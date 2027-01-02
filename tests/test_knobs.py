"""`knobs:` - configuration fields declared in the YAML.

A field of an agent, of the environment or of the tests has one address,
`<container>.<knob>`: a test gives it a value under `tests[].knobs`, a run with
`+knob.<address>=<value>`. What is asked here: each generated line in each shape of
bench, each refusal next to a legal neighbour, and that a bench without the key is what
it was.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from quick_uvm.cli import main
from quick_uvm.generator import Generator
from quick_uvm.models import ProjectConfig
from quick_uvm.svcheck import declared_members

_KNOBS = """    knobs:
      - {name: idle_cycles, width: 8, default: 0, description: clocks after a bean}
      - {name: mode, enum: {fast: 0, slow: 1}, default: fast}
      - {name: offset, type: int, default: -2}
"""
_BENCH = """knobs:
  env: [{name: expect_error, width: 1, default: 0}]
  test: [{name: bursts, width: 8, default: 1}, {name: mode, enum: {a: 0, b: 1}, default: a}]
"""
_AGENT = """  - name: {n}
    interface: {n}_if
    sequence_item: {n}_item
{knobs}    ports:
      inputs: [{{name: {n}_i, width: 8}}]
      outputs: [{{name: {n}_o, width: 8}}]
"""


def _agent(n="jb", knobs=_KNOBS):
    return _AGENT.format(n=n, knobs=knobs)


def _text(
    agents=None,
    bench=_BENCH,
    test="",
    rest="",
    name="duo",
    head="layout: flat\n",
):
    """The YAML of a small bench; `test` is the `knobs:` of its test `t1`."""
    knobs = f", knobs: {test}" if test else ""
    return (
        f"project: {{name: {name}}}\n{head}"
        f"dut: {{name: {name}, clock: clk, reset: '', combinational: true}}\n"
        f"agents:\n{_agent() if agents is None else agents}{bench}"
        f"tests: [{{name: t1{knobs}}}]\n{rest}"
    )


def _write(folder: Path, name: str, text: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.yaml"
    path.write_text(text)
    return path


def _load(tmp_path, text) -> ProjectConfig:
    return ProjectConfig.from_yaml(_write(tmp_path, "top", text))


def _gen(tmp_path, text) -> dict[str, str]:
    """{file: content} of the bench."""
    out = tmp_path / "gen"
    Generator(_load(tmp_path, text)).generate_all(out, backup=False)
    return {p.name: p.read_text() for p in out.iterdir()}


def _refused(tmp_path, text) -> str:
    """What the command line prints for a configuration that is refused."""
    path = _write(tmp_path, "top", text)
    run = CliRunner().invoke(
        main, ["generate", "-c", str(path), "-o", str(tmp_path / "gen")]
    )
    assert run.exit_code != 0, run.output
    assert "Traceback" not in run.output
    assert not (tmp_path / "gen").exists()
    return " ".join(run.output.split())


def _settings(test_file: str) -> list[str]:
    """The lines between `super.build_phase(phase);` and the next comment."""
    body = test_file.split("super.build_phase(phase);\n")[1].split("//")[0]
    return [line.strip() for line in body.strip().splitlines()]


# ---- the generated classes --------------------------------------------------


def test_the_fields_of_each_class(tmp_path):
    files = _gen(tmp_path, _text())
    for name, lines in {
        "jb_cfg.svh": [
            "  bit [7:0] idle_cycles = 8'd0;  // clocks after a bean",
            "  typedef enum {fast = 0, slow = 1} mode_e;",
            "  mode_e mode = fast;",
            "  int offset = -2;",
        ],
        "duo_env_cfg.svh": ["  bit expect_error = 1'd0;", "  duo_test_cfg test_cfg;"],
        "duo_test_cfg.svh": [
            "class duo_test_cfg extends uvm_object;",
            "  bit [7:0] bursts = 8'd1;",
            "  typedef enum {a = 0, b = 1} mode_e;",
            "  mode_e mode = a;",
        ],
    }.items():
        above = files[name].split("pragma quickuvm custom config_var_additional")[0]
        assert [ln for ln in lines if ln not in above.splitlines()] == [], name
    assert (
        "    super.new(name);\n"
        '    test_cfg = duo_test_cfg::type_id::create("test_cfg");\n'
    ) in files["duo_env_cfg.svh"]
    package = files["duo_tb_pkg.sv"]
    order = ["jb_cfg", "duo_test_cfg", "duo_env_cfg", "duo_plusargs", "duo_env"]
    at = [package.index(f'`include "{n}.svh"') for n in order]
    assert at == sorted(at)


def test_a_long_description_and_a_long_enumeration_are_wrapped(tmp_path):
    values = ", ".join(f"a_rather_long_name_{i}: {i}" for i in range(9))
    knobs = (
        f"    knobs: [{{name: m, enum: {{{values}}}, default: a_rather_long_name_8, "
        f"description: {'word ' * 40}}}]\n"
    )
    files = _gen(tmp_path, _text(_agent(knobs=knobs), bench=""))
    assert "  // word word" in files["jb_cfg.svh"]
    assert "    a_rather_long_name_8 = 8\n  } m_e;" in files["jb_cfg.svh"]
    for name in "jb_cfg.svh", "duo_plusargs.svh":
        assert max(map(len, files[name].splitlines())) <= 100, name


@pytest.mark.parametrize(
    "knob, line",
    [
        (
            "width: 64, default: 0xFFFFFFFFFFFFFFFF",
            "bit [63:0] k = 64'd" + str(2**64 - 1),
        ),
        ("width: 1, default: yes", "bit k = 1'd1;"),
        ("width: 1, default: off", "bit k = 1'd0;"),
        ("width: 8, default: 0x1F", "bit [7:0] k = 8'd31;"),
        ("width: 8, default: '12'", "bit [7:0] k = 8'd12;"),
        ("width: 8, default: '0x1F'", "bit [7:0] k = 8'd31;"),
        ("type: int, default: '-0x1F'", "int k = -31;"),
        ("width: 8, default: 255", "bit [7:0] k = 8'd255;"),
        ("type: int, default: 2147483647", "int k = 2147483647;"),
        ("type: int, default: -2147483648", "int k = 32'sh80000000;"),
        ("enum: {'on': 1, 'off': 0}, default: 'on'", "k_e k = on;"),
    ],
)
def test_the_types_and_how_yaml_writes_a_value(tmp_path, knob, line):
    text = _text(_agent(knobs=f"    knobs: [{{name: k, {knob}}}]\n"), bench="")
    assert line in _gen(tmp_path, text)["jb_cfg.svh"]


# ---- the values of a test, in every shape -------------------------------------


def test_the_values_in_a_flat_test(tmp_path):
    test = (
        "{jb.idle_cycles: 3, jb.mode: slow, jb.offset: -7, env.expect_error: yes, "
        "test.bursts: 0x14, test.mode: a}"
    )
    files = _gen(tmp_path, _text(test=test))
    assert _settings(files["t1.svh"]) == [
        "env_cfg.jb_cfg.idle_cycles = 8'd3;",
        "env_cfg.jb_cfg.mode = jb_cfg::slow;",
        "env_cfg.jb_cfg.offset = -7;",
        "env_cfg.expect_error = 1'd1;",
        "env_cfg.test_cfg.bursts = 8'd20;",
        # a value equal to the default is allowed, and written
        "env_cfg.test_cfg.mode = duo_test_cfg::a;",
    ]


def test_the_packaged_layout(tmp_path):
    text = _text(test="{jb.mode: slow, test.bursts: 2}", head="layout: packaged\n")
    files = _gen(tmp_path, text)
    assert _settings(files["t1.svh"]) == [
        "env_cfg.jb_cfg.mode = jb_cfg::slow;",
        "env_cfg.test_cfg.bursts = 8'd2;",
    ]
    package = files["duo_env_pkg.sv"]
    order = ["duo_test_cfg", "duo_env_cfg", "duo_plusargs", "duo_env"]
    at = [package.index(f'`include "{n}.svh"') for n in order]
    assert at == sorted(at)
    assert "duo_plusargs" not in files["duo_test_pkg.sv"]


def _composition(tmp_path, test="", blocks=None, head_agents="", bench=None, rest=""):
    """`left` and `right` are the same block `jar` (agent `jb`, fields of its own)."""
    _write(tmp_path, "jar", _text(name="jar", test="{test.bursts: 3}"))
    blocks = (
        blocks or "[{name: left, config: jar.yaml}, {name: right, config: jar.yaml}]"
    )
    knobs = f", knobs: {test}" if test else ""
    return (
        "project: {name: duo}\nlayout: packaged\n"
        "dut: {name: duo, clock: clk, reset: '', combinational: true}\n"
        f"{head_agents}subenvs: {blocks}\n{_BENCH if bench is None else bench}"
        f"tests: [{{name: t1{knobs}}}]\n{rest}"
    )


def test_a_block_used_twice_has_its_own_names_in_the_addresses(tmp_path):
    test = (
        "{left.jb.mode: slow, right.jb.idle_cycles: 9, right.expect_error: 1, "
        "env.expect_error: 1, test.mode: b}"
    )
    files = _gen(tmp_path, _composition(tmp_path, test))
    assert _settings(files["t1.svh"]) == [
        "env_cfg.left_cfg.left_jb_cfg.mode = left_jb_cfg::slow;",
        "env_cfg.right_cfg.right_jb_cfg.idle_cycles = 8'd9;",
        "env_cfg.right_cfg.expect_error = 1'd1;",
        "env_cfg.expect_error = 1'd1;",
        "env_cfg.test_cfg.mode = duo_test_cfg::b;",
    ]
    # the top reads for all: a block has no reader, and no fields of its tests
    assert [n for n in files if n.endswith("_plusargs.svh")] == ["duo_plusargs.svh"]
    assert [n for n in files if n.endswith("_test_cfg.svh")] == ["duo_test_cfg.svh"]
    assert "test_cfg" not in files["left_jar_env_cfg.svh"]
    assert "bit expect_error" in files["left_jar_env_cfg.svh"]
    assert "plusargs" not in files["left_jar_env.svh"]
    assert "left.jb.mode" in files["duo_plusargs.svh"]
    assert "left.test" not in files["duo_plusargs.svh"]


def test_a_nested_block(tmp_path):
    _write(
        tmp_path,
        "lane",
        _composition(tmp_path, blocks="[{name: src, config: jar.yaml}, "
                     "{name: snk, config: jar2.yaml}]").replace("name: duo", "name: lane"),
    )  # fmt: skip
    _write(
        tmp_path,
        "jar2",
        _text(_agent("ka", ""), bench="", name="jar2"),
    )
    top = _composition(
        tmp_path,
        "{left.src.jb.idle_cycles: 2, left.expect_error: 1, left.src.expect_error: 1}",
        "[{name: left, config: lane.yaml}, {name: right, config: lane.yaml}]",
    )
    files = _gen(tmp_path, top)
    assert _settings(files["t1.svh"]) == [
        "env_cfg.left_cfg.src_cfg.left_jb_cfg.idle_cycles = 8'd2;",
        "env_cfg.left_cfg.expect_error = 1'd1;",
        "env_cfg.left_cfg.src_cfg.expect_error = 1'd1;",
    ]
    assert [n for n in files if n.endswith("_plusargs.svh")] == ["duo_plusargs.svh"]
    assert "test_cfg" not in files["left_lane_env_cfg.svh"]
    package = files["duo_test_pkg.sv"]
    assert package.count("_plusargs.svh") == package.count("_test_cfg.svh") == 1


def test_a_boundary_agent(tmp_path):
    text = _composition(
        tmp_path,
        "{host.mode: slow}",
        head_agents=f"agents:\n{_agent('host')}",
    )
    files = _gen(tmp_path, text)
    assert _settings(files["t1.svh"]) == ["env_cfg.host_cfg_h.mode = host_cfg::slow;"]
    assert "c.host_cfg_h.mode = host_cfg::slow;" in files["duo_plusargs.svh"]


def test_one_declaration_sets_every_copy_of_an_agent(tmp_path):
    replicas = _agent().replace("    ports:", "    replicas: 3\n    ports:")
    text = _text(replicas, test="{jb.idle_cycles: 3}").replace(
        "reset: '', combinational: true}", "reset: rst_n}\nreset: {external: true}"
    )
    files = _gen(tmp_path / "a", text)
    assert _settings(files["t1.svh"]) == [
        f"env_cfg.jb_{i}_cfg.idle_cycles = 8'd3;" for i in range(3)
    ]
    reader = files["duo_plusargs.svh"]
    # read once, copied
    assert reader.count('number("jb.idle_cycles"') == 1
    assert '    while (given("jb.idle_cycles", text)) begin\n' in reader
    assert "      c.jb_2_cfg.idle_cycles = c.jb_0_cfg.idle_cycles;\n" in reader
    shown = '$sformatf("%0d %0d %0d",\n'
    shown += "".join(
        f"                   c.jb_{i}_cfg.idle_cycles{end}\n"
        for i, end in enumerate((",", ",", "),"))
    )
    assert shown in reader

    sizes = "    parameters: [{name: W, default: 8}]\n    instances:\n"
    sizes += (
        "      - {name: io8, values: {W: 8}}\n      - {name: io16, values: {W: 16}}\n"
    )
    sizes = _agent().replace("    ports:", f"{sizes}    ports:")
    sizes = sizes.replace("width: 8}]\n", "width_param: W}]\n")
    files = _gen(tmp_path / "b", _text(sizes, test="{jb.mode: slow}"))
    assert _settings(files["t1.svh"]) == [
        "env_cfg.io8_cfg.mode = jb_cfg#(8)::slow;",
        "env_cfg.io16_cfg.mode = jb_cfg#(16)::slow;",
    ]
    assert '    jb_cfg#(8) unset_1 = new("unset_1");\n' in files["duo_plusargs.svh"]


def test_a_parameterized_agent_names_its_class_with_the_values(tmp_path):
    agent = _agent().replace(
        "    ports:", "    parameters: [{name: W, default: 8}]\n    ports:"
    )
    files = _gen(tmp_path, _text(agent, test="{jb.mode: slow}"))
    assert _settings(files["t1.svh"]) == ["env_cfg.jb_cfg.mode = jb_cfg#(8)::slow;"]


def test_passive_and_responder_agents_have_fields(tmp_path):
    passive = _agent("mon").replace("    ports:", "    active: false\n    ports:")
    slave = _agent("sl").replace(
        "    ports:", "    mode: responder\n    request_valid: sl_o\n    ports:"
    )
    slave = slave.replace("name: sl_o, width: 8", "name: sl_o, width: 1")
    text = _text(_agent() + passive + slave, test="{mon.mode: slow, sl.mode: slow}")
    assert _settings(_gen(tmp_path, text)["t1.svh"]) == [
        "env_cfg.mon_cfg.mode = mon_cfg::slow;",
        "env_cfg.sl_cfg.mode = sl_cfg::slow;",
    ]


def test_a_vip_carries_its_fields_to_its_consumer(tmp_path):
    knobs = _KNOBS.replace("{fast: 0, slow: 1}", "{'on': 1, fast: 0}")
    vip = f"project: {{name: v, version: 1.0.0}}\nkind: vip\nlayout: packaged\nagents:\n{_agent(knobs=knobs)}"
    out = tmp_path / "vip"
    Generator(_load(tmp_path, vip)).generate_all(out, backup=False)
    assert "typedef enum {on = 1, fast = 0} mode_e;" in (out / "jb_cfg.svh").read_text()
    use = "  - {name: jb, from_vip: vip/v.qvip}\n"
    text = _text(
        use, test="{jb.mode: 'on', jb.idle_cycles: 2}", head="layout: packaged\n"
    )
    files = _gen(tmp_path, text)
    assert _settings(files["t1.svh"]) == [
        "env_cfg.jb_cfg.mode = jb_cfg::on;",
        "env_cfg.jb_cfg.idle_cycles = 8'd2;",
        # the VIP may be generated again without this bench, with a narrower field
        'duo_plusargs::holds("jb.idle_cycles", env_cfg.jb_cfg.idle_cycles, 8\'d2);',
    ]
    # 65 bits with a sign: in 64, -1 of an `int` was the highest `bit [63:0]`, and a field
    # that had changed its type held the value
    assert (
        "static function void holds(string address, bit signed [64:0] got, "
        "bit signed [64:0] wanted);\n"
    ) in files["duo_plusargs.svh"]
    assert "jb_cfg.svh" not in files
    assert "jb.offset" in files["duo_plusargs.svh"]
    # the self-test of the VIP is a consumer without a DUT
    text = (
        "project: {name: s}\nkind: selftest\nlayout: packaged\n"
        f"agents:\n{use}tests: [{{name: t1, knobs: {{jb.mode: 'on'}}}}]\n"
    )
    files = _gen(tmp_path / "..", text.replace("vip/v", str(out / "v")))
    assert _settings(files["t1.svh"]) == ["env_cfg.jb_cfg.mode = jb_cfg::on;"]
    # ... and it may not be given a declaration next to the reference
    more = use.replace("}\n", ", knobs: [{name: x, width: 1, default: 0}]}\n")
    assert "from_vip" in _refused(tmp_path / "c", _text(more))


# ---- the command line -------------------------------------------------------


def test_the_environment_reads_and_prints(tmp_path):
    files = _gen(tmp_path, _text())
    env = files["duo_env.svh"]
    read, show = "duo_plusargs::read(env_cfg);", "duo_plusargs::show(env_cfg);"
    got = env.index('"env_cfg", env_cfg))')
    assert got < env.index(read) < env.index(show) < env.index("jb_agnt = jb_agent")
    reader = files["duo_plusargs.svh"]
    for line in (
        # each value that was given is judged, and the width is the compiled class's
        '    while (given("jb.idle_cycles", text))\n'
        '      c.jb_cfg.idle_cycles = number("jb.idle_cycles", text, '
        "$bits(c.jb_cfg.idle_cycles), 0);\n",
        '      c.jb_cfg.offset = number("jb.offset", text, $bits(c.jb_cfg.offset), 1);\n',
        '    while (given("jb.mode", text))\n      case (text)\n'
        '        "fast": c.jb_cfg.mode = jb_cfg::fast;\n'
        '        "slow": c.jb_cfg.mode = jb_cfg::slow;\n'
        '        default: refuse("jb.mode", text, "fast or slow");\n      endcase\n',
        '      c.expect_error = number("env.expect_error", text, $bits(c.expect_error), 0);\n',
        '"a": c.test_cfg.mode = duo_test_cfg::a;\n',
        # a default is the class's own, and not a number written here
        '    duo_env_cfg unset_0 = new("unset_0");\n'
        '    jb_cfg unset_1 = new("unset_1");\n'
        '    duo_test_cfg unset_2 = new("unset_2");\n    line(',
        '$sformatf("%s", unset_1.mode.name()));\n',
        '$sformatf("%0d", unset_1.offset));\n',
        # a UVM without the command line would leave every default in place
        # (the linter of the CI refuses $test$plusargs without the line above it)
        "    // verilog_lint: waive plusarg-assignment\n"
        '    if (!any && ($test$plusargs("knob.") || $test$plusargs("knobs.") || '
        '$test$plusargs("knob=")))\n      `uvm_fatal("KNOB"',
        # `+knobs.<address>=` and `+knob=` stop the run like a mistyped address
        'if (meant.len() > 6 && meant.substr(0, 6) == "+knobs.")\n',
        'if (meant.substr(0, 5) != "+knob." && meant.substr(0, 5) != "+knob=") continue;\n',
    ):
        assert line in reader, line
    assert "::holds" not in reader and "holds(" not in reader
    assert max(map(len, reader.splitlines())) <= 100


@pytest.mark.parametrize("shape", ["agents", "blocks"])
def test_no_object_of_the_reader_has_the_name_of_a_class(tmp_path, shape):
    """`show` makes an object of each class to read the defaults from. The one of
    `jb_cfg` was called `new_jb_cfg`, which beside an agent `new_jb` is a class: the next
    line of `show` named the object, and the bench did not compile."""
    text = _text(_agent("new_jb") + _agent("jb") + _agent("jb_new"))
    if shape == "blocks":
        blocks = "[{name: new_lane, config: jar.yaml}, {name: lane, config: jar.yaml}]"
        text = _composition(tmp_path, blocks=blocks)
    files = _gen(tmp_path, text)
    classes = set(re.findall(r"^class (\w+)", "\n".join(files.values()), re.M))
    made = re.findall(r"^    (\w+) (\w+) = new\(", files["duo_plusargs.svh"], re.M)
    names = [name for _, name in made]
    assert {cls for cls, _ in made} <= classes and len(made) >= 5
    assert len(set(names)) == len(names) and not classes & set(names)


def test_only_the_tests_fields(tmp_path):
    bench = "knobs: {test: [{name: bursts, width: 8, default: 1}]}\n"
    files = _gen(tmp_path, _text(_agent(knobs=""), bench))
    assert "duo_plusargs.svh" in files and "duo_test_cfg.svh" in files
    assert (
        "`knobs:`"
        not in files["jb_cfg.svh"] + files["duo_env_cfg.svh"].split("test_cfg")[0]
    )


def test_no_test_cfg_without_fields_of_the_tests(tmp_path):
    files = _gen(tmp_path, _text(bench=""))
    assert "duo_plusargs.svh" in files
    assert "duo_test_cfg.svh" not in files
    assert "test_cfg" not in files["duo_env_cfg.svh"]


def test_the_runs_of_a_regression_take_addresses(tmp_path):
    runs = (
        "regress:\n  runs:\n    - {name: pace9, test: t1, plusargs: "
        "{knob.jb.idle_cycles: '0x1F', knob.jb.mode: slow, knob.test.bursts: 9, K: 1}}\n"
    )
    makefile = _gen(tmp_path, _text(rest=runs))["Makefile"]
    assert (
        "RUN_ARGS_pace9 := +knob.jb.idle_cycles=0x1F +knob.jb.mode=slow "
        "+knob.test.bursts=9 +K=1\n"
    ) in makefile


def test_a_run_takes_what_a_test_takes(tmp_path):
    """... and its command line has what the generated reader takes."""
    runs = (
        "regress:\n  runs:\n    - {name: r, test: t1, plusargs: {knob.env.expect_error: yes, "
        "knob.jb.idle_cycles: '12', knob.jb.offset: '-0x1F', knob.test.bursts: '-0'}}\n"
    )
    makefile = _gen(tmp_path, _text(rest=runs))["Makefile"]
    assert (
        "RUN_ARGS_r := +knob.env.expect_error=1 +knob.jb.idle_cycles=12 "
        "+knob.jb.offset=-0x1F +knob.test.bursts=0\n"
    ) in makefile


@pytest.mark.skipif(shutil.which("make") is None, reason="needs make")
def test_make_refuses_an_address_outside_plusargs(tmp_path):
    """`make run +knob.jb.idle_cycles=3` gives make a variable and the run nothing: it
    passed with the default."""
    rest = "regress: {filelist: xrun.f}\n"
    _gen(tmp_path, _text(rest=rest))

    def make(*args, folder=tmp_path):
        env = {k: v for k, v in os.environ.items() if not k.startswith("MAKE")}
        return subprocess.run(
            ["make", "-n", "help", *args],
            cwd=folder / "gen",
            env=env,
            capture_output=True,
            text=True,
        )

    for args, text in (
        (["+knob.jb.idle_cycles=3"], "+knob.jb.idle_cycles=3"),
        (["knob.jb.idle_cycles=3"], "+knob.jb.idle_cycles=3"),
        (["PLUSARGS=+knob.jb.mode=slow", "+knob.a.b=4"], "+knob.a.b=4"),
        # the two spellings that the run refuses, with the right one in their place
        (["+knobs.jb.idle_cycles=3"], "+knob.jb.idle_cycles=3"),
        (["knobs.jb.idle_cycles=3"], "+knob.jb.idle_cycles=3"),
        (["+knob=3"], "+knob.<address>=3"),
    ):
        run = make(*args)
        assert run.returncode != 0
        assert f'write it inside PLUSARGS, in quotes: PLUSARGS="{text}"' in run.stderr
        assert ("(the addresses: env.expect_error jb." in run.stderr) == ("<" in text)
    for other in ("+knobs_file=a.txt", "+knobby=1", "knob=3", "+KNOB.a.b=1"):
        assert make(other).returncode == 0, other
    assert make("PLUSARGS=+knob.jb.mode=slow +knob.a.b=4").returncode == 0
    assert make().returncode == 0
    # without a field there is no reader either, and the Makefile is what it was
    plain = _gen(tmp_path / "b", _text(_agent(knobs=""), "", rest=rest))
    assert "knob" not in plain["Makefile"].lower().replace("my_knob", "").replace(
        "+knob=3", ""
    )


@pytest.mark.parametrize(
    "plusargs, message",
    [
        ("{knob.jb.idel: 9}", "'knob.jb.idel' is no configuration field. The fields are: knob.env."),
        ("{knob.jb.idle_cycles: 300}", "knob.jb.idle_cycles = 300 must be a number from 0"),
        ("{knob.jb.idle_cycles: -1}", "= -1 must be a number from 0 to 255."),
        ("{knob.jb.idle_cycles: '12abc'}", "= 12abc must be a number from 0 to 255."),
        ("{knob.jb.idle_cycles: 1.5}", "= 1.5 must be a number from 0 to 255."),
        ("{knob.jb.idle_cycles: '0X1F'}", "= 0X1F must be a number from 0 to 255."),
        ("{knob.jb.mode: yes}", "must be fast or slow (YAML reads on, off, yes and no"),
        ("{knob.jb.mode: quick}", "knob.jb.mode = quick must be fast or slow."),
        ("{knob.jb.mode: 1}", "knob.jb.mode = 1 must be fast or slow."),
        ("{knob.jb.mode: null}", "knob.jb.mode has no value: it must be fast or slow."),
        ("{knob.knob.jb.mode: fast}", "write 'knob.jb.mode': 'knob.' goes there once."),
        ("{knob.knob.jb.mod: fast}", "'knob.knob.jb.mod' is no configuration field."),
        ("{knobs.jb.idle_cycles: 9}", "write 'knob.jb.idle_cycles': the key is the"),
        ("{jb.idle_cycles: 9}", "write 'knob.jb.idle_cycles': the key is the plusarg's"),
        ("{knobs.jb.mode: slow}", "write 'knob.jb.mode': the key is the plusarg's"),
        ("{knob: 3}", "'knob' has no address: write 'knob.<address>'. The fields are: knob.env."),
        ("{knob: null}", "'knob' has no address: write 'knob.<address>'. The fields are: knob.env."),
    ],
)  # fmt: skip
def test_a_run_with_a_wrong_address_or_value(tmp_path, plusargs, message):
    rest = f"regress: {{runs: [{{name: pace9, test: t1, plusargs: {plusargs}}}]}}\n"
    said = _refused(tmp_path, _text(rest=rest))
    assert message in said
    assert "pace9" in said


def test_a_run_may_have_plusargs_of_its_own(tmp_path):
    """Only `knob`, `knob.` and `knobs.` are refused; a bench without fields has nobody
    who reads them, and its keys are the user's."""
    runs = "regress: {{runs: [{{name: r, test: t1, plusargs: {}}}]}}\n"
    own = runs.format("{knobs_file: a.txt, knobby: 1, my_knob: 2}")
    makefile = _gen(tmp_path, _text(rest=own))["Makefile"]
    assert "RUN_ARGS_r := +knobs_file=a.txt +knobby=1 +my_knob=2\n" in makefile
    own = runs.format("{knob: 3, knobs: 4}")
    plain = _text(_agent(knobs=""), "", rest=own)
    makefile = _gen(tmp_path / "b", plain)["Makefile"]
    assert "RUN_ARGS_r := +knob=3 +knobs=4\n" in makefile


