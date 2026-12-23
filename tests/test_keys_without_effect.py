"""Keys that validated and changed nothing: used now, or refused with what to write.

Each refusal is paired with the legal neighbour — the same key where it means
something, or its default written out — so a rule that refuses too much fails here.
"""

from __future__ import annotations

import copy

import pytest
import yaml

from quick_uvm.generator import Generator
from quick_uvm.models import ProjectConfig

AGENT = {
    "name": "a",
    "interface": "a_if",
    "sequence_item": "a_item",
    "ports": {
        "inputs": [{"name": "din", "width": 8}],
        "outputs": [{"name": "dout", "width": 8}],
    },
}


def _cfg(agent=None, **top):
    cfg = {
        "project": {"name": "d", "author": "t"},
        "dut": {"name": "d", "clock": "clk", "reset": "rst_n"},
        "reset": {"external": True},
        "agents": [{**copy.deepcopy(AGENT), **(agent or {})}],
        "tests": [{"name": "t1"}],
    }
    return {**cfg, **copy.deepcopy(top)}


def _ports(**ports):
    base = copy.deepcopy(AGENT["ports"])
    return {"ports": {**base, **ports}}


def _load(cfg, tmp_path):
    f = tmp_path / "c.yaml"
    f.write_text(yaml.safe_dump(cfg), "utf-8")
    return ProjectConfig.from_yaml(f)


def _refused(cfg, tmp_path, *says):
    with pytest.raises(ValueError) as e:
        _load(cfg, tmp_path)
    for s in says:
        assert s in str(e.value), str(e.value)


def _gen(cfg, tmp_path):
    out = tmp_path / "tb"
    Generator(_load(cfg, tmp_path)).generate_all(out, backup=False)
    return {p.name: p.read_text("utf-8") for p in out.rglob("*") if p.is_file()}


# --- pullup on an output ----------------------------------------------------------


def test_a_pulled_up_output_is_a_net_with_a_weak_driver(tmp_path):
    outs = [{"name": "irq_n", "pullup": True}, {"name": "q", "width": 4}]
    itf = _gen(_cfg(_ports(outputs=outs)), tmp_path)["a_if.sv"]
    assert "  wire  irq_n;\n  assign (weak1, weak0) irq_n = '1;\n" in itf
    assert "logic irq_n;" not in itf
    assert "  logic [3:0] q;\n" in itf  # the other output is what it was


def test_a_pulled_up_bus_is_pulled_on_every_line(tmp_path):
    outs = [{"name": "irq_n", "width": 4, "pullup": True}]
    itf = _gen(_cfg(_ports(outputs=outs)), tmp_path)["a_if.sv"]
    assert "  wire  [3:0] irq_n;\n  assign (weak1, weak0) irq_n = '1;\n" in itf


def test_a_pullup_changes_the_interface_only(tmp_path):
    (tmp_path / "x").mkdir()
    a = _gen(_cfg(), tmp_path)
    b = _gen(
        _cfg(_ports(outputs=[{"name": "dout", "width": 8, "pullup": True}])),
        tmp_path / "x",
    )
    assert {n for n in a if a[n] != b[n]} == {"a_if.sv"}


@pytest.mark.parametrize(
    ("kind", "key", "says"),
    [
        ("inputs", "pullup", "never released"),
        ("inputs", "open_drain", "declare it under `inouts`"),
        ("outputs", "open_drain", "set `pullup: true` and drop `open_drain`"),
    ],
)
def test_a_shared_line_key_on_a_one_way_port_is_refused(tmp_path, kind, key, says):
    _refused(_cfg(_ports(**{kind: [{"name": "x", key: True}]})), tmp_path, "'x'", says)
    _load(_cfg(_ports(**{kind: [{"name": "x", key: False}]})), tmp_path)


# --- inout ports ------------------------------------------------------------------


def _inout(**kw):
    return _ports(inouts=[{"name": "dq", "width": 8, **kw}])


def test_an_inout_constraint_is_generated(tmp_path):
    item = _gen(_cfg(_inout(constraint="din[0] -> dq_oe == '1")), tmp_path)
    assert (
        "  constraint qcfg_c {\n    din[0] -> dq_oe == '1;\n  }" in item["a_item.svh"]
    )


