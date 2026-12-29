"""The names of a composition: what a reused block's prefix has to reach, and two names
that become one in what is generated.

`generate` exited 0 on each of these and the bench did not elaborate (or it stopped with
a KeyError); a boundary agent named like a block, and a block `<agent>_cfg`, are refused
by slang and taken by Xcelium 25.09. A block composed twice, or with `namespace:`, has its agents and sequences
renamed; whatever the block itself says about them kept the declared name.
"""

import re

import pytest

from quick_uvm.generator import GenerationError, Generator
from quick_uvm.models import ProjectConfig


def _agent(name, p="", extra=""):
    return (
        f"  - {{name: {name}, interface: {name}_if, sequence_item: {name}_item, "
        f"ports: {{inputs: [{{name: {p}d, width: 8}}, {{name: {p}v}}], "
        f"outputs: [{{name: {p}q, width: 8}}, {{name: {p}r}}]}}{extra}}}\n"
    )


def _block(name, agents, rest=""):
    return (
        f"project: {{name: {name}}}\nlayout: packaged\n"
        f"dut: {{name: {name}, clock: clk, reset: ''}}\nagents:\n{agents}{rest}"
    )


def _top(subenvs, rest="", name="top"):
    subs = ", ".join("{" + s + "}" for s in subenvs)
    return (
        f"project: {{name: {name}}}\nlayout: packaged\n"
        f"dut: {{name: {name}, reset: '', combinational: true}}\n"
        f"subenvs: [{subs}]\n{rest}tests: [{{name: {name}_t}}]\n"
    )


OTHER = _block("c", _agent("cg", "c"))
TWICE = _top(["name: u0, config: b.yaml", "name: u1, config: b.yaml"])
FORCED = _top(["name: u0, config: b.yaml, namespace: true", "name: u1, config: c.yaml"])


def _load(tmp_path, top, block, **more):
    files = {"top": top, "b": block, "c": OTHER, **more}
    for name, text in files.items():
        (tmp_path / f"{name}.yaml").write_text(text, encoding="utf-8")
    return ProjectConfig.from_yaml(tmp_path / "top.yaml")


def _gen(tmp_path, *args, **more):
    cfg = _load(tmp_path, *args, **more)
    out = tmp_path / "tb"
    Generator(cfg).generate_all(out)
    return out


def _env(out, dut):
    """An env's text, once every agent handle it uses is one it declares."""
    text = (out / f"{dut}_env.svh").read_text("utf-8")
    declared = set(re.findall(r"^  (?:\w+)_agent\S*\s+(\w+_agnt);", text, re.M))
    assert declared
    assert set(re.findall(r"\b(\w+_agnt)\b(?=\.ap)", text)) <= declared
    return text


BG = _agent("ag") + _agent("bg", "b")


@pytest.mark.parametrize("top,uses", [(TWICE, ("u0", "u1")), (FORCED, ("u0",))])
def test_a_reused_blocks_scoreboard_and_coverage_follow_the_prefix(tmp_path, top, uses):
    block = _block(
        "b",
        _agent("ag"),
        "analysis: {scoreboards: [{name: sb, source: ag}], coverage: [ag]}\n",
    )
    out = _gen(tmp_path, top, block)
    for u in uses:
        env = _env(out, f"{u}_b")
        assert f"{u}_ag_agnt.ap.connect(sb.axp);" in env
        assert f"{u}_ag_cov {u}_ag_cov_h;" in env
        assert not re.search(r"\bag_(cov|agnt)", env)


def test_a_reused_blocks_two_stream_scoreboard(tmp_path):
    # KeyError: 'ag'
    sb = "{name: sb, source: ag, monitor: bg, match: out_of_order, match_key: bq}"
    out = _gen(tmp_path, TWICE, _block("b", BG, f"analysis: {{scoreboards: [{sb}]}}\n"))
    for u in ("u0", "u1"):
        env = _env(out, f"{u}_b")
        assert f"{u}_ag_agnt.ap.connect" in env and f"{u}_bg_agnt.ap.connect" in env
        comparator = (out / f"{u}_b_comparator.svh").read_text("utf-8")
        assert f"{u}_bg_item" in comparator