# ---- refusals: addresses and values -------------------------------------------


@pytest.mark.parametrize(
    "test, message",
    [
        (
            "{jb.idel: 3}",
            "test 't1': 'jb.idel' is no configuration field. The fields are: "
            "env.expect_error, jb.idle_cycles, jb.mode, jb.offset, test.bursts, "
            "test.mode.",
        ),
        ("{bursts: 3}", "'bursts' is no configuration field. The fields are:"),
        ("{duo.expect_error: 3}", "'duo.expect_error' is no configuration field."),
        (
            "{knob.jb.idle_cycles: 3}",
            "test 't1': write the address without 'knob.': jb.idle_cycles.",
        ),
        (
            "{jb.idle_cycles: 300}",
            "test 't1': jb.idle_cycles = 300 must be a number from 0 to 255.",
        ),
        ("{knob.jb.idel: 3}", "'knob.jb.idel' is no configuration field."),
        ("{jb.idle_cycles: -1}", "jb.idle_cycles = -1 must be a number from 0 to 255."),
        ("{jb.idle_cycles: 1.5}", "jb.idle_cycles = 1.5 must be a number from 0 to 255."),
        ("{jb.idle_cycles: }", "jb.idle_cycles has no value: it must be a number from"),
        ("{jb.offset: 2147483648}", "must be a number from -2147483648 to 2147483647."),
        ("{jb.mode: quick}", "test 't1': jb.mode = quick must be fast or slow."),
        ("{jb.mode: 1}", "test 't1': jb.mode = 1 must be fast or slow."),
        ("{jb.mode: on}", "write such a name in quotes"),
        (
            "{jb: {idle_cycles: 3}}",
            "test 't1': write the whole address as the key: `jb.idle_cycles: 3`.",
        ),
        (
            "[{name: x, width: 8, default: 0}]",
            "test 't1': here `knobs:` gives values, as lines `<address>: <value>`",
        ),
    ],
)  # fmt: skip
def test_a_wrong_address_or_value_in_a_test(tmp_path, test, message):
    assert message in _refused(tmp_path, _text(test=test))


