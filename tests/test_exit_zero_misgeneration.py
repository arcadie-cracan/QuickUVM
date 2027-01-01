"""Six configurations that exited 0 on a bench that did not compile.

Each was found from QuickUVM Architect's side (its "Candy Lovers" tutorials),
compiled there with Xcelium 25.09 and reported; none needs a simulator to see —
the defect is in the generated text, which is what these tests read.

* #133 — the refusal of a virtual-sequence step named the agent's default
  sequence `<agent>_sequence`; it is `<agent>_seq`.
* #131 — a constraint was rendered `<entry>;` whatever the entry was: `;;` for
  one that ends with `;`, an empty statement after a block's `}`, and a `;`
  lost in a trailing `//` comment.
* #137 — the bench's only scoreboard, single-stream, was typed with the FIRST
  agent's item whatever its `source`, while the env connected the source agent.
* #129, #138 — two definitions of one name are one file: the second was
  written over the first.
* #130 — two `enum`s whose value names meet in one package.

The last three are refusals. They are rules about the bench that is generated,
so they run where `from_yaml` loads the outermost configuration — every test
here goes through a file.
"""

import copy
import re

import pytest
import yaml
from click.testing import CliRunner

from quick_uvm.cli import main as cli
from quick_uvm.generator import GenerationError, Generator, constraint_statement
from quick_uvm.models import ProjectConfig

_BASE = {
    "project": {"name": "one"},
    "dut": {"name": "one", "clock": "clk", "reset": "rst_n"},
    "reset": {"external": True},
    "clock": {"period": 10, "unit": "ns"},
    "tests": [{"name": "t", "num_items": 5}],
}


def _agent(name, inputs=None, outputs=None, inouts=None, **kw):
    ports = {
        "inputs": inputs if inputs is not None else [{"name": f"{name}x", "width": 4}],
        "outputs": (
            outputs if outputs is not None else [{"name": f"{name}y", "width": 4}]
        ),
    }
    if inouts:
        ports["inouts"] = inouts
    return {
        "name": name,
        "interface": f"{name}_if",
        "sequence_item": f"{name}_item",
        "ports": ports,
        **kw,
    }


def _load(tmp_path, agents=None, name="one.yaml", **over):
    conf = copy.deepcopy(_BASE)
    conf["agents"] = agents if agents is not None else [_agent("a")]
    for key, value in over.items():
        if value is None:  # a key of `_BASE` this bench does not have
            conf.pop(key, None)
        else:
            conf[key] = value
    path = tmp_path / name
    path.write_text(yaml.safe_dump(conf, sort_keys=False), encoding="utf-8")
    return ProjectConfig.from_yaml(path)


def _gen(tmp_path, **kw):
    out = tmp_path / "tb"
    Generator(_load(tmp_path, **kw)).generate_all(out)
    return out


def _refused(tmp_path, pattern, **kw):
    with pytest.raises(ValueError, match=pattern):
        _load(tmp_path, **kw)


# ---- #133: the default sequence's name in the refusal ------------------------


def test_vseq_step_refusal_names_the_default_sequence(tmp_path):
    vs = [{"name": "v", "body": [{"agent": "a", "sequence": "a_sequence"}]}]
    with pytest.raises(ValueError) as exc:
        _load(tmp_path, agents=[_agent("a"), _agent("b")], virtual_sequences=vs)
    msg = str(exc.value)
    assert "nor its default 'a_seq'" in msg
    # the name the message gives is one the generator accepts
    vs[0]["body"][0]["sequence"] = "a_seq"
    _load(tmp_path, agents=[_agent("a"), _agent("b")], virtual_sequences=vs)


# ---- #131: a constraint as a statement ---------------------------------------

