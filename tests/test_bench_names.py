"""Names of an ordinary bench that become one in the generated code, or that hide a
class where the code says `<class>::`. `generate` exited 0 on each, and the bench did
not compile. `LEGAL` holds the neighbours that do compile, and must load."""

import re

import pytest

from quick_uvm.models import ProjectConfig

HEAD = """project: {name: p}
dut: {name: b, clock: clk, reset: rst_n}
reset: {external: true}
"""
TESTS = "tests: [{name: t1}]\n"
NO_AUTO = "auto_virtual_sequences: false\n" + TESTS
_PARAM = ", parameters: [{name: %s, default: 8}]"
MACROS = ", seq_item_style: field_macros"


def _agent(name, p, extra="", item=None, interface=None, ports=None):
    ports = ports or (
        f"{{inputs: [{{name: {p}d, width: 8}}], outputs: [{{name: {p}q, width: 8}}]}}"
    )
    return (
        f"  - {{name: {name}, interface: {interface or name + '_if'}, "
        f"sequence_item: {item or name + '_item'}, ports: {ports}{extra}}}\n"
    )


def _two(extra="", ports2=None, **kw):
    first = "agents:\n" + _agent("ag", "a", extra, **kw)
    return first + _agent("bg", "b", ports=ports2)


def _one(extra="", **kw):
    return "agents:\n" + _agent("ag", "a", extra, **kw)


def _scoreboard(name):
    return f"analysis: {{scoreboards: [{{name: {name}, source: ag}}]}}\n"


def _library(name):
    return f", sequences: [{{name: {name}}}]"


def _virtual(step):
    return (
        "virtual_sequences: [{name: v1, body: ["
        f"{{agent: ag, sequence: {step}}}, {{agent: bg, sequence: bg_seq}}]}}]\n"
    )


def _runs(name):
    return f"tests: [{{name: t1, sequence: {{agent: ag, name: {name}}}}}]\n"


def _port(name, extra="", side="in"):
    a, b = (name, "q") if side == "in" else ("d", name)
    ports = f"{{inputs: [{{name: {a}, width: 8}}], outputs: [{{name: {b}, width: 8}}]}}"
    return _one(extra, ports=ports) + TESTS


def _parameter(name, extra=""):
    p = f", parameters: [{{name: {name}, default: 8}}]{extra}"
    return _one(p) + "auto_virtual_sequences: false\n" + TESTS


def _response(name):
    """A two-stream scoreboard; the request has the other of the two names."""
    other = {"compare": "copy", "copy": "compare"}[name]
    first = _agent("ag", "a", ports=f"{{inputs: [{{name: {other}}}], outputs: []}}")
    second = _agent("bg", "b", ports=f"{{inputs: [], outputs: [{{name: {name}}}]}}")
    board = "analysis: {scoreboards: [{name: s, source: ag, monitor: bg}]}\n"
    return "agents:\n" + first + second + board + TESTS


def _responder(respond, port="rdata", item=None, extra=""):
    ports = (
        f"{{inputs: [{{name: gnt}}, {{name: {port}, width: 8}}], "
        "outputs: [{name: rv}, {name: addr, width: 8}]}"
    )
    mode = f", mode: responder, request_valid: rv, respond: {respond}{extra}"
    return "agents:\n" + _agent("mem", "m", mode, item=item, ports=ports)


def _pipelined(item, policy="priority", extra=""):
    more = f", reorder_by: addr, reorder_policy: {policy}{extra}"
    return _responder("pipelined", item=item, extra=more) + NO_AUTO


def _nested(step):
    return (
        _one(
            f", sequences: [{{name: {step}}}, {{name: n1, kind: nested, steps: [{step}]}}]"
        )
        + TESTS
    )


def _reset(agents):
    """The agent drives the DUT's reset: no `reset: {external: true}`."""
    return "# agent-driven reset\n" + agents + TESTS


RST_TR = "{inputs: [{name: rst_n}, {name: tr}], outputs: [{name: q}]}"
STRUCT = (
    "{inputs: [{name: s, struct: [{name: k, width: 1, enum: {idle: 0, burst: 1}}]}], "
    "outputs: [{name: q}]}"
)
BURST = (
    "{inputs: [{name: d, width: 1, enum: {idle: 0, burst: 1}}], outputs: [{name: q}]}"
)
STEPS = MACROS + ", sequences: [{name: s1, kind: incrementing, field: tr}]"

