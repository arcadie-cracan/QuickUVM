"""#132 — a test's `num_items` is what the default sequence sends in THAT test.

`<agent>_seq` is one class, rendered once. It used to repeat the FIRST test's
`num_items` whichever test started it, so a later test's count appeared nowhere
in the generated code. When the tests do not all send the same number of items,
each test now puts its own count in the config DB (`num_items`) and the default
sequence reads it in `body` — one rule for every way a test reaches the default
sequence: directly, per instance, through the automatic or a declared virtual
sequence. A VIP's sequence always reads it (the tests are the consumer's).

Opt-in by use: with one count for every test the output is what it was, byte
for byte (the committed examples hold that). A composition top's tests do not
reach the blocks' sequences that way; `generate` says so instead.
"""

import re
from pathlib import Path

from click.testing import CliRunner

from quick_uvm.cli import main as cli
from quick_uvm.generator import Generator
from quick_uvm.models import (
    AgentConfig,
    DutConfig,
    InstanceConfig,
    ParamConfig,
    PortConfig,
    ProjectConfig,
    ProjectMeta,
    VseqConfig,
    VseqStep,
)
from quick_uvm.models import (
    TestConfig as TConf,
)

_GET = 'void\'(uvm_config_db#(int unsigned)::get(null, get_full_name(), "num_items", count));'


def _agent(name, **kw):
    return AgentConfig(
        name=name,
        interface=f"{name}_if",
        sequence_item=f"{name}_item",
        ports={
            "inputs": [PortConfig(name=f"{name}_in", width=8)],
            "outputs": [PortConfig(name=f"{name}_out", width=8, randomize=False)],
        },
        **kw,
    )


def _cfg(agents, tests, **extra):
    return ProjectConfig(
        project=ProjectMeta(name="t"),
        dut=DutConfig(name="d", combinational=True, reset=""),
        agents=agents,
        tests=tests,
        **extra,
    )


def _gen(tmp_path, cfg):
    Generator(cfg).generate_all(tmp_path, backup=False)
    return tmp_path


def _read(out, name):
    return (out / name).read_text()


def _sets(text):
    # the type is part of the key: a `set` and a `get` of different types miss
    return re.findall(
        r'uvm_config_db#\(int unsigned\)::set\(this, "\*", "num_items", (\d+)\);', text
    )


# ---- the gate ----------------------------------------------------------------


def test_one_count_for_every_test_is_byte_identical_to_before(tmp_path):
    # the shape every bench had: the count is a literal, no config DB anywhere
    cfg = _cfg(
        [_agent("a")], [TConf(name="t1", num_items=7), TConf(name="t2", num_items=7)]
    )
    assert not cfg.per_test_items
    out = _gen(tmp_path, cfg)
    seq = _read(out, "a_seq.svh")
    assert "repeat(7) do_item(tr);" in seq
    assert "uvm_config_db" not in seq and "count" not in seq
    for t in ("t1", "t2"):
        assert "num_items" not in _read(out, f"{t}.svh")


def test_a_default_count_and_a_written_one_that_differ_open_the_gate():
    # an unwritten num_items is 100: next to a written 3 the tests differ
    assert _cfg(
        [_agent("a")], [TConf(name="t1"), TConf(name="t2", num_items=3)]
    ).per_test_items
    assert not _cfg(
        [_agent("a")], [TConf(name="t1"), TConf(name="t2", num_items=100)]
    ).per_test_items


# ---- every way a test reaches the default sequence ---------------------------


def test_each_test_sets_its_own_count_and_the_sequence_reads_it(tmp_path):
    out = _gen(
        tmp_path,
        _cfg(
            [_agent("a")],
            [
                TConf(name="long", num_items=500),
                TConf(name="short", num_items=3),
                TConf(name="dflt"),
            ],
        ),
    )
    seq = _read(out, "a_seq.svh")
    # the first test's count is the fallback, the config DB's wins
    assert "int unsigned count = 500;" in seq
    assert _GET in seq
    assert "repeat(count) do_item(tr);" in seq
    assert seq.index(_GET) < seq.index("repeat(count)")
    assert _sets(_read(out, "long.svh")) == ["500"]
    assert _sets(_read(out, "short.svh")) == ["3"]
    assert _sets(_read(out, "dflt.svh")) == ["100"]
    # set in build_phase, before anything runs
    short = _read(out, "short.svh")
    assert short.index("::set(this") < short.index("task run_phase")


