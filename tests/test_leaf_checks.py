"""The leaf-level holes: names, widths and lists whose output could never compile.

Up to 1.8.0 each of these configurations validated and `generate` exited 0 with
SystemVerilog no compiler accepts: an agent `my-agent` (`class my-agent_driver`),
a test or an interface named with a hyphen or a reserved word, a port `input` or
`9dout`, a port declared twice in one agent, a port named `clk` (every agent
interface takes its clock as `clk`), `analysis.coverage: [a, a]` (the collector
declared twice), an agent parameter of type `banana`, `project.imports: ['9bad
pkg']`. `width: 0` and `width: -3` generated a 1-bit port. Each is refused now,
at validation (the pydantic model, so `resolve` and every entry point refuse it
too), with what to write instead.

And a bench whose agents are all passive generated a test that started a
sequence on a sequencer a passive agent never creates; it now lets the DUT run,
as a responder-only bench does.

The other half is what must NOT be refused: a name that only ever starts a
generated name (an instance, a subenv namespace, a subsystem top's or a
selftest's `dut.name`, an `unverified_ports` entry) keeps the short list of
reserved words it was always checked against, because `large_agnt` compiles.
"""

import copy

import pytest
import yaml
from pydantic import ValidationError

from quick_uvm.generator import Generator
from quick_uvm.models import (
    _SV_KEYWORDS,
    _SV_KEYWORDS_BASE,
    ProjectConfig,
    SubenvConfig,
)

_BASE = {
    "project": {"name": "t", "author": "x"},
    "dut": {"name": "d", "clock": "clk", "reset": "rst_n"},
    "reset": {"external": True},
    "agents": [
        {
            "name": "a",
            "interface": "a_if",
            "sequence_item": "a_item",
            "ports": {
                "inputs": [{"name": "din", "width": 8}],
                "outputs": [{"name": "dout", "width": 8}],
            },
        }
    ],
    "tests": [{"name": "t1"}],
}


def _cfg(edit=None):
    c = copy.deepcopy(_BASE)
    if edit:
        edit(c)
    return c


def _agent(c):
    return c["agents"][0]


def _refused(edit, *words):
    with pytest.raises(ValidationError) as e:
        ProjectConfig.model_validate(_cfg(edit))
    text = str(e.value)
    for w in words:
        assert w in text, f"{w!r} not in: {text}"


def _accepted(edit):
    return ProjectConfig.model_validate(_cfg(edit))


def _set(*path_and_value):
    *path, value = path_and_value

    def edit(c):
        o = c
        for k in path[:-1]:
            o = o[k]
        o[path[-1]] = value

    return edit


def _inputs(ports):
    return _set("agents", 0, "ports", "inputs", ports)


# --- names --------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["my-agent", "9a", "a$b", "a.b"])
def test_agent_name_must_start_an_identifier(name):
    _refused(_set("agents", 0, "name", name), "agent name", name)


@pytest.mark.parametrize("name", ["int", "begin", "input"])
def test_agent_name_may_be_a_reserved_word(name):
    # it is only ever a prefix: `int_driver`, `begin_agnt` are legal
    _accepted(_set("agents", 0, "name", name))


def test_agent_named_uvm_would_redefine_uvms_classes():
    # `class uvm_agent extends uvm_agent`, `class uvm_driver extends uvm_driver #(..)`
    _refused(_set("agents", 0, "name", "uvm"), "agent name 'uvm'", "uvm_agent")
    _accepted(_set("agents", 0, "name", "uvm_x"))
    _accepted(_set("agents", 0, "name", "Uvm"))


def test_dut_named_uvm_would_redefine_uvms_env():
    # `class uvm_env extends uvm_env`
    _refused(_set("dut", "name", "uvm"), "dut name 'uvm'", "uvm_env")
    _accepted(_set("dut", "name", "uvm_core"))


