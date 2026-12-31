"""A value or a typedef of one agent, named like a class of another package.

`layout: packaged`: `<dut>_env_pkg` and `<dut>_test_pkg` import every agent's package
with `::*`, and an agent's package exports the values and the typedefs of its `enum:`
and `struct:` ports beside its classes. A name that two of them export is ambiguous
WHERE IT IS WRITTEN: agent `b`'s class `b_agent` beside a value `b_agent` of agent `a`
did not compile, and `b_driver`, which only `b_pkg` names, does.

Each name below was compiled (slang) in the bench it is used in here, with the rule
off: the refused ones do not compile, the legal ones do.
"""

import pytest
import yaml

from quick_uvm.models import ProjectConfig


def _load(folder, cfg):
    (folder / "top.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    return ProjectConfig.from_yaml(folder / "top.yaml")


def _agent(name, value=None, **more):
    port = {"name": f"{name}x", "width": 2}
    if value is not None:
        port["enum"] = {value: 0, "zz": 1}
    return {
        "name": name,
        "interface": f"{name}_if",
        "sequence_item": f"{name}_item",
        "ports": {"inputs": [port], "outputs": [{"name": f"{name}y", "width": 8}]},
        **more,
    }


def _bench(dut, agents, **more):
    return {
        "project": {"name": "p"},
        "dut": {"name": dut, "clock": "clk", "reset": "rst_n"},
        "reset": {"external": True},
        "layout": "packaged",
        "agents": agents,
        **more,
    }


def _library(*names):
    return [{"name": n} for n in names]


def _virtual(name, agent, sequence):
    return [{"name": name, "body": [{"agent": agent, "sequence": sequence}]}]


def _flat(value=None, **more):
    """a: the values. b: a scoreboard's source, covered, its library stepped by a
    virtual sequence (b_lib), run by a test (b_t), or used by nobody (b_un). p: passive,
    a scoreboard's monitor. r: a responder."""
    r = _agent("r", mode="responder", request_valid="rv")
    r["ports"]["outputs"].append({"name": "rv"})
    keys = {
        "analysis": {
            "scoreboards": [
                {"name": "s", "source": "b"},
                {"name": "s2", "source": "a", "monitor": "p"},
            ],
            "coverage": ["b"],
        },
        "virtual_sequences": _virtual("tv", "b", "b_lib"),
        "tests": [
            {"name": "t1"},
            {"name": "t2", "vseq": "tv"},
            {"name": "t3", "sequence": {"agent": "b", "name": "b_t"}},
        ],
        **more,
    }
    agents = [
        _agent("a", value, sequences=_library("a_lib")),
        _agent("b", sequences=_library("b_lib", "b_un", "b_t")),
        _agent("p", active=False),
        r,
    ]
    return _bench("d", agents, **{k: v for k, v in keys.items() if v is not None})


AMBIGUOUS = (
    "b_agent b_cfg b_cov b_sequencer b_item b_lib b_t p_agent p_cfg p_item r_agent r_cfg "
    "r_sequencer tv d_env d_env_cfg"
)
CLEAR = (
    "b_driver b_monitor b_seq b_un p_cov p_sequencer p_seq p_monitor r_item r_cov "
    "r_responder_seq t1 d_vseq d_base_test d_base_vseq d_virtual_sequencer "
    "d_s_predictor d_s_scoreboard harmless"
)


@pytest.mark.parametrize("name", AMBIGUOUS.split())
def test_refused(tmp_path, name):
    with pytest.raises(ValueError, match="is ambiguous there. Rename one") as e:
        _load(tmp_path, _flat(name))
    assert f"value '{name}' of port 'ax' of agent 'a' has the name of" in str(e.value)


@pytest.mark.parametrize("name", CLEAR.split())
def test_legal(tmp_path, name):
    _load(tmp_path, _flat(name))


def _start(tmp_path, name, **more):
    """Two agents that send, and what the tests start by themselves."""
    agents = [_agent("a", name), _agent("b")]
    return _load(tmp_path, _bench("d", agents, analysis={}, **more))


def test_what_the_tests_start_by_themselves(tmp_path):
    # the automatic virtual sequence runs both default sequences
    for name in "b_seq", "d_vseq":
        with pytest.raises(ValueError, match="is ambiguous there"):
            _start(tmp_path, name)
        _start(tmp_path, name, auto_virtual_sequences=False)  # a_seq alone is started


def test_the_values_and_typedefs_of_a_struct(tmp_path):
    kind = {"name": "k", "width": 1, "enum": {"no": 0, "yes_b": 1}}

    def bench(sequence):
        a = _agent("a")
        a["ports"]["inputs"] = [{"name": "ax", "struct": [kind]}]
        b = _agent("b", sequences=_library(sequence))
        run = [{"name": "t", "sequence": {"agent": "b", "name": sequence}}]
        return _bench("d", [a, b], analysis={}, tests=run)

    for name in "yes_b", "ax_k_e", "ax_t":
        with pytest.raises(ValueError, match=f"'{name}' of agent 'b': the generated"):
            _load(tmp_path, bench(name))
    _load(tmp_path, bench("ax_k_t"))


def test_one_value_name_in_two_agents(tmp_path):
    b = _agent("b", "same")
    _load(tmp_path, _bench("d", [_agent("a", "same"), b], analysis={}))


def _composed(folder, value):
    """Blocks ba (agent a: the values) and bb (b, p passive); boundary agents c, q."""
    bb = [_agent("b", sequences=_library("b_lib", "b_un")), _agent("p", active=False)]
    files = {
        "ba": _bench("ba", [_agent("a", value)]),
        "bb": _bench("bb", bb, virtual_sequences=_virtual("bb_v", "b", "b_lib")),
        "top": {
            "project": {"name": "p"},
            "dut": {"name": "top", "combinational": True, "reset": ""},
            "layout": "packaged",
            "agents": [
                _agent("c", sequences=_library("c_lib", "c_un")),
                _agent("q", active=False),
            ],
            "subenvs": [
                {"name": "ua", "config": "ba.yaml"},
                {"name": "ub", "config": "bb.yaml"},
            ],
            "analysis": {
                "scoreboards": [{"name": "s", "source": "ua.a", "monitor": "ub.b"}]
            },
            "virtual_sequences": _virtual("tv", "c", "c_lib"),
            "tests": [{"name": "t1"}, {"name": "t2", "vseq": "tv"}],
        },
    }
    for name in "ba", "bb":
        (folder / f"{name}.yaml").write_text(yaml.safe_dump(files[name]), "utf-8")
    return _load(folder, files["top"])


@pytest.mark.parametrize(
    "name",
    "b_cfg b_sequencer b_item b_seq p_cfg bb_env bb_env_cfg c_agent c_cfg c_sequencer "
    "c_seq c_lib q_agent q_cfg ba_env ba_env_cfg".split(),
)
def test_refused_in_a_composition(tmp_path, name):
    with pytest.raises(ValueError, match="generated top_test_pkg imports") as e:
        _composed(tmp_path, name)
    assert f"value '{name}' of port 'ax' of agent 'a' has the name of" in str(e.value)


@pytest.mark.parametrize(
    "name",
    "b_agent b_cov b_driver b_lib b_un p_agent p_sequencer p_item bb_v bb_base_test "
    "bb_virtual_sequencer c_item c_un c_cov q_sequencer q_seq tv t1 top_env top_vseq "
    "harmless".split(),
)
def test_legal_in_a_composition(tmp_path, name):
    _composed(tmp_path, name)