def test_the_automatic_virtual_sequence_reaches_the_same_sequences(tmp_path):
    # two agents: the test runs the automatic virtual sequence, which starts each
    # agent's default sequence — both read the test's count
    out = _gen(
        tmp_path,
        _cfg(
            [_agent("a"), _agent("b")],
            [TConf(name="t1", num_items=5), TConf(name="t2", num_items=9)],
        ),
    )
    assert "d_vseq" in _read(out, "t2.svh")
    for s in ("a_seq.svh", "b_seq.svh"):
        assert _GET in _read(out, s)
    assert _sets(_read(out, "t2.svh")) == ["9"]


def test_a_declared_virtual_sequence_and_a_test_without_one(tmp_path):
    cfg = _cfg(
        [_agent("a"), _agent("b")],
        [TConf(name="plain", num_items=500), TConf(name="v", num_items=7, vseq="both")],
        virtual_sequences=[
            VseqConfig(
                name="both",
                mode="parallel",
                body=[
                    VseqStep(agent="a", sequence="a_seq"),
                    VseqStep(agent="b", sequence="b_seq"),
                ],
            )
        ],
    )
    out = _gen(tmp_path, cfg)
    assert _sets(_read(out, "v.svh")) == ["7"]
    assert _sets(_read(out, "plain.svh")) == ["500"]
    assert _GET in _read(out, "a_seq.svh") and _GET in _read(out, "b_seq.svh")


def test_per_instance_sequences_read_it_too(tmp_path):
    ag = AgentConfig(
        name="io",
        interface="io_if",
        sequence_item="io_item",
        parameters=[ParamConfig(name="W", default=8)],
        instances=[
            InstanceConfig(name="io8", values={"W": 8}),
            InstanceConfig(name="io16", values={"W": 16}),
        ],
        ports={
            "inputs": [PortConfig(name="din", width_param="W")],
            "outputs": [PortConfig(name="dout", width_param="W", randomize=False)],
        },
    )
    out = _gen(
        tmp_path,
        _cfg([ag], [TConf(name="t1", num_items=4), TConf(name="t2", num_items=6)]),
    )
    assert "io8_seq.start" in _read(out, "t2.svh")
    assert _sets(_read(out, "t2.svh")) == ["6"]
    assert _GET in _read(out, "io_seq.svh")


def test_a_library_sequence_keeps_its_own_count(tmp_path):
    # a test that selects a library sequence still sets num_items (a harmless
    # key nothing of that sequence reads); its own `count` is the S2 override
    from quick_uvm.models import SequenceConfig, TestSeqSel

    ag = _agent("a", sequences=[SequenceConfig(name="burst", kind="random", count=11)])
    out = _gen(
        tmp_path,
        _cfg(
            [ag],
            [
                TConf(name="t1", num_items=2),
                TConf(
                    name="t2",
                    num_items=3,
                    sequence=TestSeqSel(agent="a", name="burst", count=12),
                ),
            ],
        ),
    )
    t2 = _read(out, "t2.svh")
    assert "seq.count = 12;" in t2
    # it starts no default sequence: nothing to set, and its count opens no gate
    assert _sets(t2) == []
    assert _sets(_read(out, "t1.svh")) == []


def test_tests_that_select_a_library_sequence_do_not_open_the_gate(tmp_path):
    # the shape of most sequence-library benches: one test runs the default
    # sequence, the others select library sequences (their unwritten num_items is
    # 100, and nothing reads it) — the output is what it was
    from quick_uvm.models import SequenceConfig, TestSeqSel

    ag = _agent("a", sequences=[SequenceConfig(name="burst", kind="random", count=11)])
    cfg = _cfg(
        [ag],
        [
            TConf(name="rnd", num_items=500),
            TConf(name="b", sequence=TestSeqSel(agent="a", name="burst")),
        ],
    )
    assert not cfg.per_test_items
    out = _gen(tmp_path, cfg)
    assert "repeat(500) do_item(tr);" in _read(out, "a_seq.svh")
    assert "num_items" not in _read(out, "rnd.svh") + _read(out, "b.svh")


def test_a_responder_only_bench_bounds_its_tests_as_before(tmp_path):
    # no TB stimulus: each test already waits its own count; nothing to set
    resp = AgentConfig(
        name="mem",
        interface="mem_if",
        sequence_item="mem_item",
        mode="responder",
        request_valid="req",
        ports={
            "inputs": [PortConfig(name="gnt", width=1)],
            "outputs": [PortConfig(name="req", width=1)],
        },
    )
    cfg = ProjectConfig.model_validate(
        {
            "project": {"name": "t"},
            "dut": {"name": "d", "clock": "clk", "reset": "rst_n"},
            "reset": {"external": True},
            "agents": [resp.model_dump(exclude_unset=True)],
            "tests": [{"name": "t1", "num_items": 4}, {"name": "t2", "num_items": 6}],
        }
    )
    assert cfg.responder_only
    out = _gen(tmp_path, cfg)
    t2 = _read(out, "t2.svh")
    assert 'num_items", ' not in t2
    assert "repeat (6) @(posedge" in t2
    # nothing starts the default sequence there: it is what it was
    assert "repeat(4) do_item(tr);" in _read(out, "mem_seq.svh")