def test_a_bench_without_fields_says_so(tmp_path):
    said = _refused(tmp_path, _text(_agent(knobs=""), "", "{jb.x: 3}"))
    assert (
        "'jb.x' is no configuration field. This bench declares none (`knobs:`)." in said
    )


@pytest.mark.parametrize(
    "test, message",
    [
        ("{left.env.expect_error: 1}", "write 'left.expect_error': a block's own name"),
        ("{left.test.bursts: 1}", "the tests of block 'left' do not run in this bench"),
        (
            "{jb.mode: slow}",
            "'jb.mode' is no configuration field. The fields are: env.",
        ),
        ("{left_jb.mode: slow}", "'left_jb.mode' is no configuration field."),
        ("{left.jar.mode: slow}", "'left.jar.mode' is no configuration field."),
    ],
)
def test_a_wrong_address_in_a_composition(tmp_path, test, message):
    assert message in _refused(tmp_path, _composition(tmp_path, test))


def test_a_block_is_asked_by_itself(tmp_path):
    """The values of a block's own tests are judged with the block's own addresses."""
    top = _composition(tmp_path)
    _write(tmp_path, "jar", _text(name="jar", test="{jb.idle_cycles: 300}"))
    said = _refused(tmp_path, top)
    assert "jar" in said and "jb.idle_cycles = 300 must be a number" in said


