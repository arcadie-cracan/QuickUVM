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
        ({"period": 8}, {"period": 2}),  # `#1.6` in whole ns is `#2`
        ({"period": 13}, {"period": 3}),  # `#2.6`: 3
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
    _load(tmp_path, _with_vip(tmp_path, vip, clock=bench))


def test_the_message_says_the_rounded_delay(tmp_path):
    with pytest.raises(ValueError) as e:
        _load(tmp_path, _with_vip(tmp_path, {"period": 8}, clock={"period": 2}))
    text = str(e.value)
    assert "(`output #1.6` in io_if.sv)" in text
    assert "where that is, rounded to whole units, 2 ns: not less than the" in text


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
