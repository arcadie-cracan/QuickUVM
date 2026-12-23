"""The DUT stub has exactly the ports `tb_top` connects.

With a `clock:` or `reset:` LIST tb_top connected every domain, and the stub had
`dut.clock` and `dut.reset` only: named connections to ports the module does not have.
Each shape below is generated and the two port lists are compared as text; no simulator
is run.
"""

import re

import pytest
import yaml

from quick_uvm.generator import Generator
from quick_uvm.models import ProjectConfig


def _agent(name, **more):
    return {
        "name": name,
        "interface": f"{name}_if",
        "sequence_item": f"{name}_item",
        "ports": {
            "inputs": [{"name": f"{name}_din", "width": 8}],
            "outputs": [{"name": f"{name}_dout", "width": 8}],
        },
        **more,
    }


TWO = [{"name": "ca"}, {"name": "cb", "period": 6}]
RESETS = [
    {"name": "ra_n", "clock": "ca"},
    {"name": "rb", "clock": "cb", "active_low": False},
]
A_B = [_agent("a", clock="ca"), _agent("b", clock="cb")]
SCK = [{"name": "clk"}, {"name": "sck", "source": "dut"}]


def _cfg(dut=None, agents=None, **more):
    return {
        "project": {"name": "p"},
        "dut": {"name": "d", "reset": "", **(dut or {})},
        "agents": agents or A_B,
        "tests": [{"name": "t"}],
        **more,
    }


SHAPES = {
    "a reset per clock": _cfg({"reset": "ra_n"}, clock=TWO, reset=RESETS),
    "one reset": _cfg({"reset": "rst_n"}, clock=TWO),
    "no reset": _cfg(clock=TWO),
    "a clock the DUT drives": _cfg(
        {"clock": "clk", "reset": "r"},
        [_agent("a"), _agent("b", clock="sck")],
        clock=SCK,
        reset=[{"name": "r"}],
    ),
    "one clock, a reset list": _cfg(
        {"reset": "r"}, [_agent("a")], reset=[{"name": "r"}]
    ),
    "dut.clock, a reset list": _cfg(
        {"clock": "clk_i", "reset": "r"}, [_agent("a")], reset=[{"name": "r"}]
    ),
    "a named clock, a reset list": _cfg(
        {"reset": "r"}, [_agent("a")], clock={"name": "core"}, reset=[{"name": "r"}]
    ),
    "combinational, a clock list": _cfg({"combinational": True}, clock=TWO),
    "combinational, a reset list": _cfg(
        {"combinational": True}, [_agent("a")], reset=[{"name": "r"}]
    ),
    "combinational, a clock it drives": _cfg(
        {"combinational": True},
        [_agent("a"), _agent("b", clock="sck")],
        clock=SCK,
        reset=[{"name": "r"}],
    ),
    "single domain": _cfg({"clock": "clk_i", "reset": "rst_n"}, [_agent("a")]),
}