@pytest.mark.parametrize("name", ["din\n", "din\r\n"])
def test_a_trailing_line_break_is_not_part_of_an_identifier(name):
    # `$` in a regex also matches before a final line break
    _refused(_inputs([{"name": name, "width": 8}]), "port name")
    _refused(_set("tests", 0, "name", "t1\n"), "test name")
    _refused(_set("dut", "name", "d\n"), "dut name")


@pytest.mark.parametrize("name", ["a-if", "9if", "wire", "interface"])
def test_interface_name_is_an_identifier(name):
    _refused(_set("agents", 0, "interface", name), "interface name", name)


@pytest.mark.parametrize("name", ["a-item", "class", "sequence"])
def test_sequence_item_name_is_an_identifier(name):
    _refused(_set("agents", 0, "sequence_item", name), "sequence_item name", name)


@pytest.mark.parametrize("name", ["my-test", "9t", "int", "new"])
def test_test_name_is_an_identifier(name):
    _refused(_set("tests", 0, "name", name), "test name", name)


@pytest.mark.parametrize("name", ["input", "output", "9dout", "a-b", "new", "sequence"])
def test_port_name_is_an_identifier(name):
    _refused(_inputs([{"name": name, "width": 8}]), "port name", name)


def test_inout_port_name_is_an_identifier():
    def edit(c):
        _agent(c)["ports"]["inouts"] = [{"name": "inout", "width": 1}]

    _refused(edit, "port name", "inout")


@pytest.mark.parametrize("pkg", ["9bad pkg", "int", "a-b"])
def test_imports_are_package_names(pkg):
    _refused(lambda c: c["project"].update(imports=[pkg]), "project.imports", pkg)


def test_imports_with_wildcard_teach_the_form():
    _refused(
        lambda c: c["project"].update(imports=["p::*"]), "write the package name only"
    )


def test_imports_accept_a_package_name():
    _accepted(lambda c: c["project"].update(imports=["my_pkg"]))


# --- the full keyword list --------------------------------------------------------


@pytest.mark.parametrize(
    "word", ["input", "output", "inout", "sequence", "property", "new", "this"]
)
def test_keywords_include_the_whole_standard(word):
    assert word in _SV_KEYWORDS


def test_keywords_still_include_the_local_additions():
    # `option` is not a reserved word, but a covergroup member a bin must not shadow
    assert "option" in _SV_KEYWORDS


# --- a name that only starts a generated name keeps the list it always had ----------------
#
# `small` / `large` as two instances of one agent are `small_agnt` / `large_agnt`;
# a subsystem top `design` is `design_env`. Their output compiled, so the words the
# list gained must not reach them — and the words it always had still do.


def test_the_added_words_are_added():
    for word in ("small", "large", "design", "priority", "table", "instance"):
        assert word in _SV_KEYWORDS and word not in _SV_KEYWORDS_BASE
    assert "module" in _SV_KEYWORDS_BASE


def _instances(*names):
    def edit(c):
        _agent(c)["parameters"] = [{"name": "W", "default": 8}]
        _agent(c)["instances"] = [{"name": n, "values": {"W": 8}} for n in names]

    return edit


def test_instance_names_keep_the_short_list():
    _accepted(_instances("small", "large"))
    _refused(_instances("module", "ok"), "instance name 'module'", "reserved word")
    _refused(_instances("io-8", "ok"), "instance name 'io-8'")


def test_subenv_namespace_keeps_the_short_list():
    SubenvConfig(name="a", config="a.yaml", namespace="design")
    with pytest.raises(ValidationError, match="reserved word"):
        SubenvConfig(name="a", config="a.yaml", namespace="module")
    # the subenv's own name is a handle in the top's env (`add_env design;`)
    with pytest.raises(ValidationError, match="subenv name 'design'"):
        SubenvConfig(name="design", config="a.yaml")


def test_unverified_ports_keep_the_short_list():
    # a waived port is written nowhere in the bench
    _accepted(lambda c: c["dut"].update(unverified_ports=["priority"]))
    _refused(
        lambda c: c["dut"].update(unverified_ports=["module"]),
        "unverified_ports entry 'module'",
    )


