"""K2 — whitebox PROBE observation (`probes:`).

Opt-in taps of INTERNAL DUT signals via a hierarchical reference (XMR) republished on
a generated probe interface (OBSERVE-only) + a passive probe monitor for coverage.
Byte-identical when absent (locked across examples by test_example_byte_identity; the
wbx example exercises the ON path end-to-end on Xcelium, incl. a mutation proof).
"""

import re

import pytest

from quick_uvm.generator import Generator
from quick_uvm.models import (
    AgentConfig,
    DutConfig,
    PortConfig,
    ProbeConfig,
    ProjectConfig,
    ProjectMeta,
)
from quick_uvm.models import (
    TestConfig as TConf,
)


def _ag(n="cmd"):
    return AgentConfig(
        name=n,
        interface=f"{n}_if",
        sequence_item=f"{n}_it",
        ports={
            "inputs": [
                PortConfig(name="push", width=1),
                PortConfig(name="data", width=8),
            ],
            "outputs": [PortConfig(name="busy", width=1, randomize=False)],
        },
    )


def _cfg(probes=None):
    return ProjectConfig(
        project=ProjectMeta(name="d"),
        dut=DutConfig(name="d", reset="rst_n", external_reset=True),
        agents=[_ag()],
        tests=[TConf(name="t")],
        probes=probes or [],
    )


def _gen(tmp_path, probes):
    Generator(_cfg(probes)).generate_all(tmp_path)
    return tmp_path


# ---- byte-identical when absent --------------------------------------------


def test_absent_emits_no_probe_artifacts(tmp_path):
    _gen(tmp_path, [])
    assert not (tmp_path / "d_probe_if.sv").exists()
    assert not (tmp_path / "d_probe_monitor.svh").exists()
    assert "probe_if" not in (tmp_path / "tb_top.sv").read_text()
    assert "probe_mon" not in (tmp_path / "d_env.svh").read_text()


# ---- interface: raw taps + clocking + SVA hook -----------------------------


def test_probe_interface_fields_and_clocking(tmp_path):
    _gen(
        tmp_path,
        [
            ProbeConfig(name="lvl", path="u_fifo.fill", width=3),
            ProbeConfig(name="st", path="u_c.st", enum={"A": 0, "B": 1}, width=2),
            ProbeConfig(name="acc", path="u_dsp.acc", real=True),
        ],
    )
    ifc = (tmp_path / "d_probe_if.sv").read_text()
    # raw bits for integral; real declared directly
    assert "logic [2:0] lvl;" in ifc
    assert "logic [1:0] st;" in ifc
    assert "real acc;" in ifc
    # integral probes are in the sampling clocking block; the real one is NOT
    assert "input lvl;" in ifc and "input st;" in ifc
    assert "input acc;" not in ifc
    assert "pragma quickuvm custom probe_sva begin" in ifc


# ---- top: XMR taps (relative to the DUT instance) + config_db publish -------


def test_top_xmr_and_config_db(tmp_path):
    _gen(tmp_path, [ProbeConfig(name="lvl", path="u_fifo.fill_level", width=3)])
    top = (tmp_path / "tb_top.sv").read_text()
    assert "d_probe_if probe_if (.clk(clk), .rst_n(rst_n));" in top
    assert "assign probe_if.lvl = dut_inst.u_fifo.fill_level;" in top
    assert (
        'uvm_config_db#(virtual d_probe_if)::set(null, "*", "d_probe_vif", probe_if);'
        in top
    )


# ---- monitor: symbolic enum coverage via $cast -----------------------------


def test_probe_monitor_symbolic_coverage(tmp_path):
    _gen(
        tmp_path,
        [
            ProbeConfig(name="lvl", path="u_fifo.fill", width=3, coverage=True),
            ProbeConfig(
                name="st",
                path="u_c.st",
                enum={"A": 0, "B": 1, "C": 2},
                width=2,
                coverage=True,
            ),
        ],
    )
    mon = (tmp_path / "d_probe_monitor.svh").read_text()
    assert "} st_e;" in mon  # black-box enum typedef for symbolic bins
    assert "st_e s_st;" in mon
    assert "s_st = st_e'(vif.mon_cb.st);" in mon  # cast raw -> typed
    assert "s_lvl = vif.mon_cb.lvl;" in mon  # plain width: direct
    assert "cp_st: coverpoint s_st;" in mon
    # the env instantiates the probe monitor
    assert (
        "probe_mon = d_probe_monitor::type_id::create"
        in (tmp_path / "d_env.svh").read_text()
    )


