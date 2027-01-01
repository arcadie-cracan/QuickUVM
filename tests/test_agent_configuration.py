"""One field of an agent's configuration, from the test to the driver.

`<agent>_cfg.svh` invites the user to add fields. They used to stop at the agent: the
driver, the monitor and the sequencer had no handle to the object, and a test had no
place where the configuration exists and the environment is not built yet.
"""

import re

import pytest

from quick_uvm.generator import Generator
from quick_uvm.models import ProjectConfig

_BENCH = """
project: {{name: d}}
layout: {layout}
dut: {{name: d, clock: clk, reset: ''}}
agents:
  - name: cmd
    interface: cmd_if
    sequence_item: cmd_item
    active: {active}
{params}    ports:
      inputs: [{{name: din, {width}}}]
      outputs: [{{name: dout, width: 8}}]
tests: [{{name: t1}}]
"""


def _bench(tmp_path, *, layout="flat", active="true", params=False):
    p = tmp_path / "d.yaml"
    p.write_text(
        _BENCH.format(
            layout=layout,
            active=active,
            params="    parameters: [{name: W, default: 8}]\n" if params else "",
            width="width_param: W" if params else "width: 8",
        )
    )
    out = tmp_path / "gen"
    Generator(ProjectConfig.from_yaml(p)).generate_all(out, backup=False)
    return out


@pytest.mark.parametrize("params", [False, True])
@pytest.mark.parametrize("part", ["driver", "monitor", "sequencer"])
def test_each_component_has_a_handle_of_the_agents_type(tmp_path, part, params):
    out = _bench(tmp_path, params=params)
    typ = re.search(r"^  (cmd_cfg\S*) +cfg;", (out / "cmd_agent.svh").read_text(), re.M)
    assert typ is not None
    text = (out / f"cmd_{part}.svh").read_text()
    assert re.search(rf"^  {re.escape(typ[1])} cfg;", text, re.M)
    # a member of the class, not of a section of the user's
    if "class_item_additional begin" in text:
        assert text.index(" cfg;") < text.index("class_item_additional begin")


def test_the_agent_hands_it_over_when_it_creates_them(tmp_path):
    text = (_bench(tmp_path) / "cmd_agent.svh").read_text()
    build = text[text.index("build_phase(uvm_phase") : text.index("connect_phase(uvm")]
    active, rest = build.split("if (is_active == UVM_ACTIVE) begin")[1].split(
        "    end\n", 1
    )
    for handle in ("drv", "sqr"):
        assert active.index(f'create("{handle}"') < active.index(f"{handle}.cfg = cfg;")
    # a passive agent has a monitor only
    assert "mon.cfg = cfg;" in rest
    assert "drv.cfg" not in rest and "sqr.cfg" not in rest
    # before the agent's own section, which may use or change it
    assert rest.index("mon.cfg = cfg;") < rest.index("build_phase_additional begin")


@pytest.mark.parametrize("layout", ["flat", "packaged"])
def test_a_test_can_change_the_configuration(tmp_path, layout):
    out = _bench(tmp_path, layout=layout)
    path = out / "t1.svh"
    text = path.read_text()
    order = [
        "custom build_phase_additional begin",
        "super.build_phase(phase);",
        "custom config_additional begin",
        "task run_phase",
    ]
    assert [text.index(s) for s in order] == sorted(text.index(s) for s in order)
    # `env_cfg` is made by the base test's build_phase, which has returned there
    assert "env_cfg = d_env_cfg::type_id::create" in (
        (out / "d_base_test.svh").read_text()
    )
    # what the user writes there stays
    line = "    env_cfg.cmd_cfg.max_delay = 5;\n"
    mark = "    // pragma quickuvm custom config_additional end\n"
    path.write_text(text.replace(mark, line + mark))
    Generator(ProjectConfig.from_yaml(tmp_path / "d.yaml")).generate_all(
        out, backup=False
    )
    assert path.read_text() == text.replace(mark, line + mark)


