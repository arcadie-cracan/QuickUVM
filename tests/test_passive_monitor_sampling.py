"""What a PASSIVE agent's monitor reads, and when.

`@vif.cb1` resumes after the design's non-blocking assignments, so a raw `vif.x` read
there is the value from AFTER the edge. That is right for a line this agent's own driver
moves (it moves it later in the cycle) and wrong for a line that a register moves on the
edge itself, which is what feeds a passive agent: another block of a subsystem. The value
the DUT takes is the one from before the edge, `vif.cb1.x`.
That is for an item with inputs AND outputs. An agent with inputs only has no pair to
align, and keeps the raw read.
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
    _gen(tmp_path, agents=[drives, watches], reset={})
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


def test_a_monitor_on_the_duts_own_clock_loses_no_edge(tmp_path):
    """The first `sck` edge can be the first bit of a frame."""
    _gen(tmp_path, **_spi())
    assert "@vif.cb1" not in _before_the_loop(
        (tmp_path / "spi_monitor.svh").read_text()
    )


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
