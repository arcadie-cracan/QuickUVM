"""The rules about a port's width, for a port whose width is a parameter.

`bit_width` answers 1 for a port with `width_param`, and every rule that asked it was
wrong for such a port: a "must be 1 bit" let any width through, and a connection of two
equal widths was refused. They ask the value the parameter has in the generated bench."""

from __future__ import annotations

import re

import pytest
import yaml

from quick_uvm.generator import Generator
from quick_uvm.models import ProjectConfig


def _port(name, width=None):
    if width is None:
        return {"name": name}
    return {"name": name, "width_param" if isinstance(width, str) else "width": width}


def _agent(name, ins, outs, params=None, **more):
    return {
        "name": name,
        "interface": f"{name}_if",
        "sequence_item": f"{name}_seq_item",
        "ports": {"inputs": ins, "outputs": outs},
        "parameters": [{"name": k, "default": v} for k, v in (params or {}).items()],
        **more,
    }


def _bench(dut, *agents, **more):
    return {
        "project": {"name": "t"},
        "dut": {"name": dut},
        "layout": "packaged",
        "agents": list(agents),
        "analysis": {},
        "tests": [{"name": f"{dut}_t"}],
        **more,
    }


def _subsystem(name, *entries, **more):
    """`entries`: (instance, file, params)."""
    top = _bench(name, **more)
    del top["agents"], top["analysis"]
    top["dut"].update(combinational=True, reset="")
    top["subenvs"] = [
        {"name": n, "config": f"{f}.yaml", "params": p} for n, f, p in entries
    ]
    return top


def _load(tmp_path, top, **blocks):
    for name, cfg in {"top": top, **blocks}.items():
        (tmp_path / f"{name}.yaml").write_text(yaml.safe_dump(cfg), "utf-8")
    return ProjectConfig.from_yaml(tmp_path / "top.yaml")


# ---- connections ---------------------------------------------------------------


def _pair(src, dst, w=8, v=8):
    """Block `x` with an output of width `src`, `y` with an input of width `dst`."""
    x = _agent("ax", [_port("x_d")], [_port("q", src)], {"W": w})
    y = _agent("ay", [_port("d", dst)], [_port("y_q")], {"V": v}, active=False)
    return {"x": _bench("x", x), "y": _bench("y", y)}


WIRE = [{"from": "u0.q", "to": "u1.d"}]


@pytest.mark.parametrize(
    ("src", "dst", "w", "v", "refused"),
    [
        ("W", 8, {}, {}, None),
        (8, "V", {}, {}, None),
        ("W", "V", {}, {}, None),
        ("W", 16, {"W": 16}, {}, None),
        ("W", "V", {"W": 16}, {"V": 16}, None),
        ("W", None, {}, {}, r"8-bit output driving a 1-bit input; `W` of 'u0.q' is 8"),
        (None, "V", {}, {}, r"1-bit output driving a 8-bit input; `V` of 'u1.d' is 8"),
        ("W", "V", {"W": 16}, {"V": 4}, "16-bit .* 4-bit .*`W` of .* 16, `V` of .* 4"),
        ("W", 8, {"W": 16}, {}, "16-bit output driving a 8-bit input"),
        (8, 4, {}, {}, r"8-bit output driving a 4-bit input\)"),
    ],
)
def test_a_connection_compares_the_widths_of_the_bench(
    tmp_path, src, dst, w, v, refused
):
    top = _subsystem("s", ("u0", "x", w), ("u1", "y", v), connections=WIRE)
    blocks = _pair(src, dst)
    if refused:
        with pytest.raises(ValueError, match=refused):
            _load(tmp_path, top, **blocks)
        return
    Generator(_load(tmp_path, top, **blocks)).generate_all(tmp_path / "tb")
    text = (tmp_path / "tb" / "tb_top.sv").read_text("utf-8")
    assert "assign u1_ay_if_inst.d = u0_ax_if_inst.q;" in text


def test_a_clusters_own_connection_is_asked_with_the_outer_params(tmp_path):
    """The cluster alone is right (8 = 8); the top narrows one side of it."""
    cluster = _subsystem("c", ("u0", "x", {}), ("u1", "y", {}), connections=WIRE)
    blocks = _pair("W", 8)
    _load(tmp_path, cluster, **blocks)
    other = _bench("z", _agent("az", [_port("z_d")], [_port("z_q")]))
    top = _subsystem("s", ("c0", "c", {}), ("z0", "z", {}))
    _load(tmp_path, top, c=cluster, z=other, **blocks)
    top["subenvs"][0]["params"] = {"W": 4}
    said = "in 'c0': connection 'u0.q' -> 'u1.d': .*4-bit output driving a 8-bit input"
    with pytest.raises(ValueError, match=said):
        _load(tmp_path, top, c=cluster, z=other, **blocks)
    # ...and a cluster that is wrong alone can be made right from above
    blocks = _pair("W", 16)
    with pytest.raises(ValueError, match="8-bit output driving a 16-bit input"):
        _load(tmp_path, cluster, **blocks)
    top["subenvs"][0]["params"] = {"W": 16}
    _load(tmp_path, top, c=cluster, z=other, **blocks)