def test_probes_without_coverage_skip_monitor(tmp_path):
    # observe + SVA only (no coverage) -> interface + taps, but NO probe monitor
    _gen(tmp_path, [ProbeConfig(name="lvl", path="u_fifo.fill", width=3)])
    assert (tmp_path / "d_probe_if.sv").exists()
    assert not (tmp_path / "d_probe_monitor.svh").exists()
    assert "probe_mon" not in (tmp_path / "d_env.svh").read_text()


# ---- fail-closed validation ------------------------------------------------


def test_real_probe_rejects_coverage():
    with pytest.raises(Exception, match="covergroup"):
        ProbeConfig(name="a", path="x", real=True, coverage=True)


def test_real_probe_exclusive_with_width():
    with pytest.raises(Exception, match="exclusive"):
        ProbeConfig(name="a", path="x", real=True, width=4)


def test_probe_empty_path_rejected():
    with pytest.raises(Exception, match="non-empty"):
        ProbeConfig(name="a", path="   ")


def test_probe_name_collides_with_agent_port_rejected():
    with pytest.raises(Exception, match="collides"):
        _cfg([ProbeConfig(name="push", path="u.x")])  # 'push' is an agent port


def test_probe_duplicate_names_rejected():
    with pytest.raises(Exception, match="unique"):
        _cfg([ProbeConfig(name="p", path="a"), ProbeConfig(name="p", path="b")])


def test_probe_unknown_clock_rejected():
    with pytest.raises(Exception, match="not a declared clock"):
        _cfg([ProbeConfig(name="p", path="x", clock="nope")])


# ---- a packed struct: a coverpoint per leaf member -------------------------

_HDR = [
    {
        "name": "tag",
        "struct": [
            {"name": "cls", "width": 2, "enum": {"STD": 0, "EXT": 1}},
            {"name": "id", "width": 4},
        ],
    },
    {"name": "lanes", "packed_dims": [2, 4]},
    {"name": "en"},
]


def _struct_probe(name="hdr", members=_HDR, **kw):
    return ProbeConfig(
        **{"name": name, "path": f"u.{name}", "struct": members, "coverage": True, **kw}
    )


def test_a_covered_struct_probe_has_a_coverpoint_per_leaf_member(tmp_path):
    _gen(tmp_path, [_struct_probe()])
    assert "logic [14:0] hdr;" in (tmp_path / "d_probe_if.sv").read_text()
    mon = (tmp_path / "d_probe_monitor.svh").read_text()
    # innermost typedef first, in the class; the members are 4-state, so that an X
    # of the design is not covered as a 0
    order = [
        "  typedef enum logic [1:0] {\n    STD = 0,\n    EXT = 1\n  } hdr_tag_cls_e;\n",
        "    hdr_tag_cls_e cls;\n    logic [3:0] id;\n  } hdr_tag_t;\n",
        "    hdr_tag_t tag;\n    logic [1:0][3:0] lanes;\n    logic en;\n  } hdr_t;\n",
        "  hdr_t s_hdr;\n",
        "    cp_hdr_tag_cls: coverpoint s_hdr.tag.cls;\n"
        "    cp_hdr_tag_id: coverpoint s_hdr.tag.id;\n"
        "    cp_hdr_lanes: coverpoint s_hdr.lanes;\n"
        "    cp_hdr_en: coverpoint s_hdr.en;\n",
        "void'($cast(s_hdr, vif.mon_cb.hdr));",
    ]
    at = [mon.find(s) for s in order]
    assert -1 not in at and at == sorted(at), list(zip(at, order, strict=True))
    assert "bit " not in mon.split("covergroup")[0].split("vif;")[1]


def test_a_struct_probe_without_coverage_is_only_raw_bits(tmp_path):
    _gen(tmp_path, [_struct_probe(coverage=False)])
    assert "logic [14:0] hdr;" in (tmp_path / "d_probe_if.sv").read_text()
    assert not (tmp_path / "d_probe_monitor.svh").exists()


_BIT = [{"name": "x"}]