def test_a_reused_blocks_several_scoreboards(tmp_path):
    # KeyError: 'ag'
    sbs = "[{name: s1, source: ag}, {name: s2, source: bg}]"
    out = _gen(tmp_path, TWICE, _block("b", BG, f"analysis: {{scoreboards: {sbs}}}\n"))
    for u in ("u0", "u1"):
        _env(out, f"{u}_b")
        for sb, agent in (("s1", "ag"), ("s2", "bg")):
            text = (out / f"{u}_b_{sb}_predictor.svh").read_text("utf-8")
            assert f"uvm_subscriber #({u}_{agent}_item)" in text


def test_a_reused_blocks_coverage_model_keeps_its_content(tmp_path):
    # looked up by the agent's new name and not found: the generic covergroup
    cov = "{agent: ag, goal: 77, coverpoints: [{field: v}, {field: r}]}"
    block = _block("b", _agent("ag"), f"analysis: {{coverage: [{cov}]}}\n")
    out = _gen(tmp_path, TWICE, block)
    for u in ("u0", "u1"):
        assert "= 77;" in (out / f"{u}_ag_cov.svh").read_text("utf-8")


def test_a_reused_blocks_nested_sequence_starts_its_own_steps(tmp_path):
    seqs = "[{name: s1}, {name: s2}, {name: both, kind: nested, steps: [s1, s2]}]"
    out = _gen(tmp_path, TWICE, _block("b", _agent("ag", extra=f", sequences: {seqs}")))
    for u in ("u0", "u1"):
        text = (out / f"{u}_both.svh").read_text("utf-8")
        assert f"{u}_s1::type_id" in text and f"{u}_s2::type_id" in text
        assert not re.search(r"\bs[12]::type_id", text)


def test_the_prefixes_of_a_reused_subsystem_stack(tmp_path):
    block = _block(
        "b",
        BG,
        "analysis: {scoreboards: [{name: sb, source: bg}], coverage: [bg]}\n",
    )
    mid = _top(["name: m0, config: b.yaml", "name: m1, config: b.yaml"], name="mid")
    top = _top(["name: k0, config: mid.yaml", "name: k1, config: mid.yaml"])
    out = _gen(tmp_path, top, block, mid=mid)
    for u in ("k0_m0", "k0_m1", "k1_m0", "k1_m1"):
        assert f"{u}_bg_agnt.ap.connect(sb.axp);" in _env(out, f"{u}_b")
        pred = (out / f"{u}_b_predictor.svh").read_text("utf-8")
        assert f"uvm_subscriber #({u}_bg_item)" in pred


def test_a_cross_block_endpoint_still_says_the_declared_name(tmp_path):
    rest = "analysis: {scoreboards: [{name: x, source: u0.ag, monitor: u1.ag}]}\n"
    top = TWICE.replace("tests:", rest + "tests:")
    block = _block("b", _agent("ag"), "analysis: {scoreboards: [], coverage: [ag]}\n")
    env = (_gen(tmp_path, top, block) / "top_env.svh").read_text("utf-8")
    assert "u0.u0_ag_agnt.ap.connect(x.src_axp);" in env
    assert "u1.u1_ag_agnt.ap.connect(x.mon_axp);" in env


def test_a_block_used_once_is_not_renamed(tmp_path):
    seqs = "[{name: s1}, {name: both, kind: nested, steps: [s1]}]"
    block = _block(
        "b",
        _agent("ag", extra=f", sequences: {seqs}"),
        "analysis: {scoreboards: [{name: sb, source: ag}], coverage: [ag]}\n",
    )
    once = _top(["name: u0, config: b.yaml", "name: u1, config: c.yaml"])
    out = _gen(tmp_path, once, block)
    assert "ag_agnt.ap.connect(sb.axp);" in _env(out, "b")
    assert (out / "both.svh").exists() and not list(out.glob("u0_*"))