@pytest.mark.parametrize("agent_drives", [True, False])
@pytest.mark.parametrize("width", [8, 4])
def test_a_boundary_agents_end(tmp_path, agent_drives, width):
    """A boundary agent drives a wire from its inputs, a block from its outputs."""
    blocks = _pair("W", "V")
    ports = [_port("b_d", width)], [_port("b_q", width)]
    wire = (
        {"from": "b.b_d", "to": "u1.d"}
        if agent_drives
        else {"from": "u0.q", "to": "b.b_q"}
    )
    top = _subsystem("s", ("u0", "x", {}), ("u1", "y", {}), connections=[wire])
    top["agents"] = [_agent("b", *ports)]
    if width == 8:
        _load(tmp_path, top, **blocks)
        return
    src, dst = (4, 8) if agent_drives else (8, 4)
    with pytest.raises(ValueError, match=f"{src}-bit output driving a {dst}-bit"):
        _load(tmp_path, top, **blocks)


# ---- qualifiers and keys -------------------------------------------------------

IN = [_port("d", "W"), _port("e")]
OUT = [_port("q", "W"), _port("v")]
RESPONDER = {"mode": "responder", "request_valid": "v"}
KEYS = {
    "emit_when": (1, {"emit_when": "q"}),
    "request_valid": (1, {**RESPONDER, "request_valid": "q"}),
    "request_ready": (1, {**RESPONDER, "request_ready": "d"}),
    "reorder_by": (31, {**RESPONDER, "respond": "pipelined", "reorder_by": "q"}),
}


def _keyed(key, width):
    return _bench("k", _agent("ka", IN, OUT, {"W": width}, **KEYS[key][1]))


@pytest.mark.parametrize("key", KEYS)
def test_a_keys_port_is_as_wide_as_the_rule_allows(tmp_path, key):
    most = KEYS[key][0]
    _load(tmp_path, _keyed(key, most))
    said = rf"{key}='[dq]' is {most + 1} bits \(`W` is {most + 1} in this bench\)"
    with pytest.raises(ValueError, match=said):
        _load(tmp_path, _keyed(key, most + 1))


@pytest.mark.parametrize("key", KEYS)
def test_it_is_asked_with_a_subsystems_params(tmp_path, key):
    most = KEYS[key][0]
    other = _bench("z", _agent("az", [_port("z_d")], [_port("z_q")]))
    top = _subsystem("s", ("u0", "k", {"W": most + 1}), ("u1", "z", {}))
    with pytest.raises(ValueError, match=f"is {most + 1} bits"):
        _load(tmp_path, top, k=_keyed(key, most), z=other)
    top["subenvs"][0]["params"] = {"W": most}
    _load(tmp_path, top, k=_keyed(key, most + 1), z=other)


def test_it_is_asked_of_every_instance(tmp_path):
    cfg = _keyed("emit_when", 8)
    cfg["layout"] = "flat"
    del cfg["analysis"]
    one = [{"name": n, "values": {"W": 1}} for n in ("i0", "i1")]
    cfg["agents"][0]["instances"] = one
    _load(tmp_path, cfg)  # the default, 8, is nobody's width here
    one[1]["values"]["W"] = 4
    with pytest.raises(ValueError, match="is 4 bits"):
        _load(tmp_path, cfg)


def _windowed(width):
    window = {"boundary": "q", "length": 4}
    return _bench(
        "k",
        _agent("ka", IN, OUT, {"W": width}),
        analysis={"scoreboards": [{"name": "sb", "source": "ka", "window": window}]},
    )


def _tagged(width):
    sb = {"name": "sb", "source": "kb", "monitor": "ka"}
    return _bench(
        "k",
        _agent("ka", IN, OUT, {"W": width}),
        _agent("kb", [_port("b_d")], [_port("b_q")]),
        analysis={"scoreboards": [{**sb, "match": "out_of_order", "match_key": "q"}]},
        auto_virtual_sequences=False,
        layout="flat",
    )


@pytest.mark.parametrize(
    ("make", "most", "said"),
    [
        (_windowed, 1, "window.boundary 'q' is 2 bits"),
        (_tagged, 64, "match_key 'q' is 65 bits"),
    ],
)
def test_a_scoreboards_port(tmp_path, make, most, said):
    _load(tmp_path, make(most))
    with pytest.raises(ValueError, match=re.escape(said)):
        _load(tmp_path, make(most + 1))


