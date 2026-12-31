"""What a responder is held to when the test ends.

* A pipelined responder whose DUT still asks at the end always has a request in flight;
  only the requests that had the time to be answered are judged.
* `idle:` lowers a response the cycle after it is taken, for a pipelined responder too.
* A register test (`sb_enable` cleared) reads registers; its DUT may ask for nothing.
"""

import re

import pytest

from quick_uvm.generator import Generator
from quick_uvm.models import ProjectConfig

_BASE = {
    "project": {"name": "t"},
    "dut": {"name": "d", "clock": "clk", "reset": "rst_n"},
    "reset": {"external": True},
    "tests": [{"name": "t1"}],
}
_HOST = {
    "name": "h",
    "interface": "h_if",
    "sequence_item": "h_item",
    "ports": {
        "inputs": [{"name": "a", "width": 8}],
        "outputs": [{"name": "b", "width": 8}],
    },
}


def _mem(**over):
    return {
        "name": "mem",
        "interface": "mem_if",
        "sequence_item": "mem_item",
        "mode": "responder",
        "request_valid": "req",
        "ports": {
            "inputs": [{"name": "rv"}, {"name": "rid", "width": 2}],
            "outputs": [{"name": "req"}, {"name": "id", "width": 2}],
        },
        **over,
    }


_PIPELINED = {"respond": "pipelined", "reorder_by": "id"}


def _gen(tmp_path, **cfg):
    config = ProjectConfig.model_validate({**_BASE, **cfg})
    Generator(config).generate_all(tmp_path, backup=False)
    return config


def _function(sv: str, head: str) -> str:
    body = sv[sv.index(head) :]
    return body[: re.search(r"end(function|task)", body).start()]


def test_what_was_accepted_before_the_end_is_waited_for(tmp_path):
    _gen(tmp_path, agents=[_mem(**_PIPELINED)])
    sqr = (tmp_path / "mem_sequencer.svh").read_text()
    ready = _function(sqr, "function void phase_ready_to_end")
    # what is owed is fixed at the end of the stimulus: later requests are not judged
    assert "fix_what_is_owed();" in ready
    fix = _function(sqr, "function void fix_what_is_owed")
    assert "m_due  = m_accepted;" in fix and "m_owed = m_open.size();" in fix
    assert "phase.raise_objection(this" in ready
    # once, and in the run phase only: the hook is called for every phase, again and again
    assert "if (m_ending || !phase.is(uvm_run_phase::get())) return;" in ready
    settle = _function(sqr, "protected task settle")
    # bounded: a real strand must end the test and fail it
    assert "waited < m_patience" in settle
    assert "phase.drop_objection(this);" in settle
    # and by progress on what is owed, or newer answers would hold the test for ever
    assert "waited = (unanswered() == left) ? waited + 1 : 0;" in settle
    assert "m_answered" not in settle
    check = _function(sqr, "function void check_phase")
    assert "if (unanswered() != 0)" in check
    assert '`uvm_error("STRANDED_REQUESTS"' in check
    # a bench whose run phase ended another way is judged on all it accepted
    assert "if (!m_ending) fix_what_is_owed();" in check


@pytest.mark.parametrize("policy", ["priority", "round_robin", "random"])
def test_each_answer_is_booked_on_the_request_it_answers(tmp_path, policy):
    """Two totals were compared: with `reorder_policy: priority` and a DUT that kept
    asking for id 0, the answers to later requests paid for an id 3 that was never
    answered, and the test passed. (Simulated: 104 of id 0 asked, one of id 3.)"""
    _gen(tmp_path, agents=[_mem(reorder_policy=policy, **_PIPELINED)])
    seq = (tmp_path / "mem_responder_seq.svh").read_text()
    accept, drive = seq[seq.index("// ACCEPT") :].split("// DRIVE")
    assert "p_sequencer.request_accepted(in_req);" in accept
    # the REQUEST, once the driver has taken its response
    assert drive.index("finish_item(rsp);") < drive.index("request_answered(req);")
    sqr = (tmp_path / "mem_sequencer.svh").read_text()
    assert "m_open.push_back(req);" in _function(sqr, "function void request_accepted")
    one = _function(sqr, "function void settle_one")
    assert "find_first_index(r) with (r == req);" in one
    # only the front of the list was there when the test ended
    assert one.index("if (hit[0] < m_owed) m_owed--;") < one.index("m_open.delete(")
    assert "if (m_named) return m_owed;" in _function(sqr, "unsigned unanswered")
    # the way out of a starved id, told where the policy can starve one
    assert ("round_robin serves every id" in sqr) == (policy == "priority")