@pytest.mark.parametrize(
    "probes, twice",
    [
        # two enums: a's member b, and probe a_b
        (
            [
                _struct_probe("a", [{"name": "b", "enum": {"P": 0}}]),
                ProbeConfig(name="a_b", path="y", enum={"Q": 0}, coverage=True),
            ],
            "the typedef 'a_b_e' twice (also by probe 'a')",
        ),
        (
            [
                _struct_probe("a", [{"name": "b", "struct": _BIT}]),
                _struct_probe("a_b", [{"name": "y"}]),
            ],
            "the typedef 'a_b_t' twice (also by probe 'a')",
        ),
        # one probe, two paths of one name
        (
            [
                _struct_probe(
                    "a",
                    [
                        {"name": "b_c"},
                        {"name": "b", "struct": [{"name": "c"}]},
                    ],
                )
            ],
            "the coverpoint 'cp_a_b_c' twice —",
        ),
        (
            [
                _struct_probe("a", [{"name": "b"}]),
                ProbeConfig(name="a_b", path="y", coverage=True),
            ],
            "the coverpoint 'cp_a_b' twice (also by probe 'a')",
        ),
    ],
)
def test_two_paths_of_one_name_in_the_probe_monitor_are_refused(probes, twice):
    with pytest.raises(ValueError) as exc:
        _cfg(probes)
    assert twice in str(exc.value)
    # without coverage nothing is declared
    _cfg([p.model_copy(update={"coverage": False}) for p in probes])


def test_a_typedef_and_a_coverpoint_of_one_name_are_two_scopes(tmp_path):
    # class scope and covergroup scope: `cp_x_e` is both, and generated before
    _gen(
        tmp_path,
        [
            ProbeConfig(name="cp_x", path="a", enum={"P": 0}, coverage=True),
            ProbeConfig(name="x_e", path="b", coverage=True),
        ],
    )


@pytest.mark.parametrize(
    "probes, said",
    [
        # the typedef `s_a_t` and the field `s_a_t`
        ([_struct_probe("s_a", _BIT), {"name": "a_t"}], "its field 's_a_t'"),
        ([{"name": "s_a", "enum": {"P": 0}}, {"name": "a_e"}], "its field 's_a_e'"),
        ([{"name": "p", "enum": {"vif": 0}}], "enum value name 'vif'"),
        ([{"name": "p", "enum": {"type_id": 0}}], "enum value name 'type_id'"),
        (
            [_struct_probe("p", [{"name": "m", "enum": {"p_t": 0}}])],
            "enum value name 'p_t'",
        ),
        ([{"name": "mon_cb"}], "the probe interface's clocking block"),
    ],
)
def test_a_name_of_the_probe_monitors_class_or_interface_is_taken(probes, said):
    ps = [
        p
        if isinstance(p, ProbeConfig)
        else ProbeConfig(**{"path": "x", "coverage": True, **p})
        for p in probes
    ]
    with pytest.raises(ValueError) as exc:
        _cfg(ps)
    assert said in str(exc.value)
    if ps[0].name != "mon_cb":  # an uncovered probe declares nothing in the class
        _cfg([p.model_copy(update={"coverage": False}) for p in ps])


@pytest.mark.parametrize(
    "sv_type, imported",
    [("st_e", True), ("ext_pkg::st_e", False), ("logic [1:0]", False), ("byte", False)],
)
def test_the_probe_interface_imports_what_a_bare_type_needs(
    tmp_path, sv_type, imported
):
    cfg = _cfg([ProbeConfig(name="st", path="x", type=sv_type)])
    cfg.project.imports = ["ext_pkg"]
    Generator(cfg).generate_all(tmp_path)
    text = (tmp_path / "d_probe_if.sv").read_text()
    assert ("  import ext_pkg::*;\n" in text) == imported
    assert f"  {sv_type} st;" in text


def test_a_covered_probe_in_a_selftest_is_refused():
    cfg = _cfg([ProbeConfig(name="p", path="x")])
    raw = cfg.model_dump(exclude_unset=True, by_alias=True)
    raw |= {"kind": "selftest", "layout": "packaged"}
    type(cfg).model_validate(raw)  # not covered: nothing is generated that needs it
    raw["probes"] = [{"name": "p", "path": "x", "coverage": True}]
    with pytest.raises(ValueError, match="has no DUT to look into"):
        type(cfg).model_validate(raw)


