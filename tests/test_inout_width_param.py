"""A bidirectional port whose width is a parameter (`inouts` + `width_param`).

`bit_width` answers 1 for such a port, and the interface was rendered from it: one
`assign` for the bus, with one enable. Each bit needs its own."""

from __future__ import annotations

import re

import pytest
import yaml

from quick_uvm.generator import Generator
from quick_uvm.models import PortConfig, ProjectConfig


def _agent(sd=None, params=None, **more):
    return {
        "name": "a",
        "interface": "a_if",
        "sequence_item": "a_seq_item",
        "parameters": params or [{"name": "W", "default": 8}],
        "ports": {
            "inputs": [{"name": "rdy"}, {"name": "din", "width_param": "W"}],
            "outputs": [{"name": "vld"}],
            "inouts": [{"name": "sd", "width_param": "W", **(sd or {})}],
        },
        **more,
    }


def _responder(idle, **more):
    return _agent(mode="responder", request_valid="vld", idle=idle, **more)


def _cfg(agent):
    return {
        "project": {"name": "t"},
        "dut": {"name": "d"},
        "agents": [agent],
        "analysis": {},
        "tests": [{"name": "t1"}],
    }


def _gen(agent, tmp_path):
    return _gen_cfg(_cfg(agent), tmp_path)


def _gen_cfg(cfg, tmp_path):
    (tmp_path / "c.yaml").write_text(yaml.safe_dump(cfg), "utf-8")
    out = tmp_path / "out"
    Generator(ProjectConfig.from_yaml(tmp_path / "c.yaml")).generate_all(out)
    return {p.name: p.read_text("utf-8") for p in out.rglob("*.sv*")}


def _drives(text):
    """The interface's strong drivers: every `assign` but the pullup."""
    return [x for x in re.findall(r"assign (.*);", text) if "weak1" not in x]


def _same_lanes(tmp_path, sd):
    """The interface with `width_param` is the one with `width: 8`, but for the width."""
    (tmp_path / "p").mkdir()
    (tmp_path / "w").mkdir()
    param = _gen(_agent(sd), tmp_path / "p")["a_if.sv"]
    fixed = _agent(sd)
    del fixed["ports"]["inouts"][0]["width_param"]
    fixed["ports"]["inouts"][0]["width"] = 8
    text = _gen(fixed, tmp_path / "w")["a_if.sv"]
    text = text.replace("i < 8", "i < W")
    for name in "sd", "sd_o", "sd_oe":
        text = text.replace(f"[7:0] {name};", f"[W-1:0] {name};")
    assert param == text
    return param


@pytest.mark.parametrize("sd", [{}, {"pullup": True}])
def test_each_bit_has_its_own_enable(tmp_path, sd):
    text = _same_lanes(tmp_path, sd)
    assert "for (genvar i = 0; i < W; i++) begin : g_sd_lane" in text
    assert _drives(text) == ["sd[i] = sd_oe[i] ? sd_o[i] : 1'bz"]


def test_an_open_drain_bus_too(tmp_path):
    text = _gen(_agent({"open_drain": True, "pullup": True}), tmp_path)["a_if.sv"]
    assert "for (genvar i = 0; i < W; i++) begin : g_sd_lane" in text
    assert _drives(text) == ["sd[i] = (sd_oe[i] && !sd_o[i]) ? 1'b0 : 1'bz"]


@pytest.mark.parametrize(
    ("port", "genvar"),
    [
        ({"name": "i", "width_param": "W"}, "lane_i"),
        ({"name": "i", "width": 4}, "lane_i"),
        ({"name": "sd", "width_param": "i"}, "lane_i"),
        ({"name": "lane_i", "width_param": "i"}, "lane_j"),
        ({"name": "lane_i", "width": 4}, "i"),
    ],
)
def test_the_loop_does_not_hide_a_name_it_uses(tmp_path, port, genvar):
    agent = _agent(params=[{"name": k, "default": 8} for k in "Wi"])
    agent["ports"]["inouts"] = [port]
    text = _gen(agent, tmp_path)["a_if.sv"]
    n, g = port["name"], genvar
    width = port.get("width") or port["width_param"]
    assert f"for (genvar {g} = 0; {g} < {width}; {g}++)" in text
    assert _drives(text) == [f"{n}[{g}] = {n}_oe[{g}] ? {n}_o[{g}] : 1'bz"]


