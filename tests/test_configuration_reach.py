"""The configuration reaches the model, the sequences and every test.

A field added to `<agent>_cfg.svh` reached the driver and the monitor, and stopped there:
the predictor had no handle to the configuration (so a constant of the agent was written a
second time in the model), an agent's sequence saw it only through a macro written by hand,
and the generated register tests had no place to change it.
"""

import json
import re

import pytest
from click.testing import CliRunner
from pydantic import ValidationError

from quick_uvm.cli import main
from quick_uvm.generator import Generator
from quick_uvm.merger import analyze
from quick_uvm.models import ProjectConfig

_AGENT = """
  - name: {n}
    interface: {n}_if
    sequence_item: {n}_item
{extra}    ports:
      inputs: [{{name: {n}_i, {width}}}]
      outputs: [{{name: {n}_o, width: 8}}]
"""


def _agent(n, extra="", width="width: 8"):
    return _AGENT.format(n=n, extra=extra, width=width)


def _gen(tmp_path, agents, rest="tests: [{name: t1}]\n", layout="flat", reset="''"):
    p = tmp_path / "d.yaml"
    p.write_text(
        f"project: {{name: d}}\nlayout: {layout}\n"
        f"dut: {{name: d, clock: clk, reset: {reset}}}\nagents:{agents}{rest}"
    )
    out = tmp_path / "gen"
    Generator(ProjectConfig.from_yaml(p)).generate_all(out, backup=False)
    return out


def _scoreboards(out):
    return sorted(p.name[: -len("_scoreboard.svh")] for p in out.glob("*_scoreboard.*"))


_TWO = "analysis: {scoreboards: [{name: x, source: a}, {name: y, source: b}]}\n"


@pytest.mark.parametrize(
    "agents, rest, sets",
    [
        (_agent("a"), "", ["d"]),  # inferred: `sbd`
        (_agent("a"), "analysis: {scoreboards: [{name: x, source: a}]}\n", ["d"]),
        (_agent("a") + _agent("b"), _TWO, ["d_x", "d_y"]),
        (
            _agent("a", "    replicas: 2\n"),
            "reset: {external: true}\n",
            ["d_a_0", "d_a_1"],
        ),
    ],
)
def test_the_predictor_has_the_configuration(tmp_path, agents, rest, sets):
    reset = "rst_n" if "replicas" in agents else "''"
    out = _gen(tmp_path, agents, rest + "tests: [{name: t1}]\n", reset=reset)
    assert _scoreboards(out) == sets
    env = (out / "d_env.svh").read_text()
    pkg = (out / "d_tb_pkg.sv").read_text()
    for s in sets:
        for part in ("scoreboard", "predictor"):
            text = (out / f"{s}_{part}.svh").read_text()
            # a member of the class, not of a section of the user's
            assert text.index("  d_env_cfg env_cfg;") < text.index("class_item_add")
            # its class is declared before it is used, and defined where it was:
            # an `env_cfg` that uses a type of the predictor still compiles
            file = pkg.index(f'"{s}_{part}.svh"')
            assert pkg.index("typedef class d_env_cfg;") < file
            assert file < pkg.index('"d_env_cfg.svh"')
        # handed over right after `create`: the children's build_phase comes later
        handle = re.search(rf"(\w+)\s+= {s}_scoreboard::type_id::create", env)[1]
        assert re.search(
            rf"\b{handle}\s+= .*create.*\n    {handle}\.env_cfg = env_", env
        )
        sb = (out / f"{s}_scoreboard.svh").read_text()
        assert re.search(r"prd = .*create.*\n    prd\.env_cfg = env_cfg;", sb)


def test_the_predictor_of_a_packaged_bench_too(tmp_path):
    pkg = (_gen(tmp_path, _agent("a"), layout="packaged") / "d_env_pkg.sv").read_text()
    assert pkg.count('"d_env_cfg.svh"') == 1
    assert pkg.index("typedef class d_env_cfg;") < pkg.index('"d_predictor.svh"')