def test_a_real_probe_alone_may_be_named_mon_cb(tmp_path):
    # no integral probe, no clocking block
    _gen(tmp_path, [ProbeConfig(name="mon_cb", path="x", real=True)])
    assert "clocking" not in (tmp_path / "d_probe_if.sv").read_text()


@pytest.mark.parametrize("coverage", [False, True])
def test_an_empty_type_is_no_type(tmp_path, coverage):
    probe = ProbeConfig(name="st", path="x", width=3, type="", coverage=coverage)
    out = _gen(tmp_path, [probe])
    assert "logic [2:0]" in (out / "d_probe_if.sv").read_text(encoding="utf-8")


# ---- the probes of a composed block ------------------------------------------
# Every shape below was elaborated (slang, and the main ones simulated on Xcelium: each
# monitor samples the DUT of its own block) before its lines were written down here.

_COV = (
    "probes:\n"
    "  - {name: st, path: state, width: 2, enum: {IDLE: 0, RUN: 1}, coverage: true}\n"
    "  - {name: lvl, path: u_f.fill, width: 4}\n"
)
_RAW = "probes: [{name: lvl, path: u_f.fill, width: 4}]\n"
_CLOCKED = "clock: clk, reset: ''"
_COMB = "combinational: true, reset: ''"
_TWICE = ("name: u0, config: b.yaml", "name: u1, config: b.yaml")
_BESIDE = ("name: u0, config: b.yaml", "name: u1, config: c.yaml")


def _yaml_agent(n, iface=""):
    return (
        f"  - {{name: {n}, interface: {iface or n + '_if'}, sequence_item: {n}_it, "
        f"ports: {{inputs: [{{name: {n}_d, width: 8}}], "
        f"outputs: [{{name: {n}_q, width: 8}}]}}}}\n"
    )


def _yaml_block(n, probes="", dut=_CLOCKED, rest="", agents="", layout="packaged"):
    return (
        f"project: {{name: {n}}}\nlayout: {layout}\ndut: {{name: {n}, {dut}}}\n"
        f"{rest}agents:\n{agents or _yaml_agent(n + 'g')}{probes}"
    )


def _yaml_top(subenvs, rest="", n="top"):
    subs = ", ".join("{" + s + "}" for s in subenvs)
    return (
        f"project: {{name: {n}}}\nlayout: packaged\ndut: {{name: {n}, {_COMB}}}\n"
        f"subenvs: [{subs}]\n{rest}tests: [{{name: {n}_t}}]\n"
    )


def _compose(folder, top, b, **more):
    for name, text in {"top": top, "b": b, "c": _yaml_block("c"), **more}.items():
        (folder / f"{name}.yaml").write_text(text, encoding="utf-8")
    return ProjectConfig.from_yaml(folder / "top.yaml")


def _composed(folder, *args, **more):
    out = folder / "gen"
    Generator(_compose(folder, *args, **more)).generate_all(out)
    return out


def _tapped(out):
    """{instance: (interface, ports, [what is tapped], config-DB scope and key)} of the
    probes in tb_top."""
    top = (out / "tb_top.sv").read_text(encoding="utf-8")
    sets = dict(
        (inst, (iface, scope, key))
        for iface, scope, key, inst in re.findall(
            r"#\(virtual (\w+)\)::set\(\s*null, \"([^\"]+)\", \"(\w+)\", (\w+_probes)\)",
            top,
        )
    )
    found = {}
    for iface, inst, ports in re.findall(
        r"^  (\w+) (\w+_probes) \((.*)\);$", top, re.M
    ):
        assert sets[inst][0] == iface
        taps = re.findall(rf"^  assign {inst}\.(\w+) = (\S+);$", top, re.M)
        found[inst] = (iface, ports, [f"{a}={b}" for a, b in taps], *sets[inst][1:])
    assert len(found) == len(sets)
    return found