def test_dut_name_is_a_module_name_on_a_bench_that_instantiates_it():
    # `module design (` in the stub, `design dut_inst (` in the top
    _refused(_set("dut", "name", "design"), "dut name 'design'", "reserved word")
    _refused(_set("dut", "name", "module"), "dut name 'module'", "reserved word")


def test_dut_name_is_only_a_prefix_on_a_subsystem_top():
    # `design_env`, `design_vseq`, `design_test_pkg` — never `design` alone
    top = {
        "project": {"name": "t", "author": "x"},
        "layout": "packaged",
        "dut": {"name": "design", "clock": "clk", "reset": "", "combinational": True},
        "subenvs": [
            {"name": "a", "config": "a.yaml"},
            {"name": "b", "config": "b.yaml"},
        ],
        "tests": [{"name": "t1"}],
    }
    ProjectConfig.model_validate(top)
    top["dut"]["name"] = "module"
    with pytest.raises(ValidationError, match="dut name 'module'"):
        ProjectConfig.model_validate(top)


def test_dut_name_is_only_a_prefix_on_a_selftest():
    def edit(c):
        c.update(kind="selftest", layout="packaged")
        c["dut"]["name"] = "design"

    _accepted(edit)


# --- widths ---------------------------------------------------------------------------


@pytest.mark.parametrize("width", [0, -3])
def test_port_width_is_at_least_one(width):
    _refused(_inputs([{"name": "din", "width": width}]), "width must be >= 1")


def test_probe_width_is_at_least_one():
    _refused(
        lambda c: c.update(probes=[{"name": "pr", "path": "x", "width": 0}]),
        "probe 'pr'",
        "width must be >= 1",
    )


# --- one declaration per port ------------------------------------------------------------


def test_port_twice_in_inputs():
    _refused(
        _inputs([{"name": "din", "width": 8}, {"name": "din", "width": 4}]),
        "declared twice in `inputs`",
    )


def test_port_twice_in_outputs():
    def edit(c):
        _agent(c)["ports"]["outputs"] = [
            {"name": "q", "width": 1},
            {"name": "q", "width": 2},
        ]

    _refused(edit, "declared twice in `outputs`")


def test_port_in_inputs_and_outputs_keeps_its_own_message():
    # refused before this change, with advice that is not "keep one entry"
    def edit(c):
        _agent(c)["ports"]["outputs"] = [{"name": "din", "width": 8}]

    _refused(edit, "appear in both inputs and outputs", "'_in'/'_out' suffix")


def test_port_twice_in_inouts():
    def edit(c):
        _agent(c)["ports"]["inouts"] = [
            {"name": "io", "width": 1},
            {"name": "io", "width": 1},
        ]

    _refused(edit, "declared twice in `inouts`")


@pytest.mark.parametrize("kind", ["inputs", "outputs", "inouts"])
def test_port_named_clk(kind):
    def edit(c):
        _agent(c)["ports"].setdefault(kind, []).append({"name": "clk", "width": 1})

    _refused(edit, "a port named 'clk'")


@pytest.mark.parametrize("kind", ["inputs", "outputs", "inouts"])
def test_port_named_like_the_interfaces_clocking_block(kind):
    # `logic cb1;` next to `clocking cb1 @(posedge clk);`
    def edit(c):
        _agent(c)["ports"].setdefault(kind, []).append({"name": "cb1", "width": 1})

    _refused(edit, "a port named 'cb1'")
    _accepted(_inputs([{"name": "cb", "width": 1}]))


# --- analysis.coverage ---------------------------------------------------------------------


def test_coverage_entry_twice():
    _refused(
        lambda c: c.update(analysis={"coverage": ["a", "a"]}), "names agent 'a' twice"
    )