def test_a_cross_block_scoreboard_has_the_tops_configuration(tmp_path):
    for n in ("a", "b"):
        (tmp_path / f"{n}.yaml").write_text(
            f"project: {{name: {n}}}\nlayout: packaged\n"
            f"dut: {{name: {n}, clock: clk, reset: ''}}\nagents:{_agent(n + '_a')}"
        )
    p = tmp_path / "top.yaml"
    p.write_text(
        "project: {name: soc}\nlayout: packaged\n"
        "dut: {name: soc, reset: '', combinational: true}\ntests: [{name: soc_t}]\n"
        "subenvs: [{name: u_a, config: a.yaml}, {name: u_b, config: b.yaml}]\n"
        "analysis: {scoreboards: [{name: e2e, source: u_a.a_a, monitor: u_b.b_a}]}\n"
    )
    out = tmp_path / "gen"
    Generator(ProjectConfig.from_yaml(p)).generate_all(out)
    pkg = (out / "soc_test_pkg.sv").read_text()
    assert pkg.count('"soc_env_cfg.svh"') == 1
    predictor = pkg.index('"soc_e2e_predictor.svh"')
    assert pkg.index("typedef class soc_env_cfg;") < predictor
    assert "  soc_env_cfg env_cfg;" in (out / "soc_e2e_predictor.svh").read_text()
    assert "    e2e.env_cfg = env_cfg;" in (out / "soc_env.svh").read_text()
    # a block's own model has the block's
    assert "  a_env_cfg env_cfg;" in (out / "a_predictor.svh").read_text()


# ---- the sequences ---------------------------------------------------------

_LIB = "    sequences: [{name: burst, kind: directed}, {name: all, kind: nested, "
_LIB += "steps: [burst]}]\n"


def _section(text, name):
    m = re.search(
        rf"custom {name} begin\n(.*?) *// pragma \w+ custom {name} end", text, re.S
    )
    return m[1]


@pytest.mark.parametrize("params", [False, True])
def test_a_sequence_declares_its_sequencer(tmp_path, params):
    extra = "    parameters: [{name: W, default: 8}]\n" if params else ""
    width = "width_param: W" if params else "width: 8"
    out = _gen(tmp_path, _agent("a", extra + _LIB, width))
    typ = "a_sequencer#(W)" if params else "a_sequencer"
    for f in ("a_seq", "burst", "all"):
        body = _section((out / f"{f}.svh").read_text(), "class_item_additional")
        assert body.replace(" ", "") == f"`uvm_declare_p_sequencer({typ})\n"


def test_what_the_user_wrote_in_a_sequence_stays(tmp_path):
    """The macro is the section's DEFAULT text: outside it, a bench that already has the
    macro in the section (as the documentation said to do) would declare it twice."""
    out = _gen(tmp_path, _agent("a"))
    path = out / "a_seq.svh"
    text = path.read_text()
    old = _section(text, "class_item_additional")
    mine = "  int hold;\n  `uvm_declare_p_sequencer(a_sequencer)\n"
    path.write_text(text.replace(old, mine))
    _gen(tmp_path, _agent("a"))
    assert path.read_text() == text.replace(old, mine)


def test_an_empty_section_of_an_older_bench_gets_the_macro(tmp_path):
    out = _gen(tmp_path, _agent("a"))
    path = out / "a_seq.svh"
    text = path.read_text()
    path.write_text(text.replace(_section(text, "class_item_additional"), ""))
    (out / "quickuvm_sections.json").unlink()
    _gen(tmp_path, _agent("a"))
    assert path.read_text() == text


def test_an_edited_section_that_used_to_be_empty_is_named(tmp_path):
    """The record leaves out what was generated empty: an edited section of such a bench
    does not get the macro, and nothing said so."""
    out = _gen(tmp_path, _agent("a"))
    path = out / "a_seq.svh"
    text = path.read_text()
    mine = "  int hold;\n"
    path.write_text(text.replace(_section(text, "class_item_additional"), mine))
    record = out / "quickuvm_sections.json"
    data = json.loads(record.read_text())
    sections = data["files"]["a_seq.svh"]
    assert sections.pop("class_item_additional")
    record.write_text(json.dumps(data))
    fresh = path.read_text()
    config = ProjectConfig.from_yaml(tmp_path / "d.yaml")
    st = analyze(path, text, sections)
    assert st.stale == ["class_item_additional"]
    gen = Generator(config)
    gen.generate_all(out, backup=False)
    assert ("stale", str(path), "class_item_additional") in gen.section_notes
    assert path.read_text() == fresh
    # said once: the new record knows the body
    gen = Generator(config)
    gen.generate_all(out, backup=False)
    assert gen.section_notes == []