def _load(cfg, tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text(yaml.safe_dump(cfg), "utf-8")
    return ProjectConfig.from_yaml(p)


def _gen(cfg, tmp_path):
    out = tmp_path / "out"
    Generator(_load(cfg, tmp_path)).generate_all(out, backup=False)
    return {f.name: f.read_text("utf-8") for f in out.iterdir() if f.is_file()}


def _connected(top):
    """{port: net} of the DUT instance."""
    inst = re.search(r"\bd dut_inst \((.*?)\);", top, re.S).group(1)
    assert inst.count(",") == inst.count("(") - 1  # one between each two, none last
    return dict(re.findall(r"\.(\w+)\(([^)]*)\)", inst))


def _ports(stub):
    """{port: direction} of the stub's header."""
    head = re.search(r"module d \((.*?)\);", stub, re.S).group(1)
    decls = [d.split() for d in head.split(",")]
    return {d[-1]: d[0] for d in decls}


@pytest.mark.parametrize("shape", SHAPES)
def test_the_stub_has_the_ports_the_top_connects(tmp_path, shape):
    files = _gen(SHAPES[shape], tmp_path)
    ports, connected = _ports(files["d.sv"]), _connected(files["tb_top.sv"])
    assert ports.keys() == connected.keys()
    # every net of the connection is declared by the top
    for net in connected.values():
        if "." not in net:
            assert re.search(rf"\b(logic|wire)\s+{net};", files["tb_top.sv"]), net
    # nothing in the stub's body is undeclared
    used = re.findall(r"(?:pos|neg)edge (\w+)", files["d.sv"])
    assert set(used) <= ports.keys()


def test_each_agents_outputs_are_on_its_own_clock_and_reset(tmp_path):
    stub = _gen(SHAPES["a reset per clock"], tmp_path)["d.sv"]
    a, b = stub.split("// Outputs on cb")
    assert "always_ff @(posedge ca, negedge ra_n) begin\n    if (!ra_n) begin" in a
    assert "      r_a_dout <= a_din;" in a and "r_b_dout <=" not in a
    # the second domain's reset is active high, whatever the first one's is
    assert "always_ff @(posedge cb, posedge rb) begin\n    if (rb) begin" in b
    assert "      r_b_dout <= b_din;" in b and "r_a_dout <=" not in b


def test_an_output_is_not_fed_across_clocks(tmp_path):
    src, dst = _agent("a", clock="ca"), _agent("b", clock="cb")
    del dst["ports"]["inputs"]
    stub = _gen(_cfg(agents=[src, dst], clock=TWO), tmp_path)["d.sv"]
    assert "r_b_dout <= '0;" in stub  # no input on cb, no reset: a defined value
    dst["clock"] = "ca"
    stub = _gen(_cfg(agents=[src, dst], clock=TWO), tmp_path)["d.sv"]
    assert "r_b_dout <= a_din;" in stub


def test_an_agent_driven_reset_resets_every_domain(tmp_path):
    a = _agent("a", clock="ca")
    a["ports"]["inputs"].append({"name": "rst_n"})
    cfg = _cfg({"reset": "rst_n"}, [a, _agent("b", clock="cb")], clock=TWO)
    files = _gen(cfg, tmp_path)
    assert _ports(files["d.sv"]).keys() == _connected(files["tb_top.sv"]).keys()
    assert files["d.sv"].count("negedge rst_n) begin\n    if (!rst_n) begin") == 2


def test_a_clock_the_dut_drives_is_an_output_that_toggles(tmp_path):
    files = _gen(SHAPES["a clock the DUT drives"], tmp_path)
    stub = files["d.sv"]
    assert _ports(stub)["sck"] == "output" and _ports(stub)["clk"] == "input"
    assert "always_ff @(posedge clk) sck <= (sck === 1'b0);" in stub
    # what is sampled on sck is registered on the clock the DUT receives
    assert "posedge sck" not in stub and "r_b_dout <= b_din;" in stub


@pytest.mark.parametrize(
    ("dut", "clock", "port", "net"),
    [
        ({"clock": "clk_i"}, None, "clk_i", "clk"),
        ({"clock": "clk_i"}, {"name": "core"}, "clk_i", "core"),
        ({}, {"name": "core"}, "core", "core"),
        ({}, None, "clk", "clk"),
    ],
)
def test_the_clock_port_next_to_a_reset_list(tmp_path, dut, clock, port, net):
    cfg = _cfg({"reset": "r", **dut}, [_agent("a")], reset=[{"name": "r"}])
    if clock:
        cfg["clock"] = clock
    assert _connected(_gen(cfg, tmp_path)["tb_top.sv"])[port] == net


def test_a_combinational_clock_path_keeps_its_clocks(tmp_path):
    files = _gen(SHAPES["combinational, a clock it drives"], tmp_path)
    assert _ports(files["d.sv"])["sck"] == "output"
    assert "assign sck = clk;" in files["d.sv"]
    assert _connected(files["tb_top.sv"])["sck"] == "sck"  # its only driver


def test_the_stub_follows_when_a_domain_is_added(tmp_path):
    a = [_agent("a", clock="ca")]
    _gen(_cfg({"reset": "ra_n"}, a, clock=TWO[:1], reset=RESETS[:1]), tmp_path)
    two = SHAPES["a reset per clock"]
    assert _gen(two, tmp_path) == _gen(two, _new(tmp_path))
    # a design copied over it is not touched
    rtl = tmp_path / "out" / "d.sv"
    rtl.write_text("module d (input ca);\nendmodule\n", "utf-8")
    assert _gen(SHAPES["one reset"], tmp_path)["d.sv"] == rtl.read_text("utf-8")


def _new(tmp_path):
    (tmp_path / "new").mkdir()
    return tmp_path / "new"


@pytest.mark.parametrize("name", ["", "clk-i", "wire"])
def test_a_dut_clock_that_is_no_name_is_refused(tmp_path, name):
    with pytest.raises(ValueError, match="dut.clock"):
        _load(_cfg({"clock": name}, [_agent("a")]), tmp_path)


@pytest.mark.parametrize("more", [{"kind": "vip"}, {"kind": "selftest"}, {}])
def test_dut_clock_is_asked_only_where_a_dut_is_connected(tmp_path, more):
    cfg = _cfg({"clock": "clk_i"}, clock=TWO, layout="packaged", **more)
    if not more:
        cfg["dut"]["clock"] = ""  # the same as leaving it out
    elif more["kind"] == "vip":
        del cfg["tests"]
    _load(cfg, tmp_path)


def test_a_dut_clock_outside_the_list_is_refused(tmp_path):
    cfg = _cfg({"clock": "clk_i"}, clock=TWO)
    with pytest.raises(ValueError, match="dut.clock 'clk_i' is not one of") as exc:
        _load(cfg, tmp_path)
    assert "write one of ['ca', 'cb']" in str(exc.value)
    # a list of one: the port's name needs a mapping, not a second clock
    one = _cfg({"clock": "clk_i"}, [_agent("a")], clock=[{"name": "ca"}])
    with pytest.raises(ValueError, match=r"`clock: \{name: ca\}`"):
        _load(one, tmp_path)
    one["clock"] = {"name": "ca"}
    _load(one, tmp_path)
    # a clock the DUT drives is not offered: it cannot be the DUT's clock input
    with pytest.raises(ValueError, match=r"write one of \['clk'\]"):
        _load(_cfg({"clock": "clk_i"}, clock=SCK), tmp_path)
    cfg["dut"]["clock"] = "cb"
    _load(cfg, tmp_path)
    cfg["dut"]["clock"] = "clk"  # the default, written out
    _load(cfg, tmp_path)
    # a combinational DUT has no clock port: the name says nothing
    _load(_cfg({"clock": "clk_i", "combinational": True}, clock=TWO), tmp_path)


def test_two_connections_to_one_port_are_refused(tmp_path):
    lst = [{"name": "r"}]
    cfg = _cfg({"clock": "a_din", "reset": "r"}, [_agent("a")], reset=lst)
    with pytest.raises(ValueError, match="port 'a_din' is also dut.clock"):
        _load(cfg, tmp_path)
    cfg["dut"]["clock"] = "r"
    with pytest.raises(ValueError, match="also the name of a reset domain"):
        _load(cfg, tmp_path)


def test_only_a_port_the_dut_has_cannot_be_waived(tmp_path):
    cfg = _cfg({"unverified_ports": ["clk"]}, clock=TWO)
    _load(cfg, tmp_path)  # the ports are ca and cb; `clk` is the DUT's own business
    cfg["dut"]["unverified_ports"] = ["cb"]
    with pytest.raises(ValueError, match="unverified_ports 'cb'"):
        _load(cfg, tmp_path)


def test_a_zero_slack_responder_waits_on_the_interfaces_clock(tmp_path):
    dev = _agent("a", mode="responder", respond="combinational", request_valid="req")
    dev["ports"]["outputs"].append({"name": "req"})
    files = _gen(_cfg({"clock": "clk_i", "reset": "rst_n"}, [dev]), tmp_path)
    assert "interface a_if (input clk," in files["a_if.sv"]
    assert "@(posedge vif.clk);" in files["a_driver.svh"]
    assert "vif.clk_i" not in files["a_driver.svh"]


@pytest.mark.parametrize(
    ("dut", "more", "clock", "reset"),
    [
        ({"reset": "rst_n"}, {"clock": [{"name": "ca"}]}, "ca", "rst_n"),
        ({}, {"clock": [{"name": "ca"}], "reset": [{"name": "ra"}]}, "ca", "ra"),
        ({"clock": "clk_i"}, {"reset": [{"name": "ra"}]}, "clk_i", "ra"),
        ({"clock": "clk_i", "reset": "rst_n"}, {}, "clk_i", "rst_n"),
    ],
)
def test_a_composed_block_is_connected_as_in_its_own_bench(
    tmp_path, dut, more, clock, reset
):
    for n, d, k in ("x", dut, more), ("y", {"reset": "rst_n"}, {}):
        child = _cfg({**d, "name": n}, [_agent(n)], layout="packaged", **k)
        (tmp_path / f"{n}.yaml").write_text(yaml.safe_dump(child), "utf-8")
    top = _cfg({"name": "s", "combinational": True}, layout="packaged")
    del top["agents"]
    top["subenvs"] = [{"name": f"u_{n}", "config": f"{n}.yaml"} for n in "xy"]
    own = tmp_path / "own"
    Generator(ProjectConfig.from_yaml(tmp_path / "x.yaml")).generate_all(own)
    alone = (own / "tb_top.sv").read_text("utf-8")
    composed = _gen(top, tmp_path)["tb_top.sv"]
    for text, inst in (alone, "dut_inst"), (composed, "u_x_dut"):
        body = re.search(rf"\bx {inst} \((.*?)\);", text, re.S).group(1)
        ports = re.findall(r"\.(\w*)\(", body)
        assert sorted(ports) == sorted(["x_din", "x_dout", clock, reset])