REFUSED = {
    "'ag_agnt'": _two() + _scoreboard("ag_agnt") + TESTS,
    "'env_cfg'": _two() + _scoreboard("env_cfg") + TESTS,
    "'vsqr'": _two() + _scoreboard("vsqr") + TESTS,
    "name 'env_cfg'": "agents:\n" + _agent("env", "a") + TESTS,
    "'bg_seq2'": _two(_library("bg_seq2")) + _virtual("bg_seq2") + TESTS,
    "'ag_seq1'": _two(_library("ag_seq1")) + _virtual("ag_seq1") + TESTS,
    "'dut_inst'": _two(interface="dut") + TESTS,
    "'seq'": _two(_library("seq")) + _runs("seq"),
    "name 'env_cfg', which": _two(_library("env_cfg")) + _runs("env_cfg"),
    "'factory'": _two(_library("factory")) + _runs("factory"),
    # the argument of the test's run_phase
    "sequence 'phase'": _two(_library("phase")) + _runs("phase"),
    "virtual sequence 'phase'": _two()
    + _virtual("ag_seq").replace("v1", "phase")
    + "tests: [{name: t1, vseq: phase}]\n",
    "'burst'": _one(_library("burst"), ports=BURST) + TESTS,
    "value 'burst' of port 's'": _one(_library("burst"), ports=STRUCT) + TESTS,
    "typedef 's_k_e' of port 's'": _one(_library("s_k_e"), ports=STRUCT) + TESTS,
    "'step_0'": _one(
        ", sequences: [{name: step_0}, {name: n1, kind: nested, steps: [step_0]}]"
    )
    + TESTS,
    "'e'": _two(_library("e")) + _runs("e"),
    "'p_sequencer'": _two(_library("p_sequencer")) + _virtual("p_sequencer") + TESTS,
    "virtual sequence 'seq'": _two()
    + _virtual("ag_seq").replace("v1", "seq")
    + "tests: [{name: t1, vseq: seq}]\n",
    "'ag_cfg'": _two() + _scoreboard("ag_cfg") + TESTS,
    "'b_scoreboard'": _two() + _scoreboard("b_scoreboard") + TESTS,
    "'b_probe_monitor'": _two()
    + _scoreboard("b_probe_monitor")
    + "probes: [{name: st, path: x, width: 2, coverage: true}]\n"
    + TESTS,
    "port 'tr' of": _port("tr", STEPS),
    **{f"'{n}'": _two(item=n) + TESTS for n in "tr t cfg vif ap req rsp".split()},
    **{f"'{n}' ": _two(item=n) + TESTS for n in ("extr", "results_ap", "m_sequencer")},
    "name 'count'": _two(item="count")
    + "tests: [{name: t1}, {name: t2, num_items: 7}]",
    **{
        f"name '{n}'": _responder(mode, item=n) + TESTS
        for n, mode in (("request_ap", "on_request"),)
    },
    # `req`, `rsp`: UVM's members of the default sequence, which creates the item
    **{
        f"sequence_item '{n}'": _responder(mode, item=n) + TESTS
        for n, mode in (("req", "combinational"), ("rsp", "prefetch"))
    },
    **{
        f"sequence_item '{n}' ": _two(item=n) + TESTS
        for n in "print status type_id".split()
    },
    **{
        f"sequence_item '{n}':": _two(item=n) + TESTS
        for n in ("write", "predict", "sample_dut")
    },
    **{  # members of every item that UVM calls on it
        f"port '{n}'  ": _port(n)
        for n in "set_name get_full_name uvm_report_info get_sequence_id".split()
    },
    **{f"port '{n}'": _port(n) for n in "copy compare randomize create".split()},
    **{f"port '{n}' ": _port(n) for n in ("type_id", "srandom", "convert2string")},
    "port 'compare' of agent 'bg' would": _response("compare"),
    "port 'copy' of agent 'mem'": _responder("on_request", port="copy") + TESTS,
    "port 'tr' of agent 'ag'": _reset("agents:\n" + _agent("ag", "a", ports=RST_TR)),
    "port 'do_copy'": _port("do_copy", side="out"),
    "port 'get_type_name'": _port("get_type_name", MACROS, "out"),
    **{
        f"parameter '{n}'": _parameter(n)
        for n in "tr t cfg vif ap cg phase drv mon clk cb1 rst_n ad aq name "
        "seq_item_port is_active sqr type_id".split()
    },
    "parameter 'ag_driver'": _parameter("ag_driver"),
    "parameter 'ag_item'": _parameter("ag_item"),
    "parameter 's1'": _parameter("s1", _library("s1")),
    # a responder that no scoreboard asks about
    "port 'copy' of agent 'mem' would": _two()
    + _responder("on_request", port="copy").removeprefix("agents:\n")
    + _scoreboard("sbd")
    + TESTS,
    **{
        f"name '{n}', which the generated mem_responder_seq": _pipelined(n)
        for n in "in_req id_q outstanding ready pick p_sequencer".split()
    },
    "name 'm_last_id'": _pipelined("m_last_id", policy="round_robin"),
    "name 'count', which the generated s1": _two(_library("s1"), item="count") + TESTS,
    "parameter 'step_1'": _parameter(
        "step_1", ", sequences: [{name: s}, {name: n, kind: nested, steps: [s, s]}]"
    ),
    "parameter 'rhs'": _parameter("rhs"),
    **{
        f"parameter '{n}' of agent 'mem'": _responder(mode, extra=_PARAM % n) + NO_AUTO
        for n, mode in (
            ("request_fifo", "on_request"),
            ("m_req_seen", "on_request"),
            ("m_responses", "combinational"),
            ("mon_cb", "combinational"),
            ("m_t0", "prefetch"),
            ("responder", "prefetch"),
            ("mem_responder_seq", "prefetch"),
        )
    },
    **{
        f"parameter '{n}'": _pipelined(None, extra=_PARAM % n)
        for n in "m_answered m_open m_due settle request_accepted m_taken settle_counted".split()
    },
}
MEMBERS = {  # of every sequence, from UVM or its own: what `<name>` is
    "variable": "req rsp m_sequencer starting_phase response_queue events",
    "method": "body start pre_body start_item do_item print copy get_name randomize "
    "uvm_report_info get_sequence set_local num_sequences",
    "type": "type_id sequencer_t",
}
for kind, names in MEMBERS.items():
    for n in names.split():
        text = _two(_library(n)) + TESTS
        REFUSED[f"agent 'ag': sequence '{n}': `{n}` is a {kind} "] = text
        if n != "do_item":
            text = _two() + _virtual("ag_seq").replace("v1", n)
            text += f"tests: [{{name: t1, vseq: {n}}}]\n"
            REFUSED[f"virtual sequence '{n}': `{n}` is a {kind} "] = text


