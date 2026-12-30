"""S1 — typed/enum transaction fields + per-field constraints (all opt-in).

Black box by default: declaring an `enum` on a port makes QuickUVM generate the
testbench's OWN `<name>_e` typedef and a `rand <name>_e` field that self-constrains
to its legal values — the TB encodes the spec independently of the DUT's types.
The `type` escape hatch references an EXTERNAL SV type (white box, powerful when
needed) and is imported via project.imports. A plain field stays byte-identical.
"""

import json
import re

import pytest
import yaml
from click.testing import CliRunner

from quick_uvm.cli import main
from quick_uvm.generator import Generator
from quick_uvm.models import (
    AgentConfig,
    DutConfig,
    PortConfig,
    ProjectConfig,
    ProjectMeta,
)
from quick_uvm.models import (
    TestConfig as TConf,
)

OPS = {"ADD": 0, "SUB": 1, "AND": 2, "OR": 3, "XOR": 4, "SLL": 5, "SRL": 6, "SLT": 7}


def _ag(inputs, outputs=None, *, name="alu", seq_item_style="manual"):
    return AgentConfig(
        name=name,
        interface=f"{name}_if",
        sequence_item=f"{name}_seq_item",
        seq_item_style=seq_item_style,
        ports={
            "inputs": inputs,
            "outputs": outputs or [PortConfig(name="result", width=8)],
        },
    )


def _cfg(agent, *, imports=None):
    return ProjectConfig(
        project=ProjectMeta(name="t", imports=imports or []),
        dut=DutConfig(name="d", reset="", combinational=True),
        agents=[agent],
        tests=[TConf(name="t1")],
    )


def _trans(tmp_path, agent, **kw):
    Generator(_cfg(agent, **kw)).generate_all(tmp_path)
    return (tmp_path / f"{agent.sequence_item}.svh").read_text()


# ---- enum field (black box) ------------------------------------------------


def test_enum_typedef_generated_before_class(tmp_path):
    agent = _ag([PortConfig(name="op", width=4, enum=OPS)])
    txt = _trans(tmp_path, agent)
    assert "typedef enum logic [3:0] {" in txt
    assert "ADD = 4'd0," in txt
    assert "SLT = 4'd7" in txt
    assert "} op_e;" in txt
    # typedef must precede the class (a package-scope type)
    assert txt.index("} op_e;") < txt.index("class alu_seq_item")


def test_enum_input_field_is_rand_typed(tmp_path):
    agent = _ag([PortConfig(name="op", width=4, enum=OPS)])
    txt = _trans(tmp_path, agent)
    assert "rand op_e op;" in txt
    assert "rand bit [3:0] op;" not in txt  # no plain bit decl


def test_enum_output_field_uses_type(tmp_path):
    agent = _ag(
        [PortConfig(name="a", width=8)],
        outputs=[
            PortConfig(name="status", width=2, enum={"OK": 0, "ERR": 1, "BUSY": 2})
        ],
    )
    txt = _trans(tmp_path, agent)
    assert "} status_e;" in txt
    assert "       status_e status;" in txt


def test_enum_field_macro_uses_uvm_field_enum(tmp_path):
    agent = _ag(
        [PortConfig(name="op", width=4, enum=OPS)], seq_item_style="field_macros"
    )
    txt = _trans(tmp_path, agent)
    assert "`uvm_field_enum(op_e, op, UVM_ALL_ON | UVM_NOCOMPARE)" in txt
    assert "`uvm_field_int(op," not in txt  # not the int macro


def test_field_macros_compare_what_the_dut_answered(tmp_path):
    # the macros write compare(), which the scoreboard calls: with the outputs left out
    # and the inputs compared, an item agreed with itself whatever the DUT answered
    agent = _ag(
        [PortConfig(name="a", width=8), PortConfig(name="k", randomize=False)],
        outputs=[PortConfig(name="q", width=8)],
        seq_item_style="field_macros",
    )
    txt = _trans(tmp_path, agent)
    assert "`uvm_field_int(q, UVM_ALL_ON)" in txt
    assert "`uvm_field_int(a, UVM_ALL_ON | UVM_NOCOMPARE)" in txt
    assert "`uvm_field_int(k, UVM_ALL_ON | UVM_NOCOMPARE)" in txt


