"""Checking must scale with stimulus (schema-philosophy-audit, PR 4).

The audit's beginner-path finding: with `auto_virtual_sequences: true` (the
default), adding a second agent auto-drives BOTH agents' sequences in parallel
— but the default analysis wiring scoreboards only the FIRST agent, silently.
The natural second step of a beginner produced a driven-but-unchecked stream
and a green bench: the silent-pass shape one agent over from the
UNFILLED_PREDICTOR fatal that guards agent #1.

The calibration matters: REFUSING (a validation wall) would tax the simple
case — two agents must still just work, and the auto-vseq feature's own tests
drive multiple agents bare. So this is the UNFILLED_PREDICTOR pattern at
proportionate severity: the generated env raises a loud UNCHECKED_AGENT
uvm_warning per driven-but-unchecked agent, in every simulation log, counted
in the UVM severity block users read. It does not matter what drives the agent:
the auto virtual sequence, a declared one, or a test's own `sequence:`. Declaring any `analysis:` block (even
primary-only, made explicit) is the routing intent that silences it. Empty
for every committed example (all multi-agent examples declare `analysis:`),
so the guard is byte-identical wherever it does not apply.
"""

import re

from quick_uvm.generator import Generator
from quick_uvm.models import ProjectConfig


def _agent(name, **over):
    a = {
        "name": name,
        "interface": f"{name}_if",
        "sequence_item": f"{name}_item",
        "ports": {
            "inputs": [{"name": f"{name}_in", "width": 8}],
            "outputs": [{"name": f"{name}_out", "width": 8}],
        },
    }
    a.update(over)
    return a


def _cfg(agents, **over):
    base = {
        "project": {"name": "t", "author": "x"},
        "dut": {"name": "d", "clock": "clk", "reset": "rst_n"},
        "agents": agents,
        "tests": [{"name": "rand_test"}],
    }
    base.update(over)
    return ProjectConfig.model_validate(base)


def _env(tmp_path, cfg):
    Generator(cfg).generate_all(tmp_path, backup=False)
    return (tmp_path / "d_env.svh").read_text()


def test_two_driven_agents_without_analysis_warn(tmp_path):
    cfg = _cfg([_agent("a"), _agent("b")])
    assert cfg.unchecked_stimulus_agents == ["b"]
    env = _env(tmp_path, cfg)
    assert "UNCHECKED_AGENT" in env
    assert "agent 'b' is driven by this bench's sequences" in env
    # the primary agent IS scoreboarded — never listed
    assert "agent 'a' is driven" not in env


def test_analysis_block_silences_the_warning(tmp_path):
    cfg = _cfg(
        [_agent("a"), _agent("b")],
        analysis={
            "coverage": [],
            "scoreboards": [{"name": "sbd", "source": "a"}],
        },
    )
    assert cfg.unchecked_stimulus_agents == []
    assert "UNCHECKED_AGENT" not in _env(tmp_path, cfg)


def test_single_agent_emits_no_warning(tmp_path):
    cfg = _cfg([_agent("a")])
    assert cfg.unchecked_stimulus_agents == []
    assert "UNCHECKED_AGENT" not in _env(tmp_path, cfg)


def test_passive_second_agent_emits_no_warning(tmp_path):
    """A passive agent is not driven — the guard keys on STIMULUS agents."""
    cfg = _cfg([_agent("a"), _agent("b", active=False)])
    assert cfg.unchecked_stimulus_agents == []
    assert "UNCHECKED_AGENT" not in _env(tmp_path, cfg)


def test_auto_vseq_off_emits_no_warning(tmp_path):
    """With auto_virtual_sequences off only the primary is driven — no
    driven-but-unchecked stream exists (the second agent is idle)."""
    cfg = _cfg([_agent("a"), _agent("b")], auto_virtual_sequences=False)
    assert cfg.unchecked_stimulus_agents == []
    assert "UNCHECKED_AGENT" not in _env(tmp_path, cfg)


def test_responder_second_agent_emits_no_warning(tmp_path):
    """A responder is not auto-driven (its sequencer is owned by its forever
    responder sequence) — the guard keys on stimulus agents only."""
    resp = _agent(
        "mem",
        mode="responder",
        request_valid="req",
        ports={
            "inputs": [{"name": "gnt", "width": 1}],
            "outputs": [{"name": "req", "width": 1}, {"name": "addr", "width": 8}],
        },
    )
    cfg = _cfg([_agent("a"), resp])
    assert cfg.unchecked_stimulus_agents == []
    assert "UNCHECKED_AGENT" not in _env(tmp_path, cfg)


