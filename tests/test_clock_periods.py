"""The period of a generated clock is the YAML's, whatever number it is.

`clkgen` halved it in whole numbers: 5 ns ran at 4 ns, and 1 ns was `forever #0`, which
hangs at time 0. An odd period is written as two unequal halves now, and a clock of one
time unit is refused, with the finer unit to write it in. The same arithmetic gave a
reset without a clock its delay in the wrong unit.

Simulated with Verilator on the generated clkgen: periods 3 and 5 are exact in both of
its forms, next to a clock of 10.
"""

import re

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


def _two(*clocks, **reset):
    """a bench with two clock domains, an agent on each"""
    names = [c["name"] for c in clocks]
    return _bench(
        dut={"name": "d", "clock": names[0]},
        clock=list(clocks),
        reset=[{"name": "rst_n", **reset}],
        agents=[_agent("a", "x", clock=names[0]), _agent("b", "w", clock=names[1])],
    )


def _load(folder, cfg, name="c.yaml"):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(yaml.safe_dump(cfg, sort_keys=False))
    return ProjectConfig.from_yaml(folder / name)


def _gen(folder, cfg, name="c.yaml"):
    out = folder / "gen"
    Generator(_load(folder, cfg, name)).generate_all(out, backup=False)
    return {p.name: p.read_text() for p in out.iterdir()}


# --- odd periods ------------------------------------------------------------


@pytest.mark.parametrize("period, low, high", [(3, 1, 2), (5, 2, 3), (101, 50, 51)])
def test_an_odd_period_is_kept_exactly(tmp_path, period, low, high):
    clkgen = _gen(tmp_path, _bench(clock={"period": period}))["clkgen.sv"]
    halves = [int(n) for n in re.findall(r"^\s+#(\d+) clk = ~clk;", clkgen, re.M)]
    # from 0: the first half is the low one, so the edge the drive delay is counted
    # from is followed by the longer half
    assert halves == [low, high] and sum(halves) == period


def test_an_even_period_is_written_as_it_was(tmp_path):
    clkgen = _gen(tmp_path, _bench(clock={"period": 6}))["clkgen.sv"]
    assert "    forever #3 clk = ~clk;\n" in clkgen and "odd" not in clkgen


def test_two_clocks_one_of_them_odd(tmp_path):
    odd = _gen(
        tmp_path / "odd",
        _two({"name": "clk", "period": 10}, {"name": "fclk", "period": 5}),
    )
    assert "clkgen #(5) ck_fclk (fclk);" in odd["tb_top.sv"]
    assert "#(PERIOD / 2) clk = ~clk;" in odd["clkgen.sv"]
    assert "#(PERIOD - PERIOD / 2) clk = ~clk;" in odd["clkgen.sv"]
    even = _gen(
        tmp_path / "even",
        _two({"name": "clk", "period": 10}, {"name": "fclk", "period": 4}),
    )
    assert "    forever #(PERIOD / 2) clk = ~clk;\n" in even["clkgen.sv"]


def test_a_clock_the_dut_drives_does_not_change_the_generator(tmp_path):
    """its period is a hint: no clkgen makes it, odd or 1"""
    files = _gen(
        tmp_path,
        _two(
            {"name": "clk", "period": 10}, {"name": "sck", "period": 1, "source": "dut"}
        ),
    )
    assert "    forever #(PERIOD / 2) clk = ~clk;\n" in files["clkgen.sv"]


# --- a period of one time unit ----------------------------------------------


def test_one_time_unit_has_no_half(tmp_path):
    with pytest.raises(ValueError, match="`period: 1000, unit: ps`"):
        _load(tmp_path, _bench(clock={"period": 1}))
    ok = _gen(tmp_path / "ps", _bench(clock={"period": 1000, "unit": "ps"}))
    assert "forever #500 clk = ~clk;" in ok["clkgen.sv"]


def test_the_smallest_unit_has_no_finer_one(tmp_path):
    with pytest.raises(ValueError, match="longer period"):
        _load(tmp_path, _bench(clock={"period": 1, "unit": "fs"}))