_CONSTRAINTS = [
    # the plain entry: exactly what `{{ c }};` wrote
    ("ax != 0", "ax != 0;"),
    ("ax != 0  ", "ax != 0  ;"),
    ("soft ax == 1", "soft ax == 1;"),
    ("solve ax before bx", "solve ax before bx;"),
    # ended by the user: no second `;`
    ("ax != 0;", "ax != 0;"),
    ("ax != 0 ;  ", "ax != 0 ;"),
    ("ax inside {1, 2};", "ax inside {1, 2};"),
    # a `}` that closes an EXPRESSION still needs its `;`
    ("ax inside {[1:3]}", "ax inside {[1:3]};"),
    ("ax dist {0 := 1, [1:3] :/ 2}", "ax dist {0 := 1, [1:3] :/ 2};"),
    ("unique {ax, bx}", "unique {ax, bx};"),
    ("y == {ax, bx}", "y == {ax, bx};"),
    ("{ax, bx} == 8'h12", "{ax, bx} == 8'h12;"),
    ("(ax == 1) -> bx inside {2, 3}", "(ax == 1) -> bx inside {2, 3};"),
    # a `}` that closes a constraint SET ends the statement by itself
    ("if (ax > 2) { ax != 5; }", "if (ax > 2) { ax != 5; }"),
    (
        "if (ax > 2) { ax != 5; } else { ax != 1; }",
        "if (ax > 2) { ax != 5; } else { ax != 1; }",
    ),
    ("foreach (q[i]) { q[i] < 4; }", "foreach (q[i]) { q[i] < 4; }"),
    ("(ax == 1) -> { bx == 2; cx == 3; }", "(ax == 1) -> { bx == 2; cx == 3; }"),
    ("if (ax > 2) /* c */ { ax != 5; }", "if (ax > 2) /* c */ { ax != 5; }"),
    # …and a statement after one does not
    ("if (ax > 2) ax != 5", "if (ax > 2) ax != 5;"),
    ("if (ax > 2) { ax != 5; } else ax != 1", "if (ax > 2) { ax != 5; } else ax != 1;"),
    ("(ax == 1) -> (bx == 2)", "(ax == 1) -> (bx == 2);"),
    # a `{…}` that is the WHOLE body of `->` / `if` / `else` is a set, as the
    # grammar reads it: a bare concatenation there has to be parenthesized
    ("ax -> {bx, cx}", "ax -> {bx, cx}"),
    ("ax -> ({bx, cx})", "ax -> ({bx, cx});"),
    # comments: the `;` goes after the CODE, where a `//` cannot take it
    ("ax != 0 // why", "ax != 0; // why"),
    ("ax != 0; // was: ax != 3;", "ax != 0; // was: ax != 3;"),
    ("ax inside {1, 2} // tail", "ax inside {1, 2}; // tail"),
    ("if (ax > 2) { ax != 5; } // tail", "if (ax > 2) { ax != 5; } // tail"),
    ("ax != 0\n// ax != 3;\n", "ax != 0;\n// ax != 3;"),
    ("// first\nax != 0", "// first\nax != 0;"),
    ("ax != 0 /* why */", "ax != 0 /* why */;"),
    ("ax != 0; /* why */", "ax != 0; /* why */"),
    # `<->` is an operator like any other: what follows it is a concatenation
    ("ax <-> {bx, cx}", "ax <-> {bx, cx};"),
    ("(m == 2) <->\n  {v, r}", "(m == 2) <->\n  {v, r};"),
    ("(ax == 1) <-> (bx == 2)", "(ax == 1) <-> (bx == 2);"),
    # what stands before a `{` is read as code too: a `)` or a `//` in a string
    ('if (s != "//") { x == 1; }', 'if (s != "//") { x == 1; }'),
    ('s != ")//" && x inside {1, 2}', 's != ")//" && x inside {1, 2};'),
    ('s != ")" && x inside {1, 2}', 's != ")" && x inside {1, 2};'),
    ("if (a) /* else */ x inside {1, 2}", "if (a) /* else */ x inside {1, 2};"),
    ("x inside {1, 2} // if (a) {", "x inside {1, 2}; // if (a) {"),
    # an escaped identifier runs to the next white space, whatever is in it
    ("\\a// == 1", "\\a// == 1;"),
    ("\\a{ == {b, c}", "\\a{ == {b, c};"),
    # a string literal is not code
    ('name != "a;b"', 'name != "a;b";'),
    ('name != "x}"', 'name != "x}";'),
    ('name != "a // b"', 'name != "a // b";'),
    # nothing to end
    ("", ""),
    ("// nothing", "// nothing"),
]


@pytest.mark.parametrize("entry, statement", _CONSTRAINTS)
def test_constraint_statement(entry, statement):
    assert constraint_statement(entry) == statement


def _constraint_block(out, name):
    text = (out / "a_item.svh").read_text(encoding="utf-8")
    m = re.search(rf"constraint {name} \{{\n(.*?)\n  \}}\n", text, re.S)
    assert m, text
    return m.group(1)