def test_coverage_rich_and_bare_entry_for_one_agent():
    _refused(
        lambda c: c.update(
            analysis={
                "coverage": [{"agent": "a", "coverpoints": [{"field": "din"}]}, "a"]
            }
        ),
        "names agent 'a' twice",
    )


# --- an agent parameter's type -----------------------------------------------------------


def _param(type_):
    return lambda c: _agent(c).update(
        parameters=[{"name": "W", "type": type_, "default": 8}]
    )


@pytest.mark.parametrize(
    "type_",
    [
        "int",
        "int unsigned",
        "integer",
        "longint",
        "shortint signed",
        "byte",
        "time",
        "bit",
        "logic [15:0]",
        "logic signed [W-1:0]",
        "bit[7:0]",
        "reg",
        "my_pkg::width_t",
        # everything below compiled before the check and still must
        "real",
        "shortreal",
        "realtime",
        "logic [1:0][7:0]",
        "logic [$clog2(N)-1:0]",
        "signed [7:0]",
        "unsigned",
        "[7:0]",
        "",
        "$unit::width_t",
        "my_pkg::cls::width_t",
        "my_pkg::cls#(8)::width_t",
        "my_pkg::width_t [3:0]",
    ],
)
def test_param_type_accepted(type_):
    def edit(c):
        _param(type_)(c)
        if type_ in ("bit", "reg"):
            _agent(c)["parameters"][0]["default"] = 1  # one bit holds no 8

    _accepted(edit)


@pytest.mark.parametrize(
    "type_",
    [
        "banana",
        "width_t",
        "itn",
        "int [7:0]",
        "string",
        "chandle",
        "event",
        "type",
        "wire",
        "p::",
        "::width_t",
        "int::x",
        "my_pkg::int",
        "logic banana",
        "bit [7:0];",
        "bit [7:0); endinterface //]",
    ],
)
def test_param_type_refused(type_):
    _refused(_param(type_), "parameter 'W'", "pkg::width_t")


# --- a bench where every agent is passive ------------------------------------------------------


def _test_body(tmp_path, cfg):
    Generator(ProjectConfig.model_validate(cfg)).generate_all(tmp_path, backup=False)
    text = (tmp_path / "t1.svh").read_text()
    return text[text.index("task run_phase") : text.index("endtask")]


def test_passive_only_bench_lets_the_dut_run(tmp_path):
    body = _test_body(tmp_path, _cfg(_set("agents", 0, "active", False)))
    assert ".start(" not in body
    assert "passive bench: letting the DUT run" in body
    assert "repeat (100) @(posedge env_cfg.a_cfg.vif.clk);" in body


def _fields(tmp_path):
    """The agent-config fields the generated env config declares."""
    text = (tmp_path / "d_env_cfg.svh").read_text()
    return [ln.split()[-1].rstrip(";") for ln in text.splitlines() if "_cfg;" in ln]


def test_passive_only_bench_with_replicas_waits_on_a_field_that_exists(tmp_path):
    # the env config of a replicated agent has `a_0_cfg`, `a_1_cfg` — no `a_cfg`
    def edit(c):
        _agent(c).update(active=False, replicas=2)

    body = _test_body(tmp_path, _cfg(edit))
    assert ".start(" not in body
    assert "repeat (100) @(posedge env_cfg.a_0_cfg.vif.clk);" in body
    assert _fields(tmp_path) == ["a_0_cfg", "a_1_cfg"]


def test_passive_only_bench_with_instances_waits_on_a_field_that_exists(tmp_path):
    def edit(c):
        _instances("io8", "io16")(c)
        _agent(c)["active"] = False

    body = _test_body(tmp_path, _cfg(edit))
    assert ".start(" not in body
    assert "repeat (100) @(posedge env_cfg.io8_cfg.vif.clk);" in body
    assert _fields(tmp_path) == ["io8_cfg", "io16_cfg"]


