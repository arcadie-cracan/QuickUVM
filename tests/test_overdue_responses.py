"""`max_latency`: a response that never came is as late as one can be.

Until now it was the SB_LEFTOVER warning whatever its age, so a DUT that stopped answering
in the middle of a run passed the very check that bounds its answers.
"""

import re

import pytest

from quick_uvm.generator import Generator
from quick_uvm.models import ProjectConfig

_BASE = {
    "project": {"name": "t"},
    "dut": {"name": "d", "clock": "clk", "reset": "rst_n"},
    "reset": {"external": True},
    "agents": [
        {
            "name": "q",
            "interface": "q_if",
            "sequence_item": "q_item",
            "ports": {"inputs": [{"name": "q_id", "width": 4}, {"name": "q_v"}]},
        },
        {
            "name": "r",
            "interface": "r_if",
            "sequence_item": "r_item",
            "active": False,
            "ports": {"outputs": [{"name": "r_id", "width": 4}, {"name": "r_v"}]},
        },
    ],
    "tests": [{"name": "t1"}],
}
_BY_TAG = {"match": "out_of_order", "match_key": "r_id"}


def _gen(tmp_path, **cfg):
    config = ProjectConfig.model_validate({**_BASE, **cfg})
    Generator(config).generate_all(tmp_path, backup=False)
    return config


def _comparator(tmp_path, **sb):
    entry = {"name": "sb", "source": "q", "monitor": "r", **sb}
    _gen(tmp_path, analysis={"scoreboards": [entry]})
    return (tmp_path / "d_comparator.svh").read_text()


@pytest.mark.parametrize("mode", [{}, _BY_TAG], ids=["in_order", "by_tag"])
def test_an_overdue_expected_fails_the_test(tmp_path, mode):
    sv = _comparator(tmp_path, max_latency=8, **mode)
    body = sv[sv.index("function void check_overdue") :]
    body = body[: body.index("endfunction")]
    # judged by its age against the window: a young one is left for SB_LEFTOVER
    assert re.search(r"\$realtime - exp_age\w*(\[k\])?\[0\]\) > MaxLatency", body)
    # it fails the summary, not only the log
    assert "ERROR_CNT += overdue;" in body and "VECT_CNT  += overdue;" in body
    assert '`uvm_error("SB_LATENCY"' in body
    assert re.search(r"exp_tr = exp_(q|pool\[k\])\[0\];", body)
    # both queues move together, or the next compare pairs the wrong two
    assert len(re.findall(r"pop_front\(\)", body)) == 2


def test_the_item_printed_is_the_one_expected_first(tmp_path):
    """The pool is walked by key: without a look at the age, tag 1 expected at 110 ns was
    printed as "the first one expected" and not tag 9, expected at 10 ns."""
    body = _comparator(tmp_path, max_latency=8, **_BY_TAG)
    body = body[body.index("function void check_overdue") :]
    kept = body[: body.index("exp_tr = exp_pool[k][0];")]
    assert "if (overdue == 0 || exp_age[k][0] < first) begin" in kept
    assert "first  = exp_age[k][0];" in kept


def test_a_flush_does_not_hide_a_dut_that_never_answers(tmp_path):
    """The flush waited for its first response before anything was stamped: with
    `sb_flush` set, a DUT that never answered was the SB_LEFTOVER warning again."""
    sv = _comparator(tmp_path, max_latency=8)
    run = sv[sv.index("task run_phase") : sv.index("endtask")]
    # everything expected is taken from the fifo in one place, which stamps it
    assert run.count("expfifo.get(") == 1
    stamp = run.index("exp_age_q.push_back($realtime);")
    assert run.index("fork") < run.index("expfifo.get(") < stamp
    # and the flush is after it, on pairs that both came: item and age leave together
    flush = run.index("if (flush_count != 0) begin")
    assert stamp < run.index("exp_tr = exp_q.pop_front();") < flush
    assert "flush_count--;\n          void'(exp_age_q.pop_front());" in run[flush:]
    # without a window there is no age, and the flush is what it was
    plain = _comparator(tmp_path)
    assert "repeat (flush_count) begin" in plain and "exp_q" not in plain


@pytest.mark.parametrize("mode", [{}, _BY_TAG], ids=["in_order", "by_tag"])
def test_it_is_judged_before_the_leftovers_and_only_when_checking(tmp_path, mode):
    sv = _comparator(tmp_path, max_latency=8, **mode)
    report = sv[sv.index("function void report_phase") :]
    # a register test turns the scoreboard off (`sb_enable`): nothing is judged then
    assert "if (enabled) check_overdue();" in report
    assert report.index("check_overdue();") < report.index("SB_LEFTOVER")
    assert report.index("check_overdue();") < report.index("if (ERROR_CNT)")


@pytest.mark.parametrize("mode", [{}, _BY_TAG], ids=["in_order", "by_tag"])
def test_without_a_window_nothing_is_overdue(tmp_path, mode):
    assert "check_overdue" not in _comparator(tmp_path, **mode)