@pytest.mark.parametrize(
    "text",
    ["dq != 0", "din[0] -> (dq == 1)", "/* x */ dq inside {1, 2}", "this.dq != 0"],
)
def test_a_constraint_on_the_sampled_line_is_refused(tmp_path, text):
    _refused(_cfg(_inout(constraint=text)), tmp_path, "`dq_o`", "`dq_oe`")


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("dq", "dq_oe inside {0, '1}"),
        ("dq", "dq_o < $bits(dq)"),
        ("d0", "d0_oe == 1'd0"),
        ("d0", "d0_oe == 1'sd 0"),
        ("b1", "b1_o == 1'b1"),
    ],
)
def test_a_constraint_on_what_we_drive_is_accepted(tmp_path, name, text):
    ports = _ports(inouts=[{"name": name, "constraint": text}])
    assert f"    {text};\n" in _gen(_cfg(ports), tmp_path)["a_item.svh"]


@pytest.mark.parametrize("style", ["manual", "field_macros"])
def test_an_inout_that_is_not_randomized(tmp_path, style):
    ag = {**_inout(randomize=False), "seq_item_style": style}
    item = _gen(_cfg(ag), tmp_path)["a_item.svh"]
    assert "rand bit [7:0] dq_o" not in item and "rand_mode" not in item
    assert "       bit [7:0] dq_o;" in item and "       bit [7:0] dq_oe;" in item
    assert "  rand bit [7:0] din;" in item


def test_an_inout_whose_randomization_is_off_by_default(tmp_path):
    item = _gen(_cfg(_inout(rand_mode=False)), tmp_path)["a_item.svh"]
    assert "  rand bit [7:0] dq_o;" in item and "  rand bit [7:0] dq_oe;" in item
    new = item[item.index("function new") : item.index("function void do_copy")]
    assert "    dq_o.rand_mode(0);" in new and "    dq_oe.rand_mode(0);" in new


@pytest.mark.parametrize(
    "kw",
    [
        {"constraint": "dq_oe == 0", "randomize": False},
        {"constraint": "dq_oe == 0", "rand_mode": False},
        {"randomize": False, "rand_mode": False},
    ],
)
def test_an_inout_follows_an_inputs_rules(tmp_path, kw):
    _refused(_cfg(_inout(**kw)), tmp_path, "inout port 'dq'")


@pytest.mark.parametrize(
    ("kw", "width"),
    [
        ({"enum": {"LO": 0, "HI": 1}}, 8),
        ({"type": "my_pkg::dq_t"}, 8),
        ({"width": 1, "struct": [{"name": "m", "width": 3}]}, 3),
    ],
)
def test_a_typed_inout_is_refused(tmp_path, kw, width):
    key = next(k for k in kw if k != "width")
    _refused(_cfg(_inout(**kw)), tmp_path, f"`{key}`", f"`width: {width}`")


# --- scoreboards, resets, sequences, fields -----------------------------------------


@pytest.mark.parametrize("extra", [[], [{"name": "s2", "source": "a"}]])
def test_a_latency_needs_two_streams(tmp_path, extra):
    sbs = [{"name": "s1", "source": "a", "max_latency": 4}, *extra]
    _refused(
        _cfg(analysis={"scoreboards": sbs}), tmp_path, "scoreboard 's1'", "'monitor'"
    )


@pytest.mark.parametrize("comb", [False, True])
def test_a_polarity_without_a_reset(tmp_path, comb):
    dut = {"name": "d", "clock": "clk", "reset": "", "combinational": comb}
    _refused(
        _cfg(dut=dut, reset={"active_low": False}), tmp_path, "`dut.reset` is empty"
    )
    _load(_cfg(dut=dut, reset={"active_low": True}), tmp_path)


def test_a_polarity_beside_a_reset_is_read(tmp_path):
    top = _gen(_cfg(reset={"active_low": False, "external": True}), tmp_path)
    assert "rst_n = 1'b1;   // assert" in top["tb_top.sv"]
    dut = {"name": "d", "clock": "clk", "reset": ""}
    lst = [{"name": "rst", "active_low": False}]
    _load(_cfg(dut=dut, reset=lst), tmp_path)


LIB = [
    {"name": "burst", "count": 16},
    {"name": "pair", "kind": "nested", "steps": ["burst", "burst"]},
]


def test_a_nested_sequence_has_no_count(tmp_path):
    lib = copy.deepcopy(LIB)
    lib[1]["count"] = 5
    _refused(_cfg({"sequences": lib}), tmp_path, "'pair'", "repeat them in `steps`")
    lib[1]["count"] = 100
    _load(_cfg({"sequences": lib}), tmp_path)