def _valued(name):
    """A value of an `enum:` port of agent 'ag', beside an agent 'bg'."""
    return _two(ports=BURST.replace("burst", name)) + _scoreboard("sbd") + TESTS


# a member of every test: the test that has the name, or starts what has it
for n in "e env_cfg factory print run copy build_phase status lookup type_id".split():
    REFUSED[f"test '{n}': `{n}` is a member "] = _two() + f"tests: [{{name: {n}}}]\n"
for n in "build_phase run status lookup report set_config_int".split():
    REFUSED[f"sequence '{n}': test 't1' starts it"] = _two(_library(n)) + _runs(n)
    text = _two() + _virtual("ag_seq").replace("v1", n)
    text += f"tests: [{{name: t1, vseq: {n}}}]\n"
    REFUSED[f"virtual sequence '{n}': test 't1' starts it"] = text
RAL = "register_model: {block: blk, package: p_pkg, bus_agent: ag, coverage: false}\n"
for key, n in (
    ("block", "lookup"),
    ("adapter", "print"),
    ("adapter", "reg2bus"),
    ("frontdoor", "status"),
    ("frontdoor", "body"),
):
    text = RAL.replace("block: blk", f"block: {n}")
    if key != "block":
        text = RAL.replace("bus_agent", f"{key}: {n}, bus_agent")
    REFUSED[f"register_model.{key} '{n}'"] = _two() + text + TESTS