def test_a_block_composed_twice_has_two_probe_interfaces(tmp_path):
    out = _composed(tmp_path, _yaml_top(_TWICE), _yaml_block("b", _COV))
    assert _tapped(out) == {
        f"{u}_probes": (
            f"{u}_b_probe_if",
            f".clk({u}_clk)",
            [f"st={u}_dut.state", f"lvl={u}_dut.u_f.fill"],
            f"uvm_test_top.e.{u}.*",
            f"{u}_b_probe_vif",
        )
        for u in ("u0", "u1")
    }
    for u in ("u0", "u1"):
        mon = (out / f"{u}_b_probe_monitor.svh").read_text(encoding="utf-8")
        assert f"virtual {u}_b_probe_if vif;" in mon
        assert f'::get(this, "", "{u}_b_probe_vif", vif)' in mon
        env = (out / f"{u}_b_env.svh").read_text(encoding="utf-8")
        assert f"{u}_b_probe_monitor" in env
        pkg = (out / f"{u}_b_env_pkg.sv").read_text(encoding="utf-8")
        assert f'`include "{u}_b_probe_monitor.svh"' in pkg
        assert f"interface {u}_b_probe_if" in (out / f"{u}_b_probe_if.sv").read_text()


def test_namespace_reaches_the_probes(tmp_path):
    top = _yaml_top(
        (
            "name: u0, config: b.yaml, namespace: pre",
            "name: u1, config: c.yaml, namespace: true",
        )
    )
    out = _composed(
        tmp_path, top, _yaml_block("b", _COV), c=_yaml_block("c", _RAW, layout="flat")
    )
    tapped = _tapped(out)
    assert tapped["u0_probes"][0] == "pre_b_probe_if"
    assert tapped["u0_probes"][3:] == ("uvm_test_top.e.u0.*", "pre_b_probe_vif")
    assert tapped["u1_probes"][0] == "u1_c_probe_if"
    assert not (out / "u1_c_probe_monitor.svh").exists()  # nothing is covered


def test_probes_of_a_nested_subsystem(tmp_path):
    mid = _yaml_top(("name: m0, config: b.yaml", "name: m1, config: c.yaml"), n="mid")
    top = _yaml_top(("name: k0, config: mid.yaml", "name: k1, config: mid.yaml"))
    out = _composed(tmp_path, top, _yaml_block("b", _COV), mid=mid)
    tapped = _tapped(out)
    assert sorted(tapped) == ["k0_m0_probes", "k1_m0_probes"]
    iface, ports, taps, scope, key = tapped["k1_m0_probes"]
    # the prefix the block has (it is once in `mid`), and the path of the leaf
    assert (iface, ports) == ("k1_b_probe_if", ".clk(k1_m0_clk)")
    assert taps == ["st=k1_m0_dut.state", "lvl=k1_m0_dut.u_f.fill"]
    assert (scope, key) == ("uvm_test_top.e.k1.m0.*", "k1_b_probe_vif")


_DRIVEN = "reset: {external: true}\n"


@pytest.mark.parametrize(
    ("dut", "rest", "ports"),
    [
        (_CLOCKED, "", ".clk(u0_clk)"),
        ("clock: clk, reset: rst_n", _DRIVEN, ".clk(u0_clk), .rst_n(u0_rst_n)"),
        (_CLOCKED, "reset: [{name: arst_n}]\n", ".clk(u0_clk), .arst_n(u0_arst_n)"),
        (
            "clock: sysclk, reset: ''",
            "clock: [{name: sysclk, period: 8}]\n",
            ".sysclk(u0_sysclk)",
        ),
        (
            "clock: sysclk, reset: rst_n",
            "clock: {name: core}\n" + _DRIVEN,
            ".core(u0_core), .rst_n(u0_rst_n)",
        ),
        # combinational: the cadence of the top
        (_COMB, "", ".clk(tick)"),
        (_COMB, "clock: {name: tock}\n", ".tock(tick)"),
    ],
)
def test_a_composed_probe_is_on_the_blocks_clock_and_reset(tmp_path, dut, rest, ports):
    top = _yaml_top(_TWICE, "clock: {name: tick}\nagents:\n" + _yaml_agent("x"))
    out = _composed(tmp_path, top, _yaml_block("b", _COV, dut, rest))
    assert _tapped(out)["u0_probes"][1] == ports
    declared = (out / "u0_b_probe_if.sv").read_text(encoding="utf-8")
    for port in re.findall(r"\.(\w+)\(", ports):
        assert re.search(rf"input {port}\b", declared)


