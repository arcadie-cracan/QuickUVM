"""A VIP drives its pins a number of time units after the clock edge, computed from the
VIP's own clock. The consumer compiles that number under its own -timescale, on its own
clock: `output #2000`, 2 ns in a VIP written in ps, was 2000 ns in a bench in ns, no
stimulus reached the DUT, and the test passed. The manifest says the delay and its unit
now, and a consumer whose clock cannot take it is refused.
"""

import pytest
import yaml

from quick_uvm.generator import Generator
from quick_uvm.models import ProjectConfig


def _agent(name="a", port="x", **over):
    return {
        "name": name,
        "interface": f"{name}_if",
        "sequence_item": f"{name}_item",
        "ports": {
            "inputs": [{"name": port, "width": 8}],
            "outputs": [{"name": f"{port}_q", "width": 8}],
        },
        **over,
    }


def _bench(**over):
    return {"project": {"name": "p"}, "dut": {"name": "d"}, "agents": [_agent()]} | over


def _load(folder, cfg, name="c.yaml"):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(yaml.safe_dump(cfg, sort_keys=False))
    return ProjectConfig.from_yaml(folder / name)


def _gen(folder, cfg, name="c.yaml"):
    out = folder / "gen"
    Generator(_load(folder, cfg, name)).generate_all(out, backup=False)
    return {p.name: p.read_text() for p in out.iterdir()}


def _soc(folder, first=None, second=None, comb=(), **top):
    """two blocks, each with a clock of its own unless `comb` names it"""
    folder.mkdir(parents=True, exist_ok=True)
    for name, port, clock in ("one", "x", first), ("two", "w", second):
        block = _bench(
            layout="packaged",
            dut={"name": name, "reset": ""},
            agents=[_agent(f"{name}_a", port)],
            clock=clock or {},
        )
        if name in comb:
            block["dut"]["combinational"] = True
        (folder / f"{name}.yaml").write_text(yaml.safe_dump(block))
    return {
        "project": {"name": "s"},
        "layout": "packaged",
        "dut": {"name": "soc", "reset": "", "combinational": True},
        "subenvs": [{"name": n, "config": f"{n}.yaml"} for n in ("one", "two")],
    } | top


def _with_vip(folder, vip_clock=None, manifest=None, agent=None, **over):
    """a consumer of a VIP generated with `vip_clock`; `manifest` edits its .qvip"""
    vip = {"project": {"name": "v"}, "kind": "vip", "layout": "packaged"}
    vip |= {"clock": vip_clock or {}, "agents": [_agent("io", **(agent or {}))]}
    _gen(folder / "v", vip)
    qvip = folder / "v" / "gen" / "v.qvip"
    if manifest:
        data = yaml.safe_load(qvip.read_text())
        manifest(data["agents"]["io"])
        qvip.write_text(yaml.safe_dump(data))
    return (
        _bench(
            layout="packaged",
            dut={"name": "d", "reset": ""},
            agents=[{"name": "io", "from_vip": "v/gen/v.qvip"}],
        )
        | over
    )


def test_the_manifest_says_the_drive_delay_and_its_unit(tmp_path):
    _with_vip(tmp_path, {"period": 5000, "unit": "ps", "drive_offset_pct": 21})
    data = yaml.safe_load((tmp_path / "v" / "gen" / "v.qvip").read_text())
    io = data["agents"]["io"]
    assert (io["drive_skew"], io["timescale_unit"]) == (1050, "ps")
    assert "output #1050;" in (tmp_path / "v" / "gen" / "io_if.sv").read_text()


@pytest.mark.parametrize(
    "vip, bench",
    [
        ({"period": 10000, "unit": "ps"}, {}),  # one clock, written in two units
        ({"period": 100}, {"period": 10}),  # `#20`: two cycles late
        ({"period": 50}, {"period": 10}),  # `#10`: on the next edge
    ],
)
def test_a_delay_the_consumers_clock_cannot_take_is_refused(tmp_path, vip, bench):
    with pytest.raises(ValueError, match="(?s)agent 'io' comes from a VIP.*again"):
        _load(tmp_path, _with_vip(tmp_path, vip, clock=bench))


@pytest.mark.parametrize(
    "vip, bench",
    [
        ({}, {}),
        ({}, {"period": 10000, "unit": "ps"}),  # 2 ps after the edge: early, and right
        ({"period": 10}, {"period": 100}),
        ({"period": 45}, {"period": 10}),  # `#9`
        ({"period": 7}, {"period": 2}),  # `#1.4` is `#1`
        ({"period": 12}, {"period": 3}),  # `#2.4`: 2
        ({"period": 2}, {"period": 2}),  # `#0.4`: with the edge
    ],
)
def test_a_delay_inside_the_period_is_not(tmp_path, vip, bench):
    cfg = _load(tmp_path, _with_vip(tmp_path, vip, clock=bench))
    assert cfg.load_notes == []


# The bench runs in whole units: `#1.6` in a period of 2 is `#2`, the next edge, where a
# right DUT passed in two simulators and failed in the third. Refused, for an agent of a
# VIP and for one of the bench.

LATE = {"period": 2, "drive_offset_pct": 80}


def _refused(folder, cfg):
    with pytest.raises(ValueError) as said:
        _load(folder, cfg)
    return str(said.value)


@pytest.mark.parametrize(
    "vip, bench, said",
    [
        ({"period": 8}, {"period": 2}, "1.6 ns"),
        ({"period": 13}, {"period": 3}, "2.6 ns"),
    ],
)
def test_a_vips_delay_rounded_to_the_period_is_refused(tmp_path, vip, bench, said):
    note = _refused(tmp_path, _with_vip(tmp_path, vip, clock=bench))
    assert f"agent 'io' drives its pins {said} after the edge of clock" in note
    assert "VIP's own configuration a smaller `drive_offset_pct`" in note