# the block's class comes from the user's package, next to the ones the bench makes
CLASH = {
    "ag_seq": "the default sequence of agent 'ag' is a class",
    "ag_driver": "a class of agent 'ag' is a class",
    "ag_cfg": "a class of agent 'ag' is a class",
    "t1": "test 't1' is a class",
    "lib": "sequence 'lib' is a class",
    "v1": "virtual sequence 'v1' is a class",
    "b_env": "the class 'b_env' of the environment is a class",
    "b_base_test": "the class 'b_base_test' of the environment is a class",
    "reg_test": "the class 'reg_test' of the environment is a class",
}
for n, whose in CLASH.items():
    text = (
        _two(_library("lib"))
        + _virtual("lib")
        + RAL.replace("block: blk", f"block: {n}")
    )
    REFUSED[f"register_model.block '{n}': {whose} of that name too"] = text + TESTS
# and next to the types and the values of the items' `enum:` ports
for n, whose in {
    "burst": "the `enum:` value 'burst' of port 'd' of agent 'ag'",
    "d_e": "the typedef 'd_e' of port 'd' of agent 'ag'",
}.items():
    text = _two(ports=BURST) + RAL.replace("block: blk", f"block: {n}") + TESTS
    REFUSED[f"{whose} has the name of `register_model.block`: the "] = text
TWO = "{inputs: [{name: d, width: 1, enum: {idle: 0, burst: 1}}, "
TWO += "{name: q, width: 1, enum: {lo: 0, hi: 1}}], outputs: [{name: o}]}"
for n in ("d_e", "q_e"):
    text = _one(ports=TWO.replace("burst", n)) + TESTS
    REFUSED[f"value '{n}' of agent 'ag', port 'd' (`d_e`) has the name of"] = text
REFUSED |= {f"value 'ag_{s}'": _valued(f"ag_{s}") for s in "driver cov cfg".split()}
LEGAL = {
    "control": _two() + _scoreboard("sbd") + TESTS,
    "a scoreboard agnt": _two() + _scoreboard("agnt") + TESTS,
    "a scoreboard with an agent's name": _two() + _scoreboard("ag") + TESTS,
    "a library sequence ag_seq9": _two(_library("ag_seq9"))
    + _virtual("ag_seq9")
    + TESTS,
    "a library sequence seq that no test starts": _two(_library("seq")) + TESTS,
    "a library sequence phase that no test starts": _two(_library("phase"))
    + _virtual("phase")
    + "tests: [{name: t1, vseq: v1}]\n",
    "a nested step phase": _nested("phase"),
    "a test seq": _two() + "tests: [{name: seq}]\n",
    "a port tr": _port("tr"),
    "a port tr, macros": _port("tr", MACROS),
    "a port tr, macros, random": _port("tr", MACROS + _library("s1")),
    "ports of the monitor's names": _port("vif") + "",
    "a port do_copy, macros": _port("do_copy", MACROS),
    "a port name": _port("name"),
    "a parameter W": _parameter("W"),
    "a parameter req": _parameter("req"),
    "a port compare of an agent nothing compares": _two(
        ports2="{inputs: [{name: compare}], outputs: [{name: copy}]}"
    )
    + _scoreboard("sbd")
    + TESTS,
    "a request with a port compare, a response with a port copy": _response("copy"),
    "a combinational responder with a port copy": _two()
    + _responder("combinational", port="copy").removeprefix("agents:\n")
    + _scoreboard("sbd")
    + TESTS,
    "a field clk of a parameterized agent": _parameter(
        "W", ", fields: [{name: clk, max_size: 4}]"
    ),
    "a port type_name of a parameterized agent": _one(
        ", parameters: [{name: W, default: 8}]",
        ports="{inputs: [{name: type_name}], outputs: [{name: q}]}",
    )
    + "auto_virtual_sequences: false\n"
    + TESTS,
    "a nested step tr": _nested("tr"),
    "a prefetch responder with a port copy": _two()
    + _responder("prefetch", port="copy").removeprefix("agents:\n")
    + _scoreboard("sbd")
    + TESTS,
    "m_last_id, no round robin": _pipelined("m_last_id"),
    "locals of the pipelined sequencer": _pipelined(None, extra=_PARAM % "left"),
    "m_answered, no pipeline": _responder("on_request", extra=_PARAM % "m_answered")
    + NO_AUTO,
    "step_1, one step": _parameter(
        "step_1", ", sequences: [{name: s}, {name: n, kind: nested, steps: [s]}]"
    ),
    "rhs, macros": _parameter("rhs", MACROS),
    "a scoreboard b_virtual_sequencer without one": _one()
    + _scoreboard("b_virtual_sequencer")
    + TESTS,
    "an item count, one number of items": _two(item="count") + TESTS,
    "a library sequence step_0 that nothing nests": _two(_library("step_0")) + TESTS,
    "a parameter mon_cb": _parameter("mon_cb"),
    "a virtual sequence do_item": _two() + _virtual("ag_seq").replace("v1", "do_item"),
    "a nested sequence do_item": _one(
        ", sequences: [{name: s}, {name: do_item, kind: nested, steps: [s]}]"
    )
    + TESTS,
    "a library sequence p_sequencer": _two(_library("p_sequencer")) + TESTS,
    "a library sequence count": _two(_library("count")) + _runs("count"),
    "a test phase": _two() + "tests: [{name: phase}]\n",
    # hidden in a component only, and no component creates it
    "a sequence status that a virtual sequence starts": _two(_library("status"))
    + _virtual("status")
    + TESTS,
    "a sequence factory that nothing starts": _two(_library("factory")) + TESTS,
    **{f"a port {n}": _port(n) for n in "clone get_name record pack initiator".split()},
    "a value drv": _valued("drv"),
    # near the names of classes, and none of them
    **{
        f"a register block {n}": _two()
        + RAL.replace("block: blk", f"block: {n}")
        + TESTS
        for n in ("t1_block", "ag_seq_block", "t2", "b_reg_cov", "b_regs")
    },
}