# ---- refusals: declarations -----------------------------------------------------


@pytest.mark.parametrize(
    "knob, message",
    [
        ("name: k, default: 0", "give one of width, type: int, enum."),
        ("name: k, width: 8, type: int, default: 0", "give one of width, type: int, enum"),
        ("name: k, width: 0, default: 0", "width must be 1 to 64 (got 0)."),
        ("name: k, width: 65, default: 0", "width must be 1 to 64 (got 65)."),
        ("name: k, width: 8", "default"),
        ("name: k, width: 8, default: 256", "256 must be a number from 0 to 255."),
        ("name: k, width: 8, default: -1", "-1 must be a number from 0 to 255."),
        ("name: k, enum: {a: 0}, default: b", "b must be a."),
        ("name: k, enum: {a: 0, b: 1, c: 2}, default: 1", "1 must be a, b or c."),
        ("name: k, enum: {}, default: 1", "must have at least one value"),
        ("name: k, enum: {a: 0, b: 0}, default: a", "'b' and 'a' are both 0"),
        ("name: k, enum: {a: -1}, default: a", "does not fit"),
        ("name: k, type: string, default: a", "type"),
        ("name: k, width: 8, default: 0, max: 3", "unknown key `max`"),
        ("name: a b, width: 8, default: 0", "a b"),
        ("name: soft, width: 8, default: 0", "soft"),
        ("name: vif, width: 8, default: 0", "'vif': class jb_cfg has it already."),
        ("name: is_active, width: 1, default: 0", "'is_active': class jb_cfg has"),
        ("name: copy, width: 1, default: 0", "'copy': class jb_cfg has it already."),
        ("name: jb_cfg, width: 1, default: 0", "'jb_cfg': class jb_cfg has it"),
        ("name: jb_if, width: 1, default: 0", "'jb_if': class jb_cfg has it"),
        ("name: uvm_x, width: 1, default: 0", "names that begin with `uvm_` are UVM's"),
        ("name: k, enum: {vif: 0}, default: vif", "a value named 'vif'"),
        ("name: k, enum: {k: 0}, default: k", "the name of the knob itself"),
        ("name: k, width: 8, default: '0x1FF'", "0x1FF must be a number from 0 to 255."),
        ("name: k, enum: {STOPPED: 0}, default: STOPPED", "UVM has a value of that name"),
    ],
)  # fmt: skip
def test_a_wrong_declaration(tmp_path, knob, message):
    text = _text(_agent(knobs=f"    knobs: [{{{knob}}}]\n"), bench="")
    said = _refused(tmp_path, text)
    assert message in said
    assert "agent 'jb'" in said


@pytest.mark.parametrize(
    "first, second, message",
    [
        ("name: k, width: 8", "name: k, width: 4", "two knobs are named 'k'."),
        ("name: k, width: 8", "name: K, width: 4", None),
        (
            "name: m, enum: {fast: 0}",
            "name: s, enum: {fast: 0}",
            "'fast' is a value of 'm' and of 's'; both are in class jb_cfg.",
        ),
        ("name: m, enum: {fast: 0}", "name: s, enum: {fast2: 0}", None),
        (
            "name: m, enum: {fast: 0}",
            "name: fast, width: 1",
            "'fast' is a value of 'm'",
        ),
        ("name: m, enum: {fast: 0}", "name: m_e, width: 1", "as the type of knob 'm'"),
        ("name: m, width: 1", "name: m_e, width: 1", None),
    ],
)
def test_two_declarations_in_one_class(tmp_path, first, second, message):
    def knob(text):
        return f"{{{text}, default: {'fast2' if 'fast2' in text else 'fast' if 'enum' in text else 0}}}"

    text = _text(
        _agent(knobs=f"    knobs: [{knob(first)}, {knob(second)}]\n"), bench=""
    )
    if message is None:
        _gen(tmp_path, text)
    else:
        assert message in _refused(tmp_path, text)


def test_one_name_in_two_classes_is_legal(tmp_path):
    """Each class has its own scope: an agent, another agent, the environment and the
    tests may have a field `mode` with the same values, and a port may have them too."""
    agents = _agent("jb") + _agent("kc").replace(
        "width: 8}]\n", "width: 1, enum: {fast: 0, slow: 1}}]\n", 1
    )
    bench = "knobs: {{env: [{0}], test: [{0}]}}\n".format(
        "{name: mode, enum: {fast: 0, slow: 1}, default: fast}"
    )
    files = _gen(tmp_path, _text(agents, bench, "{env.mode: slow, kc.mode: slow}"))
    assert "env_cfg.mode = duo_env_cfg::slow;" in files["t1.svh"]


@pytest.mark.parametrize(
    "env, test, message",
    [
        (
            "jb_cfg",
            None,
            "`knobs:`, env: a knob cannot be named 'jb_cfg': class duo_env",
        ),
        ("duo_env_cfg", None, "class duo_env_cfg has it already"),
        (
            "test_cfg",
            "x",
            "a knob cannot be named 'test_cfg': class duo_env_cfg has it",
        ),
        (
            "test_cfg",
            None,
            None,
        ),  # no fields of the tests: the class has no such handle
        ("jb", "jb", None),
        (None, "copy", "`knobs:`, test: a knob cannot be named 'copy'"),
        (None, "duo_test_cfg", "class duo_test_cfg has it already"),
        ("x", "x", None),
    ],
)
def test_the_names_the_bench_classes_have(tmp_path, env, test, message):
    halves = [
        f"{half}: [{{name: {name}, width: 1, default: 0}}]"
        for half, name in (("env", env), ("test", test))
        if name
    ]
    text = _text(bench=f"knobs: {{{', '.join(halves)}}}\n")
    if message is None:
        _gen(tmp_path, text)
    else:
        assert message in _refused(tmp_path, text)


def test_a_block_or_an_agent_cannot_take_a_word_that_starts_an_address(tmp_path):
    said = _refused(tmp_path, _text(_agent("test")))
    assert (
        "agent 'test': 'test' starts the addresses of the tests' own fields "
        "(test.<knob>). Rename the agent."
    ) in said
    blocks = "[{name: env, config: jar.yaml}, {name: right, config: jar.yaml}]"
    said = _refused(tmp_path, _composition(tmp_path, blocks=blocks))
    assert "block 'env': 'env' starts the addresses of the environment's own" in said
    # without a field there is no address, and the names stay legal
    assert "t1.svh" in _gen(tmp_path / "b", _text(_agent("test", ""), bench=""))


def test_the_wrong_shape(tmp_path):
    values = "    knobs: {idle_cycles: 5}\n"
    said = _refused(tmp_path, _text(_agent(knobs=values), bench=""))
    assert (
        "agent 'jb': here `knobs:` declares fields, in a list: "
        "`- { name: idle_cycles, width: 8, default: 5 }`. A value for one test goes in "
        "that test's `knobs:`, as `jb.idle_cycles: 5`."
    ) in said
    said = _refused(tmp_path, _text(bench="knobs: {test: {bursts: 3}}\n"))
    assert "here `test:` declares fields, in a list" in said
    assert "`test.bursts: 3`" in said
    two = "the top-level `knobs:` holds two lists, `env:` (the environment's fields)"
    for bench in "[{name: x, width: 1, default: 0}]", "{jb: [{name: x, width: 1}]}":
        assert two in _refused(tmp_path, _text(bench=f"knobs: {bench}\n"))


