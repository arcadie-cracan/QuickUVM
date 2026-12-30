"""Shapes that generated with exit 0 and did not compile, or compared nothing.

Each was found by generating a feature next to another and elaborating the result.
The assertions are on the generated text: no simulator runs here.
"""

import re

import pytest
import yaml

from quick_uvm.generator import Generator
from quick_uvm.models import CoverageBin, ProjectConfig, TransitionBin


def _bench(ins=("x",), outs=("q",), agent=None, dut=None, **top):
    def port(p):
        return {"name": p} if isinstance(p, str) else p

    ports = {"inputs": [port(p) for p in ins], "outputs": [port(p) for p in outs]}
    a = {"name": "a", "interface": "a_if", "sequence_item": "a_item", "ports": ports}
    return {
        "project": {"name": "p"},
        "dut": {"name": "d1", "clock": "clk", "reset": "", **(dut or {})},
        "agents": [{**a, **(agent or {})}],
        "tests": [{"name": "t1"}],
        **top,
    }


def _gen(tmp_path, cfg):
    (tmp_path / "x.yaml").write_text(yaml.safe_dump(cfg), encoding="utf8")
    Generator(ProjectConfig.from_yaml(tmp_path / "x.yaml")).generate_all(tmp_path / "o")
    return lambda f: (tmp_path / "o" / f).read_text(encoding="utf8")


# ---- members that a local or an argument hides -----------------------------


@pytest.mark.parametrize("name", ["eq", "s", "rhs", "comparer"])
def test_a_port_named_like_a_local_is_read_through_this(tmp_path, name):
    # `eq &= (eq === tr.eq)` compiled, and compared the local `eq`: the DUT's output
    # was never checked
    item = _gen(tmp_path, _bench(outs=[name, "ok"]))("a_item.svh")
    assert f"eq &= (this.{name} === tr.{name});" in item
    assert f"    this.{name} = tr.{name};" in item
    assert f'$sformatf("{name}=%b  ", this.{name})' in item
    assert "eq &= (ok === tr.ok);" in item  # the others as before


def test_a_port_called_name_can_have_its_randomization_off(tmp_path):
    port = {"name": "name", "rand_mode": False}
    item = _gen(tmp_path, _bench(ins=[port]))("a_item.svh")
    assert "    this.name.rand_mode(0);" in item


# ---- numbers over 31 bits --------------------------------------------------


@pytest.mark.parametrize(
    "kw, text",
    [
        ({"range": [0, 2**31 - 1]}, "{[0:2147483647]}"),
        ({"range": [2**31, 2**32 - 1]}, "{[32'd2147483648:32'd4294967295]}"),
        ({"value": 2**40}, "{41'd1099511627776}"),
        ({"values": [1, 2**32 - 1]}, "{1, 32'd4294967295}"),
    ],
)
def test_a_bin_over_31_bits_is_sized(kw, text):
    assert CoverageBin(name="b", **kw).sv_bin == text


@pytest.mark.parametrize(
    "seq, text",
    [
        ("0 => 1 => 5[*3]", "0 => 1 => 5[*3]"),
        ("4294967295 => 0", "32'd4294967295 => 0"),
        ("[0:4294967295] => 0", "[0:32'd4294967295] => 0"),
        ("4_294_967_295 => 0", "32'd4294967295 => 0"),
        # a literal with a base is left as it is
        ("32'd4294967295 => 32'hFFFF_FFFF", "32'd4294967295 => 32'hFFFF_FFFF"),
        ("32'd 4294967295 => 0", "32'd 4294967295 => 0"),
        ("IDLE => BUSY", "IDLE => BUSY"),
    ],
)
def test_a_transition_state_over_31_bits_is_sized(seq, text):
    assert TransitionBin(name="t", seq=seq).sv_seq == text


def test_sized_bins_reach_the_covergroup(tmp_path):
    cp = {
        "field": "addr",
        "bins": [{"name": "hi", "range": [2**31, 2**32 - 1]}],
        "transitions": [{"name": "wrap", "seq": "4294967295 => 0"}],
    }
    cov = {"coverage": [{"agent": "a", "coverpoints": [cp]}]}
    cfg = _bench(ins=[{"name": "addr", "width": 32}], analysis=cov)
    text = _gen(tmp_path, cfg)("a_cov.svh")
    assert "bins hi = {[32'd2147483648:32'd4294967295]};" in text
    assert "bins wrap = (32'd4294967295 => 0);" in text


# ---- register model --------------------------------------------------------