def _load(folder, text):
    if "# agent-driven reset" in text:
        text = text.replace("reset: {external: true}\n", "")
    (folder / "b.yaml").write_text(text, encoding="utf-8")
    return ProjectConfig.from_yaml(folder / "b.yaml")


@pytest.mark.parametrize("layout", ["", "layout: packaged\n"])
@pytest.mark.parametrize("name", REFUSED)
def test_refused(tmp_path, name, layout):
    with pytest.raises(ValueError, match=re.escape(name.strip())):
        _load(tmp_path, HEAD + layout + REFUSED[name])


def test_a_value_named_like_a_test(tmp_path):
    """One package in a flat bench; with `layout: packaged` the test is in another."""
    text = _one(ports=BURST.replace("burst", "t1")) + TESTS
    with pytest.raises(ValueError, match="value 't1' of port 'd' of agent 'ag'"):
        _load(tmp_path, HEAD + text)
    _load(tmp_path, HEAD + "layout: packaged\n" + text)
    text = _two(ports=BURST.replace("burst", "bg_seq")) + NO_AUTO
    with pytest.raises(ValueError, match="'bg_seq' of port 'd' of agent 'ag'"):
        _load(tmp_path, HEAD + text)


@pytest.mark.parametrize(
    "name",
    "bg_driver bg_monitor bg_cov b_env b_env_cfg b_scoreboard b_predictor b_base_test "
    "b_base_vseq b_virtual_sequencer".split(),
)
def test_a_value_named_like_a_class_of_the_one_package(tmp_path, name):
    """What the packages of `layout: packaged` make of it: test_imported_names.py."""
    with pytest.raises(ValueError, match=f"value '{name}' of port 'd' of agent 'ag'"):
        _load(tmp_path, HEAD + _valued(name))


REGISTERS = """register_model: {package: r_pkg, block: r_block, map: m, bus_agent: ag,
  adapter: r_ad, reg_test: true, coverage: true, csr_tests: [rw]}
"""
PROBE = "probes: [{name: st, path: u.st, width: 2, coverage: true}]\n"