def test_a_bench_that_consumes_a_vip_always_sets_it(tmp_path):
    # the VIP's sequence reads the config DB; with one test and one count the
    # consumer set nothing, and the VIP's own fallback (100) was sent, not 10
    import shutil

    examples = Path(__file__).resolve().parents[1] / "examples"
    for n in ("f2_iovip", "f2_con"):
        shutil.copytree(
            examples / n, tmp_path / n, ignore=shutil.ignore_patterns("sim")
        )
    vip = ProjectConfig.from_yaml(tmp_path / "f2_iovip" / "f2_iovip.yaml")
    Generator(vip).generate_all(tmp_path / "f2_iovip" / "gen", backup=False)
    cfg = ProjectConfig.from_yaml(tmp_path / "f2_con" / "f2_con.yaml")
    assert {t.num_items for t in cfg.tests} == {10}  # one count in all the tests
    assert cfg.per_test_items
    out = tmp_path / "f2_con" / "gen"
    Generator(cfg).generate_all(out, backup=False)
    assert _sets(_read(out, "rand_test.svh")) == ["10"]
    assert _GET in _read(tmp_path / "f2_iovip" / "gen", "io_seq.svh")


def test_a_first_test_that_selects_a_library_sequence_is_not_the_count(tmp_path):
    # the literal (and the fallback) is the first test that may START the default
    # sequence: with a library test first, `t1`'s 5 was rendered as 100
    from quick_uvm.models import SequenceConfig, TestSeqSel

    ag = _agent("a", sequences=[SequenceConfig(name="burst", kind="random")])
    cfg = _cfg(
        [ag],
        [
            TConf(name="lib_t", sequence=TestSeqSel(agent="a", name="burst")),
            TConf(name="t1", num_items=5),
        ],
    )
    assert not cfg.per_test_items
    out = _gen(tmp_path, cfg)
    assert "repeat(5) do_item(tr);" in _read(out, "a_seq.svh")


def test_a_count_parameter_next_to_a_vip_is_refused_once_the_reference_is_known(
    tmp_path,
):
    # the references are marked after validation: the gate a VIP opens was not
    # seen by the validator, and the bench generated a class that does not compile
    import shutil

    import pytest

    examples = Path(__file__).resolve().parents[1] / "examples"
    shutil.copytree(
        examples / "f2_iovip",
        tmp_path / "f2_iovip",
        ignore=shutil.ignore_patterns("sim"),
    )
    (tmp_path / "c").mkdir()
    cfg_file = tmp_path / "c" / "c.yaml"
    cfg_file.write_text(
        "project: {name: c}\n"
        "layout: packaged\n"
        "dut: {name: c, clock: clk, reset: '', combinational: true}\n"
        "auto_virtual_sequences: false\n"
        "agents:\n"
        "  - name: a\n"
        "    interface: a_if\n"
        "    sequence_item: a_item\n"
        "    parameters: [{name: count, default: 8}]\n"
        "    ports: {inputs: [{name: x, width: 4}]}\n"
        "  - {name: io, from_vip: ../f2_iovip/gen/f2_iovip.qvip}\n"
        "tests: [{name: t1, num_items: 5}]\n"
    )
    with pytest.raises(ValueError, match="parameter named 'count'"):
        ProjectConfig.from_yaml(cfg_file)


def test_a_vip_sequence_always_reads_it(tmp_path):
    # the tests that start a VIP's sequence are the consumer's (a VIP has none)
    cfg = ProjectConfig(
        project=ProjectMeta(name="v"),
        kind="vip",
        layout="packaged",
        agents=[_agent("a")],
    )
    assert cfg.per_test_items
    out = _gen(tmp_path, cfg)
    seq = next(out.rglob("a_seq.svh")).read_text()
    assert _GET in seq and "int unsigned count = 100;" in seq