@pytest.mark.parametrize(
    "entry, line",
    [
        ("ax != 0", "    ax != 0;"),
        ("ax != 0;", "    ax != 0;"),
        ("if (ax == 1) { ax != 0; }", "    if (ax == 1) { ax != 0; }"),
        ("ax != 0 // why", "    ax != 0; // why"),
    ],
)
def test_constraints_list_is_rendered_as_statements(tmp_path, entry, line):
    out = _gen(tmp_path, agents=[_agent("a", constraints=[entry])])
    assert _constraint_block(out, "trans_c") == line


@pytest.mark.parametrize("entry", ["ax != 0", "ax != 0;"])
def test_port_constraint_is_rendered_as_a_statement(tmp_path, entry):
    ports = [{"name": "ax", "width": 4, "constraint": entry}]
    out = _gen(tmp_path, agents=[_agent("a", inputs=ports)])
    assert _constraint_block(out, "qcfg_c") == "    ax != 0;"


# ---- #137: the sole single-stream scoreboard follows its `source` -------------

_SB_FILES = (
    "one_predictor.svh",
    "one_comparator.svh",
    "one_scoreboard.svh",
    "one_reference_model.svh",
)


def _items(out, names=_SB_FILES):
    """The agents' items the scoreboard's files are typed with."""
    found = set()
    for n in names:
        found |= set(re.findall(r"\b([ab]_item)\b", (out / n).read_text("utf-8")))
    return found


@pytest.mark.parametrize(
    "sb",
    [
        {"name": "sbd", "source": "b"},
        {"source": "b"},
        {"name": "sbd", "source": "b", "match": "in_order"},
    ],
)
def test_sole_scoreboard_is_typed_with_its_source(tmp_path, sb):
    out = _gen(
        tmp_path,
        agents=[_agent("a"), _agent("b")],
        analysis={"scoreboards": [sb]},
    )
    assert _items(out) == {"b_item"}
    env = (out / "one_env.svh").read_text("utf-8")
    assert "b_agnt.ap.connect(sbd.axp);" in env


def test_sole_scoreboard_on_the_first_agent_is_unchanged(tmp_path):
    # …and so is the implicit scoreboard, which is wired to the first agent
    (tmp_path / "x").mkdir()
    first = _gen(
        tmp_path / "x",
        agents=[_agent("a"), _agent("b")],
        analysis={"scoreboards": [{"name": "sbd", "source": "a"}]},
    )
    assert _items(first) == {"a_item"}
    (tmp_path / "y").mkdir()
    implicit = _gen(tmp_path / "y", agents=[_agent("a")])
    assert _items(implicit) == {"a_item"}


def test_windowed_sole_scoreboard_reads_its_source_agents_ports(tmp_path):
    b = _agent("b", outputs=[{"name": "by", "width": 4}, {"name": "bv", "width": 1}])
    sb = {"name": "sbd", "source": "b", "window": {"boundary": "bv", "length": 4}}
    out = _gen(tmp_path, agents=[_agent("a"), b], analysis={"scoreboards": [sb]})
    model = (out / "one_reference_model.svh").read_text("utf-8")
    assert _items(out, ["one_reference_model.svh"]) == {"b_item"}
    assert re.search(r"\bbv\b", model) and not re.search(r"\bay\b", model)


def test_a_reused_blocks_scoreboard_is_typed_with_its_renamed_source(tmp_path):
    # a block composed twice has its agents renamed (`u0_b`), and `source` with them
    (tmp_path / "p.yaml").write_text(
        """project: {name: p}
dut: {name: p, clock: clk, reset: '', combinational: true}
agents:
  - name: a
    interface: a_if
    sequence_item: a_item
    ports: {inputs: [{name: ax, width: 4}], outputs: [{name: ay, width: 4}]}
  - name: b
    interface: b_if
    sequence_item: b_item
    ports: {inputs: [{name: bx, width: 4}], outputs: [{name: by, width: 4}]}
analysis: {scoreboards: [{name: sbd, source: b}]}
tests: [{name: p_t}]
""",
        encoding="utf-8",
    )
    (tmp_path / "soc.yaml").write_text(
        """project: {name: soc}
dut: {name: soc, clock: clk, reset: '', combinational: true}
layout: packaged
subenvs:
  - {name: u0, config: p.yaml}
  - {name: u1, config: p.yaml}
tests: [{name: soc_t}]
""",
        encoding="utf-8",
    )
    out = tmp_path / "tb"
    Generator(ProjectConfig.from_yaml(tmp_path / "soc.yaml")).generate_all(out)
    for u in ("u0", "u1"):
        pred = (out / f"{u}_p_predictor.svh").read_text("utf-8")
        assert f"uvm_subscriber #({u}_b_item)" in pred