def test_enum_output_field_macro_is_compared(tmp_path):
    agent = _ag(
        [PortConfig(name="a", width=8)],
        outputs=[PortConfig(name="status", width=2, enum={"OK": 0, "ERR": 1})],
        seq_item_style="field_macros",
    )
    txt = _trans(tmp_path, agent)
    assert "`uvm_field_enum(status_e, status, UVM_ALL_ON)" in txt


# ---- external type (white box opt-in) --------------------------------------


def test_external_type_field_uses_type_verbatim(tmp_path):
    agent = _ag([PortConfig(name="op", width=4, type="alu_pkg::opcode_e")])
    txt = _trans(tmp_path, agent)
    assert "rand alu_pkg::opcode_e op;" in txt
    assert "typedef enum" not in txt  # no TB enum generated for the type path


def test_external_type_imports_into_tb_pkg(tmp_path):
    agent = _ag([PortConfig(name="op", width=4, type="alu_pkg::opcode_e")])
    Generator(_cfg(agent, imports=["alu_pkg"])).generate_all(tmp_path)
    pkg = (tmp_path / "d_tb_pkg.sv").read_text()
    assert "import alu_pkg::*;" in pkg


# ---- per-field constraint --------------------------------------------------


def test_field_constraint_emitted_in_block(tmp_path):
    agent = _ag(
        [
            PortConfig(name="a", width=8, constraint="a != 0"),
            PortConfig(name="b", width=8),
        ]
    )
    txt = _trans(tmp_path, agent)
    assert "constraint qcfg_c {" in txt
    assert "a != 0;" in txt


def test_no_constraint_block_when_none(tmp_path):
    agent = _ag([PortConfig(name="a", width=8)])
    txt = _trans(tmp_path, agent)
    assert "qcfg_c" not in txt


# ---- plain field stays byte-identical --------------------------------------


def test_plain_field_unchanged(tmp_path):
    """A plain {name,width,randomize} field emits exactly the legacy decls."""
    agent = _ag(
        [
            PortConfig(name="a", width=8),
            PortConfig(name="en", width=1, randomize=False),
        ],
        outputs=[PortConfig(name="result", width=8)],
    )
    txt = _trans(tmp_path, agent)
    assert "  rand bit [7:0] a;" in txt
    assert "       bit en;" in txt
    assert "       logic [7:0] result;" in txt
    assert "typedef enum" not in txt
    assert "qcfg_c" not in txt


# ---- validation + sv_type --------------------------------------------------


def test_enum_and_type_mutually_exclusive():
    with pytest.raises(Exception, match="at most one type specifier"):
        PortConfig(name="op", width=4, enum=OPS, type="alu_pkg::opcode_e")


def test_sv_type_property():
    assert PortConfig(name="op", width=4, enum=OPS).sv_type == "op_e"
    assert (
        PortConfig(name="op", type="alu_pkg::opcode_e").sv_type == "alu_pkg::opcode_e"
    )
    assert PortConfig(name="a", width=8).sv_type == "bit [7:0]"
    assert PortConfig(name="f", width=1).sv_type == "bit"


# ---- enum value validation (fail closed on illegal SV) ---------------------


def test_enum_value_out_of_range_rejected():
    with pytest.raises(Exception, match="does not fit"):
        PortConfig(name="op", width=2, enum={"A": 0, "B": 4})


def test_enum_negative_value_rejected():
    with pytest.raises(Exception, match="does not fit"):
        PortConfig(name="op", width=4, enum={"A": -1, "B": 1})


def test_enum_duplicate_values_rejected():
    with pytest.raises(Exception, match="must be unique"):
        PortConfig(name="op", width=4, enum={"A": 0, "B": 0})


def test_empty_enum_rejected():
    with pytest.raises(Exception, match="at least one value"):
        PortConfig(name="op", width=4, enum={})


def test_enum_label_must_be_sv_identifier():
    with pytest.raises(Exception, match="legal SystemVerilog identifier"):
        PortConfig(name="op", width=4, enum={"2bad": 0})


def test_enum_value_at_width_boundary_ok():
    # 7 is the max in 3 bits — must be accepted, 8 must not
    PortConfig(name="op", width=3, enum={"LO": 0, "HI": 7})
    with pytest.raises(Exception, match="does not fit"):
        PortConfig(name="op", width=3, enum={"LO": 0, "HI": 8})