def test_add_test_that_opens_the_gate_regenerates_what_reads_it(tmp_path):
    # a one-test bench gets a second count: the default sequence must start
    # reading the config DB and the first test setting it, in the same command
    # (only the new test was written: it set a count nothing read)
    cfg_file = tmp_path / "b.yaml"
    cfg_file.write_text(
        "project: {name: b}\n"
        "dut: {name: b, clock: clk, reset: '', combinational: true}\n"
        "agents:\n"
        "  - {name: a, interface: a_if, sequence_item: a_item,\n"
        "     ports: {inputs: [{name: x, width: 4}]}}\n"
        "tests: [{name: t1, num_items: 100}]\n"
    )
    out = tmp_path / "tb"
    r = CliRunner().invoke(cli, ["generate", "-c", str(cfg_file), "-o", str(out)])
    assert r.exit_code == 0, r.output
    assert "repeat(100) do_item(tr);" in _read(out, "a_seq.svh")
    r = CliRunner().invoke(
        cli,
        [
            "add-test",
            "-c",
            str(cfg_file),
            "-n",
            "short",
            "--num-items",
            "5",
            "-o",
            str(out),
        ],
    )
    assert r.exit_code == 0, r.output
    assert _GET in _read(out, "a_seq.svh")
    assert _sets(_read(out, "short.svh")) == ["5"]
    assert _sets(_read(out, "t1.svh")) == ["100"]
    # and the bench is what a fresh generation of the new configuration gives
    fresh = tmp_path / "fresh"
    r = CliRunner().invoke(cli, ["generate", "-c", str(cfg_file), "-o", str(fresh)])
    assert r.exit_code == 0, r.output
    for n in ("a_seq.svh", "t1.svh", "short.svh"):
        assert _read(out, n) == _read(fresh, n), n


def test_a_parameter_named_count_is_refused_where_it_meets_the_member():
    import pytest
    from pydantic import ValidationError

    from quick_uvm.models import SequenceConfig

    def ag(**kw):
        return _agent("a", parameters=[ParamConfig(name="count", default=8)], **kw)

    # the default sequence has the member only behind the gate
    _cfg([ag()], [TConf(name="t1")])
    with pytest.raises(ValidationError, match="parameter named 'count'"):
        _cfg([ag()], [TConf(name="t1", num_items=2), TConf(name="t2", num_items=3)])
    # a library sequence has it always
    with pytest.raises(ValidationError, match="parameter named 'count'"):
        ag(sequences=[SequenceConfig(name="burst", kind="random")])


# ---- a composition: said, not changed ----------------------------------------

_LEAF = """project: {{name: {n}}}
dut: {{name: {n}, clock: clk, reset: '', combinational: true}}
agents:
  - name: {a}
    interface: {a}_if
    sequence_item: {a}_item
{passive}    ports:
      inputs:  [{{name: din,  width: 8}}]
      outputs: [{{name: dout, width: 8, randomize: false}}]
tests: [{{name: {n}_t}}]
"""


def _composition(tmp_path, tests):
    (tmp_path / "producer.yaml").write_text(
        _LEAF.format(n="producer", a="pa", passive="")
    )
    (tmp_path / "consumer.yaml").write_text(
        _LEAF.format(n="consumer", a="ca", passive="    active: false\n")
    )
    top = tmp_path / "top.yaml"
    top.write_text(
        "project: {name: soc}\n"
        "layout: packaged\n"
        "dut: {name: soc, clock: clk, reset: '', combinational: true}\n"
        f"tests: {tests}\n"
        "subenvs:\n"
        "  - {name: p1, config: producer.yaml}\n"
        "  - {name: c1, config: consumer.yaml}\n"
        "connections:\n"
        "  - {from: p1.dout, to: c1.din}\n"
    )
    return top


def test_a_composition_is_unchanged_and_names_the_tests_whose_count_is_ignored(
    tmp_path,
):
    top = _composition(
        tmp_path,
        "[{name: a_t, num_items: 5}, {name: b_t, num_items: 9}, {name: c_t, num_items: 5}]",
    )
    cfg = ProjectConfig.from_yaml(top)
    assert not cfg.per_test_items
    assert cfg.ignored_num_items == ["b_t"]
    out = tmp_path / "gen"
    r = CliRunner().invoke(cli, ["generate", "-c", str(top), "-o", str(out)])
    assert r.exit_code == 0, r.output
    assert "test 'b_t': num_items is not what it sends on a composition" in r.output
    # no boundary agent: none is mentioned
    assert "boundary" not in r.output
    assert "'a_t'" not in r.output and "'c_t'" not in r.output
    assert not any('num_items", ' in p.read_text() for p in out.rglob("*.svh"))


def test_a_composition_with_one_count_says_nothing(tmp_path):
    top = _composition(
        tmp_path, "[{name: a_t, num_items: 5}, {name: b_t, num_items: 5}]"
    )
    assert ProjectConfig.from_yaml(top).ignored_num_items == []
    r = CliRunner().invoke(
        cli, ["generate", "-c", str(top), "-o", str(tmp_path / "gen")]
    )
    assert r.exit_code == 0, r.output
    assert "num_items is not what it sends" not in r.output