def test_c_predictor_marshals_the_source_agents_fields(tmp_path):
    sb = {"name": "sbd", "source": "b", "reference_model": {"language": "c"}}
    out = _gen(
        tmp_path, agents=[_agent("a"), _agent("b")], analysis={"scoreboards": [sb]}
    )
    bridge = (out / "one_reference_model.svh").read_text("utf-8")
    c = (out / "one_reference_model.c").read_text("utf-8")
    for text in (bridge, c):
        fields = set(re.findall(r"\b([ab][xy])\b", text))
        assert fields == {"bx", "by"}
        assert "scoreboard's source agent ('b')" in text
        assert "primary" not in text
    assert "function b_item one_predictor::predict(b_item t);" in bridge


def test_c_predictor_on_the_first_agent_keeps_its_wording(tmp_path):
    sb = {"name": "sbd", "source": "a", "reference_model": {"language": "c"}}
    out = _gen(
        tmp_path, agents=[_agent("a"), _agent("b")], analysis={"scoreboards": [sb]}
    )
    assert "only the primary agent ('a') is marshaled" in (
        out / "one_reference_model.c"
    ).read_text("utf-8")


def test_c_bridge_width_is_checked_on_the_source_agent(tmp_path):
    wide = [{"name": "w", "width": 65}]
    sb = {"name": "sbd", "source": "b", "reference_model": {"language": "c"}}
    # 65 bits on the FIRST agent, which the bridge does not marshal: accepted
    _load(
        tmp_path,
        agents=[_agent("a", inputs=wide), _agent("b")],
        analysis={"scoreboards": [sb]},
    )
    # …and on the source agent: refused (it was the other way round)
    _refused(
        tmp_path,
        "field 'w' is 65 bits",
        agents=[_agent("a"), _agent("b", inputs=wide)],
        analysis={"scoreboards": [sb]},
    )


# ---- #129, #138: one file per definition -------------------------------------


def _seqs(*names):
    return [{"name": n} for n in names]


@pytest.mark.parametrize(
    "file, over",
    [
        # #129 — a library sequence named like another generated class
        (
            "burst.svh",
            {
                "agents": [
                    _agent("a", sequences=_seqs("burst")),
                    _agent("b", sequences=_seqs("burst")),
                ]
            },
        ),
        (
            "smoke.svh",
            {
                "agents": [_agent("a", sequences=_seqs("smoke"))],
                "tests": [{"name": "smoke"}],
            },
        ),
        (
            "b_seq.svh",
            {"agents": [_agent("a", sequences=_seqs("b_seq")), _agent("b")]},
        ),
        (
            "b_driver.svh",
            {"agents": [_agent("a", sequences=_seqs("b_driver")), _agent("b")]},
        ),
        (
            "v.svh",
            {
                "agents": [_agent("a", sequences=_seqs("v", "w")), _agent("b")],
                "virtual_sequences": [
                    {"name": "v", "body": [{"agent": "a", "sequence": "w"}]}
                ],
            },
        ),
        ("one_env.svh", {"agents": [_agent("a", sequences=_seqs("one_env"))]}),
        # #138 — two agents that name one interface or one item
        ("a_item.svh", {"agents": [_agent("a"), _agent("b", sequence_item="a_item")]}),
        ("a_if.sv", {"agents": [_agent("a"), _agent("b", interface="a_if")]}),
        (
            "b_driver.svh",
            {"agents": [_agent("a", sequence_item="b_driver"), _agent("b")]},
        ),
    ],
)
def test_one_file_for_two_definitions_is_refused(tmp_path, file, over):
    _refused(tmp_path, rf"Two generated files are named '{re.escape(file)}'", **over)


def test_the_refusal_says_whose_the_two_files_are(tmp_path):
    with pytest.raises(ValueError) as exc:
        _load(
            tmp_path,
            agents=[_agent("a", sequences=_seqs("smoke"))],
            tests=[{"name": "smoke"}],
        )
    assert ": sequence 'smoke' of agent 'a', and test 'smoke'." in str(exc.value)