def test_the_prefix_does_not_silence_an_unchecked_agent(tmp_path):
    # which agents are driven is read from the block's `tests:`
    seq = ", sequences: [{name: s1}]"
    agents = _agent("ag") + _agent("bg", "b", seq)
    vseq = (
        "virtual_sequences: [{name: v, body: [{agent: ag, sequence: ag_seq}, "
        "{agent: bg, sequence: s1}]}]\ntests: [{name: t, vseq: v}]\n"
    )
    sel = (
        "auto_virtual_sequences: false\n"
        "tests: [{name: t, sequence: {agent: bg, name: s1}}]\n"
    )
    for i, rest in enumerate((vseq, sel)):
        (tmp_path / str(i)).mkdir()
        out = _gen(tmp_path / str(i), TWICE, _block("b", agents, rest))
        for u in ("u0", "u1"):
            assert f"agent '{u}_bg' is driven" in _env(out, f"{u}_b")


def _vip(tmp_path, cov="io"):
    """A block that names its VIP agent `io` everywhere a block can."""
    (tmp_path / "vip.yaml").write_text(
        _block("v", _agent("io", extra=", sequences: [{name: burst}]")).replace(
            "layout:", "kind: vip\nlayout:"
        ),
        encoding="utf-8",
    )
    vip = ProjectConfig.from_yaml(tmp_path / "vip.yaml")
    Generator(vip).generate_all(tmp_path / "vipout")
    return _block(
        "b",
        "  - {name: io, from_vip: vipout/v.qvip}\n" + _agent("ag", "a"),
        "analysis: {scoreboards: [{name: s1, source: io, monitor: ag}, "
        "{name: s2, source: ag, monitor: io}], coverage: [ag, COV]}\n"
        "virtual_sequences: [{name: v, body: [{agent: io, sequence: burst}, "
        "{agent: io, sequence: io_seq}, {agent: ag, sequence: ag_seq}]}]\n"
        "tests: [{name: t, sequence: {agent: io, name: burst}}]\n".replace("COV", cov),
    )


def test_a_vip_agent_keeps_its_names_in_a_prefixed_block(tmp_path):
    # the env package imported `u0_io_pkg`: the VIP has `io_pkg` only
    out = _gen(tmp_path, FORCED, _vip(tmp_path))
    pkg = (out / "u0_b_env_pkg.sv").read_text("utf-8")
    assert "import io_pkg::*;" in pkg and "import u0_ag_pkg::*;" in pkg
    env = _env(out, "u0_b")
    assert "io_agent  io_agnt;" in env and "u0_ag_agent  u0_ag_agnt;" in env
    assert "io_agnt.ap.connect(s1.src_axp);" in env
    assert "io_agnt.ap.connect(s2.mon_axp);" in env
    assert "io_cov io_cov_h;" in env and "u0_ag_cov u0_ag_cov_h;" in env
    vseq = (out / "u0_v.svh").read_text("utf-8")
    assert "burst io_seq1;" in vseq and "io_seq io_seq2;" in vseq
    assert "u0_ag_seq u0_ag_seq3;" in vseq and "u0_io" not in vseq + env


def test_what_a_block_says_about_its_vip_agent_still_names_it(tmp_path):
    rich = "{agent: io, coverpoints: [{field: v}]}"
    cfg = _load(tmp_path, FORCED, _vip(tmp_path, rich)).subenv_configs["u0"]
    assert [m.agent for m in cfg.coverage_models] == ["io"]
    sel = cfg.tests[0].sequence
    assert (sel.agent, sel.name) == ("io", "burst")


def test_a_generated_agent_is_not_named_like_a_nested_blocks_vip(tmp_path):
    # one level down, no rule between two blocks sees the pair
    mid = _top(["name: m0, config: b.yaml", "name: m1, config: c.yaml"], name="mid")
    top = _top(
        ["name: k0, config: mid.yaml", "name: k1, config: d.yaml"],
        f"agents:\n{_agent('io', 'z')}",
    )
    more = {"mid": mid, "d": _block("d", _agent("dg", "d"))}
    with pytest.raises(ValueError, match="is also a file of agent 'io'"):
        _load(tmp_path, top, _vip(tmp_path), **more)


