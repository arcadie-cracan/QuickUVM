"""What a PASSIVE agent's monitor reads, and when.

`@vif.cb1` resumes after the design's non-blocking assignments, so a raw `vif.x` read
there is the value from AFTER the edge. That is right for a line this agent's own driver
moves (it moves it later in the cycle) and wrong for a line that a register moves on the
edge itself, which is what feeds a passive agent: another block of a subsystem. The value
the DUT takes is the one from before the edge, `vif.cb1.x`.
That is for an item with inputs AND outputs that a single-stream scoreboard compares:
the pair is what is compared. Everywhere else WHEN an item is published counts, and the
raw read has the inputs of the edge where that happens.
"""

import re

from quick_uvm.generator import Generator
from quick_uvm.models import ProjectConfig

_BASE = {
    "project": {"name": "t"},
    "dut": {"name": "d", "clock": "clk", "reset": "rst_n"},
    "reset": {"external": True},
    "tests": [{"name": "t1"}],
}
_INPUTS = [
    {"name": "op", "width": 2, "enum": {"NOP": 0, "ADD": 1}},
    {"name": "s", "struct": [{"name": "ok"}, {"name": "v", "width": 3}]},
    {"name": "pd", "packed_dims": [2, 4]},
    {"name": "ty", "width": 8, "type": "logic signed [7:0]"},
    {"name": "x", "width": 9},
]


def _agent(name="a", **over):
    return {
        "name": name,
        "interface": f"{name}_if",
        "sequence_item": f"{name}_item",
        "ports": {"inputs": _INPUTS, "outputs": [{"name": "y", "width": 8}]},
        **over,
    }


def _gen(tmp_path, **cfg):
    config = ProjectConfig.model_validate({**_BASE, **cfg})
    Generator(config).generate_all(tmp_path, backup=False)
    return config


def _raw_inputs(monitor: str) -> list[str]:
    """The inputs read around the clocking block."""
    return [
        n for n in ("op", "s", "pd", "ty", "x") if re.search(rf"vif\.{n}\b", monitor)
    ]


def _through_cb1(monitor: str) -> list[str]:
    return [
        n for n in ("op", "s", "pd", "ty", "x") if re.search(rf"cb1\.{n}\b", monitor)
    ]


def test_a_passive_agent_samples_its_inputs_through_the_clocking_block(tmp_path):
    _gen(tmp_path, agents=[_agent(active=False)])
    mon = (tmp_path / "a_monitor.svh").read_text()
    assert _raw_inputs(mon) == []
    assert _through_cb1(mon) == ["op", "s", "pd", "ty", "x"]


_B = _agent("b", ports={"inputs": [{"name": "r"}], "outputs": [{"name": "z"}]})


def _reads(tmp_path, where, **cfg):
    """How agent `a` (passive, inputs and outputs) reads its inputs: raw or cb1."""
    _gen(tmp_path / where, agents=[_agent(active=False), _B], **cfg)
    mon = (tmp_path / where / "a_monitor.svh").read_text()
    assert bool(_raw_inputs(mon)) != bool(_through_cb1(mon))
    # and the monitor says which of the two it does
    said = "Through the clocking block" in mon
    assert said == bool(_through_cb1(mon))
    assert ("is read with its new value" in mon) != said
    assert ("is no handshake" in mon) == said
    return "cb1" if said else "raw"


def _board(source, monitor=None, **over):
    ends = {"source": source, "monitor": monitor} if monitor else {"source": source}
    return {"name": f"{source}_{monitor}", **ends, **over}


def test_only_a_single_stream_scoreboard_compares_the_pair(tmp_path):
    """A request that reached a two-stream scoreboard a clock later came after an answer
    of the same cycle: SB_NOEXP on 46 of 52 vectors with `match: out_of_order`, on a bench
    that passed with 1.12.0. (Simulated.)"""
    ooo = {"match": "out_of_order", "match_key": "z"}
    for where, boards, how in (
        ("implicit", None, "cb1"),
        ("single", [_board("a")], "cb1"),
        ("both", [_board("a"), _board("a", "b")], "cb1"),
        ("source", [_board("a", "b", **ooo)], "raw"),
        ("monitor", [_board("b", "a")], "raw"),
        ("other", [_board("b")], "raw"),
        ("none", [], "raw"),
    ):
        cfg = {} if boards is None else {"analysis": {"scoreboards": boards}}
        assert _reads(tmp_path, where, **cfg) == how, where