def test_names_that_differ_by_letter_case_only_are_one_file(tmp_path):
    with pytest.raises(ValueError) as exc:
        _load(
            tmp_path,
            agents=[_agent("a", interface="bus_if"), _agent("b", interface="Bus_if")],
        )
    msg = str(exc.value)
    assert "'bus_if.sv' and 'Bus_if.sv'" in msg
    assert "letter case" in msg


@pytest.mark.parametrize(
    "agents",
    [
        # distinct names
        [_agent("a", sequences=_seqs("burst")), _agent("b", sequences=_seqs("blast"))],
        # one NAME, two files: a class `a_if` (a_if.svh) next to the interface
        # `a_if` (a_if.sv), and the reverse — both compile
        [_agent("a"), _agent("b", sequence_item="a_if")],
        [_agent("a"), _agent("b", interface="a_item")],
    ],
)
def test_two_files_are_not_refused(tmp_path, agents):
    cfg = _load(tmp_path, agents=agents)
    outputs = [s.output for s in Generator(cfg).files_to_generate()]
    assert len(outputs) == len({o.casefold() for o in outputs})


_RM = {
    "package": "regs_pkg",
    "block": "regs_c",
    "map": "default_map",
    "bus_agent": "a",
    "adapter": "a_reg_adapter",
}


def test_a_test_named_like_the_register_models_test_class_is_refused(tmp_path):
    # `class reg_test` lives in `<dut>_reg_test.svh`: no file name gives it away
    _refused(
        tmp_path,
        "'reg_test' .test 'reg_test'. is also the name of a class the register model",
        register_model=_RM,
        tests=[{"name": "reg_test"}],
    )
    _refused(
        tmp_path,
        "'reg_test' .sequence 'reg_test' of agent 'a'. is also the name of a class",
        register_model=_RM,
        agents=[_agent("a", sequences=_seqs("reg_test"))],
    )
    # without a register model `reg_test` is a name like any other
    _load(tmp_path, tests=[{"name": "reg_test"}])
    # …and with a package per agent a SEQUENCE of that name is in another
    # package than the register test (a test is not: the tests share one)
    _load(
        tmp_path,
        layout="packaged",
        register_model=_RM,
        agents=[_agent("a", sequences=_seqs("reg_test"))],
    )
    _refused(
        tmp_path,
        "'reg_test' .test 'reg_test'. is also the name of a class",
        layout="packaged",
        register_model=_RM,
        tests=[{"name": "reg_test"}],
    )


_TOP = """project: {name: soc}
dut: {name: soc, clock: clk, reset: '', combinational: true}
layout: packaged
subenvs:
  - {name: p1, config: producer.yaml}
  - {name: c1, config: consumer.yaml}
tests: [{name: soc_t}]
"""


def _leaf(n, a, extra_ports="", passive=False, agent_extra=""):
    return f"""project: {{name: {n}}}
dut: {{name: {n}, clock: clk, reset: '', combinational: true}}
agents:
  - name: {a}
    interface: {a}_if
    sequence_item: {a}_item
{"    active: false" if passive else ""}
{agent_extra}    ports:
      inputs:
        - {{name: din, width: 8}}
{extra_ports}      outputs:
        - {{name: dout, width: 8, randomize: false}}
tests: [{{name: {n}_t}}]
"""


def _write_soc(tmp_path, producer, top=_TOP):
    (tmp_path / "producer.yaml").write_text(producer, encoding="utf-8")
    (tmp_path / "consumer.yaml").write_text(
        _leaf("consumer", "ca", passive=True), encoding="utf-8"
    )
    (tmp_path / "soc.yaml").write_text(top, encoding="utf-8")
    return tmp_path / "soc.yaml"


def test_a_blocks_file_named_like_the_tops_is_refused(tmp_path):
    # the whole composition is generated into one folder: a block's sequence
    # named like the top's test is the same file
    producer = _leaf("producer", "pa", agent_extra="    sequences: [{name: soc_t}]\n")
    with pytest.raises(ValueError, match="Two generated files are named 'soc_t.svh'"):
        ProjectConfig.from_yaml(_write_soc(tmp_path, producer))
    # the block alone is a bench of its own, where the name is free
    ProjectConfig.from_yaml(tmp_path / "producer.yaml")