@pytest.mark.parametrize(
    "knobs, entry",
    [
        (
            "{name: idle_cycles, width: 8, default: 0}",
            "- {name: idle_cycles, width: 8, default: 0}",
        ),
        (
            "{name: mode, enum: {fast: 0, slow: 1}, default: fast}",
            "- {name: mode, enum: {fast: 0, slow: 1}, default: fast}",
        ),
        # the name as the key of the field
        ("{mode: {width: 8, default: 3}}", "- {name: mode, width: 8, default: 3}"),
    ],
)
def test_a_field_without_its_dash(tmp_path, knobs, entry):
    for text, key in (
        (_text(_agent(knobs=f"    knobs: {knobs}\n"), bench=""), "knobs"),
        (_text(bench=f"knobs: {{env: {knobs}}}\n"), "env"),
    ):
        said = _refused(tmp_path, text)
        assert (
            f"`{key}:` is a list of fields, each after a dash: write `{entry}`" in said
        )
        assert "A value for one test" not in said
    # a field may be CALLED `name`, and this is a value for it
    said = _refused(tmp_path, _text(_agent(knobs="    knobs: {name: 5}\n"), bench=""))
    assert "as `jb.name: 5`" in said


@pytest.mark.parametrize(
    "said",
    [
        "pragma quickuvm custom config_var_additional begin",
        "pragma quickuvm custom config_var_additional begin " + "word " * 20,
        "like // pragma quickuvm custom x end",
    ],
)
def test_a_description_that_reads_like_a_marker(tmp_path, said):
    """It is a comment in the class: the file could not be generated a second time."""
    knob = f'    knobs: [{{name: k, width: 8, default: 0, description: "{said}"}}]\n'
    got = _refused(tmp_path, _text(_agent(knobs=knob), bench=""))
    assert "agent 'jb', knob 'k': `description:` is written as a comment" in got
    fine = knob.replace(said, "see the docs on pragma quickuvm sections")
    path = _write(tmp_path / "b", "top", _text(_agent(knobs=fine), bench=""))
    for _ in range(2):
        Generator(ProjectConfig.from_yaml(path)).generate_all(tmp_path / "g")


_PORT = "{name: jb_i, width: 1, enum: {fast: 0, slow: 1}}"


def _with_port(agent, port=_PORT):
    return agent.replace("{name: jb_i, width: 8}", port)


def test_a_value_named_like_a_value_of_a_port_has_its_number(tmp_path):
    """`cfg.mode == slow` in the driver is the PORT's `slow`: both simulators compared
    the two numbers, and said nothing that stops a run."""
    other = _KNOBS.replace("{fast: 0, slow: 1}", "{fast: 1, slow: 0}")
    same = _with_port(_agent())
    _gen(tmp_path / "same", _text(same))
    said = _refused(tmp_path, _text(_with_port(_agent(knobs=other))))
    assert (
        "agent 'jb', knob 'mode': its value 'fast' is 1, and 'fast' of port 'jb_i' of "
        "agent 'jb' is 0. Code that says `mode == fast` without `jb_cfg::` compares"
    ) in said
    # the port of another agent: the packages of both are imported in the environment
    two = _agent("kc", knobs=other) + _with_port(_agent(knobs=""))
    for head in "layout: flat\n", "layout: packaged\n":
        assert "agent 'kc', knob 'mode'" in _refused(tmp_path, _text(two, head=head))
    for half in "env", "test":
        field = "{name: mode, enum: {slow: 0}, default: slow}"
        text = _text(same, f"knobs: {{{half}: [{field}]}}\n")
        assert f"`knobs:`, {half}, 'mode': its value 'slow'" in _refused(tmp_path, text)
    # a value inside a `struct:` port is in the package too
    struct = "{name: jb_i, struct: [{name: op, width: 1, enum: {fast: 0, slow: 1}}]}"
    said = _refused(tmp_path, _text(_with_port(_agent(knobs=other), struct)))
    assert "'fast' of port 'jb_i'" in said


def test_the_fields_of_the_top_and_the_ports_of_a_block(tmp_path):
    top = _composition(
        tmp_path, bench="knobs: {test: [{name: m, enum: {slow: 7}, default: slow}]}\n"
    )
    _gen(tmp_path, top)
    _write(tmp_path, "jar", _text(_with_port(_agent()), name="jar"))
    said = _refused(tmp_path / "b", top.replace("jar.yaml", "../jar.yaml"))
    assert "`knobs:`, test, 'm': its value 'slow' is 7, and 'slow' of port" in said


def test_two_vips_with_one_value_name_get_a_note(tmp_path):
    """Nobody can rename a value of a VIP from here."""
    port = _PORT.replace("jb_i", "kc_i")
    for n, agent in {
        "v": _agent(knobs=_KNOBS.replace("{fast: 0, slow: 1}", "{fast: 1, slow: 0}")),
        "w": _agent("kc", "").replace("{name: kc_i, width: 8}", port),
    }.items():
        vip = f"project: {{name: {n}}}\nkind: vip\nlayout: packaged\nagents:\n{agent}"
        Generator(_load(tmp_path, vip)).generate_all(tmp_path / n, backup=False)
    use = "  - {name: jb, from_vip: v/v.qvip}\n  - {name: kc, from_vip: w/w.qvip}\n"
    cfg = _load(tmp_path, _text(use, head="layout: packaged\n"))
    notes = [n for n in cfg.load_notes if "Both come from VIPs" in n]
    assert len(notes) == 2 and "write `jb_cfg::fast`" in notes[0]
    mine = "  - {name: jb, from_vip: v/v.qvip}\n" + _agent("kc", "").replace(
        "{name: kc_i, width: 8}", port
    )
    said = _refused(tmp_path, _text(mine, head="layout: packaged\n"))
    assert "'fast' of port 'kc_i' of agent 'kc' is 0" in said


def test_a_vip_has_no_environment_and_no_tests(tmp_path):
    vip = f"project: {{name: v}}\nkind: vip\nlayout: packaged\nagents:\n{_agent()}"
    for half in "env", "test":
        bench = f"knobs: {{{half}: [{{name: x, width: 1, default: 0}}]}}\n"
        said = _refused(tmp_path, vip + bench)
        assert "a VIP has no environment and no tests: declare the field on its" in said
    assert "jb_cfg.svh" in _gen(tmp_path, vip + "knobs: {}\n")


@pytest.mark.parametrize(
    "text, file",
    [
        (_text().replace("name: t1", "name: duo_plusargs"), "duo_plusargs.svh"),
        (_text().replace("name: t1", "name: duo_test_cfg"), "duo_test_cfg.svh"),
        (_text(_agent("duo_test")), "duo_test_cfg.svh"),
    ],
)
def test_the_new_files_are_in_the_checks_of_names(tmp_path, text, file):
    assert file in _refused(tmp_path, text)
    without = re.sub(r"knobs:\n(  .*\n)+", "", text.replace(_KNOBS, ""))
    assert "knobs" not in without
    _gen(tmp_path, without)


_BOARD = "analysis: {scoreboards: [{name: duo_plusargs, source: SRC}]}\n"


def test_the_environment_declares_nothing_that_hides_the_reader(tmp_path):
    """`duo_plusargs::read(env_cfg)` under a handle `duo_plusargs` did not compile."""
    hides = (
        "would declare 'duo_plusargs' in the generated duo_env, which hides the class"
    )
    board = _BOARD.replace("SRC", "jb")
    assert f"scoreboard 'duo_plusargs' {hides}" in _refused(tmp_path, _text(rest=board))
    _gen(tmp_path / "plain", _text(_agent(knobs=""), "", rest=board))

    top = _composition(
        tmp_path,
        rest=_BOARD.replace("SRC", "left.jb, monitor: right.jb"),
    )
    assert f"cross-block scoreboard 'duo_plusargs' {hides}" in _refused(tmp_path, top)
    blocks = "[{name: duo_plusargs, config: jar.yaml}, {name: right, config: jar.yaml}]"
    said = _refused(tmp_path, _composition(tmp_path, blocks=blocks))
    assert f"block 'duo_plusargs' {hides}" in said
    # a block's environment has no reader when it is composed
    top = _composition(tmp_path).replace("right, config: jar", "right, config: two")
    own = _BOARD.replace("SRC", "ka").replace("duo", "two")
    _write(tmp_path, "two", _text(_agent("ka"), name="two", rest=own))
    _gen(tmp_path, top)
    assert "'two_plusargs'" in _refused(
        tmp_path / "alone", _text(_agent("ka"), name="two", rest=own)
    )


@pytest.mark.parametrize(
    "jar",
    [
        _text(name="jar", bench="knobs: {env: [{name: LEFT, width: 1, default: 0}]}\n"),
        _text(
            _agent(knobs="    knobs: [{name: LEFT, width: 1, default: 0}]\n"),
            name="jar",
            bench="",
        ),
        _text(
            name="jar",
            bench="knobs: {env: [{name: m, enum: {LEFT: 0}, default: LEFT}]}\n",
        ),
    ],
)
def test_a_field_named_like_a_class_that_a_prefix_makes(tmp_path, jar):
    """`left_jb_cfg` is no name of the block's own file, and is a class when the block
    is composed as `left` and `right`."""
    top = _composition(tmp_path)
    _write(tmp_path, "jar", jar.replace("LEFT", "left_jb_cfg"))
    said = _refused(tmp_path, top)
    assert "block 'left_jar': " in said
    assert "named 'left_jb_cfg': class left_" in said
    _write(tmp_path, "jar", jar.replace("LEFT", "left_jb"))
    _gen(tmp_path, top)


# ---- without the key ------------------------------------------------------------


@pytest.mark.parametrize("empty", ["knobs: {}\n", "knobs: []\n", "knobs: {env: []}\n"])
def test_an_empty_key_is_no_key(tmp_path, empty):
    def trees(text):
        files = _gen(tmp_path, text)
        return {n: hashlib.sha256(t.encode()).hexdigest() for n, t in files.items()}

    plain = trees(_text(_agent(knobs=""), bench=""))
    agent = _agent(knobs="    knobs: {}\n" if "{}" in empty else "    knobs: []\n")
    assert trees(_text(agent, empty, "{}")) == plain
    assert not [n for n in plain if "plusargs" in n or "test_cfg" in n]


