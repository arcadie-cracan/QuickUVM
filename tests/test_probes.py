"""K2 — whitebox PROBE observation (`probes:`).

Opt-in taps of INTERNAL DUT signals via a hierarchical reference (XMR) republished on
a generated probe interface (OBSERVE-only) + a passive probe monitor for coverage.
Byte-identical when absent (locked across examples by test_example_byte_identity; the
wbx example exercises the ON path end-to-end on Xcelium, incl. a mutation proof).
"""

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