def test_the_filelists_compile_a_blocks_probe_interface(tmp_path):
    top = _yaml_top(_TWICE, "sim: {tools: [xcelium, questa, vcs]}\n")
    out = _composed(tmp_path, top, _yaml_block("b", _COV))
    for name in ("run.f", "compile.f"):
        lines = (out / name).read_text(encoding="utf-8").splitlines()
        for u in ("u0", "u1"):
            assert lines.count(f"{u}_b_probe_if.sv") == 1
            assert lines.index(f"{u}_b_probe_if.sv") < lines.index("tb_top.sv")
    # an interface is no class: no package includes it
    for pkg in out.glob("*_pkg.sv"):
        assert "probe_if.sv" not in pkg.read_text(encoding="utf-8")


_PARAMETERIZED = (
    "  - {name: bg, interface: bg_if, sequence_item: bg_it, parameters: "
    "[{name: W, default: 8}], ports: {inputs: [{name: d, width_param: W}], "
    "outputs: [{name: q, width_param: W}]}}\n"
)


def _compared(out):
    """{(block, probe): (signal, bits)} of the width comparisons in tb_top."""
    top = (out / "tb_top.sv").read_text(encoding="utf-8")
    found = re.findall(
        r'digits = \$sformatf\("%b", (\S+)\);\s+if \(digits\.len\(\) != (\d+)\)\s+'
        r"`uvm_warning\(\"PROBE_WIDTH\", \$sformatf\(\s+"
        r"\"block '(\S+)', probe '(\w+)': (\d+) bits",
        top,
    )
    assert len(found) == top.count("PROBE_WIDTH")
    assert all(bits == said for _, bits, _, _, said in found)
    return {(b, p): (sig, int(bits)) for sig, bits, b, p, _ in found}


def test_the_width_of_a_probe_is_compared_where_params_may_change_it(tmp_path):
    probes = "probes: [{name: cnt, path: cnt, width: 8}]\n"
    block = _yaml_block("b", probes, agents=_PARAMETERIZED)
    subs = ("name: u0, config: b.yaml, params: {W: 16}", _BESIDE[1])
    out = _composed(tmp_path, _yaml_top(subs), block)
    assert _compared(out) == {("u0", "cnt"): ("u0_dut.cnt", 8)}
    (tmp_path / "x").mkdir()
    out = _composed(tmp_path / "x", _yaml_top(_TWICE), _yaml_block("b", _COV))
    assert _compared(out) == {}


@pytest.mark.parametrize(
    ("probe", "bits"),
    [
        ("width: 32", 32),  # of a `real` signal too: YAML cannot say what it is
        ("width: 2, enum: {A: 0, B: 1}", 2),
        ("packed_dims: [4, 2]", 8),
        ("struct: [{name: hi, width: 3}, {name: lo, width: 4}]", 7),
        ("type: 'logic [7:0]'", 8),
        ("type: int", 32),
        # no width to lose, or none that can be read from here
        ("real: true", None),
        ("type: real", None),
        ("type: shortreal", None),
        ("type: 'pk::an_unpacked_array_t'", None),
    ],
)
def test_a_width_is_compared_in_a_form_that_every_signal_takes(tmp_path, probe, bits):
    """`$bits` of a `real` signal stops the elaboration (Xcelium: *E,DBITNS), and the
    block's own bench elaborates with such a probe."""
    block = _yaml_block(
        "b", f"probes: [{{name: p, path: u_f.a, {probe}}}]\n", agents=_PARAMETERIZED
    )
    out = _composed(tmp_path, _yaml_top(_TWICE), block)
    assert "$bits(" not in (out / "tb_top.sv").read_text(encoding="utf-8")
    assert _compared(out) == (
        {(u, "p"): (f"{u}_dut.u_f.a", bits) for u in ("u0", "u1")} if bits else {}
    )


def test_the_code_in_a_composed_probes_sections_is_kept(tmp_path):
    cfg = _compose(tmp_path, _yaml_top(_TWICE), _yaml_block("b", _COV))
    out = tmp_path / "gen"
    Generator(cfg).generate_all(out)
    path = out / "u1_b_probe_if.sv"
    mark = "// pragma quickuvm custom probe_sva begin\n"
    text = path.read_text(encoding="utf-8")
    assert mark in text
    mine = text.replace(
        mark, mark + "  a_low: assert property (@(posedge clk) lvl < 4);\n"
    )
    path.write_text(mine, encoding="utf-8")
    Generator(cfg).generate_all(out)
    assert path.read_text(encoding="utf-8") == mine
    assert "a_low" not in (out / "u0_b_probe_if.sv").read_text(encoding="utf-8")


