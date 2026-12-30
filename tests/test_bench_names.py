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
MACROS = ", seq_item_style: field_macros"


def _agent(name, p, extra="", item=None, interface=None, ports=None):
    ports = ports or (
        f"{{inputs: [{{name: {p}d, width: 8}}], outputs: [{{name: {p}q, width: 8}}]}}"
    )
    return (
        f"  - {{name: {name}, interface: {interface or name + '_if'}, "
        f"sequence_item: {item or name + '_item'}, ports: {ports}{extra}}}\n"
    )


def _two(extra="", **kw):
    return "agents:\n" + _agent("ag", "a", extra, **kw) + _agent("bg", "b")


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
    "'burst'": _one(_library("burst"), ports=BURST) + TESTS,
    "port 'tr' of": _port("tr", STEPS),
    **{f"'{n}'": _two(item=n) + TESTS for n in "tr t cfg vif ap req rsp".split()},
    **{f"port '{n}'": _port(n) for n in "copy compare randomize create".split()},
    "port 'do_copy'": _port("do_copy", side="out"),
    "port 'get_type_name'": _port("get_type_name", MACROS, "out"),
    **{
        f"parameter '{n}'": _parameter(n)
        for n in "tr t cfg vif ap cg phase drv mon clk cb1 rst_n ad aq".split()
    },
    "parameter 'ag_driver'": _parameter("ag_driver"),
    "parameter 'ag_item'": _parameter("ag_item"),
    "parameter 's1'": _parameter("s1", _library("s1")),
}
LEGAL = {
    "control": _two() + _scoreboard("sbd") + TESTS,
    "a scoreboard agnt": _two() + _scoreboard("agnt") + TESTS,
    "a scoreboard with an agent's name": _two() + _scoreboard("ag") + TESTS,
    "a library sequence ag_seq9": _two(_library("ag_seq9"))
    + _virtual("ag_seq9")
    + TESTS,
    "a library sequence seq that no test starts": _two(_library("seq")) + TESTS,
    "a test seq": _two() + "tests: [{name: seq}]\n",
    "a port tr": _port("tr"),
    "a port tr, macros": _port("tr", MACROS),
    "a port tr, macros, random": _port("tr", MACROS + _library("s1")),
    "ports of the monitor's names": _port("vif") + "",
    "a port do_copy, macros": _port("do_copy", MACROS),
    "a port name": _port("name"),
    "a parameter W": _parameter("W"),
    "a parameter req": _parameter("req"),
    "a parameter name": _parameter("name"),
    "a parameter mon_cb": _parameter("mon_cb"),
}


def _load(folder, text):
    (folder / "b.yaml").write_text(text, encoding="utf-8")
    return ProjectConfig.from_yaml(folder / "b.yaml")


@pytest.mark.parametrize("layout", ["", "layout: packaged\n"])
@pytest.mark.parametrize("name", REFUSED)
def test_refused(tmp_path, name, layout):
    with pytest.raises(ValueError, match=re.escape(name)):
        _load(tmp_path, HEAD + layout + REFUSED[name])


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