@pytest.mark.parametrize(
    ("kw", "says"),
    [
        ({"bound_size": False, "max_size": 32}, "`pay.size() <= 32`"),
        ({"bound_size": False, "min_size": 1}, "`pay.size() >= 1`"),
        (
            {"bound_size": False, "min_size": 4, "max_size": 32},
            "`pay.size() inside {[4:32]}`",
        ),
        ({"randomize": False, "max_size": 32}, "`randomize: false`"),
    ],
)
def test_bounds_that_are_switched_off(tmp_path, kw, says):
    _refused(_cfg({"fields": [{"name": "pay", **kw}]}), tmp_path, says)


@pytest.mark.parametrize(
    "kw",
    [
        {"max_size": 32, "min_size": 1},
        {"bound_size": False},
        {"randomize": False},
        {"bound_size": False, "min_size": 0, "max_size": 64},
    ],
)
def test_bounds_that_are_read_or_left_alone(tmp_path, kw):
    _load(_cfg({"fields": [{"name": "pay", **kw}]}), tmp_path)


# --- a VIP, replicas ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("top", "says"),
    [
        ({"sim": {"tools": ["xcelium"]}}, "'sim'"),
        ({"top_name": "my_top"}, "'top_name'"),
        ({"auto_virtual_sequences": False}, "'auto_virtual_sequences'"),
        (
            {"dut": {"name": "d", "reset": "rst_n", "unverified_ports": ["scan"]}},
            "'dut.unverified_ports'",
        ),
    ],
)
def test_a_vip_has_no_bench_level_keys(tmp_path, top, says):
    vip = _cfg(kind="vip", layout="packaged")
    del vip["tests"]
    _load(vip, tmp_path)
    _load({**vip, "top_name": "tb_top", "auto_virtual_sequences": True}, tmp_path)
    _refused({**vip, **top}, tmp_path, says)


def test_a_parameterized_vip_with_two_agents(tmp_path):
    """Its automatic virtual sequence was refused, with the advice to switch it off
    — which a VIP now refuses elsewhere. A VIP renders none: both load."""
    par = {"parameters": [{"name": "W", "default": 8}]}
    vip = _cfg(par, kind="vip", layout="packaged")
    del vip["tests"]
    b = _cfg({"name": "b", "interface": "b_if", "sequence_item": "b_item"})
    b["agents"][0]["ports"] = {"inputs": [{"name": "x"}], "outputs": [{"name": "y"}]}
    vip["agents"] += b["agents"]
    _load(vip, tmp_path)
    _load({**vip, "auto_virtual_sequences": False}, tmp_path)
    del vip["agents"][0]["parameters"]
    _refused({**vip, "auto_virtual_sequences": False}, tmp_path, "silently dropped")


def test_an_older_vip_manifest_says_to_generate_the_vip_again(tmp_path):
    vip = _cfg({"sequences": LIB}, kind="vip", layout="packaged")
    del vip["tests"]
    vdir = tmp_path / "vip"
    vdir.mkdir()
    Generator(_load(vip, vdir)).generate_all(vdir / "out", backup=False)
    man = next((vdir / "out").rglob("*.qvip"))
    use = _cfg(layout="packaged")
    use["agents"] = [{"name": "a", "from_vip": str(man)}]
    _load(use, tmp_path)
    data = yaml.safe_load(man.read_text("utf-8"))
    data["agents"]["a"]["config"]["sequences"][1]["count"] = 5
    man.write_text(yaml.safe_dump(data), "utf-8")
    _refused(use, tmp_path, man.name, "generate the VIP again", "nested sequence")


def test_virtual_sequences_do_not_reach_replicas(tmp_path):
    """The env handed the sequencer `a_agnt.sqr`, a handle a replicated bench does
    not declare (`a_0_agnt`, …): exit 0, and nothing that compiles."""
    vs = [{"name": "v", "body": [{"agent": "a", "sequence": "a_seq"}]}]
    cfg = _cfg({"replicas": 2}, virtual_sequences=vs)
    _refused(cfg, tmp_path, "`virtual_sequences`", "`replicas`")
    _refused({**cfg, "tests": [{"name": "t", "vseq": "v"}]}, tmp_path, "`vseq: v`")
    _load(_cfg({"replicas": 2}), tmp_path)
    _load(_cfg(virtual_sequences=vs), tmp_path)


# --- num_items beside a selected sequence ---------------------------------------------