def test_a_composed_block_is_asked_for_its_own_scoreboards(tmp_path):
    cfg = {**_BASE, "agents": [_agent(active=False), _B]}
    for boards, how in (([_board("a")], True), ([_board("a", "b")], False)):
        block = ProjectConfig.model_validate(
            {**cfg, "analysis": {"scoreboards": boards}}
        )
        gen = Generator(block)._of_block(block)
        specs = gen.files_to_generate(subenv=True)
        (mon,) = [s for s in specs if s.output == "a_monitor.svh"]
        assert mon.context["pairs_at_cb1"] is how


def test_a_vip_reads_as_before(tmp_path):
    vip = {k: v for k, v in _BASE.items() if k != "tests"}
    vip |= {"kind": "vip", "layout": "packaged", "agents": [_agent(active=False)]}
    config = ProjectConfig.model_validate(vip)
    Generator(config).generate_all(tmp_path, backup=False)
    (mon,) = tmp_path.rglob("a_monitor.svh")
    assert _through_cb1(mon.read_text()) == []


def test_an_active_agent_beside_it_is_unchanged(tmp_path):
    _gen(tmp_path, agents=[_agent()])
    mon = (tmp_path / "a_monitor.svh").read_text()
    assert _raw_inputs(mon) == ["op", "s", "pd", "ty", "x"]
    assert _through_cb1(mon) == []


def test_the_reset_is_tested_again_through_the_clocking_block_too(tmp_path):
    # an agent-driven reset is one of the inputs; a passive agent only watches it
    drives = _agent("a", ports={"inputs": [{"name": "rst_n"}], "outputs": []})
    watches = _agent(
        "b",
        active=False,
        reset_port="b_rst_n",
        ports={
            "inputs": [{"name": "b_rst_n"}, {"name": "x", "width": 9}],
            "outputs": [{"name": "z"}],
        },
    )
    boards = {"scoreboards": [{"name": "sb", "source": "b"}]}
    _gen(tmp_path, agents=[drives, watches], reset={}, analysis=boards)
    mon = (tmp_path / "b_monitor.svh").read_text()
    assert re.search(r"if \(!vif\.cb1\.b_rst_n\)", mon)
    assert not re.search(r"vif\.b_rst_n\b", mon)
    active = (tmp_path / "a_monitor.svh").read_text()
    assert re.search(r"if \(!vif\.rst_n\)", active)


def test_a_passive_agent_of_a_combinational_dut_keeps_its_own_sampling(tmp_path):
    _gen(
        tmp_path,
        dut={"name": "d", "combinational": True, "reset": ""},
        reset={},
        agents=[_agent("b", active=False)],
    )
    # both read at the same instant, after the DUT settled: nothing to repair there
    assert "PASSIVE, so other logic" not in (tmp_path / "b_monitor.svh").read_text()


def _spi(**over):
    return {
        "agents": [
            _agent("h", clock="clk", reset="rst_n"),
            {
                "name": "spi",
                "interface": "spi_if",
                "sequence_item": "spi_item",
                "clock": "sck",
                "active": False,
                "ports": {"outputs": [{"name": "mosi"}]},
                **over,
            },
        ],
        "clock": [
            {"name": "clk", "period": 10},
            {"name": "sck", "period": 40, "source": "dut"},
        ],
        "reset": [{"name": "rst_n", "active_low": True, "clock": "clk"}],
    }


def _before_the_loop(monitor: str) -> str:
    run = monitor[monitor.index("task run_phase") :]
    return run[: run.index("forever")]


def _primes(folder, monitor="spi_monitor.svh") -> bool:
    text = _before_the_loop((folder / monitor).read_text())
    # one of the two: the clock is waited for, or the comment says that it is not
    assert ("@vif.cb1;" in text) != ("No clock is skipped here" in text)
    return "@vif.cb1;" in text


_BOARD = {"scoreboards": [{"name": "sb", "source": "h", "monitor": "spi"}]}