@pytest.mark.parametrize(
    "name, more",
    [(n, REGISTERS) for n in "r_ad b_reg_cov b_reg_cg b_reg_cb b_csr_rw_test".split()]
    + [("reg_test", REGISTERS), ("b_probe_monitor", PROBE)],
)
def test_a_value_named_like_a_class_the_bench_has_for_that(tmp_path, name, more):
    with pytest.raises(ValueError, match=f"value '{name}' of port 'd' of agent 'ag'"):
        _load(tmp_path, HEAD + _valued(name) + more)
    _load(tmp_path, HEAD + _valued(name))  # no such class there


def test_a_value_named_like_a_responders_sequence(tmp_path):
    slave = ", mode: responder, request_valid: bq"
    ports = BURST.replace("burst", "bg_responder_seq")
    first = "agents:\n" + _agent("ag", "a", ports=ports)
    pins = "{inputs: [{name: bd, width: 8}], outputs: [{name: bq}]}"
    text = first + _agent("bg", "b", slave, ports=pins) + NO_AUTO
    with pytest.raises(ValueError, match="value 'bg_responder_seq' of port 'd'"):
        _load(tmp_path, HEAD + text)


ENUM = "{name: op, width: 2, enum: {ADD: 0, SUB: 1}}"
TYPED = "{name: op, width: 2, type: op_e}"


@pytest.mark.parametrize("port", [ENUM, TYPED])
@pytest.mark.parametrize(
    "ports, bad",
    [
        ("inputs: [{name: op_e}, %s], outputs: [{name: q}]", True),
        ("inputs: [%s], outputs: [{name: op_e}]", True),  # the outputs come first
        ("inputs: [{name: d}], outputs: [{name: op_e}, %s]", True),
        ("inputs: [%s, {name: op_e}], outputs: [{name: q}]", False),
        ("inputs: [{name: op_e}], outputs: [%s]", False),
    ],
)
def test_a_port_named_like_the_type_of_another(tmp_path, port, ports, bad):
    text = HEAD + _one(ports="{" + ports % port + "}") + TESTS
    if not bad:
        _load(tmp_path, text)
        if port == TYPED:
            return
        text = HEAD + _one(MACROS, ports="{" + ports % port + "}") + TESTS
    with pytest.raises(ValueError, match="port 'op_e' has the name of the type of"):
        _load(tmp_path, text)


@pytest.mark.parametrize("name", ["get_randstate", "set_randstate"])
def test_a_port_named_like_a_function_of_the_language(tmp_path, name):
    with pytest.raises(ValueError, match=f"'{name}'"):
        _load(tmp_path, HEAD + _port(name))


@pytest.mark.parametrize("layout", ["", "layout: packaged\n"])
@pytest.mark.parametrize("name", LEGAL)
def test_legal(tmp_path, name, layout):
    _load(tmp_path, HEAD + layout + LEGAL[name])


def test_a_vip_is_asked_too(tmp_path):
    vip = """project: {name: v}
kind: vip
layout: packaged
dut: {name: v, clock: clk, reset: ''}
agents:
"""
    with pytest.raises(ValueError, match="'tr'"):
        _load(tmp_path, vip + _agent("io", "a", item="tr"))