def test_code_that_counts_by_hand_is_still_understood(tmp_path):
    """`m_accepted` and `m_answered` are public, and a section or a sequence of the
    user's may count with them: one response for two requests, or a whole responder."""
    _gen(tmp_path, agents=[_mem(**_PIPELINED)])
    sqr = (tmp_path / "mem_sequencer.svh").read_text()
    assert re.search(r"^  int unsigned m_accepted;", sqr, re.M)
    assert re.search(r"^  int unsigned m_answered;", sqr, re.M)
    answered = _function(sqr, "function void request_answered")
    assert "settle_counted(req);" in answered
    counted = _function(sqr, "function void settle_counted")
    assert "while (m_open.size() != 0 && m_open.size() + m_answered >" in counted
    one = _function(sqr, "function void settle_one")
    assert "with (r.id === req.id);" in one  # the oldest of the same id goes
    totals = "return (m_answered < m_due) ? m_due - m_answered : 0;"
    assert totals in _function(sqr, "unsigned unanswered")


def test_an_answer_counted_by_hand_is_booked_before_anything_is_judged(tmp_path):
    """A section that says `m_answered++; continue;` (it sent its own response, or none
    was needed) makes no later `request_answered` call that would book it: the last such
    request, or all of them, were STRANDED. (Simulated: 3 requests, 3 answers, 1 error.)
    """
    _gen(tmp_path, agents=[_mem(**_PIPELINED)])
    sqr = (tmp_path / "mem_sequencer.svh").read_text()
    book = "settle_counted(m_taken);"
    # when the end fixes what is owed, and at each look while it waits
    fix = _function(sqr, "function void fix_what_is_owed")
    assert fix.index(book) < fix.index("m_owed = m_open.size();")
    left = _function(sqr, "unsigned unanswered")
    assert left.index(book) < left.index("return m_owed;")
    # it is the request the section had, not the oldest: an id that starves while the
    # others are counted by hand is still owed
    seq = (tmp_path / "mem_responder_seq.svh").read_text()
    drive = seq[seq.index("// DRIVE") :]
    take = drive.index("p_sequencer.request_taken(req);")
    assert drive.index("pop_front()") < take < drive.index("response_logic begin")
    taken = _function(sqr, "function void request_taken")
    assert taken.index(book) < taken.index("m_taken = req;")
    # a sequence of the user's may never say which it took: then the oldest goes
    assert "if (hit.size() == 0 && req != null)" in _function(sqr, "void settle_one")


def test_the_wait_does_not_stand_on_a_clock_the_dut_may_have_stopped(tmp_path):
    _gen(
        tmp_path,
        agents=[
            {**_HOST, "clock": "clk", "reset": "rst_n"},
            _mem(clock="sck", **_PIPELINED),
        ],
        clock=[
            {"name": "clk", "period": 10},
            {"name": "sck", "period": 40, "source": "dut"},
        ],
        reset=[{"name": "rst_n", "active_low": True, "clock": "clk"}],
    )
    settle = _function((tmp_path / "mem_sequencer.svh").read_text(), "task settle")
    loop = settle.split("end\n")[0]
    assert "#40ns;" in loop and "@(posedge" not in loop


def test_a_responder_that_is_not_pipelined_waits_for_nothing(tmp_path):
    _gen(tmp_path, agents=[_mem()])
    sqr = tmp_path / "mem_sequencer.svh"
    assert not sqr.exists() or "phase_ready_to_end" not in sqr.read_text()


def test_idle_on_a_pipelined_responder_is_driven(tmp_path):
    _gen(tmp_path / "idle", agents=[_mem(idle={"rv": 0}, **_PIPELINED)])
    drv = (tmp_path / "idle/mem_driver.svh").read_text()
    assert "try_next_item" in drv and "drive_idle();" in drv
    # without `idle:` the last response is held, as before
    _gen(tmp_path / "held", agents=[_mem(**_PIPELINED)])
    held = (tmp_path / "held/mem_driver.svh").read_text()
    assert "try_next_item" not in held and "drive_idle" not in held