# ---- constraint placement validation ---------------------------------------


def _agent_with(inputs, outputs):
    return AgentConfig(
        name="alu",
        interface="alu_if",
        sequence_item="alu_seq_item",
        ports={"inputs": inputs, "outputs": outputs},
    )


def test_constraint_on_output_rejected():
    with pytest.raises(Exception, match="outputs are sampled"):
        _agent_with(
            [PortConfig(name="a", width=8)],
            [PortConfig(name="result", width=8, constraint="result < 100")],
        )


def test_constraint_on_nonrand_input_rejected():
    with pytest.raises(Exception, match="randomize=false"):
        _agent_with(
            [PortConfig(name="en", width=1, randomize=False, constraint="en == 1")],
            [PortConfig(name="result", width=8)],
        )


def test_same_name_in_inputs_and_outputs_rejected():
    # one field -> one transaction member (and one DPI-C formal, K0); a name in
    # both lists would double-declare. Reject it at config time.
    with pytest.raises(Exception, match="both"):
        _agent_with(
            [PortConfig(name="data", width=8)],
            [PortConfig(name="data", width=8, randomize=False)],
        )


# ---- per-field rand_mode ---------------------------------------------------


def test_rand_mode_false_disables_in_new(tmp_path):
    # the field is still `rand`, but new() disables its rand_mode by default
    agent = _ag(
        [
            PortConfig(name="a", width=8),
            PortConfig(name="bias", width=8, rand_mode=False),
        ]
    )
    txt = _trans(tmp_path, agent)
    assert "rand bit [7:0] bias;" in txt  # still a rand field
    assert "bias.rand_mode(0);" in txt  # disabled in new()


def test_rand_mode_default_emits_no_call(tmp_path):
    # default rand_mode=true -> byte-identical (no rand_mode call)
    txt = _trans(tmp_path, _ag([PortConfig(name="a", width=8)]))
    assert "rand_mode" not in txt


def test_rand_mode_on_output_rejected():
    with pytest.raises(Exception, match="rand_mode only applies to rand input"):
        _agent_with(
            [PortConfig(name="a", width=8)],
            [PortConfig(name="result", width=8, rand_mode=False)],
        )


def test_rand_mode_on_nonrand_input_rejected():
    with pytest.raises(Exception, match="non-rand field has no rand_mode"):
        _agent_with(
            [PortConfig(name="en", width=1, randomize=False, rand_mode=False)],
            [PortConfig(name="result", width=8)],
        )


def test_rand_mode_false_with_constraint_rejected():
    # a held field checked against its own constraint can fail randomize() -> reject
    with pytest.raises(Exception, match="both a constraint and rand_mode=false"):
        _agent_with(
            [
                PortConfig(
                    name="b", width=8, rand_mode=False, constraint="b inside {[1:7]}"
                )
            ],
            [PortConfig(name="result", width=8)],
        )


# ---- monitor casts logic->enum (IEEE 1800.2 strong typing) -----------------


def test_monitor_casts_enum_field_combinational(tmp_path):
    agent = _ag(
        [PortConfig(name="a", width=8), PortConfig(name="op", width=4, enum=OPS)]
    )
    Generator(_cfg(agent)).generate_all(tmp_path)
    mon = (tmp_path / "alu_monitor.svh").read_text()
    assert "t.op = op_e'(vif.mon_cb.op);" in mon
    assert "t.op = vif.mon_cb.op;" not in mon  # no bare logic->enum assignment
    # plain fields keep the bare assignment (byte-identical)
    assert "t.a = vif.mon_cb.a;" in mon


def test_monitor_plain_field_uncast(tmp_path):
    agent = _ag([PortConfig(name="a", width=8)])
    Generator(_cfg(agent)).generate_all(tmp_path)
    mon = (tmp_path / "alu_monitor.svh").read_text()
    assert "t.a = vif.mon_cb.a;" in mon
    assert "$cast" not in mon


# ---- enum-aware coverage + symbolic printing -------------------------------


def test_enum_coverpoint_uses_auto_bins(tmp_path):
    agent = _ag([PortConfig(name="op", width=4, enum=OPS)])
    Generator(_cfg(agent)).generate_all(tmp_path)
    cov = (tmp_path / "alu_cov.svh").read_text()
    assert "op_cp : coverpoint tr.op;" in cov  # auto one-bin-per-label
    assert "op_bins[8]" not in cov  # not the generic range partition