def test_the_probes_of_a_block_have_an_owner(tmp_path):
    cfg = _compose(tmp_path, _yaml_top(_TWICE), _yaml_block("b", _COV))
    owned = {
        f["file"]
        for e in Generator(cfg).manifest(tmp_path / "gen")["elements"]
        if e["owner"] == "probes"
        for f in e["files"]
    }
    assert owned == {
        f"{u}_b_probe_{f}" for u in ("u0", "u1") for f in ("if.sv", "monitor.svh")
    }


def test_a_composition_without_probes_has_nothing_of_them(tmp_path):
    out = _composed(tmp_path, _yaml_top(_TWICE), _yaml_block("b"))
    for f in out.iterdir():
        assert "probe" not in f.read_text(encoding="utf-8").lower(), f.name


def test_the_probes_of_a_subsystem_belong_to_its_blocks(tmp_path):
    with pytest.raises(ValueError, match="Put them in the configuration of the block"):
        _compose(tmp_path, _yaml_top(_TWICE, _RAW), _yaml_block("b"))


_PREFIXED = ("name: u0, config: b.yaml, namespace: true", _BESIDE[1])


@pytest.mark.parametrize(
    ("top", "block", "other", "said"),
    [
        (  # the instance, and a clock net of the block / of the top
            _yaml_top(_TWICE),
            _yaml_block(
                "b", _COV, "clock: probes, reset: ''", "clock: {name: probes}\n"
            ),
            "",
            "block 'u0' and the probes of block 'u0' would both declare 'u0_probes'",
        ),
        (
            _yaml_top(_TWICE, "clock: {name: u0_probes}\n"),
            _yaml_block("b", _COV, _COMB),
            "",
            "where the probe interface of block 'u0' already has that name",
        ),
        (  # the interface's file, and a boundary agent's
            _yaml_top(_BESIDE, "agents:\n" + _yaml_agent("x", "b_probe_if")),
            _yaml_block("b", _COV),
            "",
            "'b_probe_if.sv': the probes of block 'b', and the interface of agent 'x'",
        ),
        (  # ... and one of a block whose prefix makes the same name
            _yaml_top((_BESIDE[0], "name: u1, config: c.yaml, namespace: b")),
            _yaml_block("b", _COV),
            _yaml_block("c", agents=_yaml_agent("probe")),
            "the probes of block 'b', and the interface of agent 'b_probe'",
        ),
        (  # the interface, and a DUT module
            _yaml_top(_BESIDE),
            _yaml_block("b", _COV),
            _yaml_block("b_probe_if", agents=_yaml_agent("cg")),
            "the probe interface of block 'u0' is 'b_probe_if', the name of the DUT "
            "module of block 'u1'",
        ),
        (  # inside the monitor, under the name it has with the prefix
            _yaml_top(_TWICE),
            _yaml_block("b", _COV.replace("RUN", "u1_b_probe_cg")),
            "",
            "enum value 'u1_b_probe_cg' of probe 'st' and the covergroup of the probes",
        ),
    ],
)
def test_a_composed_probes_names_meet_no_other(tmp_path, top, block, other, said):
    more = {"c": other} if other else {}
    with pytest.raises(ValueError, match=re.escape(said)):
        _compose(tmp_path, top, block, **more)


@pytest.mark.parametrize(
    ("top", "block", "other"),
    [
        # a block under its own name: the interface is `b_probe_if`, the instance not
        (_yaml_top(("name: b, config: b.yaml", _BESIDE[1])), _COV, ""),
        # the prefix takes the interface away from the module's name
        (
            _yaml_top(_PREFIXED),
            _COV,
            _yaml_block("b_probe_if", agents=_yaml_agent("cg")),
        ),
        # a value named like the monitor of the block's own bench, or of this one
        (_yaml_top(_TWICE), _COV.replace("RUN", "b_probe_monitor"), ""),
        (_yaml_top(_TWICE), _COV.replace("RUN", "u0_b_probe_monitor"), ""),
        # not covered: no monitor, whose name is free
        (_yaml_top(_BESIDE, "agents:\n" + _yaml_agent("b_probe", "y_if")), _RAW, ""),
    ],
)
def test_legal_names_beside_a_composed_probe(tmp_path, top, block, other):
    more = {"c": other} if other else {}
    assert _tapped(_composed(tmp_path, top, _yaml_block("b", block), **more))