def _seq(name, **kw):
    return {"sequence": {"agent": "a", "name": name, **kw}}


def _vseq(*steps):
    body = [{"agent": "a", "sequence": s} for s in steps]
    return [{"name": "v", "body": body}]


@pytest.mark.parametrize(
    ("test", "steps", "says"),
    [
        (_seq("burst"), None, "write `sequence: {agent: a, name: burst, count: 7}`"),
        (_seq("burst", count=9), None, "this test sends `sequence.count`, 9"),
        (_seq("pair"), None, "on the steps of that nested sequence"),
        ({"vseq": "v"}, ["burst"], "set `count` on those sequences. "),
        ({"vseq": "v"}, ["burst", "pair"], "(on the steps of a nested one)"),
    ],
)
def test_num_items_beside_a_library_sequence(tmp_path, test, steps, says):
    top = {"virtual_sequences": _vseq(*steps)} if steps else {}
    tests = [{"name": "t1", "num_items": 7, **test}]
    _refused(
        _cfg({"sequences": LIB}, tests=tests, **top),
        tmp_path,
        "test 't1': `num_items: 7` is not read",
        says,
    )
    tests[0]["num_items"] = 0
    _refused(_cfg({"sequences": LIB}, tests=tests, **top), tmp_path, "Remove it.")
    tests[0]["num_items"] = 100  # the default, as a dump writes it
    _load(_cfg({"sequences": LIB}, tests=tests, **top), tmp_path)


def test_num_items_is_kept_where_a_default_sequence_runs(tmp_path):
    top = {"virtual_sequences": _vseq("burst", "a_seq")}
    tests = [{"name": "t1", "num_items": 7}, {"name": "t2", "vseq": "v"}]
    tests[1]["num_items"] = 8
    files = _gen(_cfg({"sequences": LIB}, tests=tests, **top), tmp_path)
    assert '"num_items", 7)' in files["t1.svh"]
    assert '"num_items", 8)' in files["t2.svh"]


def test_a_composed_blocks_tests_are_not_asked(tmp_path):
    """They are not generated, and the first one's count is what the block's default
    sequence sends under the parent's top sequence."""
    for n in "xy":
        ag = {"name": n, "interface": f"{n}_if", "sequence_item": f"{n}_item"}
        ag["sequences"] = [{"name": f"{n}_burst"}]
        dut = {"name": n, "clock": "clk", "reset": "rst_n"}
        sel = {"agent": n, "name": f"{n}_burst"}
        tests = [{"name": f"{n}_t", "num_items": 7, "sequence": sel}]
        child = _cfg(ag, dut=dut, tests=tests)
        (tmp_path / f"{n}.yaml").write_text(yaml.safe_dump(child), "utf-8")
        _refused(child, tmp_path, "`num_items: 7` is not read")
    top = _cfg(dut={"name": "s", "combinational": True, "reset": ""}, reset={})
    top.update(agents=[], layout="packaged")
    top["subenvs"] = [{"name": f"u_{n}", "config": f"{n}.yaml"} for n in "xy"]
    files = _gen(top, tmp_path)
    assert "repeat(7)" in files["x_seq.svh"]


def test_a_composition_takes_the_count_of_a_test_that_reads_it(tmp_path):
    """The default sequences of a composition repeat one test's count. It was the
    first test's, even one whose virtual sequence starts library sequences only."""
    for n in "xy":
        ag = {"name": n, "interface": f"{n}_if", "sequence_item": f"{n}_item"}
        dut = {"name": n, "clock": "clk", "reset": "rst_n"}
        child = _cfg(ag, dut=dut, tests=[{"name": f"{n}_t"}])
        (tmp_path / f"{n}.yaml").write_text(yaml.safe_dump(child), "utf-8")
    top = _cfg({"sequences": LIB}, layout="packaged", reset={})
    top["dut"] = {"name": "s", "combinational": True, "reset": ""}
    top["subenvs"] = [{"name": f"u_{n}", "config": f"{n}.yaml"} for n in "xy"]
    top["virtual_sequences"] = _vseq("burst")
    top["tests"] = [{"name": "t1", "vseq": "v"}, {"name": "t2", "num_items": 7}]
    assert "repeat(7)" in _gen(top, tmp_path)["a_seq.svh"]
    assert _load(top, tmp_path).ignored_num_items == []
    top["tests"][0]["num_items"] = 7
    _refused(top, tmp_path, "test 't1': `num_items: 7` is not read next to `vseq: v`")