# ---- a field typed by hand, and a second generation -------------------------------


def _type_in(path: Path, section: str, code: str) -> None:
    text = path.read_text()
    begin = f"pragma quickuvm custom {section} begin\n"
    assert begin in text
    path.write_text(text.replace(begin, begin + code + "\n"))


_BY_HAND = [
    ("jb_cfg.svh", "  int unsigned idle_cycles = 3;", "idle_cycles"),
    ("jb_cfg.svh", "  int a, b[2] = '{1, 2}, mode;", "mode"),
    ("jb_cfg.svh", "  typedef enum {quick, slow = 3} speed_e;", "slow"),
    ("jb_cfg.svh", "  typedef bit [1:0] mode_e;", "mode_e"),
    ("jb_cfg.svh", "  function int offset(); return 1; endfunction", "offset"),
    ("duo_env_cfg.svh", "  my_cfg test_cfg;", "test_cfg"),
    ("duo_env_cfg.svh", "  bit expect_error;", "expect_error"),
    ("duo_test_cfg.svh", "  rand bit [3:0] bursts;", "bursts"),
    # a `/*` in a string opens no comment, and a `define ends with its line
    ("jb_cfg.svh", '  string a = "/*";  int mode;  string b = "*/";', "mode"),
    ("jb_cfg.svh", "  `define W 8\n  int mode;", "mode"),
]


@pytest.mark.parametrize("file, code, name", _BY_HAND)
def test_a_field_typed_by_hand_is_refused_at_generate(tmp_path, file, code, name):
    plain = _text(_agent(knobs=""), bench="")
    if file == "duo_test_cfg.svh":
        plain = _text(bench=_BENCH.replace("name: bursts", "name: other"))
    path = _write(tmp_path, "top", plain)
    out = tmp_path / "gen"
    Generator(ProjectConfig.from_yaml(path)).generate_all(out, backup=False)
    _type_in(out / file, "config_var_additional", code)
    before = {p.name: p.read_bytes() for p in out.iterdir()}
    path.write_text(_text())
    run = CliRunner().invoke(main, ["generate", "-c", str(path), "-o", str(out)])
    assert run.exit_code != 0
    said = " ".join(run.output.split())
    assert (
        f"{file}, section 'config_var_additional', already declares '{name}'. Remove "
        f"it there, or take the knob out of the YAML."
    ) in said
    assert {p.name: p.read_bytes() for p in out.iterdir()} == before


@pytest.mark.parametrize(
    "code",
    [
        "  // int idle_cycles;",
        '  string s = "int idle_cycles;";',
        "  function int twice(); int idle; return 2 * idle_cycles; endfunction",
        "  function int f(int idle_cycles); return idle_cycles; endfunction",
        "  int derived = idle_cycles + offset;",
        "  constraint c { derived < idle_cycles; }",
        '  function void show(); mode_e m = mode; `uvm_info("X", $sformatf("%0d", idle_cycles), UVM_LOW) endfunction',
        "  mode_e other = slow;",
        "  covergroup cg; coverpoint idle_cycles; cross mode, idle_cycles; endgroup",
        "  class inner; int idle_cycles; endclass",
        "  `define W mode",
        "  `define PAIR(a) int a; \\\n    int mode;\n  `undef PAIR",
        "  `ifndef mode\n  `endif",
        '  string open = "/*";  // int mode; "*/"',
    ],
)
def test_the_users_code_may_use_a_field(tmp_path, code):
    path = _write(tmp_path, "top", _text())
    out = tmp_path / "gen"
    Generator(ProjectConfig.from_yaml(path)).generate_all(out, backup=False)
    _type_in(out / "jb_cfg.svh", "config_var_additional", code)
    before = (out / "jb_cfg.svh").read_bytes()
    Generator(ProjectConfig.from_yaml(path)).generate_all(out, backup=False)
    assert (out / "jb_cfg.svh").read_bytes() == before


def test_status_says_that_generate_refuses(tmp_path):
    path = _write(tmp_path, "top", _text(_agent(knobs=""), bench=""))
    out = tmp_path / "gen"
    Generator(ProjectConfig.from_yaml(path)).generate_all(out, backup=False)
    _type_in(out / "jb_cfg.svh", "config_var_additional", "  int idle_cycles = 3;")

    def status():
        run = CliRunner().invoke(main, ["status", "-c", str(path), "-o", str(out)])
        assert run.exit_code == 0, run.output
        return " ".join(run.output.split())

    assert "REFUSES" not in status()
    path.write_text(_text())
    assert (
        "`generate` REFUSES this, and writes nothing: jb_cfg.svh, section "
        "'config_var_additional', already declares 'idle_cycles'."
    ) in status()
    run = CliRunner().invoke(main, ["describe", "-c", str(path), "-o", str(out)])
    said = {
        e["file"]: e.get("refused") for e in json.loads(run.output)["status"]["files"]
    }
    assert said.pop("jb_cfg.svh").startswith("jb_cfg.svh, section 'config_var_add")
    assert set(said.values()) == {None}  # the other files have nothing to refuse
    text = CliRunner().invoke(main, ["describe", "--help"]).output
    assert "refused   why `generate` refuses the file" in text


def test_what_a_scope_inside_a_class_declares_is_its_own():
    """A covergroup that samples a field and a class with a member of its name were
    refused as a second declaration."""
    code = """
      covergroup cg @(posedge clk); coverpoint k; a: coverpoint m; cross k, m; endgroup : cg
      covergroup cs with function sample(bit k); coverpoint k; endgroup
      static class inner #(int N = 2) extends base; int k; class deep; int k2; endclass
        function void k3(); endfunction endclass : inner
      typedef class later;  int mine;  function int after(); return k; endfunction
      pure virtual function int owed();  bit last;
    """
    assert sorted(declared_members(code)) == sorted(
        "cg cs inner later mine after owed last".split()
    )
    # one that is cut by an `ifdef` is a second declaration where the macro is defined
    assert declared_members("`ifdef DEBUG\n int k;\n`endif\n") == ["k"]


@pytest.mark.parametrize(
    "code, names",
    [
        # a directive takes its line, with what a `\\` at its end adds, in a comment too
        ("`define W mode\nint a;", "a"),
        ("`define W int k; \\\n  int m;\nint a;", "a"),
        ("`define W 1 // one \\\n  int m;\nint a;", "a"),
        ("`define W int k; \\\r\n  int m;\r\nint a;\r\n", "a"),
        ('`include "int k;"\n`timescale 1ns / 1ps\nint a;', "a"),
        # ... but a condition takes one name, and code may stand behind it
        ("`ifndef mode\nint a;\n`elsif other\nint b;\n`else int c;\n`endif", "a b c"),
        ("`undef mode\nint a;", "a"),
        # a macro that is used, with its arguments, however deep
        ("`M(int k;, f(g(h(1)), (2)), int m;) int a;", "a"),
        ("`W a;  int b;", "b"),
        # a comment mark in a string, a quote in a comment, a string over two lines
        ('string a = "/*"; int b; string c = "*/";', "a b c"),
        ('string a = "//"; int b;', "a b"),
        ('/* " */ int a; /* " */ int b; // " \nint c;', "a b c"),
        ('string a = "\\"; int k;";  int b;', "a b"),
        ('string a = "one \\\n int k;"; int b;', "a b"),
        ("// /*\nint a; // */\nint b;", "a b"),
    ],
)
def test_a_directive_a_comment_and_a_string_declare_nothing(code, names):
    assert sorted(declared_members(code)) == names.split()


def test_what_a_piece_of_a_class_declares():
    code = """
      rand bit [3:0] a = 4'd1, b;  logic c [4];  virtual foo_if v;  static int q[$];
      foo_pkg::t_e x = foo_pkg::A;  typedef struct packed {bit s1; bit s2;} st;
      uvm_event #(int, bit) ev;  const int k = f(1, 2);  string n = {"a", "b"};
      extern function void far(int p);  extern virtual task slow(int q);
      virtual function void near(int r); int inner; endfunction : near
      constraint lim { a < 3; if (b) { a > 1; } }
      enum {E1, E2 = 2} e;  `uvm_field_int(nope, UVM_ALL_ON)
      event done;
    """
    assert sorted(declared_members(code)) == sorted(
        "a b c v q x st ev k n far slow near lim e E1 E2 done".split()
    )


def test_a_second_generation_keeps_the_users_code(tmp_path):
    path = _write(tmp_path, "top", _text(test="{jb.mode: slow}"))
    out = tmp_path / "gen"
    Generator(ProjectConfig.from_yaml(path)).generate_all(out, backup=False)
    mine = {
        ("jb_cfg.svh", "config_var_additional"): "  int my_own = 4;",
        ("duo_test_cfg.svh", "config_var_additional"): "  int my_count;",
        ("duo_env_cfg.svh", "config_var_additional"): "  bit my_bit;",
        ("t1.svh", "config_additional"): "    duo_plusargs::read(env_cfg);",
    }
    for (file, section), code in mine.items():
        _type_in(out / file, section, code)
    added = _KNOBS + "      - {name: added, width: 4, default: 2}\n"
    test = "{jb.mode: fast, jb.added: 5}"
    path.write_text(_text(_agent(knobs=added), test=test))
    Generator(ProjectConfig.from_yaml(path)).generate_all(out, backup=False)
    for (file, _), code in mine.items():
        assert code in (out / file).read_text(), file
    assert _settings((out / "t1.svh").read_text()) == [
        "env_cfg.jb_cfg.mode = jb_cfg::fast;",
        "env_cfg.jb_cfg.added = 4'd5;",
    ]
    assert (
        'number("jb.added", text, $bits(c.jb_cfg.added), 0)'
        in (out / "duo_plusargs.svh").read_text()
    )