RM = {"package": "r", "block": "rb", "adapter": "ad", "bus_agent": "a"}


@pytest.mark.parametrize(
    "layout, pkg", [("flat", "d1_tb_pkg.sv"), ("packaged", "d1_env_pkg.sv")]
)
@pytest.mark.parametrize("coverage", [True, False])
def test_register_coverage_is_in_the_environments_package(
    tmp_path, layout, pkg, coverage
):
    cfg = _bench(layout=layout, register_model={**RM, "coverage": coverage})
    text = _gen(tmp_path, cfg)(pkg)
    assert text.count('`include "d1_reg_cov.svh"') == coverage
    if coverage:
        assert text.index('"d1_reg_cov.svh"') < text.index('"d1_env.svh"')


def test_a_class_of_the_register_coverage_keeps_its_name(tmp_path):
    # with one package per agent, the coverage is in the environment's package: a
    # virtual sequence of that name would be a second class of it
    seqs = [{"name": "s1"}, {"name": "d1_reg_cb"}]
    cfg = _bench(
        layout="packaged",
        agent={"sequences": seqs},
        register_model={**RM, "coverage": True},
    )
    _gen(tmp_path, cfg)  # a library sequence is in the agent's package
    cfg["agents"][0]["sequences"] = seqs[:1]
    step = {"agent": "a", "sequence": "s1"}
    cfg["virtual_sequences"] = [{"name": "d1_reg_cb", "body": [step]}]
    with pytest.raises(ValueError, match="'d1_reg_cb'.*register model"):
        _gen(tmp_path, cfg)


def test_a_register_model_on_a_replicated_agent_is_refused(tmp_path):
    cfg = _bench(
        agent={"replicas": 2},
        dut={"reset": "rst_n"},
        reset={"external": True},
        register_model=RM,
    )
    with pytest.raises(ValueError, match="one sequencer per replica"):
        _gen(tmp_path, cfg)


# ---- the DUT's stub, and instances -----------------------------------------


@pytest.mark.parametrize(
    "outs, dut, reg",
    [
        (["valid", "ready"], {}, "r_valid"),
        (["valid", "r_valid"], {}, "stub_r_valid"),
        (["valid", "r_valid", "stub_r_valid"], {}, "stub1_r_valid"),
        (["valid"], {"clock": "r_valid"}, "stub_r_valid"),
        (["rst"], {"reset": "r_rst"}, "stub_r_rst"),
        (["w"], {}, "stub_r_w"),
    ],
)
def test_a_register_of_the_stub_is_no_port(tmp_path, outs, dut, reg):
    top = {"reset": {"external": True}} if "reset" in dut else {}
    agent = {"parameters": [{"name": "r_w", "default": 8}]} if outs == ["w"] else {}
    stub = _gen(tmp_path, _bench(outs=outs, dut=dut, agent=agent, **top))("d1.sv")
    assert re.search(rf"^  logic {reg};$", stub, re.M)
    declared = re.findall(r"^\s+(?:input |output )?logic\s+(\w+)", stub, re.M)
    assert len(declared) == len(set(declared)), declared


def test_instances_connect_an_agent_driven_reset_once(tmp_path):
    agent = {
        "parameters": [{"name": "W", "default": 8}],
        "instances": [{"name": "lo"}, {"name": "hi", "values": {"W": 16}}],
    }
    ins = [{"name": "x", "width_param": "W"}, "rst_n"]
    cfg = _bench(ins=ins, agent=agent, dut={"reset": "rst_n"})
    assert _gen(tmp_path, cfg)("tb_top.sv").count(".rst_n(") == 2


# ---- file headers ----------------------------------------------------------


def test_a_line_break_in_the_author_stays_in_the_comment(tmp_path):
    cfg = _bench()
    cfg["project"]["author"] = "A\nB  C"
    text = _gen(tmp_path, cfg)("a_agent.svh")
    assert re.search(r"^// Author: +A B C$", text, re.M)
    cfg["project"]["author"] = "A  B"  # one line: as it is written
    assert re.search(r"^// Author: +A  B$", _gen(tmp_path, cfg)("a_agent.svh"), re.M)


@pytest.mark.parametrize("name", ["p\n", "p\n\n", "\np", "p\nq"])
def test_a_line_break_in_the_name_is_in_no_file(tmp_path, name):
    """`name: |` in YAML ends with one: `compile.f` had a line `.`, make a line `.`."""
    cfg = _bench(sim={}, regress={})
    cfg["project"]["name"] = name
    read = _gen(tmp_path, cfg)
    want = " ".join(name.split())
    for f in ("compile.f", "Makefile", "sim_xcelium.sh", "a_agent.svh"):
        lines = read(f).splitlines()
        assert any(want in line for line in lines[:12]), f
        assert not [line for line in lines if re.match(r"(\.$|q\b)", line)], f