def test_enum_printed_by_name(tmp_path):
    agent = _ag([PortConfig(name="op", width=4, enum=OPS)])
    txt = _trans(tmp_path, agent)
    assert 'op=%s ", op.name() != "" ? op.name() : ' in " ".join(txt.split())


# ---- the width of a built-in `type:` ----------------------------------------


@pytest.mark.parametrize(
    "type_, width",
    [
        ("byte", 8),
        ("shortint unsigned", 16),
        ("int", 32),
        ("integer", 32),
        ("longint", 64),
        ("time", 64),
        ("bit", 1),
        ("logic [7:0]", 8),
        ("logic signed [0:15]", 16),
        ("bit [1:0][7:0]", 16),
    ],
)
def test_a_built_in_type_says_the_ports_width(type_, width):
    assert PortConfig(name="p", type=type_).width == width
    assert PortConfig(name="p", type=type_, width=width).width == width


def test_that_width_is_the_interfaces(tmp_path):
    # it was 1: a byte in the item, one wire in the interface and at the DUT
    agent = _ag([PortConfig(name="a", type="byte")])
    Generator(_cfg(agent)).generate_all(tmp_path)
    assert "logic [7:0] a;" in (tmp_path / "alu_if.sv").read_text()


@pytest.mark.parametrize(
    "type_, width",
    [("logic [7:0]", 4), ("logic [7:0]", 9), ("byte", 9), ("bit", 2), ("int", 33)],
)
def test_a_width_that_is_not_the_types_is_refused(type_, width):
    with pytest.raises(ValueError, match="`width:` says") as e:
        PortConfig(name="p", type=type_, width=width)
    assert f"`type: {type_}`" in str(e.value)


def test_the_widths_that_are_not_judged():
    # a wider type by name holds every value of the lines
    assert PortConfig(name="p", type="int", width=8).width == 8
    # and these the YAML cannot size: `width:` says it
    for type_ in ("pkg::t", "logic [pkg::W-1:0]"):
        assert PortConfig(name="p", type=type_, width=5).width == 5
        assert PortConfig(name="p", type=type_).width == 1


@pytest.mark.parametrize("type_", ["byte", "int", "integer"])
def test_one_wire_of_a_wider_type_is_width_1(tmp_path, type_):
    """what such a port was without `width:` before the width was the type's"""
    agent = _ag([PortConfig(name="a", type=type_, width=1)])
    Generator(_cfg(agent)).generate_all(tmp_path)
    assert "  logic a;\n" in (tmp_path / "alu_if.sv").read_text()
    assert f"  rand {type_} a;\n" in (tmp_path / "alu_seq_item.svh").read_text()


# ---- ... and of one that cannot be sized -------------------------------------


def _ports(*inputs, name="a", dut="d", **over):
    agent = {
        "name": name,
        "interface": f"{name}_if",
        "sequence_item": f"{name}_item",
        "ports": {"inputs": list(inputs), "outputs": [{"name": f"{name}_q"}]},
    }
    return {"project": {"name": "t"}, "dut": {"name": dut}, "agents": [agent]} | over


def _notes(folder, cfg, name="c.yaml"):
    (folder / name).write_text(yaml.safe_dump(cfg, sort_keys=False))
    return ProjectConfig.from_yaml(folder / name).load_notes


@pytest.mark.parametrize("type_", ["my_pkg::t", "op_t", "logic [8-1:0]"])
def test_a_type_without_a_width_that_cannot_be_read_is_said(tmp_path, type_):
    # one wire for a field of any width, exit 0, and not a word
    (note,) = _notes(tmp_path, _ports({"name": "x", "type": type_}, {"name": "y"}))
    assert note.startswith(f"agent 'a', port 'x': the width of `type: {type_}`")
    assert "one wire is generated. Write `width:`" in note


@pytest.mark.parametrize(
    "port",
    [
        {"type": "my_pkg::t", "width": 8},
        {"type": "my_pkg::t", "width": 1},
        {"type": "byte"},
        {"type": "logic [7:0]"},
        {"width": 8},
        {},
    ],
)
def test_nothing_is_said_of_a_width_that_is_known(tmp_path, port):
    assert _notes(tmp_path, _ports({"name": "x", **port})) == []