def test_the_blocks_of_a_composition(tmp_path):
    comb = "layout: packaged\ndut: {name: %s, combinational: true, reset: ''}\n"

    def block(name, agents):
        text = "project: {name: p}\n" + comb % name + "agents:\n" + agents
        (tmp_path / f"{name}.yaml").write_text(text, encoding="utf-8")

    def top(second):
        subs = f"[{{name: u0, config: one.yaml}}, {{name: u1, config: {second}.yaml}}]"
        return "project: {name: p}\n" + comb % "soc" + f"subenvs: {subs}\n" + TESTS

    block("one", _agent("env", "a"))
    block("two", _agent("zg", "a"))
    with pytest.raises(ValueError, match="'env_cfg'"):
        _load(tmp_path, top("two"))
    _load(tmp_path, top("one"))

    def boundary(lib, extra="", item=None):
        ag = "agents:\n" + _agent("bd", "c", _library(lib), item=item) + extra
        run = f"tests: [{{name: t1, sequence: {{agent: bd, name: {lib}}}}}]\n"
        return top("one").replace(TESTS, ag + run)

    for name in ("seq", "e", "env_cfg", "phase"):
        with pytest.raises(ValueError, match=f"name '{name}'"):
            _load(tmp_path, boundary(name))
    with pytest.raises(ValueError, match="'tr'"):
        _load(tmp_path, boundary("s1", item="tr"))
    with pytest.raises(ValueError, match="'factory': test 't1' starts it from another"):
        _load(tmp_path, boundary("factory"))
    with pytest.raises(ValueError, match="test 'print': `print` is a member"):
        _load(tmp_path, top("one").replace(TESTS, "tests: [{name: print}]\n"))
    with pytest.raises(ValueError, match="'lookup': test 't1' starts it"):
        _load(tmp_path, boundary("lookup"))
    # the base test of a composition has no variable of that name
    _load(tmp_path, top("one").replace(TESTS, "tests: [{name: factory}]\n"))


def test_a_value_named_like_the_typedef_of_a_struct(tmp_path):
    ports = STRUCT.replace("idle: 0", "s_t: 0")
    with pytest.raises(ValueError, match="'s_t' of agent 'ag', port 's' .*typedef"):
        _load(tmp_path, HEAD + _one(ports=ports) + TESTS)


def test_a_sequence_called_factory(tmp_path):
    """Xcelium's uvm_pkg has a `factory`: ambiguous where another package's is used."""
    text = _two(_library("factory")) + _virtual("factory") + TESTS
    _load(tmp_path, HEAD + text)
    with pytest.raises(ValueError, match="'factory' of agent 'ag': virtual sequence"):
        _load(tmp_path, HEAD + "layout: packaged\n" + text)
    text = _two(_library("factory")) + _runs("factory")
    with pytest.raises(ValueError, match="'factory'"):
        _load(tmp_path, HEAD + "layout: packaged\n" + text)


@pytest.mark.parametrize("layout", ["flat", "packaged"])
def test_a_block_has_a_package_per_agent_whatever_its_layout(tmp_path, layout):
    comb = "dut: {name: %s, combinational: true, reset: ''}\n"
    one = _agent("ag", "a", _library("factory"))
    one += "virtual_sequences: [{name: v1, body: [{agent: ag, sequence: factory}]}]\n"
    for n, agents in (("one", one), ("two", _agent("zg", "z"))):
        text = f"project: {{name: p}}\nlayout: {layout}\n" + comb % n
        (tmp_path / f"{n}.yaml").write_text(text + "agents:\n" + agents)
    subs = "subenvs: [{name: u0, config: one.yaml}, {name: u1, config: two.yaml}]\n"
    top = "project: {name: p}\nlayout: packaged\n" + comb % "soc" + subs + TESTS
    with pytest.raises(ValueError, match="'factory' of agent 'ag': virtual sequence"):
        _load(tmp_path, top)


def test_what_a_cross_block_scoreboard_compares(tmp_path):
    comb = "layout: packaged\ndut: {name: %s, combinational: true, reset: ''}\n"

    def block(name, agents):
        text = "project: {name: p}\n" + comb % name + "agents:\n" + agents
        text += "analysis: {scoreboards: [], coverage: []}\n"
        (tmp_path / f"{name}.yaml").write_text(text, encoding="utf-8")

    named = "{inputs: [{name: bd}], outputs: [{name: compare}]}"
    block("one", _agent("xg", "a") + _agent("yg", "b", ports=named))
    block("two", _agent("zg", "c"))
    subs = "subenvs: [{name: u0, config: one.yaml}, {name: u1, config: two.yaml}]\n"
    top = "project: {name: p}\n" + comb % "soc" + subs + TESTS
    board = "analysis: {scoreboards: [{name: x, source: %s, monitor: %s}]}\n"
    _load(tmp_path, top)
    _load(tmp_path, top + board % ("u0.yg", "u1.zg"))
    with pytest.raises(ValueError, match="port 'compare' of agent 'yg'"):
        _load(tmp_path, top + board % ("u1.zg", "u0.yg"))