def test_the_commands_know_the_new_files(tmp_path):
    path = _write(tmp_path, "top", _text())
    out = tmp_path / "gen"

    def run(*args):
        return CliRunner().invoke(
            main, [args[0], "-c", str(path), *args[1:]], catch_exceptions=False
        )

    assert run("generate", "-o", str(out)).exit_code == 0
    new = {"duo_test_cfg.svh", "duo_plusargs.svh"}
    shown = run("list", "-o", str(out)).output
    assert all(n in shown for n in new)
    manifest = json.loads(run("manifest", "-o", str(out)).output)
    owner = {
        Path(f["file"]).name: e["owner"]
        for e in manifest["elements"]
        for f in e["files"]
    }
    assert {owner[n] for n in new} == {"aggregate"}
    assert run("status", "-o", str(out)).exit_code == 0
    (out / "duo_plusargs.svh").unlink()
    assert "duo_plusargs.svh" in run("status", "-o", str(out)).output


# ---- what `resolve` answers ---------------------------------------------------


def _classes(*folders: Path) -> dict[str, str]:
    """{class: its text}, of what was generated."""
    return {
        m[1]: m[0]
        for folder in folders
        for path in folder.glob("*.svh")
        for m in re.finditer(r"(?ms)^class (\w+).*?^endclass", path.read_text())
    }


def _agrees(cfg: ProjectConfig, *folders: Path) -> dict:
    """`configuration` of the bench in the first of `folders`, asked of the files: its
    addresses are the reader's, each object is where it says and has each field with that
    type and default, and its tests give what the generated ones assign."""
    said = cfg.resolved()["configuration"]
    dut, classes = cfg.dut.name, _classes(*folders)
    fields = {f["address"]: (c, f) for c in said["containers"] for f in c["fields"]}
    assert list(fields) == [f"{c['name']}.{f['name']}" for c, f in fields.values()]
    reader = classes[f"{dut}_plusargs"]
    for asked in (r'\bgiven\("([^"]+)", text', r'\bline\("([^"]+)",'):
        assert re.findall(asked, reader) == list(fields)

    def literal(field: dict, value: str, scope: str = "") -> str:
        if "enum" in field:
            assert value in field["enum"]
            return f"{scope}{value}"
        return f"{field['width']}'d{value}" if "width" in field else value

    for container in said["containers"]:
        for thing in container["objects"]:
            start, *steps = thing["path"].split(".")
            assert start == "env_cfg"
            at = f"{dut}_env_cfg"
            for step in steps:
                at = re.search(rf"(?m)^  (\w+(?:#\(.*?\))?) {step};", classes[at])[1]
            # the handle of a parameterized agent may have the defaults: the name alone
            assert at.partition("#")[0] == thing["class"].partition("#")[0]
            body = classes[thing["class"].partition("#")[0]]
            for f in container["fields"]:
                kind = f"{f['name']}_e" if "enum" in f else f.get("type")
                if "width" in f:
                    kind = f"bit [{f['width'] - 1}:0]" if f["width"] > 1 else "bit"
                default = literal(f, f["default"]).replace(
                    "-2147483648", "32'sh80000000"
                )
                assert f"\n  {kind} {f['name']} = {default};" in body
                for label, number in f.get("enum", {}).items():
                    assert re.search(rf"\b{label} = {number}\b", body)

    for test, given in said["tests"].items():
        lines = []
        for address, value in given.items():
            container, f = fields[address]
            lines += [
                f"env_cfg{o['path'][7:]}.{f['name']} = "
                f"{literal(f, value, o['class'] + '::')};"
                for o in container["objects"]
            ]
        body = " ".join(classes[test].split())
        set_there = re.findall(
            r"env_cfg\.[\w.]+ = [^;]+;", body.split("// `env_cfg` is")[0]
        )
        assert set_there == lines, test
    return said


def _answer(tmp_path, text: str, *more: Path) -> dict:
    cfg = _load(tmp_path, text)
    Generator(cfg).generate_all(tmp_path / "gen", backup=False)
    return _agrees(cfg, tmp_path / "gen", *more)


def test_resolve_has_the_fields_and_what_each_test_gives(tmp_path):
    test = (
        "{jb.mode: slow, jb.idle_cycles: 0x0A, env.expect_error: yes, test.bursts: 1}"
    )
    answer = _answer(
        tmp_path, _text(test=test).replace("{name: t1,", "{name: t0}, {name: t1,")
    )
    assert answer == {
        "settable": True,
        "containers": [
            {
                "name": "env",
                "kind": "env",
                "declared_in": "here",
                "objects": [{"class": "duo_env_cfg", "path": "env_cfg"}],
                "fields": [
                    {
                        "address": "env.expect_error",
                        "name": "expect_error",
                        "width": 1,
                        "default": "0",
                    }
                ],
            },
            {
                "name": "jb",
                "kind": "agent",
                "declared_in": "here",
                "objects": [{"class": "jb_cfg", "path": "env_cfg.jb_cfg"}],
                "fields": [
                    {
                        "address": "jb.idle_cycles",
                        "name": "idle_cycles",
                        "width": 8,
                        "default": "0",
                        "description": "clocks after a bean",
                    },
                    {
                        "address": "jb.mode",
                        "name": "mode",
                        "enum": {"fast": 0, "slow": 1},
                        "default": "fast",
                    },
                    {
                        "address": "jb.offset",
                        "name": "offset",
                        "type": "int",
                        "default": "-2",
                    },
                ],
            },
            {
                "name": "test",
                "kind": "test",
                "declared_in": "here",
                "objects": [{"class": "duo_test_cfg", "path": "env_cfg.test_cfg"}],
                "fields": [
                    {
                        "address": "test.bursts",
                        "name": "bursts",
                        "width": 8,
                        "default": "1",
                    },
                    {
                        "address": "test.mode",
                        "name": "mode",
                        "enum": {"a": 0, "b": 1},
                        "default": "a",
                    },
                ],
            },
        ],
        "tests": {
            "t0": {},
            # one spelling for each value, and the default when it is written
            "t1": {
                "jb.mode": "slow",
                "jb.idle_cycles": "10",
                "env.expect_error": "1",
                "test.bursts": "1",
            },
        },
    }


def test_resolve_of_a_bench_without_fields_has_no_configuration(tmp_path):
    for n, bench in enumerate(("", "knobs: {env: [], test: []}\n")):
        text = _text(_agent(knobs=""), bench=bench)
        assert "configuration" not in _load(tmp_path / str(n), text).resolved()
    # the other keys are those of the same bench without the key
    with_fields = _load(tmp_path / "a", _text()).resolved()
    del with_fields["configuration"]
    assert with_fields == _load(tmp_path / "b", text).resolved()


def test_resolve_writes_a_value_that_javascript_reads_as_it_is(tmp_path):
    """A number over 2**53 changes there, so every value is a text."""
    knobs = (
        "    knobs:\n"
        "      - {name: most, width: 64, default: 18446744073709551615}\n"
        "      - {name: seed, width: 64, default: 0}\n"
        "      - {name: least, type: int, default: 0}\n"
    )
    test = "{jb.most: 0xFFFFFFFFFFFFFFFE, jb.seed: 9007199254740993, jb.least: -2147483647}"
    text = _text(_agent(knobs=knobs), bench="", test=test)
    answer = _answer(tmp_path, text)
    assert [f["default"] for f in answer["containers"][0]["fields"]] == [
        "18446744073709551615",
        "0",
        "0",
    ]
    assert answer["tests"] == {
        "t1": {
            "jb.most": "18446744073709551614",
            "jb.seed": "9007199254740993",
            "jb.least": "-2147483647",
        }
    }
    path = _write(tmp_path, "top", text)
    out = CliRunner().invoke(main, ["resolve", "-c", str(path)]).output
    as_javascript = json.loads(out, parse_int=float)
    assert as_javascript["configuration"] == answer


def test_resolve_names_every_test_a_run_can_name(tmp_path):
    model = (
        "register_model: {package: ral_pkg, block: my_block, bus_agent: jb, "
        "csr_tests: [rw]}\n"
    )
    resolved = _load(tmp_path, _text(test="{test.bursts: 2}", rest=model)).resolved()
    assert resolved["configuration"]["tests"] == {
        "t1": {"test.bursts": "2"},
        "reg_test": {},
        "duo_csr_rw_test": {},
    }
    assert list(resolved["configuration"]["tests"]) == [
        t["name"] for t in resolved["tests"]
    ]
    # ... the one that is there when none is written too
    text = _text().replace("tests: [{name: t1}]\n", "")
    assert _load(tmp_path, text).resolved()["configuration"]["tests"] == {"test1": {}}


def _containers(answer: dict) -> dict[str, tuple]:
    return {
        c["name"]: (
            c["kind"],
            c["declared_in"],
            c.get("file"),
            [(o["class"], o.get("path")) for o in c["objects"]],
        )
        for c in answer["containers"]
    }