@pytest.mark.parametrize("shape", [{}, {"idle": {"rv": 0}}], ids=["held", "idle"])
def test_a_register_test_does_not_ask_the_responder_for_answers(tmp_path, shape):
    model = {"package": "ral_pkg", "block": "blk", "bus_agent": "h"}
    _gen(tmp_path / "reg", agents=[_HOST, _mem(**shape)], register_model=model)
    check = _function(
        (tmp_path / "reg/mem_driver.svh").read_text(), "function void check_phase"
    )
    off = check.index("if (!checked) return;")
    assert check.index('get(this, "", "sb_enable", checked)') < off
    assert off < check.index("DEAD_RESPONDER")
    # no register test, nothing to respect
    _gen(tmp_path / "plain", agents=[_HOST, _mem(**shape)])
    assert "sb_enable" not in (tmp_path / "plain/mem_driver.svh").read_text()


def test_a_vips_responder_respects_it_because_its_consumer_may_have_registers(tmp_path):
    vip = {k: v for k, v in _BASE.items() if k != "tests"}  # a VIP has none
    vip |= {"kind": "vip", "layout": "packaged", "agents": [_mem()]}
    config = ProjectConfig.model_validate(vip)
    Generator(config).generate_all(tmp_path, backup=False)
    drivers = list(tmp_path.rglob("mem_driver.svh"))
    assert drivers and all("sb_enable" in d.read_text() for d in drivers)


def test_the_run_lasts_until_the_monitor_has_the_last_answer(tmp_path):
    """The run phase ended on the edge where the driver took the last answer, and the
    monitor samples that same edge: 3 responses of 4, in three simulators, and a wrong
    last one was not checked."""
    _gen(tmp_path / "a", agents=[_mem(**_PIPELINED)])
    sqr = (tmp_path / "a/mem_sequencer.svh").read_text()
    ready = _function(sqr, "function void phase_ready_to_end")
    # also when everything has been answered: the last of it may be on this very edge
    assert "if (m_accepted == 0) return;" in ready
    assert "unanswered()" not in ready
    settle = _function(sqr, "protected task settle")
    wait = "if (left == 0) repeat (2) @(posedge cfg.vif.clk);"
    assert settle.index("unanswered() == left") < settle.index(wait)
    assert settle.index(wait) < settle.index("phase.drop_objection(this);")
    # a clock that the DUT drives may stop: time, not edges
    clocks = [{"name": "clk"}, {"name": "ck", "period": 40, "source": "dut"}]
    mem = _mem(**_PIPELINED, clock="ck")
    _gen(tmp_path / "b", agents=[_HOST | {"clock": "clk"}, mem], clock=clocks)
    settle = (tmp_path / "b/mem_sequencer.svh").read_text()
    settle = _function(settle, "protected task settle")
    # the DUT may have stopped it, and `period:` is only a hint of it
    last = settle.split("end\n", 1)[1]
    assert "repeat (2) @(posedge cfg.vif.clk);" in last and "#40000ns;" in last
    assert "join_any" in last and "disable fork;" in last


def test_a_vip_does_not_wait_for_ever_for_a_clock(tmp_path):
    """The bench that takes the VIP may put it on a clock the DUT drives, and stops: the
    VIP's own file cannot know, so each wait for an edge has a time too."""
    vip = {"project": {"name": "t"}, "kind": "vip", "layout": "packaged"}
    vip |= {"dut": {"name": "d", "reset": ""}, "clock": {"period": 5}}
    config = ProjectConfig.model_validate({**vip, "agents": [_mem(**_PIPELINED)]})
    Generator(config).generate_all(tmp_path, backup=False)
    settle = (tmp_path / "mem_sequencer.svh").read_text()
    settle = _function(settle, "protected task settle")
    assert settle.count("@(posedge") == 2 == settle.count("#5000ns;")
    assert settle.count("join_any") == 2 == settle.count("disable fork;")