def test_a_finer_unit_elsewhere_makes_it_longer(tmp_path):
    """1 us next to a 10 ns clock is 1000 time units of the bench"""
    slow, fast = {"name": "slow", "period": 1, "unit": "us"}, {"name": "fast"}
    files = _gen(tmp_path, _two(slow, fast))
    assert "clkgen #(1000) ck_slow (slow);" in files["tb_top.sv"]
    with pytest.raises(ValueError, match="clock 'fast': a period of 1 ns"):
        _load(tmp_path / "one", _two(slow, {**fast, "period": 1}))


def test_a_vip_generates_no_clock_and_its_self_test_does(tmp_path):
    vip = {"project": {"name": "v"}, "kind": "vip", "layout": "packaged"}
    vip |= {"clock": {"period": 1}, "agents": [_agent()]}
    assert "clkgen.sv" not in _gen(tmp_path / "vip", vip)
    with pytest.raises(ValueError, match="a period of 1 ns"):
        _load(tmp_path / "self", vip | {"kind": "selftest"})


# --- compositions -------------------------------------------------------------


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


def test_a_composition_asks_the_clocks_it_generates(tmp_path):
    odd = _gen(tmp_path / "odd", _soc(tmp_path / "odd", first={"period": 5}))
    assert "clkgen #(5) ck_one_clk (one_clk);" in odd["tb_top.sv"]
    assert "#(PERIOD - PERIOD / 2) clk = ~clk;" in odd["clkgen.sv"]
    even = _gen(tmp_path / "even", _soc(tmp_path / "even"))
    assert "    forever #(PERIOD / 2) clk = ~clk;\n" in even["clkgen.sv"]
    with pytest.raises(ValueError, match="block 'two': clock 'clk': a period of 1 ns"):
        _load(tmp_path / "one", _soc(tmp_path / "one", second={"period": 1}))


def test_a_clock_a_composition_does_not_use_is_not_asked(tmp_path):
    """a combinational block sits on the top's clock, and the top's own is there only
    for such a block (or a boundary agent)"""
    block = tmp_path / "block"
    files = _gen(block, _soc(block, first={"period": 1}, comb=("one",)))
    assert "clkgen #(10) ck_two_clk (two_clk);" in files["tb_top.sv"]
    top = tmp_path / "top"
    _gen(top, _soc(top, clock={"period": 1}))
    shared = tmp_path / "shared"
    with pytest.raises(ValueError, match="clock 'clk': a period of 1 ns"):
        _load(shared, _soc(shared, comb=("one",), clock={"period": 1}))


# --- a reset without a clock --------------------------------------------------


def test_a_reset_without_a_clock_waits_five_periods_of_the_first(tmp_path):
    slow, fast = {"name": "slow", "period": 1, "unit": "us"}, {"name": "fast"}
    top = _gen(tmp_path / "units", _two(slow, fast))["tb_top.sv"]
    assert "    #5000;\n" in top  # it was #5: 5 ns, before the first edge of `slow`
    assert (
        "    #50;\n" in _gen(tmp_path / "ns", _two({"name": "clk"}, fast))["tb_top.sv"]
    )


def test_the_advice_in_a_composition_names_the_other_clocks(tmp_path):
    """one time unit for all blocks: the clock alone in ps was the next refusal"""
    with pytest.raises(ValueError) as e:
        _load(tmp_path, _soc(tmp_path, first={"period": 1}, second={"period": 2}))
    text = str(e.value)
    assert text.startswith("block 'one': clock 'clk': a period of 1 ns")
    assert "composed blocks share one time unit: block 'two': `period: 2000" in text
    ps = [{"period": n, "unit": "ps"} for n in (1000, 2000)]
    _load(tmp_path / "ok", _soc(tmp_path / "ok", *ps))
    # with the clock of the file itself, where a block sits on it
    shared = tmp_path / "shared"
    with pytest.raises(ValueError, match="the clock of this file `period: 10000, "):
        _load(shared, _soc(shared, first={"period": 1}, comb=("two",)))


def test_the_advice_for_one_bench_stays_short(tmp_path):
    slow, fast = {"name": "slow", "period": 1}, {"name": "fast"}
    with pytest.raises(ValueError, match="unit: ps`\\.$"):
        _load(tmp_path, _two(slow, fast))