def test_passive_only_is_not_responder_only(tmp_path):
    # `responder_only` is read by other rules (`per_test_items`, and through it the
    # default sequence's file): a passive bench must not change what they answer.
    # Only the tests' run_phase knows a bench is passive.
    def two_counts(c):
        c["tests"] = [{"name": "t1", "num_items": 5}, {"name": "t2", "num_items": 9}]

    def passive(c):
        two_counts(c)
        _agent(c)["active"] = False

    cfg = _accepted(passive)
    assert cfg.passive_only and not cfg.responder_only
    assert cfg.per_test_items and _accepted(two_counts).per_test_items

    out = {}
    for name, edit in (("active", two_counts), ("passive", passive)):
        d = tmp_path / name
        Generator(ProjectConfig.model_validate(_cfg(edit))).generate_all(
            d, backup=False
        )
        out[name] = {
            p.name: p.read_text() for p in d.iterdir() if p.suffix in (".sv", ".svh")
        }
    # what differs is what `active: false` always changed (the agent's own files:
    # no driver output, a sampling clocking block) and, now, the tests
    assert out["passive"]["a_seq.svh"] == out["active"]["a_seq.svh"]
    assert out["passive"]["t1.svh"] != out["active"]["t1.svh"]


def test_a_reactive_bench_is_worded_as_before(tmp_path):
    # the control for the wording: a responder-only bench is not "passive"
    def edit(c):
        _agent(c)["ports"]["outputs"].append({"name": "req", "width": 1})
        _agent(c).update(mode="responder", request_valid="req")

    body = _test_body(tmp_path, _cfg(edit))
    assert "reactive bench: letting the DUT run" in body
    assert "passive" not in body
    assert "repeat (100) @(posedge env_cfg.a_cfg.vif.clk);" in body


# --- ... and a reset that only a passive agent could drive --------------------------------------


def _passive_with_reset_port(c):
    c.pop("reset")
    _agent(c)["active"] = False
    _agent(c)["ports"]["inputs"].append({"name": "rst_n", "width": 1})


def _load(tmp_path, cfg, **kw):
    path = tmp_path / "c.yaml"
    path.write_text(yaml.safe_dump(cfg, sort_keys=False))
    return ProjectConfig.from_yaml(path, **kw)


def test_passive_only_bench_whose_reset_is_an_agent_port_is_refused(tmp_path):
    # the tests wait instead of starting a sequence on a null sequencer, so a
    # reset nobody drives would float through a run that ends green
    with pytest.raises(ValueError, match="driven by nobody") as e:
        _load(tmp_path, _cfg(_passive_with_reset_port))
    assert "'rst_n' is a port of agent 'a'" in str(e.value)


def test_passive_only_bench_whose_reset_is_a_reset_port_is_refused(tmp_path):
    def edit(c):
        c.pop("reset")
        c["dut"]["reset"] = "arst"
        _agent(c).update(active=False, reset_port="arst")
        _agent(c)["ports"]["inputs"].append({"name": "arst", "width": 1})

    with pytest.raises(ValueError, match="driven by nobody") as e:
        _load(tmp_path, _cfg(edit))
    assert "Remove `reset_port` and the port 'arst'" in str(e.value)


def test_that_reset_rule_is_about_the_generated_bench_only(tmp_path):
    # the same block composed in a subsystem may take the port from another block
    _load(tmp_path, _cfg(_passive_with_reset_port), _child=True)
    _accepted(_passive_with_reset_port)


def test_an_active_agent_may_drive_the_reset(tmp_path):
    def edit(c):
        _passive_with_reset_port(c)
        _agent(c)["active"] = True

    _load(tmp_path, _cfg(edit))


def test_passive_only_bench_with_a_top_driven_reset_loads(tmp_path):
    _load(tmp_path, _cfg(_set("agents", 0, "active", False)))


def test_active_bench_still_starts_its_sequence(tmp_path):
    # the control: the same bench with the agent active
    body = _test_body(tmp_path, _cfg())
    assert "seq.start(e.a_agnt.sqr);" in body
    assert "letting the DUT run" not in body
