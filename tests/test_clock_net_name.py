"""`clock: {name: ...}` — a single clock's name is the clock NET of tb_top.

It used to validate and then fail at `generate` (a clocked DUT), or to be dropped
without a word (a combinational DUT, a self-test, a subsystem top). The DUT's clock
PORT is `dut.clock` and does not follow the net's name.
"""

import copy
import re

import pytest
import yaml

from quick_uvm.generator import GenerationError, Generator
from quick_uvm.merger import MergeError
from quick_uvm.models import ProjectConfig

NET = "core_clk"


def _agent(name="a", **kw):
    return {
        "name": name,
        "interface": f"{name}_if",
        "sequence_item": f"{name}_item",
        "ports": {
            "inputs": [{"name": f"{name}_din", "width": 8}],
            "outputs": [{"name": f"{name}_dout", "width": 8}],
        },
        **kw,
    }


def _flat(name=NET, **kw):
    cfg = {
        "project": {"name": "p", "author": "a"},
        "dut": {"name": "d", "clock": "clk", "reset": "rst_n"},
        "reset": {"external": True},
        "clock": {"name": name},
        "agents": [_agent()],
        "tests": [{"name": "t"}],
    }
    cfg.update(kw)
    return cfg


COMB = {"dut": {"name": "d", "combinational": True, "reset": ""}, "reset": {}}


def _load(cfg, tmp_path):
    """As `generate` loads it: the rules about the generated bench run too."""
    f = tmp_path / "c.yaml"
    f.write_text(yaml.safe_dump(cfg), "utf-8")
    return ProjectConfig.from_yaml(f)


def _gen(cfg, out):
    c = ProjectConfig.model_validate(copy.deepcopy(cfg))
    Generator(c).generate_all(out, backup=False)
    return _code(out)


def _code(out, top="tb_top.sv"):
    text = (out / top).read_text(encoding="utf-8")
    return "\n".join(ln.split("//")[0].rstrip() for ln in text.splitlines())


def _no_clk_net(top):
    """`clk` is left as a port name (`.clk(...)`) only."""
    return not re.search(r"(?<!\.)\bclk\b", top)


def test_the_net_is_named_and_the_port_stays(tmp_path):
    top = _gen(_flat(), tmp_path)
    assert f"logic {NET};" in top
    assert f"clkgen ck_{NET} ({NET});" in top
    assert f"repeat (5) @(posedge {NET});" in top
    assert f"a_if a_if_inst (.clk({NET}), .rst_n(rst_n));" in top
    assert f".clk({NET})," in top[top.index("d dut_inst") :]
    assert _no_clk_net(top)


def test_the_port_is_dut_clock(tmp_path):
    cfg = _flat(dut={"name": "d", "clock": "sysclk", "reset": "rst_n"})
    top = _gen(cfg, tmp_path)
    assert f".sysclk({NET})" in top
    assert re.search(r"\binput\s+sysclk,", (tmp_path / "d.sv").read_text("utf-8"))


def test_agent_driven_reset_connects_the_interfaces_by_position(tmp_path):
    agent = _agent()
    agent["ports"]["inputs"].append({"name": "rst_n", "width": 1})
    top = _gen(_flat(reset={}, agents=[agent]), tmp_path)
    assert f"a_if a_if_inst ({NET});" in top and _no_clk_net(top)


@pytest.mark.parametrize(
    "extra",
    [
        {"replicas": 2},
        {
            "parameters": [{"name": "W", "default": 8}],
            "instances": [
                {"name": "i8", "values": {"W": 8}},
                {"name": "i16", "values": {"W": 16}},
            ],
        },
    ],
    ids=["replicas", "instances"],
)
def test_replicas_and_instances(tmp_path, extra):
    top = _gen(_flat(agents=[_agent(**extra)]), tmp_path)
    assert f"logic {NET};" in top and f".clk({NET})" in top and _no_clk_net(top)


def test_combinational_dut_with_a_probe(tmp_path):
    """The probe interface was connected to `core_clk`, a net nobody declared."""
    probes = [{"name": "st", "path": "u.st", "width": 2}]
    top = _gen(_flat(**COMB, probes=probes), tmp_path)
    assert f"logic {NET};" in top
    assert f"d_probe_if probe_if (.{NET}({NET}));" in top and _no_clk_net(top)


def test_selftest(tmp_path):
    top = _gen(_flat(kind="selftest", layout="packaged"), tmp_path)
    assert f"clkgen ck_{NET} ({NET});" in top and _no_clk_net(top)


def test_a_clock_named_like_the_generators_instance(tmp_path):
    """`ck` is the default generator's instance: `logic ck; clkgen ck (ck);`."""
    top = _gen(_flat("ck"), tmp_path)
    assert "logic ck;" in top and "clkgen ck_ck (ck);" in top