def test_the_vip_itself_is_told(tmp_path):
    """Its own clock runs nothing: 2.7 ns is a full period of it, and a good delay in a
    bench of 10 ns. The bench that has such a clock refuses it."""
    vip = _bench(kind="vip", layout="packaged", agents=[_agent("io")])
    vip["clock"] = {"period": 3, "drive_offset_pct": 90}
    (note,) = _load(tmp_path, vip).load_notes
    assert "agent 'io' drives its pins 2.7 ns after" in note
    # the finer unit would only move the refusal to the consumer
    assert "finer unit" not in note
    assert "A bench with such a clock and a clocked DUT refuses this VIP" in note
    # a VIP usually has no `dut:`, and says it all the same
    assert _load(tmp_path, {k: v for k, v in vip.items() if k != "dut"}).load_notes == [
        note
    ]
    _load(tmp_path, _with_vip(tmp_path, vip["clock"], clock={"period": 10}))


def test_a_combinational_dut_takes_a_pin_that_moves_on_the_edge(tmp_path):
    """Its inputs and outputs are read together, just before the next edge."""
    dut = {"name": "d", "reset": "", "combinational": True}
    assert _load(tmp_path, _bench(clock=LATE, dut=dut)).load_notes == []


def test_an_agent_that_drives_nothing_is_not_asked(tmp_path):
    out = _agent() | {"ports": {"inputs": [], "outputs": [{"name": "q"}]}}
    assert _load(tmp_path, _bench(clock=LATE, agents=[out])).load_notes == []


def test_the_clock_of_a_combinational_block_and_the_one_it_runs_on(tmp_path):
    """Its interface has the delay of the clock in its own file: `#2000`, in ns."""
    ps = {"period": 10000, "unit": "ps"}
    top = _soc(tmp_path, first=ps, second=ps, comb=("one", "two"))
    said = _refused(tmp_path, top | {"clock": {"period": 10}})
    assert "block 'one': agent 'one_a' drives its pins 2000 ns after" in said
    assert "clock 'clk' of the block's configuration the same `period: 10, uni" in said
    # two cycles late do no harm: inputs and outputs are sampled together
    slow = {"period": 100}
    _load(tmp_path, _soc(tmp_path, first=slow, second=slow, comb=("one", "two")))


def test_a_boundary_agent_over_combinational_blocks_is_not_asked(tmp_path):
    for comb in (("one", "two"), ("one",)):
        top = _soc(tmp_path, first=LATE, second={"period": 2}, comb=comb)
        top |= {"clock": LATE, "agents": [_agent("bd")]}
        if comb == ("one", "two"):
            _load(tmp_path, top)
        else:
            assert "agent 'bd' drives its pins 1.6 ns after" in _refused(tmp_path, top)


def test_an_ordinary_agents_too(tmp_path):
    note = _refused(tmp_path, _bench(clock=LATE))
    assert "agent 'a' drives its pins 1.6 ns after the edge of clock" in note
    assert "(`output #1.6` in a_if.sv)" in note
    assert "smaller `drive_offset_pct`, or write it in a finer unit (`period: " in note
    for clock in (
        {"period": 2000, "unit": "ps", "drive_offset_pct": 80},  # what it asks for
        {"period": 2, "drive_offset_pct": 74},
        {"period": 10, "drive_offset_pct": 94},
    ):
        assert _load(tmp_path, _bench(clock=clock)).load_notes == []
    passive = _bench(clock=LATE, agents=[_agent(active=False)])
    assert _load(tmp_path, passive).load_notes == []


def test_the_agent_of_a_block_too(tmp_path):
    note = _refused(tmp_path, _soc(tmp_path, first=LATE))
    assert "block 'one': agent 'one_a' drives its pins 1.6 ns after" in note
    assert "Give the clock a smaller `drive_offset_pct`." in note


def test_what_is_not_judged(tmp_path):
    slow = {"period": 100}

    def older(entry):
        del entry["drive_skew"], entry["timescale_unit"]

    _load(tmp_path / "old", _with_vip(tmp_path / "old", slow, older))
    # a passive agent drives nothing
    passive = {"active": False}
    _load(tmp_path / "p", _with_vip(tmp_path / "p", slow, agent=passive, clock={}))


def test_a_combinational_block_is_on_the_clock_of_the_composition(tmp_path):
    """not on its own, which is not generated there"""
    top = _soc(tmp_path)
    block = _with_vip(tmp_path, {"period": 100}, clock={"period": 10})
    block["dut"] |= {"name": "one", "combinational": True}
    (tmp_path / "one.yaml").write_text(yaml.safe_dump(block))
    _load(tmp_path, top | {"clock": {"period": 100}})
    with pytest.raises(ValueError, match="'io' comes from a VIP.*20 ns: not less"):
        _load(tmp_path, top)


def test_a_block_that_takes_the_vip_is_asked_too(tmp_path):
    for sub, clock in ("ok", {"period": 100}), ("late", {"period": 10}):
        folder = tmp_path / sub
        top = _soc(folder)
        block = _with_vip(folder, {"period": 100}, clock=clock)
        block["dut"]["name"] = "one"
        (folder / "one.yaml").write_text(yaml.safe_dump(block))
        if sub == "ok":
            _load(folder, top)
        else:
            with pytest.raises(ValueError, match="block 'one': agent 'io' comes from"):
                _load(folder, top)
