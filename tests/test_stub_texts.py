"""The examples and comments in the stubs a user fills in: each must be true of the bench
it is written into, and a place it offers for the user's code must survive a regeneration.
"""

import re

from quick_uvm.generator import Generator
from quick_uvm.models import ProjectConfig

_BASE = {
    "project": {"name": "t"},
    "dut": {"name": "d", "clock": "clk", "reset": "rst_n"},
    "reset": {"external": True},
    "tests": [{"name": "t1"}],
}


def _agent(name="a", inputs=("x",), outputs=("y",), **over):
    return {
        "name": name,
        "interface": f"{name}_if",
        "sequence_item": f"{name}_item",
        "ports": {
            "inputs": [{"name": n} for n in inputs],
            "outputs": [{"name": n} for n in outputs],
        },
        **over,
    }


def _gen(tmp_path, **cfg):
    config = ProjectConfig.model_validate({**_BASE, **cfg})
    Generator(config).generate_all(tmp_path, backup=False)
    return config


def _section(sv: str, name: str) -> str:
    begin = sv.index(f"pragma quickuvm custom {name} begin")
    return sv[begin : sv.index(f"pragma quickuvm custom {name} end")]


def _model(tmp_path, **cfg):
    _gen(tmp_path, **cfg)
    return (tmp_path / "d_reference_model.svh").read_text()


# ---- the single-stream predictor -------------------------------------------------------


def test_the_example_tests_the_reset_only_where_the_item_has_it(tmp_path):
    driven = _agent(inputs=("rst_n", "x"))
    sv = _section(_model(tmp_path / "a", agents=[driven], reset={}), "prediction_logic")
    assert "if (!extr.rst_n) begin" in sv
    assert "extr.y = extr.x;" in sv
    # driven by the top: no field of that name, and no item before the reset is over
    sv = _section(_model(tmp_path / "t", agents=[_agent()]), "prediction_logic")
    assert "extr.rst_n" not in sv
    assert "extr.y = extr.x;" in sv
    assert "no reset field" in sv


def test_a_dut_without_a_reset_gets_an_example_too(tmp_path):
    dut = {"name": "d", "clock": "clk", "reset": ""}
    sv = _section(
        _model(tmp_path, agents=[_agent()], dut=dut, reset={}), "prediction_logic"
    )
    assert "extr.y = extr.x;" in sv
    assert "reset" not in sv


def test_an_agent_with_only_outputs_gets_no_example_of_its_inputs(tmp_path):
    only_out = _agent("b", inputs=(), active=False)
    boards = {"scoreboards": [{"name": "sb", "source": "b"}]}
    sv = _model(
        tmp_path, agents=[_agent("a", outputs=("z",)), only_out], analysis=boards
    )
    assert "extr.<output> = " in _section(sv, "prediction_logic")


def test_state_is_offered_only_where_a_regeneration_keeps_it(tmp_path):
    pair = [_agent("a"), _agent("b", inputs=("r",), outputs=("z",))]
    boards = {"scoreboards": [{"name": "sb", "source": "a", "monitor": "b"}]}
    for name, cfg in {
        "single": {"agents": [_agent()]},
        "two": {"agents": pair, "analysis": boards},
    }.items():
        sv = _model(tmp_path / name, **cfg)
        inside = _section(sv, "prediction_logic")
        assert "class_item_additional" in inside and "d_predictor.svh" in inside
        # and nothing outside the section invites a line the next generation removes
        assert "static" not in sv.replace(inside, "")
        predictor = (tmp_path / name / "d_predictor.svh").read_text()
        assert "pragma quickuvm custom class_item_additional begin" in predictor


def test_state_declared_as_the_stub_says_survives_a_regeneration(tmp_path):
    cfg = {"agents": [_agent()]}
    path = tmp_path / "d_reference_model.svh"
    sv = _model(tmp_path, **cfg)
    mark = "  // pragma quickuvm custom prediction_logic end"
    mine = "  begin\n    static logic prev = '0;\n    extr.y = prev;\n  end\n"
    path.write_text(sv.replace(mark, mine + mark))
    assert mine in _model(tmp_path, **cfg)


def test_the_c_stub_says_where_its_state_goes(tmp_path):
    board = {"name": "sb", "source": "a", "reference_model": {"language": "c"}}
    _gen(tmp_path, agents=[_agent()], analysis={"scoreboards": [board]})
    (source,) = tmp_path.glob("*reference_model.c")
    text = source.read_text()
    assert re.search(r"`static` variable declared here", text)


# ---- the two-stream predictor ----------------------------------------------------------


def _two(tmp_path, a=None, b=None, **cfg):
    boards = {"scoreboards": [{"name": "sb", "source": "a", "monitor": "b"}]}
    agents = [a or _agent("a"), b or _agent("b", inputs=("r",), outputs=("z",))]
    return _model(tmp_path, agents=agents, analysis=boards, **cfg)


def test_the_two_stream_stub_says_what_its_response_holds(tmp_path):
    sv = _two(tmp_path)
    # `extr` is created here, not copied from what was observed
    assert "extr.copy" not in sv
    assert "`extr` is a copy" not in sv and "`extr` is just" not in sv
    assert "outputs are X until they are assigned" in sv
    assert '`uvm_fatal("UNFILLED_PREDICTOR"' in _section(sv, "prediction_logic")


_APART = "ONE ITEM ARE ONE CLOCK APART"


def test_it_says_that_an_item_is_not_a_handshake(tmp_path):
    sv = _section(_two(tmp_path / "active"), "prediction_logic")
    assert _APART in sv and "t.x = vif.x;" in sv
    passive = _section(
        _two(tmp_path / "passive", a=_agent("a", active=False)), "prediction_logic"
    )
    assert "t.x = vif.cb1.x;" in passive


def test_it_says_so_only_where_an_item_has_the_two_halves(tmp_path):
    split = _two(
        tmp_path / "split",
        a=_agent("a", outputs=()),
        b=_agent("b", inputs=(), outputs=("z",), active=False),
    )
    assert _APART not in split
    comb = {"name": "d", "combinational": True, "reset": ""}
    assert _APART not in _two(tmp_path / "comb", dut=comb, reset={})


def test_the_monitor_says_that_the_two_halves_are_a_clock_apart(tmp_path):
    said = "`valid && ready` of an item is no handshake"
    _gen(tmp_path / "both", agents=[_agent()])
    assert said in (tmp_path / "both/a_monitor.svh").read_text()
    watches = _agent("b", inputs=(), outputs=("q",), active=False)
    _gen(tmp_path / "out", agents=[_agent(), watches])
    assert said not in (tmp_path / "out/b_monitor.svh").read_text()


# ---- the coverage collector ------------------------------------------------------------


def test_the_covergroup_is_not_said_to_be_the_users_to_edit(tmp_path):
    """The generated coverpoints are outside the marked section: an edit of them was lost."""
    _gen(tmp_path, agents=[_agent()])
    cov = (tmp_path / "a_cov.svh").read_text()
    assert "Modify the covergroup" not in cov
    assert "in the marked section below" in cov