def test_a_blocks_vip_is_chained_and_guarded_like_the_tops(tmp_path):
    out = _gen(tmp_path, FORCED, _vip(tmp_path))
    assert "-F ../vipout/io_pkg.f" in (out / "u0_b_env_pkg.f").read_text("utf-8")
    # a file of the bench named like one of the VIP's
    (tmp_path / "top.yaml").write_text(
        FORCED.replace("name: top_t", "name: io_driver"), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="is also a file of agent 'io'"):
        ProjectConfig.from_yaml(tmp_path / "top.yaml")
    # a copy of the VIP's agent left in the bench's folder
    (out / "io_driver.svh").write_text("// old\n", encoding="utf-8")
    cfg = _load(tmp_path, FORCED, _vip(tmp_path))
    with pytest.raises(GenerationError, match="holds a generated copy"):
        Generator(cfg).generate_all(out)


def test_a_block_with_a_vip_agent_is_not_composed_twice(tmp_path):
    with pytest.raises(ValueError, match="agent 'io' comes from a VIP, and another"):
        _load(tmp_path, TWICE, _vip(tmp_path))


def test_a_name_that_only_the_prefix_makes_illegal(tmp_path):
    top = _top(["name: u0, config: b.yaml, namespace: PRE", "name: u1, config: c.yaml"])
    block = _block("b", _agent("ag").replace("ag_item", "match"))
    with pytest.raises(ValueError, match="'match' with the prefix 'first': 'first_mat"):
        _load(tmp_path, top.replace("PRE", "first"), block)
    with pytest.raises(ValueError, match="the prefix 'uvm' makes UVM's own"):
        _load(tmp_path, top.replace("PRE", "uvm"), block)


def test_a_refusal_says_whose_prefix_it_names(tmp_path):
    rest = "virtual_sequences: [{name: s1, body: [{agent: ag, sequence: s1}]}]\n"
    block = _block("b", _agent("ag", extra=", sequences: [{name: s1}]"), rest)
    with pytest.raises(ValueError, match="`u[01]_` is the prefix of block 'u[01]': in"):
        _load(tmp_path, TWICE, block)


# ---- two names that are one in the generated code ---------------------------------


def _names(blocks=("u0", "u1"), agent="", sb=""):
    subs = [f"name: {n}, config: {c}.yaml" for n, c in zip(blocks, "bc")]
    rest = f"agents:\n{_agent(agent, 'z')}" if agent else ""
    if sb:
        rest += (
            f"analysis: {{scoreboards: [{{name: {sb}, source: {blocks[0]}.ag, "
            f"monitor: {blocks[1]}.cg}}]}}\n"
        )
    return _top(subs, rest)


@pytest.mark.parametrize(
    "top,message",
    [
        (_names(agent="u0"), "boundary agent 'u0' has the name of block 'u0'"),
        (
            _names(agent="u0_ag"),
            "boundary agent 'u0_ag' and agent 'ag' of block 'u0' would both declare "
            "'u0_ag_sqr' in the generated top_virtual_sequencer. Rename one",
        ),
        (
            _names(agent="x").replace("x_if", "u0_ag_if"),
            "would both declare 'u0_ag_if_inst' in the generated tb_top",
        ),
        (
            _names(("x_agnt", "u1"), "x"),
            "boundary agent 'x' and block 'x_agnt' would both declare 'x_agnt'",
        ),
        (
            _names(("x_agent", "u1"), "x"),
            "block 'x_agent' would declare 'x_agent' in the generated top_env, which "
            "hides the class 'x_agent' of boundary agent 'x' there",
        ),
        (_names(("x_cfg", "u1"), "x"), "hides the class 'x_cfg' of boundary agent"),
        (_names(("c_env", "u1")), "hides the class 'c_env' of block 'u1' there"),
        (_names(("b_env", "u1")), "the class 'b_env' of its own there. Rename it"),
        (
            _names(("vsqr", "u1")),
            "block 'vsqr' would declare 'vsqr' in the generated top_env, which uses "
            "that name itself. Rename it",
        ),
        (_names(("env_cfg", "u1")), "block 'env_cfg' would declare 'env_cfg'"),
        (_names(("phase", "u1")), "block 'phase' would declare 'phase'"),
        (_names(("top_env_cfg", "u1")), "of the environment itself there. Rename it"),
        (
            _names(("top_virtual_sequencer", "u1")),
            "hides the class 'top_virtual_sequencer' of the environment itself",
        ),
        (_names(("u0", "ck_u0")), "both declare 'ck_u0_clk' in the generated tb_top"),
        (
            _names(agent="x").replace("x_if", "b"),
            "interface 'b' of agent 'x' has the name of the DUT module of block 'u0'",
        ),
        (_names(sb="u0"), "cross-block scoreboard 'u0' and block 'u0' would both"),
        (_names(sb="vsqr"), "cross-block scoreboard 'vsqr' would declare 'vsqr'"),
        (_names(agent="x", sb="x_agnt"), "scoreboard 'x_agnt' and boundary agent 'x'"),
    ],
)
def test_two_names_that_are_one_are_refused(tmp_path, top, message):
    with pytest.raises(ValueError, match=re.escape(message)):
        _load(tmp_path, top, _block("b", _agent("ag")))