def test_an_emptied_section_is_not_clean(tmp_path):
    out = _gen(tmp_path, _agent("a"))
    path = out / "a_seq.svh"
    text = path.read_text()
    body = _section(text, "class_item_additional")
    path.write_text(text.replace(body, ""))
    st = analyze(path, text, {})
    assert st.emptied == ["class_item_additional"] and not st.clean
    done = CliRunner().invoke(
        main, ["status", "-c", str(tmp_path / "d.yaml"), "-o", str(out)]
    )
    assert re.search(
        r"a_seq\.svh\n +- empty \(regen will refresh.*class_item_add", done.output
    )
    # a comment keeps it without the macro
    path.write_text(text.replace(body, "  // none\n"))
    _gen(tmp_path, _agent("a"))
    assert _section(path.read_text(), "class_item_additional") == "  // none\n"


@pytest.mark.parametrize("name", ["m", "get", "set", "m_set_p"])
def test_a_responder_needs_its_sequencers_name(tmp_path, name):
    extra = f"    mode: responder\n    request_valid: {name}_y\n"
    with pytest.raises(ValidationError, match="needs another name for the agent"):
        _gen(tmp_path, _agent(name, extra, "width: 1"))


@pytest.mark.parametrize("name", ["m", "p", "get", "set", "m_set_p"])
def test_no_macro_where_uvm_hides_the_sequencers_name(tmp_path, name):
    """`m_sequencer` in a sequence is UVM's member, so for an agent `m` the macro does
    not compile (`examples/csoc` and `examples/psoc` have one)."""
    out = _gen(tmp_path, _agent(name, _LIB))
    for f in (f"{name}_seq", "burst", "all"):
        text = (out / f"{f}.svh").read_text()
        assert _section(text, "class_item_additional") == ""


# ---- the tests -------------------------------------------------------------


def test_a_test_can_set_up_its_sequence(tmp_path):
    out = _gen(tmp_path, _agent("a"))
    path = out / "t1.svh"
    text = path.read_text()
    order = ["seq = a_seq::type_id", "custom sequence_additional begin", "seq.start("]
    assert [text.index(s) for s in order] == sorted(text.index(s) for s in order)
    mark = "    // pragma quickuvm custom sequence_additional end\n"
    path.write_text(text.replace(mark, "    seq.count = 3;\n" + mark))
    _gen(tmp_path, _agent("a"))
    assert "    seq.count = 3;\n" + mark in path.read_text()


def test_the_register_tests_can_change_the_configuration(tmp_path):
    rm = (
        "register_model: {package: r_pkg, block: r_blk, bus_agent: a, "
        "csr_tests: [hw_reset]}\ntests: [{name: t1}]\n"
    )
    out = _gen(tmp_path, _agent("a"), rm)
    for f in ("d_reg_test", "d_csr_hw_reset_test"):
        text = (out / f"{f}.svh").read_text()
        order = [
            "super.build_phase",
            "custom config_additional begin",
            "task run_phase",
        ]
        assert [text.index(s) for s in order] == sorted(text.index(s) for s in order)


@pytest.mark.parametrize(
    "old, new",
    [
        ("sequence_item: a_item", "sequence_item: p_sequencer"),
        ("    ports:", "    sequences: [{name: p_sequencer}]\n    ports:"),
        ("    ports:", "    parameters: [{name: p_sequencer, default: 8}]\n    ports:"),
    ],
)
def test_no_macro_where_its_member_hides_a_name(tmp_path, old, new):
    agent = _agent("a")
    assert old in agent
    out = _gen(tmp_path, agent.replace(old, new, 1))
    text = (out / "a_seq.svh").read_text()
    assert _section(text, "class_item_additional") == ""


def test_an_item_named_like_the_handle_is_refused(tmp_path):
    agent = _agent("a").replace("a_item", "env_cfg")
    with pytest.raises(ValidationError, match="choose another name"):
        _gen(tmp_path, agent)