def test_a_block_composed_twice_says_it_once(tmp_path):
    shape = {"layout": "packaged"}
    block = _ports({"name": "x", "type": "p::t"}, **shape)
    block["dut"] |= {"combinational": True, "reset": ""}
    (tmp_path / "b.yaml").write_text(yaml.safe_dump(block))
    top = {
        "project": {"name": "s"},
        "dut": {"name": "soc", "reset": "", "combinational": True},
        "subenvs": [{"name": n, "config": "b.yaml"} for n in ("u0", "u1")],
        **shape,
    }
    (note,) = _notes(tmp_path, top)
    assert note.startswith("block 'd': agent 'a', port 'x': ")


def test_the_note_is_not_in_the_json(tmp_path):
    assert _notes(tmp_path, _ports({"name": "x", "type": "p::t"}))
    for command in ("resolve", "manifest"):
        done = CliRunner().invoke(main, [command, "-c", str(tmp_path / "c.yaml")])
        assert done.exit_code == 0, done.output
        json.loads(done.stdout)
        assert "port 'x': the width of" in done.stderr


# a VIP's manifest says the width of every port with a `type:`


_TYPED = [
    {"name": "one", "type": "int", "width": 1},
    {"name": "all", "type": "int"},
    {"name": "own", "type": "logic [3:0]"},
    {"name": "lone", "type": "logic"},
    {"name": "far", "type": "my_pkg::t", "width": 6},
]


def _consumer(folder, *inputs, edit=lambda port: None):
    """the configuration of a bench that takes agent `a` from a VIP with `inputs`;
    `edit` changes each input in the VIP's manifest"""
    vip = _ports(*inputs, kind="vip", layout="packaged")
    vip["project"]["name"] = "v"
    (folder / "v.yaml").write_text(yaml.safe_dump(vip))
    vip_cfg = ProjectConfig.from_yaml(folder / "v.yaml")
    Generator(vip_cfg).generate_all(folder / "v", backup=False)
    manifest = yaml.safe_load((folder / "v" / "v.qvip").read_text())
    for port in manifest["agents"]["a"]["config"]["ports"]["inputs"]:
        edit(port)
    (folder / "v" / "v.qvip").write_text(yaml.safe_dump(manifest))
    cfg = _ports(layout="packaged")
    cfg["agents"] = [{"name": "a", "from_vip": "v/v.qvip"}]
    (folder / "c.yaml").write_text(yaml.safe_dump(cfg))
    return ProjectConfig.from_yaml(folder / "c.yaml")


def test_a_consumer_has_the_widths_of_its_vip(tmp_path):
    # the 1 of `{type: int, width: 1}` was left out of the manifest as a default,
    # and the consumer took the type's 32
    cfg = _consumer(tmp_path, *_TYPED)
    widths = {p.name: p.bit_width for p in cfg.agents[0].input_ports}
    assert widths == {"one": 1, "all": 32, "own": 4, "lone": 1, "far": 6}
    assert cfg.load_notes == []
    Generator(cfg).generate_all(tmp_path / "c", backup=False)
    stub = (tmp_path / "c" / "d.sv").read_text()
    iface = (tmp_path / "v" / "a_if.sv").read_text()
    for name, bits in widths.items():
        wires = re.escape(f"[{bits - 1}:0] " if bits > 1 else "")
        assert re.search(rf"input\s+{wires}{name}\b", stub), name
        assert re.search(rf"logic\s+{wires}{name};", iface), name


def test_a_type_without_a_width_in_an_older_manifest_is_one_wire(tmp_path):
    # up to 1.12.0 the interface had one wire, and the manifest did not say it
    def older(port):
        if port.get("width") in (1, 32, 4):
            del port["width"]

    cfg = _consumer(tmp_path, *_TYPED, edit=older)
    widths = {p.name: p.bit_width for p in cfg.agents[0].input_ports}
    assert widths == {"one": 1, "all": 1, "own": 1, "lone": 1, "far": 6}
    (note,) = cfg.load_notes
    assert "older version, which gave the ports 'one', 'all', 'own' one wire" in note
    assert "Generate the VIP again" in note