@pytest.mark.parametrize("shape", [{}, COMB], ids=["clocked", "combinational"])
def test_the_default_is_unchanged(tmp_path, shape):
    named = _flat("clk", **shape)
    bare = {k: v for k, v in named.items() if k != "clock"}
    assert _gen(named, tmp_path / "n") == _gen(bare, tmp_path / "b")
    assert "clkgen ck (clk);" in _code(tmp_path / "b")


def test_a_reset_list_is_as_before(tmp_path):
    """Next to a list of resets, with `dut.clock` left at `clk`, the clock's name is
    the net AND the DUT's port."""
    top = _gen(_flat(reset=[{"name": "rst_n"}]), tmp_path)
    assert f"clkgen #(10) ck_{NET} ({NET});" in top and f".{NET}({NET})" in top


# --- regeneration --------------------------------------------------------------


def test_naming_the_clock_later_refreshes_an_untouched_top(tmp_path):
    _gen(_flat("clk"), tmp_path)
    top = _gen(_flat(), tmp_path)
    assert f".clk({NET})" in top and _no_clk_net(top)


def _edit(out, old, new):
    f = out / "tb_top.sv"
    s = f.read_text("utf-8")
    assert s.count(old) == 1, s.count(old)
    f.write_text(s.replace(old, new), "utf-8")


SYSCLK = {"dut": {"name": "d", "clock": "sysclk", "reset": "rst_n"}}
LOOP = "  // pragma quickuvm custom selftest_loopback begin\n"
END = "  // pragma quickuvm custom dut_connections end\n"


@pytest.mark.parametrize(
    ("shape", "old", "new"),
    [
        (SYSCLK, ".sysclk(clk)", ".sysclk(clk), .scan(1'b0)"),
        ({}, "repeat (5) @(posedge clk);", "repeat (20) @(posedge clk);"),
        (COMB, END, "  chk u_chk (.clk(clk));\n" + END),
        (
            {"kind": "selftest", "layout": "packaged"},
            LOOP,
            LOOP + "  always @(posedge clk) a_if_inst.a_dout <= a_if_inst.a_din;\n",
        ),
    ],
    ids=["dut connection", "reset generator", "combinational", "selftest"],
)
def test_a_section_that_uses_the_old_net_is_refused(tmp_path, shape, old, new):
    """`clk` left in a preserved section would be an undriven net (exit 0)."""
    _gen(_flat("clk", **shape), tmp_path)
    _edit(tmp_path, old, new)
    before = (tmp_path / "tb_top.sv").read_bytes()
    with pytest.raises(MergeError, match="has no such net") as e:
        _gen(_flat(**shape), tmp_path)
    assert f"Write `{NET}` there" in str(e.value)
    assert (tmp_path / "tb_top.sv").read_bytes() == before
    # what the message says to do
    f = tmp_path / "tb_top.sv"
    f.write_text(re.sub(r"(?<!\.)\bclk\b", NET, f.read_text("utf-8")), "utf-8")
    assert _no_clk_net(_gen(_flat(**shape), tmp_path))


@pytest.mark.parametrize(
    "line",
    [
        "  // the old clk",
        "  /* clk\n     clk */",
        '  initial $display("clk");',
        "  chk u_chk (.clk(core_clk));",
        "  wire q = a_if_inst.clk;",
        "  logic other, clk;\n  assign clk = core_clk;",
    ],
)
def test_a_clk_that_is_not_the_old_net_is_left_alone(tmp_path, line):
    _gen(_flat(**COMB), tmp_path)
    _edit(tmp_path, END, line + "\n" + END)
    assert line.strip() in (tmp_path / "tb_top.sv").read_text("utf-8")
    _gen(_flat(**COMB), tmp_path)


def test_a_deleted_connection_names_the_port_to_connect(tmp_path):
    _gen(_flat(**SYSCLK), tmp_path)
    _edit(tmp_path, f".sysclk({NET})", ".sysclk()")
    with pytest.raises(MergeError) as e:
        _gen(_flat(**SYSCLK), tmp_path)
    assert f"Connect it, e.g.  .sysclk({NET})" in str(e.value)


# --- names the top already uses --------------------------------------------------


PROBE = {"probes": [{"name": "st", "path": "u.st", "width": 2}]}
INST = {
    "agents": [
        _agent(
            parameters=[{"name": "W", "default": 8}],
            instances=[{"name": "i8", "values": {"W": 8}}],
        )
    ]
}