_BOUNDARY = """agents:
  - name: a
    interface: a_if
    sequence_item: a_item
    ports: {{inputs: [{{name: x, width: 4}}], outputs: [{{name: y, width: 4}}]}}
  - name: b
    interface: {iface}
    sequence_item: {item}
    ports: {{inputs: [{{name: x, width: 4}}], outputs: [{{name: y, width: 4}}]}}
"""


def test_an_include_file_with_one_content_is_one_definition(tmp_path):
    # two boundary agents of a subsystem top, the same ports, ONE item: each
    # agent's package includes the one file. Written once, nothing replaced.
    top = _write_soc(
        tmp_path,
        _leaf("producer", "pa"),
        top=_TOP + _BOUNDARY.format(iface="b_if", item="a_item"),
    )
    out = tmp_path / "tb"
    Generator(ProjectConfig.from_yaml(top)).generate_all(out)
    assert not [p.name for p in out.iterdir() if ".bak" in p.name]
    for n in ("a", "b"):
        assert '`include "a_item.svh"' in (out / f"{n}_pkg.sv").read_text("utf-8")


def test_a_design_unit_is_never_one_file_for_two(tmp_path):
    # …but ONE interface for the two, the same text or not, is two `a_if_inst`
    # in the top
    top = _write_soc(
        tmp_path,
        _leaf("producer", "pa"),
        top=_TOP + _BOUNDARY.format(iface="a_if", item="b_item"),
    )
    with pytest.raises(ValueError, match="Two generated files are named 'a_if.sv'"):
        ProjectConfig.from_yaml(top)


def test_generate_refuses_before_it_writes(tmp_path):
    # a configuration built in memory never met `from_yaml`
    conf = copy.deepcopy(_BASE)
    conf["agents"] = [
        _agent("a", sequences=_seqs("burst")),
        _agent("b", sequences=_seqs("burst")),
    ]
    out = tmp_path / "tb"
    with pytest.raises(GenerationError, match="Two generated files are named"):
        Generator(ProjectConfig(**conf)).generate_all(out)
    assert not out.exists() or not list(out.iterdir())


def test_one_item_for_one_package_is_the_class_twice(tmp_path):
    # the exception above is for two PACKAGES. Two tests of one name are one
    # file with one content too — included twice by the one package of tests
    _refused(
        tmp_path,
        "Two generated files are named 't.svh': test 't', twice",
        tests=[{"name": "t", "num_items": 5}, {"name": "t", "num_items": 7}],
    )


def test_a_reused_blocks_virtual_sequence_is_one_class_per_use(tmp_path):
    # its name was the one that got no prefix: `v.svh` was written twice (a
    # `.bak.0`), then refused
    block = _leaf("producer", "pa") + (
        "virtual_sequences:\n  - name: v\n    body: [{agent: pa, sequence: pa_seq}]\n"
    )
    (tmp_path / "producer.yaml").write_text(block, encoding="utf-8")
    (tmp_path / "soc.yaml").write_text(
        _TOP.replace("c1, config: consumer.yaml", "p2, config: producer.yaml"),
        encoding="utf-8",
    )
    cfg = ProjectConfig.from_yaml(tmp_path / "soc.yaml")
    out = tmp_path / "tb"
    Generator(cfg).generate_all(out)
    assert not (out / "v.svh").exists()
    reused = [s.name for s in cfg.subenvs if s.config == "producer.yaml"]
    assert len(reused) == 2
    for u in reused:
        text = (out / f"{u}_v.svh").read_text("utf-8")
        assert f"class {u}_v extends {u}_producer_base_vseq;" in text
        assert f"{u}_pa_seq {u}_pa_seq1;" in text
        assert f"p_sequencer.{u}_pa_sqr" in text


_VIP = """project: {name: iovip}
kind: vip
layout: packaged
clock: {period: 10, unit: ns}
agents:
  - name: io
    interface: io_if
    sequence_item: io_item
    ports:
      inputs:  [{name: din,  width: 8}]
      outputs: [{name: dout, width: 8, randomize: false}]
"""