def test_three_agents_lists_both_unchecked(tmp_path):
    cfg = _cfg([_agent("a"), _agent("b"), _agent("c")])
    assert cfg.unchecked_stimulus_agents == ["b", "c"]
    env = _env(tmp_path, cfg)
    assert "agent 'b' is driven" in env
    assert "agent 'c' is driven" in env


# -- whatever drives the agent ------------------------------------------------
# The rule knew the auto virtual sequence only: the same two agents under a
# declared virtual sequence, or a test on the second one, gave a green bench with
# an unverified agent and no warning.


def _lib(name):
    """An agent with a library sequence `<name>_lib` next to its default one."""
    return _agent(name, sequences=[{"name": f"{name}_lib", "kind": "random"}])


def _vseq(*agents, name="v"):
    steps = [{"agent": a, "sequence": f"{a}_seq"} for a in agents]
    return {"name": name, "body": steps}


def _warned(tmp_path, cfg):
    """The agents the generated env warns about; the same list as the model's and
    as `resolve`'s."""
    env = _env(tmp_path, cfg)
    found = re.findall(r"\"UNCHECKED_AGENT\",\s*\{\"agent '(\w+)'", env)
    assert found == cfg.unchecked_stimulus_agents
    guards = [g for g in cfg.resolved()["guards"] if g.startswith("UNCHECKED")]
    assert guards == [f"UNCHECKED_AGENT: {a}" for a in found]
    return found


def test_declared_vseq_over_both_agents_warns(tmp_path):
    cfg = _cfg(
        [_agent("a"), _agent("b")],
        virtual_sequences=[_vseq("a", "b")],
        tests=[{"name": "plain"}, {"name": "both", "vseq": "v"}],
    )
    assert cfg.auto_vseq_name is None
    assert _warned(tmp_path, cfg) == ["b"]


def test_only_the_agents_of_the_vseq_a_test_runs_are_driven(tmp_path):
    agents = [_agent("a"), _agent("b"), _agent("c")]
    cfg = _cfg(
        agents,
        virtual_sequences=[_vseq("a", "c", name="v"), _vseq("b", name="unused")],
        tests=[{"name": "t", "vseq": "v"}],
    )
    assert _warned(tmp_path, cfg) == ["c"]


def test_declared_vseq_no_test_runs_warns_about_nothing(tmp_path):
    cfg = _cfg([_agent("a"), _agent("b")], virtual_sequences=[_vseq("a", "b")])
    assert _warned(tmp_path, cfg) == []


def test_test_on_the_second_agents_sequence_warns(tmp_path):
    on_b = {"name": "t", "sequence": {"agent": "b", "name": "b_lib"}}
    on_a = {"name": "t", "sequence": {"agent": "a", "name": "a_lib"}}
    off = {"auto_virtual_sequences": False}
    agents = [_lib("a"), _lib("b")]
    assert _warned(tmp_path / "b", _cfg(agents, tests=[on_b], **off)) == ["b"]
    # the control: the same bench, its test on the agent the scoreboard checks
    assert _warned(tmp_path / "a", _cfg(agents, tests=[on_a], **off)) == []


def test_default_sequence_of_an_agent_that_is_not_the_first_warns(tmp_path):
    """The scoreboard is on `agents[0]`, a passive one; the test drives the other."""
    cfg = _cfg([_agent("a", active=False), _agent("b")])
    assert _warned(tmp_path, cfg) == ["b"]


def test_auto_vseq_counts_when_no_test_here_runs_it(tmp_path):
    """A block with `tests: []` is driven by the composition it is part of."""
    assert _warned(tmp_path / "none", _cfg([_agent("a"), _agent("b")], tests=[])) == [
        "b"
    ]
    on_a = {"name": "t", "sequence": {"agent": "a", "name": "a_lib"}}
    assert _warned(tmp_path / "a", _cfg([_lib("a"), _lib("b")], tests=[on_a])) == ["b"]


def test_analysis_silences_a_declared_vseq_too(tmp_path):
    cfg = _cfg(
        [_agent("a"), _agent("b")],
        virtual_sequences=[_vseq("a", "b")],
        tests=[{"name": "both", "vseq": "v"}],
        analysis={"coverage": [], "scoreboards": [{"name": "sbd", "source": "a"}]},
    )
    assert _warned(tmp_path, cfg) == []