@pytest.mark.parametrize(
    ("net", "shape"),
    [
        ("a_if_inst", {}),
        ("dut_inst", {}),
        ("probe_if", PROBE),
        ("i8_dut", INST),
        ("i8_if_inst", INST),
        ("dut_inst", {"agents": [_agent(replicas=2)]}),
        ("a_0_if_inst", {"agents": [_agent(replicas=2)]}),
    ],
)
def test_a_name_the_top_declares_is_refused(tmp_path, net, shape):
    with pytest.raises(ValueError, match=f"clock '{net}'"):
        _load(_flat(net, **shape), tmp_path)


@pytest.mark.parametrize(
    ("net", "shape"),
    [
        ("probe_if", {}),
        ("dut_inst", INST),
        ("dut_inst", {"kind": "selftest", "layout": "packaged"}),
    ],
)
def test_a_name_this_top_does_not_declare_is_accepted(tmp_path, net, shape):
    top = _gen(_flat(net, **shape), tmp_path / "tb")
    assert len(re.findall(rf"logic {net};|\b{net} \(", top)) == 1
    _load(_flat(net, **shape), tmp_path)


def test_a_vip_has_no_top_to_clash_with(tmp_path):
    cfg = _flat("a_if_inst", kind="vip", layout="packaged")
    del cfg["tests"]
    _load(cfg, tmp_path)


def test_the_net_can_be_waived_as_a_port():
    """The bench drives the port `clk_i`; a DUT port named like the net is free."""
    dut = {"name": "d", "clock": "clk_i", "reset": "rst_n"}
    ok = {"dut": {**dut, "unverified_ports": [NET]}}
    for resets in {"external": True}, [{"name": "rst_n"}]:
        ProjectConfig.model_validate(_flat(**ok, reset=resets))
        cfg = _flat(dut={**dut, "unverified_ports": ["clk_i"]}, reset=resets)
        with pytest.raises(ValueError, match="bench clock/reset net"):
            ProjectConfig.model_validate(cfg)


# --- a subsystem top ---------------------------------------------------------------


def _child(name, clocked, clock=None):
    dut = {"name": name, "combinational": not clocked, "reset": "rst_n"}
    cfg = _flat("clk", dut=dut, layout="packaged", agents=[_agent(f"{name}_a")])
    cfg["project"] = {"name": name, "author": "a"}
    del cfg["clock"]
    if not clocked:
        dut["reset"] = ""
        cfg["reset"] = {}
    if clock:
        cfg["clock"] = clock
    return cfg


def _top(tmp_path, net, children=None):
    for c in children or [_child("x", False), _child("y", True)]:
        path = tmp_path / f"{c['project']['name']}.yaml"
        path.write_text(yaml.safe_dump(c), "utf-8")
    cfg = _flat(net, **COMB, layout="packaged", agents=[_agent("bnd")])
    cfg["subenvs"] = [{"name": f"u_{n}", "config": f"{n}.yaml"} for n in "xy"]
    (tmp_path / "top.yaml").write_text(yaml.safe_dump(cfg), "utf-8")
    return ProjectConfig.from_yaml(tmp_path / "top.yaml")


def test_subsystem_top_names_the_shared_clock(tmp_path):
    Generator(_top(tmp_path, NET)).generate_all(tmp_path / "tb", backup=False)
    top = _code(tmp_path / "tb")
    assert top.count(f"logic {NET};") == 1
    assert f"clkgen ck_{NET} ({NET});" in top
    assert f"bnd_if bnd_if_inst (.clk({NET}), .rst_n(rst_n));" in top
    assert f"x_a_if u_x_x_a_if_inst ({NET});" in top
    assert f"@(posedge {NET});" in top and _no_clk_net(top)
    assert "logic u_y_clk;" in top  # a block's clock is its own


def test_all_combinational_subsystem(tmp_path):
    cfg = _top(tmp_path, NET, [_child("x", False), _child("y", False)])
    Generator(cfg).generate_all(tmp_path / "tb", backup=False)
    top = _code(tmp_path / "tb")
    assert f"clkgen ck_{NET} ({NET});" in top and _no_clk_net(top)


@pytest.mark.parametrize(
    "net",
    [
        "rst_n",
        "u_y_clk",
        "u_y_rst_n",
        "bnd_if_inst",
        "u_x_dut",
        "u_y_y_a_if_inst",
        "ck_u_y_clk",
    ],
)
def test_subsystem_names_already_taken(tmp_path, net):
    with pytest.raises(ValueError, match=f"clock '{net}'"):
        _top(tmp_path, net)


def test_a_named_clock_of_a_composed_block_keeps_its_port(tmp_path):
    kids = [_child("x", False), _child("y", True, {"name": NET})]
    Generator(_top(tmp_path, "clk", kids)).generate_all(tmp_path / "tb", backup=False)
    assert f".clk(u_y_{NET})," in _code(tmp_path / "tb")


