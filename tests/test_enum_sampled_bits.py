"""An `enum:` field keeps the bits the interface carried, also of a value it does not name.

The driver parks its lines at all ones until the first item, and a monitor without
`emit_when` samples that cycle. With `$cast` the field stayed X (the cast fails and
assigns nothing) while the DUT saw 2'b11: the model predicted from X, and the
scoreboard reported a mismatch on the first vector of a correct DUT.
"""

import pytest

from quick_uvm.generator import Generator
from quick_uvm.models import PortConfig, ProjectConfig

E2 = {"A": 0, "B": 1}


def _gen(tmp_path, ports, dut=None, **agent):
    cfg = ProjectConfig.model_validate(
        {
            "project": {"name": "b"},
            "dut": dut or {"name": "b", "clock": "clk", "reset": ""},
            "agents": [
                {
                    "name": "ag",
                    "interface": "ag_if",
                    "sequence_item": "ag_item",
                    "ports": ports,
                    **agent,
                }
            ],
            "analysis": {"scoreboards": [], "coverage": []},
        }
    )
    Generator(cfg).generate_all(tmp_path)
    return lambda f: (tmp_path / f).read_text()


D = {"name": "d", "width": 2, "enum": E2}
Q = {"name": "q", "width": 2, "enum": {"IDLE": 0, "BUSY": 1}}


@pytest.mark.parametrize(
    "dut, agent, d, q",
    [
        (None, {}, "vif.d", "vif.cb1.q"),
        (None, {"active": False}, "vif.d", "vif.cb1.q"),
        (
            {"name": "b", "combinational": True, "reset": ""},
            {},
            "vif.mon_cb.d",
            "vif.mon_cb.q",
        ),
    ],
    ids=["clocked", "passive", "combinational"],
)
def test_monitor_keeps_the_bits_of_an_unnamed_value(tmp_path, dut, agent, d, q):
    read = _gen(tmp_path, {"inputs": [D], "outputs": [Q]}, dut, **agent)
    mon = read("ag_monitor.svh")
    assert f"    t.d = d_e'({d});\n" in mon
    assert f"    t.q = q_e'({q});\n" in mon
    assert "$cast" not in mon


def test_the_driver_still_parks_at_all_ones(tmp_path):
    read = _gen(tmp_path, {"inputs": [D], "outputs": [Q]})
    assert "vif.d <= '1;" in read("ag_driver.svh")


@pytest.mark.parametrize(
    "type_, stmt",
    [
        ("p::op_t", "t.d = p::op_t'(vif.d);"),
        ("op_t", "t.d = op_t'(vif.d);"),
        ("pc#(2)::t", "t.d = pc#(2)::t'(vif.d);"),
        ("p::pc#(.W($clog2(4)))::t", "t.d = p::pc#(.W($clog2(4)))::t'(vif.d);"),
        # no static cast can be written with this
        ("logic signed [1:0]", "void'($cast(t.d, vif.d));"),
        # `t` is a variable there: `t'(...)` would be a cast to it
        ("t", "void'($cast(t.d, vif.d));"),
        ("cfg", "void'($cast(t.d, vif.d));"),
        ("p::t", "t.d = p::t'(vif.d);"),
        # nor with a function that every component has: `status'(...)` is its value
        ("status", "void'($cast(t.d, vif.d));"),
        ("run", "void'($cast(t.d, vif.d));"),
        ("p::status", "t.d = p::status'(vif.d);"),
    ],
)
def test_external_type(tmp_path, type_, stmt):
    port = {"name": "d", "width": 2, "type": type_}
    read = _gen(tmp_path, {"inputs": [port], "outputs": [Q]})
    assert f"    {stmt}\n" in read("ag_monitor.svh")


def test_a_struct_and_a_plain_port_are_copied_as_before():
    s = PortConfig(name="h", struct=[{"name": "k", "width": 2, "enum": E2}])
    assert s.sampled("t.h", "vif.h") == "t.h = vif.h;"
    assert PortConfig(name="d").sampled("t.d", "vif.d") == "t.d = vif.d;"


def test_an_unnamed_value_is_printed_by_its_bits(tmp_path):
    item = _gen(tmp_path, {"inputs": [D], "outputs": [Q]})("ag_item.svh")
    for f in "d", "q":
        assert f'{f}.name() != "" ? {f}.name() : $sformatf("%b", {f})' in " ".join(
            item.split()
        )


def test_a_responders_enum_ready_is_cast_both_times(tmp_path):
    rdy = {"name": "rdy", "enum": {"NO": 0, "YES": 1}}
    ports = {"inputs": [D, rdy], "outputs": [{"name": "rq"}, Q]}
    kw = {"mode": "responder", "request_valid": "rq", "request_ready": "rdy"}
    mon = _gen(tmp_path, ports, **kw)("ag_monitor.svh")
    assert mon.count("    t.rdy = rdy_e'(vif.rdy);\n") == 2
    assert "t.rdy = vif.rdy;" not in mon


@pytest.mark.parametrize(
    "port, low, stmt",
    [
        ({"enum": {"ON": 0, "OFF": 1}}, True, "if (!vif.r) t.r = r_e'(1'b0);"),
        ({"type": "p::b_t"}, False, "if (vif.r) t.r = p::b_t'(1'b1);"),
        ({}, True, "if (!vif.r) t.r = '0;"),
        ({}, False, "if (vif.r) t.r = '1;"),
    ],
)
def test_an_agent_driven_reset_is_reassigned_with_its_type(tmp_path, port, low, stmt):
    ports = {"inputs": [D, {"name": "r", **port}], "outputs": [Q]}
    kw = {"reset_port": "r", "reset_port_active_low": low}
    dut = {"name": "b", "clock": "clk", "reset": "r"}
    assert f"    {stmt}\n" in _gen(tmp_path, ports, dut, **kw)("ag_monitor.svh")