# ---- a responder that answers in the same cycle ----------------------------


@pytest.mark.parametrize("idle", [None, {"x": 0}])
def test_a_combinational_responder_without_idle(tmp_path, idle):
    agent = {"mode": "responder", "request_valid": "q", "respond": "combinational"}
    text = _gen(tmp_path, _bench(agent={**agent, **({"idle": idle} if idle else {})}))(
        "a_driver.svh"
    )
    assert ("m_active_drives++" in text) == ("m_active_drives;" in text) == bool(idle)


# ---- the C model's bridge --------------------------------------------------

C_MODEL = {
    "scoreboards": [{"name": "sb", "source": "a", "reference_model": {"language": "c"}}]
}


@pytest.mark.parametrize(
    "outs, var",
    [
        (["q"], "q"),
        (["t"], "t_o"),
        (["extr"], "extr_o"),
        (["t", "t_o"], "t_o_o"),
    ],
)
def test_an_output_named_like_a_variable_of_predict(tmp_path, outs, var):
    text = _gen(tmp_path, _bench(outs=outs, analysis=C_MODEL))("d1_reference_model.svh")
    body = text[text.index("::predict(") :]
    assert f"  byte {var};\n" in body
    assert f"  extr.{outs[0]} = {var};\n" in body
    assert f"    {var}{',' if len(outs) > 1 else ''}\n" in body


@pytest.mark.parametrize(
    "type_, line",
    [
        ("p::pc#(2)::t", "extr.q = p::pc#(2)::t'(q);"),
        ("cfg", "extr.q = cfg'(q);"),  # a variable of the monitor, not of predict()
        ("t", "if (!$cast(extr.q, q))"),
        ("logic signed [1:0]", "if (!$cast(extr.q, q))"),
    ],
)
def test_the_models_answer_replaces_the_duts(tmp_path, type_, line):
    """`extr` is a copy of what the DUT answered: a `$cast` that failed without a word
    left that in the field, and the comparison passed."""
    q = {"name": "q", "width": 2, "type": type_}
    text = _gen(tmp_path, _bench(outs=[q], analysis=C_MODEL))("d1_reference_model.svh")
    assert f"  {line}\n" in text
    assert "void'($cast" not in text


@pytest.mark.parametrize("type_, out", [("q2", "q2"), ("extr", "z")])
def test_a_type_named_like_a_variable_of_predict(tmp_path, type_, out):
    outs = [{"name": "y", "width": 2, "type": type_}, {"name": out, "width": 2}]
    text = _gen(tmp_path, _bench(outs=outs, analysis=C_MODEL))("d1_reference_model.svh")
    assert "  if (!$cast(extr.y, y))\n" in text


# ---- the flags of the field macros -----------------------------------------


def test_field_macros_compare_the_payload_of_a_response(tmp_path):
    """A two-stream model predicts the monitor agent's `fields:` in a new item."""
    cfg = _bench(agent={"seq_item_style": "field_macros"})
    fields = [
        {"name": "payload", "kind": "queue"},
        {"name": "note", "kind": "queue", "randomize": False},
    ]
    ports = {"inputs": [{"name": "y"}], "outputs": [{"name": "r"}]}
    b = {"name": "b", "interface": "b_if", "sequence_item": "b_item", "ports": ports}
    cfg["agents"].append({**b, "seq_item_style": "field_macros", "fields": fields})
    cfg["analysis"] = {"scoreboards": [{"name": "s", "source": "a", "monitor": "b"}]}
    item = _gen(tmp_path, cfg)("b_item.svh")
    # Xcelium refuses a macro that names a field declared below it
    macros = item.index("utils_begin(")
    for field in ("logic r;", "bit y;", "payload[$];", "note[$];"):
        assert item.index(f" {field}") < macros, field
    assert "`uvm_field_queue_int(payload, UVM_ALL_ON)" in item
    assert "`uvm_field_queue_int(note, UVM_ALL_ON | UVM_NOCOMPARE)" in item
    assert "`uvm_field_int(r, UVM_ALL_ON)" in item
    assert "`uvm_field_int(y, UVM_ALL_ON | UVM_NOCOMPARE)" in item