@pytest.mark.parametrize(
    "file, over",
    [
        ("io_if.sv", {"interface": "io_if"}),
        ("io_item.svh", {"sequence_item": "io_item"}),
        ("io_driver.svh", {"sequences": [{"name": "io_driver"}]}),
        ("io_seq.svh", {"sequences": [{"name": "io_seq"}]}),
    ],
)
def test_a_name_of_a_referenced_vip_agents_is_refused(tmp_path, file, over):
    # the VIP's files are not generated here, so no second spec names them —
    # but this folder is first on the include path, and tb_top had two
    # `io_if_inst`
    vip = tmp_path / "vip"
    vip.mkdir()
    (vip / "iovip.yaml").write_text(_VIP, encoding="utf-8")
    Generator(ProjectConfig.from_yaml(vip / "iovip.yaml")).generate_all(vip / "gen")
    io = {"name": "io", "from_vip": "vip/gen/iovip.qvip"}
    # the VIP's interface takes no reset, so neither does the bench
    conf = dict(
        layout="packaged", dut={"name": "one", "clock": "clk", "reset": ""}, reset=None
    )
    _load(tmp_path, agents=[io, _agent("b")], **conf)  # the control
    with pytest.raises(ValueError) as exc:
        _load(tmp_path, agents=[io, _agent("b", **over)], **conf)
    msg = str(exc.value)
    assert f"'{file}' (" in msg
    assert "is also a file of agent 'io'" in msg


def test_listing_the_files_is_not_what_load_reports(tmp_path, monkeypatch):
    # the rule asks the generator for its file names at load. What goes wrong
    # while they are listed — a refusal `generate` has always made, a file it
    # reads, a defect — stays `generate`'s to report: it must not become the
    # answer of every command that loads the configuration
    def broken(self, subenv=False):
        raise KeyError("g")

    monkeypatch.setattr(Generator, "files_to_generate", broken)
    cfg = _load(tmp_path)
    with pytest.raises(KeyError):
        Generator(cfg).generate_all(tmp_path / "tb")


def test_add_test_leaves_the_configuration_when_the_name_is_taken(tmp_path):
    # `add-test -n a_driver` wrote the test over the agent's driver (exit 0);
    # refused now — and the YAML it had already written is put back
    _load(tmp_path)
    path = tmp_path / "one.yaml"
    before = path.read_bytes()
    out = str(tmp_path / "tb")
    r = CliRunner().invoke(
        cli, ["add-test", "-c", str(path), "-n", "a_driver", "-o", out]
    )
    assert r.exit_code != 0
    assert "was not added" in r.output and "a_driver.svh" in r.output
    assert path.read_bytes() == before
    r = CliRunner().invoke(cli, ["add-test", "-c", str(path), "-n", "t2", "-o", out])
    assert r.exit_code == 0, r.output
    assert (tmp_path / "tb" / "t2.svh").exists()


# ---- #130: enum value names that meet in one package --------------------------

_E = {"IDLE": 0, "GO": 1}


def _enum_in(name, **kw):
    return _agent(name, inputs=[{"name": f"{name}x", "width": 4, "enum": _E}], **kw)


def test_two_agents_enums_share_the_flat_package(tmp_path):
    with pytest.raises(ValueError) as exc:
        _load(tmp_path, agents=[_enum_in("a"), _enum_in("b")])
    msg = str(exc.value)
    assert "enum value name 'IDLE' is declared twice in one package" in msg
    assert "agent 'a', port 'ax' (`ax_e`)" in msg
    assert "agent 'b', port 'bx' (`bx_e`)" in msg
    assert "layout: packaged" in msg


def test_two_agents_enums_have_a_package_each_when_packaged(tmp_path):
    out = _gen(tmp_path, agents=[_enum_in("a"), _enum_in("b")], layout="packaged")
    for n in ("a", "b"):
        assert "IDLE = 4'd0" in (out / f"{n}_item.svh").read_text("utf-8")


@pytest.mark.parametrize("layout", ["flat", "packaged"])
def test_one_agents_enums_meet_in_either_layout(tmp_path, layout):
    # an OUTPUT's enum is a typedef too, in the same file
    a = _agent(
        "a",
        inputs=[{"name": "ax", "width": 4, "enum": _E}],
        outputs=[{"name": "ay", "width": 4, "enum": _E}],
    )
    with pytest.raises(ValueError) as exc:
        _load(tmp_path, agents=[a], layout=layout)
    msg = str(exc.value)
    assert "enum value name 'IDLE' is declared twice" in msg
    # another layout does not help one agent, so it is not suggested
    assert "layout: packaged" not in msg


def test_an_inouts_enum_is_refused_for_what_it_is(tmp_path):
    """It gave no typedef, so its value names clashed with nothing; the key itself
    did nothing, and is refused for that — not as a name declared twice."""
    b = _agent("b", inouts=[{"name": "bz", "width": 4, "enum": _E}])
    with pytest.raises(ValueError, match="inout port 'bz' sets `enum`") as exc:
        _load(tmp_path, agents=[_enum_in("a"), b])
    assert "declared twice" not in str(exc.value)