_LEAF = """
project: {{name: {n}}}
layout: packaged
dut: {{name: {n}, clock: clk, reset: ''}}
agents:
  - name: {n}_a
    interface: {n}_if
    sequence_item: {n}_item
    ports:
      inputs: [{{name: din, width: 8}}]
      outputs: [{{name: dout, width: 8}}]
{extra}"""


def _top(tmp_path, extra=""):
    (tmp_path / "a.yaml").write_text(_LEAF.format(n="a", extra=extra))
    (tmp_path / "b.yaml").write_text(_LEAF.format(n="b", extra=""))
    p = tmp_path / "top.yaml"
    p.write_text(
        "project: {name: soc}\nlayout: packaged\n"
        "dut: {name: soc, reset: '', combinational: true}\n"
        "tests: [{name: soc_t}]\n"
        "subenvs:\n"
        "  - {name: u_a, config: a.yaml}\n"
        "  - {name: u_b, config: b.yaml}\n"
    )
    return p


def test_a_compositions_test_too(tmp_path):
    out = tmp_path / "gen"
    Generator(ProjectConfig.from_yaml(_top(tmp_path))).generate_all(out)
    text = (out / "soc_t.svh").read_text()
    assert text.index("super.build_phase(phase);") < text.index(
        "custom config_additional begin"
    )
    # the path its comment names
    assert "env_cfg.<block>_cfg.<agent>_cfg.<field>" in text
    assert "env_cfg.u_a_cfg.a_a_cfg = a_a_cfg::" in (
        (out / "soc_base_test.svh").read_text()
    )


@pytest.mark.parametrize("coverage", ["true", "false"])
def test_probes_of_a_composed_block_are_connected(tmp_path, coverage):
    """Up to 1.9.0 the subsystem top connected no probe interface: covered, the block's
    monitor had no `<dut>_probe_vif` in the config DB; not covered, nothing said that
    the signals were not observed. Then it was refused, and now it is connected."""
    extra = f"probes: [{{name: st, path: state, width: 2, coverage: {coverage}}}]\n"
    out = tmp_path / "gen"
    Generator(ProjectConfig.from_yaml(_top(tmp_path, extra))).generate_all(out)
    top = (out / "tb_top.sv").read_text()
    assert "  a_probe_if u_a_probes (.clk(u_a_clk));\n" in top
    assert "  assign u_a_probes.st = u_a_dut.state;\n" in top
    assert (
        "    uvm_config_db#(virtual a_probe_if)::set(\n"
        '        null, "uvm_test_top.e.u_a.*", "a_probe_vif", u_a_probes);\n'
    ) in top
    assert "u_b_probes" not in top  # block `b` has none
    # the monitor is there, and its package has its class, when something is covered
    pkg = (out / "a_env_pkg.sv").read_text()
    covered = coverage == "true"
    assert ('`include "a_probe_monitor.svh"' in pkg) is covered
    assert ("a_probe_monitor" in (out / "a_env.svh").read_text()) is covered
    assert (out / "a_probe_monitor.svh").exists() is covered


@pytest.mark.parametrize("coverage", ["true", "false"])
def test_a_packaged_bench_includes_its_probe_monitor(tmp_path, coverage):
    """The env creates the monitor, and in `layout: packaged` no package held its
    class (`*E,NOIPRT`)."""
    p = tmp_path / "a.yaml"
    p.write_text(
        _LEAF.format(
            n="a",
            extra="probes: [{name: st, path: state, width: 2, coverage: "
            + coverage
            + "}]\n",
        )
    )
    out = tmp_path / "gen"
    Generator(ProjectConfig.from_yaml(p)).generate_all(out)
    pkg = (out / "a_env_pkg.sv").read_text()
    include = '`include "a_probe_monitor.svh"'
    if coverage == "true":
        assert pkg.index(include) < pkg.index('`include "a_env.svh"')
    else:
        assert include not in pkg
        assert "probe_mon" not in (out / "a_env.svh").read_text()