def test_resolve_of_a_composition(tmp_path):
    (tmp_path / "blocks").mkdir()
    _write(tmp_path / "blocks", "jar", _text(name="jar", test="{test.bursts: 3}"))
    _write(
        tmp_path / "blocks",
        "jar2",
        _text(_agent("ka", ""), bench="", name="jar2"),
    )
    blocks = "[{name: src, config: jar.yaml}, {name: snk, config: jar2.yaml}]"
    lane = _composition(tmp_path, blocks=blocks).replace("name: duo", "name: lane")
    _write(tmp_path / "blocks", "lane", lane)
    top = _composition(
        tmp_path,
        "{left.src.jb.mode: slow, right.expect_error: 1, host.idle_cycles: 4}",
        "[{name: left, config: blocks/lane.yaml}, {name: right, config: blocks/lane.yaml}]",
        head_agents=f"agents:\n{_agent('host')}",
    )
    answer = _answer(tmp_path, top)
    here, lane, jar = (
        ("here", None),
        ("block", "blocks/lane.yaml"),
        ("block", "blocks/jar.yaml"),
    )
    expected = {
        "env": ("env", *here, [("duo_env_cfg", "env_cfg")]),
        "host": ("agent", *here, [("host_cfg", "env_cfg.host_cfg_h")]),
    }
    for side in ("left", "right"):
        path = f"env_cfg.{side}_cfg"
        expected |= {
            side: ("env", *lane, [(f"{side}_lane_env_cfg", path)]),
            f"{side}.src": ("env", *jar, [(f"{side}_jar_env_cfg", f"{path}.src_cfg")]),
            f"{side}.src.jb": (
                "agent",
                *jar,
                [(f"{side}_jb_cfg", f"{path}.src_cfg.{side}_jb_cfg")],
            ),
        }
    expected["test"] = ("test", *here, [("duo_test_cfg", "env_cfg.test_cfg")])
    # not here: `snk`, which has no field, and the blocks' `test`
    assert _containers(answer) == expected
    assert answer["tests"] == {
        "t1": {
            "left.src.jb.mode": "slow",
            "right.expect_error": "1",
            "host.idle_cycles": "4",
        }
    }
    # the block asked by itself has its tests' fields
    alone = _load(tmp_path, (tmp_path / "blocks" / "jar.yaml").read_text()).resolved()
    assert alone["configuration"]["tests"] == {"t1": {"test.bursts": "3"}}


def _blocks(*files: object) -> str:
    return f"[{', '.join(f'{{name: b{i}, config: {f}}}' for i, f in enumerate(files))}]"


@pytest.mark.parametrize(
    "links, top, config, says",
    [
        ({}, "ws/top.yaml", "blk/jar.yaml", "blk/jar.yaml"),  # no link
        ({}, "ws/top.yaml", "./blk/../blk/jar.yaml", "blk/jar.yaml"),
        ({"a/b/top.yaml": "ws/top.yaml"}, "a/b/top.yaml", "blk/jar.yaml", None),
        ({"ws/lnk": "far/blk"}, "ws/top.yaml", "lnk/jar.yaml", None),
        ({"ws/lnk.yaml": "ws/blk/jar.yaml"}, "ws/top.yaml", "lnk.yaml", None),
        ({"a/lnk": "ws"}, "a/lnk/top.yaml", "blk/jar.yaml", None),
        ({"a/lnk": "ws"}, "a/lnk/top.yaml", "../far/blk/jar.yaml", None),
        # `..` from a link: not `blk/jar.yaml`, which is another file here
        ({"ws/lnk": "far/blk"}, "ws/top.yaml", "lnk/../blk/jar.yaml", "../far/blk/jar.yaml"),
        ({}, "ws/top.yaml", "{root}/far/blk/jar.yaml", "../far/blk/jar.yaml"),
        # an absolute path, and no relative one that leads there through the link
        ({"lnk": "x/y/ws"}, "lnk/top.yaml", "{root}/far/blk/jar.yaml", "{root}/far/blk/jar.yaml"),
    ],
)  # fmt: skip
@pytest.mark.parametrize("inside", [False, True], ids=["", "from its folder"])
def test_resolve_names_a_block_by_the_path_it_was_loaded_from(
    tmp_path, monkeypatch, links, top, config, says, inside
):
    # Links were followed: a top that is one named its blocks by a path from the
    # folder of the real file, which led nowhere from the folder of the link.
    root = tmp_path.resolve()
    config, says = (t.format(root=root.as_posix()) for t in (config, says or config))
    text = _composition(root, blocks=_blocks(config, config))
    for folder in ("ws", "x/y/ws"):
        _write(root / folder, "top", text)
    for folder in ("ws/blk", "far/blk", "a/b/blk"):
        _write(root / folder, "jar", _text(name="jar"))
    for link, target in links.items():
        (root / link).parent.mkdir(parents=True, exist_ok=True)
        try:
            (root / link).symlink_to(root / target, (root / target).is_dir())
        except (OSError, NotImplementedError):
            pytest.skip("no symbolic links here")
    path = root / top
    if inside:
        monkeypatch.chdir(path.parent)
        path = Path(path.name)
    run = CliRunner().invoke(main, ["resolve", "-c", str(path)])
    assert run.exit_code == 0, run.output
    answer = json.loads(run.stdout)["configuration"]
    files = {c["name"]: c["file"] for c in answer["containers"] if "file" in c}
    if inside and says.startswith(root.as_posix()):
        # the folder one is in has no link in its name: a relative path leads there
        says = "../../../far/blk/jar.yaml"
    assert files == dict.fromkeys(("b0", "b0.jb", "b1", "b1.jb"), says)
    loaded = ProjectConfig.from_yaml(path).subenv_configs["b0"].source_path
    assert (path.parent / says).samefile(loaded)


def test_resolve_names_a_block_of_a_block_that_is_a_link(tmp_path):
    lane = _composition(tmp_path, blocks=_blocks("../blk/jar.yaml", "../blk/jar.yaml"))
    _write(tmp_path / "far/lane", "lane", lane.replace("name: duo", "name: lane"))
    _write(tmp_path / "far/blk", "jar", _text(name="jar"))
    top = _composition(tmp_path, blocks=_blocks("lnk/lane.yaml", "lnk/lane.yaml"))
    path = _write(tmp_path / "ws", "top", top)
    try:
        (tmp_path / "ws/lnk").symlink_to(tmp_path / "far/lane", True)
    except (OSError, NotImplementedError):
        pytest.skip("no symbolic links here")
    answer = ProjectConfig.from_yaml(path).resolved()["configuration"]
    files = {c["name"]: c.get("file") for c in answer["containers"]}
    assert files["b0"] == files["b1"] == "lnk/lane.yaml"
    assert files["b0.b1"] == files["b1.b0.jb"] == "../far/blk/jar.yaml"


def test_a_composition_without_fields_of_its_own_answers_for_its_blocks(tmp_path):
    def keys(block: str) -> set[str]:
        top = _composition(tmp_path, blocks=_blocks("b.yaml", "b.yaml"), bench="")
        _write(tmp_path, "b", block)
        return set(_load(tmp_path, top).resolved())

    # a block's `test` fields are not in this bench: its tests do not run here
    only_test = "knobs: {test: [{name: bursts, width: 8, default: 1}]}\n"
    assert "configuration" not in keys(_text(_agent(knobs=""), bench=only_test))
    assert "configuration" in keys(_text(bench=only_test))


def test_resolve_has_one_object_for_each_copy(tmp_path):
    replicas = _agent().replace("    ports:", "    replicas: 3\n    ports:")
    text = _text(replicas, test="{jb.mode: slow}").replace(
        "reset: '', combinational: true}", "reset: rst_n}\nreset: {external: true}"
    )
    assert _containers(_answer(tmp_path / "a", text))["jb"][3] == [
        ("jb_cfg", f"env_cfg.jb_{i}_cfg") for i in range(3)
    ]
    sizes = "    parameters: [{name: W, default: 8}]\n    instances:\n"
    sizes += "      - {name: io8}\n      - {name: io16, values: {W: 16}}\n"
    sizes = _agent().replace("    ports:", f"{sizes}    ports:")
    sizes = sizes.replace("width: 8}]\n", "width_param: W}]\n")
    answer = _answer(tmp_path / "b", _text(sizes, test="{jb.mode: slow}"))
    assert _containers(answer)["jb"][3] == [
        ("jb_cfg#(8)", "env_cfg.io8_cfg"),
        ("jb_cfg#(16)", "env_cfg.io16_cfg"),
    ]


def test_resolve_of_a_vip_and_of_its_consumers(tmp_path):
    agent = _agent().replace(
        "    ports:", "    parameters: [{name: W, default: 8}]\n    ports:"
    )
    vip = f"project: {{name: v, version: 1.0.0}}\nkind: vip\nlayout: packaged\nagents:\n{agent}"
    cfg = _load(tmp_path, vip)
    Generator(cfg).generate_all(tmp_path / "vip", backup=False)
    ships = cfg.resolved()["configuration"]
    assert (ships["settable"], ships["tests"]) == (False, {})
    # nothing is made of the class there
    assert _containers(ships) == {"jb": ("agent", "here", None, [("jb_cfg", None)])}

    use = "  - {name: jb, from_vip: vip/v.qvip}\n"
    text = _text(use, test="{jb.mode: slow}", head="layout: packaged\n")
    answer = _answer(tmp_path, text, tmp_path / "vip")
    assert _containers(answer)["jb"] == (
        "agent",
        "vip",
        None,
        [("jb_cfg#(8)", "env_cfg.jb_cfg")],
    )
    assert answer["containers"][1]["fields"] == ships["containers"][0]["fields"]
    # a block that takes it from the VIP does not declare it either
    _write(tmp_path, "one", text.replace("name: duo", "name: one"))
    _write(tmp_path, "jar2", _text(_agent("ka", ""), bench="", name="jar2"))
    blocks = "[{name: left, config: one.yaml}, {name: right, config: jar2.yaml}]"
    top = _composition(tmp_path, "{left.jb.mode: slow}", blocks)
    shutil.rmtree(tmp_path / "gen")
    answer = _answer(tmp_path, top, tmp_path / "vip")
    assert _containers(answer)["left.jb"][1:3] == ("vip", None)
    assert _containers(answer)["left"][1:3] == ("block", "one.yaml")


_EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


@pytest.mark.parametrize(
    "name, vip",
    [
        ("regfile", ""),
        ("dsoc", ""),
        ("f2_con", "f2_iovip"),
        ("f2_selftest", "f2_iovip"),
    ],
)
def test_resolve_agrees_with_the_examples(name, vip):
    cfg = ProjectConfig.from_yaml(_EXAMPLES / name / f"{name}.yaml")
    folders = [_EXAMPLES / n / "gen" for n in (name, vip) if n]
    assert _agrees(cfg, *folders)["settable"]