def test_two_blocks_whose_names_run_together(tmp_path):
    more = {"c": _block("c", _agent("c", "c"))}
    files = {"top": _names(("a", "a_b")), "b": _block("b", _agent("b_c")), **more}
    for name, text in files.items():
        (tmp_path / f"{name}.yaml").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="would both declare 'a_b_c_sqr'"):
        ProjectConfig.from_yaml(tmp_path / "top.yaml")


def test_a_sequence_handle_and_a_block_clock_meet_other_names(tmp_path):
    # the top's virtual sequence: a local `u0_ag_seq`, and block u1's class
    (tmp_path / "x").mkdir()
    c = OTHER.replace("cg_", "u0_ag_").replace("name: cg", "name: u0_ag")
    with pytest.raises(ValueError, match="hides the class 'u0_ag_seq' of agent 'u0_ag"):
        _load(tmp_path / "x", _names(), _block("b", _agent("ag")), c=c)
    # tb_top: the block's clock net and its DUT
    block = _block("b", _agent("ag"), "clock: {name: dut}\n")
    with pytest.raises(ValueError, match="both declare 'u0_dut'"):
        _load(tmp_path, _names(), block)


def test_a_name_is_judged_where_it_is_generated(tmp_path):
    # inside `mid` the block `c_env` would hide the class `c_env`; composed under a
    # prefix, the class is `k0_c_env`. And `mid` gets no tb_top of its own
    mid = _names(("c_env", "u1")).replace("name: top", "name: mid")
    top = _top(["name: k0, config: mid.yaml", "name: k1, config: mid.yaml"])
    out = _gen(tmp_path, top, _block("b", _agent("ag")), mid=mid)
    assert "k0_c_env u1;" in (out / "k0_mid_env.svh").read_text("utf-8")


def test_a_clash_inside_a_nested_subsystem(tmp_path):
    mid = _names(("c_env", "u1")).replace("name: top", "name: mid")
    top = _top(["name: k0, config: mid.yaml", "name: k1, config: d.yaml"])
    more = {"mid": mid, "d": _block("d", _agent("dg", "d"))}
    with pytest.raises(ValueError, match="'c_env' in the generated mid_env"):
        _load(tmp_path, top, _block("b", _agent("ag")), **more)


@pytest.mark.parametrize(
    "top",
    [
        # a block named like its own module, its agent, another block's module or
        # agent; a boundary agent named like a block's agent's port or `clk`
        _names(("b", "c")),
        _names(("ag", "cg")),
        _names(("cg", "ag")),
        _names(("c", "b")),
        _names(("top_env", "u1")),
        _names(agent="clk"),
        _names(agent="x", sb="sb"),
    ],
)
def test_names_that_only_look_alike_generate(tmp_path, top):
    # each compiled (slang) before it was written down here
    assert (_gen(tmp_path, top, _block("b", _agent("ag"))) / "tb_top.sv").exists()