def test_a_block_used_twice_is_asked_under_its_new_names(tmp_path):
    """Reuse of a cluster renames its agents, and the scoreboards that name them."""
    cluster = _subsystem("c", ("u0", "k", {}), ("u1", "y", {}), connections=WIRE)
    y = _pair("W", "V")["y"]
    top = _subsystem("s", ("c0", "c", {"V": 1}), ("c1", "c", {"V": 1}))
    _load(tmp_path, top, c=cluster, k=_windowed(1), y=y)
    top["subenvs"][1]["params"] = {"V": 3, "W": 3}
    with pytest.raises(
        ValueError, match="in 'c1.u0': .*'sb': window.boundary 'q' is 3"
    ):
        _load(tmp_path, top, c=cluster, k=_windowed(1), y=y)


def test_a_default_that_is_only_a_placeholder(tmp_path):
    _load(tmp_path, _keyed("emit_when", 0))
    cluster = _subsystem("c", ("u0", "x", {}), ("u1", "y", {}), connections=WIRE)
    _load(tmp_path, cluster, **_pair("W", 8, w=0))


def test_a_vip_is_asked_where_it_is_used(tmp_path):
    """Its default is nobody's width: the bench that takes the agent sets it."""
    vip = _keyed("emit_when", 8)
    vip["kind"] = "vip"
    del vip["analysis"], vip["tests"]
    Generator(_load(tmp_path, vip)).generate_all(tmp_path / "vip")
    manifest = next((tmp_path / "vip").rglob("*.qvip"))
    user = _bench("k")
    user["agents"] = [
        {"name": "ka", "from_vip": manifest.relative_to(tmp_path).as_posix()}
    ]
    with pytest.raises(ValueError, match="agent 'ka': emit_when='q' is 8 bits"):
        _load(tmp_path, user)
    other = _bench("z", _agent("az", [_port("z_d")], [_port("z_q")]))
    top = _subsystem("s", ("u0", "k", {"W": 1}), ("u1", "z", {}))
    _load(tmp_path, top, k=user, z=other)


# ---- a value the parameter's type does not hold ------------------------------


def _typed(type_, default, **more):
    return _agent(
        "g",
        [_port("a", 8)],
        [_port("y", 8)],
        parameters=[{"name": "N", "type": type_, "default": default}],
        **more,
    )


@pytest.mark.parametrize(
    "type_, value, got",
    [
        ("byte", 200, -56),
        ("bit", 9, 1),
        ("bit [3:0]", 16, 0),
        ("int unsigned", -1, 2**32 - 1),
        ("shortint", 40000, 40000 - 2**16),
        ("logic signed [3:0]", 8, -8),
    ],
)
def test_a_default_its_type_does_not_hold_is_refused(type_, value, got):
    with pytest.raises(ValueError, match="parameter 'N': the default is") as e:
        ProjectConfig.model_validate(_bench("d", _typed(type_, value)))
    assert f"the generated bench would have {got}." in str(e.value)


@pytest.mark.parametrize(
    "type_, value",
    [
        ("byte", 127),
        ("byte", -128),
        ("byte unsigned", 200),
        ("bit [3:0]", 15),
        ("int", -1),
        ("logic [W-1:0]", 300),
        ("pkg::t", 300),
        ("unsigned", 300),
        ("", 300),
    ],
)
def test_the_values_it_holds_and_the_types_that_are_not_sized(type_, value):
    agent = _typed(type_, value)
    if type_ == "logic [W-1:0]":
        agent["parameters"].insert(0, {"name": "W", "default": 9})
    ProjectConfig.model_validate(_bench("d", agent))


def test_the_values_of_the_instances(tmp_path):
    def bench(n):
        lanes = [{"name": "u0", "values": {"N": 1}}, {"name": "u1", "values": {"N": n}}]
        cfg = _bench("d", _typed("byte", 8, instances=lanes), layout="flat")
        del cfg["analysis"]
        return ProjectConfig.model_validate(cfg)

    bench(9)
    with pytest.raises(ValueError, match="instance 'u1': parameter 'N' is 200"):
        bench(200)


def test_the_params_of_a_subsystem(tmp_path):
    block = _bench("b", _typed("byte", 8))
    _load(tmp_path, _subsystem("t", ("u0", "b", {"N": 9}), ("u1", "b", {})), b=block)
    with pytest.raises(ValueError, match="subenv 'u0': params: 'N' is 200"):
        _load(
            tmp_path, _subsystem("t", ("u0", "b", {"N": 200}), ("u1", "b", {})), b=block
        )