def test_a_monitor_on_the_duts_own_clock_loses_no_edge(tmp_path):
    """The first `sck` edge can be the first bit of a frame. It is kept where nothing
    compares the stream, and where `emit_when:` says which items count."""
    _gen(tmp_path / "implicit", **_spi())  # the scoreboard is on the first agent
    assert not _primes(tmp_path / "implicit")
    _gen(tmp_path / "none", **_spi(), analysis={"scoreboards": []})
    assert not _primes(tmp_path / "none")
    ports = {"outputs": [{"name": "mosi"}, {"name": "ok"}]}
    _gen(tmp_path / "ew", **_spi(ports=ports, emit_when="ok"), analysis=_BOARD)
    assert not _primes(tmp_path / "ew")


def test_a_compared_stream_keeps_its_first_item(tmp_path):
    """A forwarded clock runs from the start: the value on its first edge answers no
    request, and the scoreboard was one item off for the whole run."""
    _gen(tmp_path / "two", **_spi(), analysis=_BOARD)
    assert _primes(tmp_path / "two")
    text = (tmp_path / "two/spi_monitor.svh").read_text()
    assert "The first edge is skipped" in text and "`emit_when: <" in text
    alone = {"scoreboards": [{"name": "sb", "source": "spi"}]}
    _gen(tmp_path / "source", **_spi(), analysis=alone)
    assert _primes(tmp_path / "source")
    # the implicit scoreboard is on the first agent
    cfg = _spi()
    cfg["agents"].reverse()
    _gen(tmp_path / "implicit", **cfg)
    assert _primes(tmp_path / "implicit")


def test_a_stream_someone_else_may_compare_keeps_its_first_item(tmp_path):
    """A VIP, and a block of a composition: the scoreboard can be in another file."""
    cfg = ProjectConfig.model_validate(
        {**_BASE, **_spi(), "analysis": {"scoreboards": []}}
    )
    gen, spi = Generator(cfg), cfg.agents[1]
    assert not gen._stream_compared(spi)
    assert gen._of_block(cfg)._stream_compared(spi)
    vip = {
        "project": {"name": "t"},
        "kind": "vip",
        "layout": "packaged",
        "dut": {"name": "d", "reset": ""},
        "clock": _spi()["clock"],
        "agents": _spi()["agents"][1:],
    }
    Generator(ProjectConfig.model_validate(vip)).generate_all(tmp_path, backup=False)
    assert _primes(tmp_path)


def test_a_passive_agent_with_inputs_only_is_sampled_as_before(tmp_path):
    """No output, so no pair to align. The raw value after the edge is the one the DUT
    takes at the NEXT edge, where the item is published: through the clocking block it
    came a clock late, and an out-of-order scoreboard got the answer before the request.
    """
    _gen(
        tmp_path / "in",
        agents=[_agent("a", active=False, ports={"inputs": _INPUTS, "outputs": []})],
    )
    mon = (tmp_path / "in/a_monitor.svh").read_text()
    assert _raw_inputs(mon) == ["op", "s", "pd", "ty", "x"]
    assert _through_cb1(mon) == []
    assert "Through the clocking block" not in mon
    # a shared line is an output too: it is read with the inputs of its edge
    ports = {"inputs": _INPUTS, "inouts": [{"name": "sda"}]}
    _gen(tmp_path / "io", agents=[_agent("a", active=False, ports=ports)])
    mon = (tmp_path / "io/a_monitor.svh").read_text()
    assert _raw_inputs(mon) == []


def test_the_priming_clock_stays_where_an_item_needs_it(tmp_path):
    # an output at the first edge answers no input this monitor has seen
    ports = {"inputs": [{"name": "miso"}], "outputs": [{"name": "mosi"}]}
    _gen(tmp_path / "in", **_spi(ports=ports))
    assert "@vif.cb1" in _before_the_loop((tmp_path / "in/spi_monitor.svh").read_text())
    # a clock of the testbench runs from the start: an edge more or less is no loss
    outputs = {"outputs": [{"name": "q"}]}
    _gen(tmp_path / "tb", agents=[_agent(), _agent("b", active=False, ports=outputs)])
    assert "@vif.cb1" in _before_the_loop((tmp_path / "tb/b_monitor.svh").read_text())