def _clocked_pair(tmp_path, net):
    """Every block clocked and no boundary agent: the top's clock is not used."""
    for n in "yz":
        (tmp_path / f"{n}.yaml").write_text(yaml.safe_dump(_child(n, True)), "utf-8")
    cfg = _flat(net, **COMB, layout="packaged", agents=[])
    cfg["subenvs"] = [{"name": f"u_{n}", "config": f"{n}.yaml"} for n in "yz"]
    return cfg


def test_a_top_without_a_clock_of_its_own_is_not_asked(tmp_path):
    top = _load(_clocked_pair(tmp_path, "u_y_clk"), tmp_path)
    Generator(top).generate_all(tmp_path / "tb", backup=False)
    assert _code(tmp_path / "tb").count("logic u_y_clk;") == 1


def test_a_composed_block_is_not_asked(tmp_path):
    """The nets of a block, or of a nested cluster, have the parent's prefix."""
    _top(tmp_path, "clk")  # writes x.yaml and y.yaml
    cluster = _flat("u_y_clk", **COMB, layout="packaged", agents=[])
    cluster["project"] = {**cluster["project"], "name": "clu"}
    cluster["dut"] = {**cluster["dut"], "name": "clu"}
    cluster["subenvs"] = [{"name": f"u_{n}", "config": f"{n}.yaml"} for n in "xy"]
    (tmp_path / "clu.yaml").write_text(yaml.safe_dump(cluster), "utf-8")
    with pytest.raises(ValueError, match="clock 'u_y_clk'"):
        ProjectConfig.from_yaml(tmp_path / "clu.yaml")
    # (not `w_a_if_inst`: the interface has the parent's prefix too, and tb_top
    # declared `u_w_w_a_if_inst` twice)
    leaf = _child("w", True, {"name": "dut_inst"})
    (tmp_path / "w.yaml").write_text(yaml.safe_dump(leaf), "utf-8")
    cfg = _flat("clk", **COMB, layout="packaged", agents=[])
    cfg["subenvs"] = [
        {"name": "u_clu", "config": "clu.yaml"},
        {"name": "u_w", "config": "w.yaml"},
    ]
    top = _load(cfg, tmp_path)
    Generator(top).generate_all(tmp_path / "tb", backup=False)
    code = _code(tmp_path / "tb")
    assert "logic u_clu_u_y_clk;" in code and "logic u_w_dut_inst;" in code


def test_the_shared_clock_written_by_hand_is_refused_by_its_name(tmp_path):
    out = tmp_path / "tb"
    Generator(_top(tmp_path, NET)).generate_all(out, backup=False)
    checker = f"  clock_checker ck_chk ({NET});\n"  # not a second generator
    _edit(out, END, checker + END)
    Generator(_top(tmp_path, NET)).generate_all(out, backup=False)
    _edit(out, checker, checker + f"  logic {NET};\n")
    with pytest.raises(GenerationError, match=f"`{NET}` is declared or driven twice"):
        Generator(_top(tmp_path, NET)).generate_all(out, backup=False)


def test_a_hand_written_checker_on_the_default_clock_is_accepted(tmp_path):
    out = tmp_path / "tb"
    Generator(_top(tmp_path, "clk")).generate_all(out, backup=False)
    _edit(out, END, "  clock_checker ck_chk (clk);\n" + END)
    Generator(_top(tmp_path, "clk")).generate_all(out, backup=False)


def test_a_subsystem_section_that_uses_the_old_net_is_refused(tmp_path):
    out = tmp_path / "tb"
    Generator(_top(tmp_path, "clk")).generate_all(out, backup=False)
    _edit(out, END, "  soc_glue u_glue (.clk(clk));\n" + END)
    with pytest.raises(MergeError, match="has no such net"):
        Generator(_top(tmp_path, NET)).generate_all(out, backup=False)


def _with_clock_port(side="inputs", **kw):
    cfg = _flat("clk", **kw)
    cfg["dut"]["clock"] = "pclk"
    cfg["agents"][0]["ports"][side].append({"name": "pclk"})
    return cfg


@pytest.mark.parametrize("side", ["inputs", "outputs"])
def test_an_agent_port_that_is_the_duts_clock_is_refused(tmp_path, side):
    # the top connected the DUT port twice, and its stub declared it twice
    with pytest.raises(ValueError, match="agent 'a' port 'pclk' is also dut.clock"):
        _load(_with_clock_port(side), tmp_path)


def test_that_port_name_where_it_is_not_the_duts_clock(tmp_path):
    cfg = _with_clock_port()
    cfg["dut"]["clock"] = "clk"
    _load(cfg, tmp_path)
    cfg = _with_clock_port()
    cfg["dut"].update(combinational=True, reset="")
    del cfg["reset"], cfg["clock"]
    _load(cfg, tmp_path)  # no clock is connected to a combinational DUT