@pytest.mark.parametrize("dut", [{}, {"combinational": True, "reset": ""}])
def test_instances_connect_the_shared_line(tmp_path, dut):
    agent = _agent()
    agent["instances"] = [{"name": f"i{w}", "values": {"W": w}} for w in (4, 16)]
    cfg = _cfg(agent)
    del cfg["analysis"]
    cfg["dut"].update(dut)
    top = _gen_cfg(cfg, tmp_path)["tb_top.sv"]
    for w in 4, 16:
        body = re.search(rf"d#\({w}\) \w+ \((.*?)\);", top, re.S).group(1)
        assert f".sd(i{w}_if_inst.sd)" in body


IDLE = {"rdy": 0, "din": 200, "sd_o": 5, "sd_oe": 3}


# how often each value is written: driven, parked at time 0, compared
WRITTEN = {
    "on_request": {"rdy": 3, "din": 3, "sd_o": 2, "sd_oe": 2},
    "combinational": {"rdy": 3, "din": 3, "sd_o": 1, "sd_oe": 1},
}


@pytest.mark.parametrize("respond", WRITTEN)
def test_idle_values_are_written_at_the_parameters_width(tmp_path, respond):
    text = _gen(_responder(IDLE, respond=respond), tmp_path)["a_driver.svh"]
    for name, value in IDLE.items():
        got = re.findall(rf"\b{name} +(?:<=|==?) (1'd\d+|W'\(\S+?\))", text)
        want = "1'd0" if name == "rdy" else f"W'(64'd{value})"
        assert got == [want] * WRITTEN[respond][name], name


def _load(cfg, tmp_path, block=None):
    """The bench of `cfg`, or of a subsystem whose block `u0` it is, with `params`."""
    (tmp_path / "c.yaml").write_text(yaml.safe_dump(cfg), "utf-8")
    if block is None:
        return ProjectConfig.from_yaml(tmp_path / "c.yaml")
    other = {
        "project": {"name": "t"},
        "layout": "packaged",
        "dut": {"name": "e"},
        "agents": [
            {
                "name": "b",
                "interface": "b_if",
                "sequence_item": "b_seq_item",
                "ports": {"inputs": [{"name": "b_in"}], "outputs": [{"name": "b_out"}]},
            }
        ],
        "analysis": {},
        "tests": [{"name": "t2"}],
    }
    top = {
        "project": {"name": "s"},
        "layout": "packaged",
        "dut": {"name": "s", "combinational": True, "reset": ""},
        "subenvs": [
            {"name": "u0", "config": "c.yaml", "params": block},
            {"name": "u1", "config": "e.yaml"},
        ],
        "tests": [{"name": "t3"}],
    }
    (tmp_path / "e.yaml").write_text(yaml.safe_dump(other), "utf-8")
    (tmp_path / "s.yaml").write_text(yaml.safe_dump(top), "utf-8")
    return ProjectConfig.from_yaml(tmp_path / "s.yaml")


@pytest.mark.parametrize(
    ("default", "params", "value", "width"),
    [
        (8, None, 255, None),
        (8, None, 256, 8),
        (8, {"W": 4}, 200, 4),  # narrowed by the subsystem: 200 would become 8
        (4, {"W": 16}, 200, None),  # ...and widened
        (0, {"W": 16}, 1, None),  # a default that only stands for "to be set"
        (0, None, 1, None),  # ...is not the idle value's fault
    ],
)
def test_an_idle_value_has_to_fit_the_width_of_the_bench(
    tmp_path, default, params, value, width
):
    cfg = _cfg(_responder({"sd_o": value}, params=[{"name": "W", "default": default}]))
    cfg["layout"] = "packaged"
    if width is None:
        _load(cfg, tmp_path, params)
        return
    with pytest.raises(ValueError, match=rf"{width}-bit width \(`W` is {width} in"):
        _load(cfg, tmp_path, params)


def test_a_negative_idle_value_is_refused():
    with pytest.raises(ValueError, match="-1 for port 'sd_o' does not fit its W-bit"):
        ProjectConfig.model_validate(_cfg(_responder({"sd_o": -1})))


def test_an_undeclared_parameter_is_refused_on_an_inout_too():
    with pytest.raises(ValueError, match="'X' is not a declared parameter"):
        ProjectConfig.model_validate(_cfg(_agent({"width_param": "X"})))


def test_a_value_wider_than_64_bits_keeps_its_digits():
    assert PortConfig(name="p", width_param="W").sv_value(1 << 70) == (
        f"W'(71'd{1 << 70})"
    )
    assert PortConfig(name="p", width=4).sv_value(3) == "4'd3"


@pytest.mark.parametrize("name", ["sd", "sd_o", "sd_oe"])
def test_a_field_may_not_take_the_name_of_an_inouts_member(name):
    with pytest.raises(ValueError, match=f"field '{name}' collides with a port"):
        ProjectConfig.model_validate(_cfg(_agent(fields=[{"name": name}])))