def test_distinct_enum_value_names_are_accepted(tmp_path):
    b = _agent("b", inputs=[{"name": "bx", "width": 4, "enum": {"STOP": 0, "RUN": 1}}])
    _load(tmp_path, agents=[_enum_in("a"), b])


def test_a_struct_members_enum_is_in_the_same_package(tmp_path):
    hdr = {
        "name": "bx",
        "struct": [
            {"name": "kind", "width": 2, "enum": {"IDLE": 0, "DATA": 1}},
            {"name": "len", "width": 2},
        ],
    }
    with pytest.raises(ValueError) as exc:
        _load(tmp_path, agents=[_enum_in("a"), _agent("b", inputs=[hdr])])
    assert "port 'bx' (`bx_kind_e`)" in str(exc.value)


def test_a_flat_block_is_judged_as_it_is_generated(tmp_path):
    # Two agents of a FLAT block share enum value names. Alone, the block is a
    # flat bench and does not compile; composed by a subsystem it is generated
    # with a package per agent, and must not be refused.
    second = """  - name: pb
    interface: pb_if
    sequence_item: pb_item
    ports:
      inputs:
        - {name: op2, width: 2, enum: {IDLE: 0, GO: 1}}
"""
    producer = _leaf(
        "producer",
        "pa",
        extra_ports="        - {name: op, width: 2, enum: {IDLE: 0, GO: 1}}\n",
    ).replace("tests:", second + "tests:")
    top = _write_soc(tmp_path, producer)
    ProjectConfig.from_yaml(top)
    with pytest.raises(ValueError, match="enum value name 'IDLE' is declared twice"):
        ProjectConfig.from_yaml(tmp_path / "producer.yaml")


def _probe(name, **kw):
    return {"name": name, "path": f"u.{name}", "width": 2, "enum": _E, **kw}


def test_two_covered_probes_enums_share_the_monitors_class(tmp_path):
    probes = [_probe("st", coverage=True), _probe("nx", coverage=True)]
    with pytest.raises(ValueError) as exc:
        _load(tmp_path, probes=probes)
    msg = str(exc.value)
    assert "declared twice in one class (the probe monitor)" in msg
    assert "probe 'st' (`st_e`)" in msg and "probe 'nx' (`nx_e`)" in msg
    assert "layout: packaged" not in msg


def test_a_covered_struct_probes_enums_share_the_monitors_class(tmp_path):
    kind = {"name": "kind", "width": 2, "enum": _E}
    st = {"name": "hdr", "path": "u.hdr", "struct": [kind], "coverage": True}
    for other in (_probe("st", coverage=True), {**st, "name": "hdr2"}):
        with pytest.raises(ValueError) as exc:
            _load(tmp_path, probes=[st, other])
        msg = str(exc.value)
        assert "declared twice in one class (the probe monitor)" in msg
        assert "probe 'hdr' (`hdr_kind_e`)" in msg
    _load(tmp_path, probes=[st, _probe("st")])  # not covered: no typedef


def test_a_probes_enum_without_coverage_is_no_typedef(tmp_path):
    out = _gen(tmp_path, probes=[_probe("st", coverage=True), _probe("nx")])
    assert (out / "one_probe_monitor.svh").read_text("utf-8").count("typedef enum") == 1


def test_a_probes_enum_may_repeat_an_agents_names(tmp_path):
    # the monitor's class scope hides the package's names
    _load(tmp_path, agents=[_enum_in("a")], probes=[_probe("st", coverage=True)])


def test_a_composed_blocks_probes_declare_their_values_in_one_class(tmp_path):
    probes = (
        "probes:\n"
        "  - {name: st, path: u.st, width: 2, enum: {IDLE: 0, GO: 1}, coverage: true}\n"
        "  - {name: nx, path: u.nx, width: 2, enum: {IDLE: 0, GO: 1}, coverage: true}\n"
    )
    top = _write_soc(tmp_path, _leaf("producer", "pa") + probes)
    with pytest.raises(ValueError, match="'IDLE' is declared twice") as exc:
        ProjectConfig.from_yaml(top)
    for p in ("st", "nx"):
        assert f"by block 'p1', probe '{p}' (`{p}_e`)" in str(exc.value)
