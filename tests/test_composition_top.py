"""What a subsystem top says is what its bench does.

A subsystem top (`subenvs`) is a combinational shell that may carry agents of
its own (BOUNDARY agents, H2). Four things it accepted and did not do, each
exit 0 and each read in the generated files (#126, #140 … #143):

* with every composed block clocked, the boundary agents' interfaces sat on a
  `clk` the top neither declared nor drove (simulated: `z` for the whole run,
  the test never ended);
* a declared virtual sequence got no file, a test's `vseq:` / `sequence:` was
  not started, and `auto_virtual_sequences` / `auto_vseq_mode` changed nothing —
  every test started `<top>_vseq`, a fork of every default sequence;
* a boundary agent consumed by reference (`from_vip`) was generated again in
  the bench, and the bench compiled that copy;
* a `sim:` block produced none of its files.
"""

import shutil
from pathlib import Path

import pytest
from pydantic import ValidationError

from quick_uvm.generator import Generator
from quick_uvm.models import ProjectConfig

_NESTED = Path(__file__).resolve().parents[1] / "examples" / "nested"

_COMB = "dut: {{name: {n}, clock: clk, reset: '', combinational: true}}\n"
_CLOCKED = "dut: {{name: {n}, clock: clk, reset: rst_n}}\nreset: {{external: true}}\n"
_LEAF = """project: {{name: {n}}}
{dut}clock: {{period: 10, unit: ns}}
agents:
  - name: {a}
    interface: {a}_if
    sequence_item: {a}_item
{passive}    ports:
      inputs:  [{{name: din,  width: 8}}]
      outputs: [{{name: dout, width: 8, randomize: false}}]
tests: [{{name: {n}_t}}]
"""

_CMD = """  - name: cmd
    interface: cmd_if
    sequence_item: cmd_item
{cmd_extra}    ports:
      inputs: [{{name: x, width: 8}}]
"""
_RSP = """  - name: rsp
    interface: rsp_if
    sequence_item: rsp_item
    ports:
      inputs: [{name: r, width: 8}]
      outputs: [{name: y, width: 8, randomize: false}]
"""


def _leaf(n, a, clocked, active=True):
    return _LEAF.format(
        n=n,
        a=a,
        dut=(_CLOCKED if clocked else _COMB).format(n=n),
        passive="" if active else "    active: false\n",
    )


def _write_top(
    tmp_path,
    *,
    clocked=(False, False),
    agents=True,
    extra="",
    tests="tests: [{name: soc_t}]\n",
    cmd_extra="",
    more_agents="",
    subenvs=True,
):
    """A top with two blocks (`p1` produces, `c1` consumes) and, by default, two
    boundary agents `cmd` and `rsp`. `subenvs=False` writes the same top as an
    ordinary bench — the control for "on a bench it IS generated"."""
    (tmp_path / "producer.yaml").write_text(_leaf("producer", "pa", clocked[0]))
    (tmp_path / "consumer.yaml").write_text(
        _leaf("consumer", "ca", clocked[1], active=False)
    )
    text = (
        "project: {name: soc}\n"
        "layout: packaged\n"
        "dut: {name: soc, clock: clk, reset: '', combinational: true}\n"
        "clock: {period: 10, unit: ns}\n" + tests + extra
    )
    if agents:
        text += "agents:\n" + _CMD.format(cmd_extra=cmd_extra) + _RSP + more_agents
    if subenvs:
        text += (
            "subenvs:\n"
            "  - {name: p1, config: producer.yaml}\n"
            "  - {name: c1, config: consumer.yaml}\n"
            "connections:\n"
            "  - {from: p1.dout, to: c1.din}\n"
        )
    p = tmp_path / "top.yaml"
    p.write_text(text)
    return p


def _gen(tmp_path, **kw):
    cfg = ProjectConfig.from_yaml(_write_top(tmp_path, **kw))
    out = tmp_path / "gen"
    Generator(cfg).generate_all(out, backup=False)
    return out


def _read(out, name):
    return (out / name).read_text()


# --- #140: the boundary agents' clock -----------------------------------------


def _declares(top, net):
    return f"  logic {net};\n" in top


@pytest.mark.parametrize(
    "clocked",
    [(True, True), (True, False), (False, True), (False, False)],
    ids=["all-clocked", "producer-clocked", "consumer-clocked", "all-combinational"],
)
def test_boundary_agents_sit_on_a_declared_and_driven_clock(tmp_path, clocked):
    top = _read(_gen(tmp_path, clocked=clocked), "tb_top.sv")
    assert "  cmd_if cmd_if_inst (clk);\n" in top
    assert "  rsp_if rsp_if_inst (clk);\n" in top
    # whatever the blocks are: the net exists and a generator drives it
    assert _declares(top, "clk"), top
    assert "  clkgen ck (clk);\n" in top
    assert top.count("  logic clk;\n") == 1
    assert top.count("  clkgen ck (clk);\n") == 1


def test_no_shared_clock_without_anything_on_it(tmp_path):
    # every block clocked and no boundary agent: nothing uses `clk`, and none is
    # declared — the output of a pure composition over clocked blocks is unchanged
    top = _read(_gen(tmp_path, clocked=(True, True), agents=False), "tb_top.sv")
    assert not _declares(top, "clk")
    assert "clkgen ck (clk);" not in top
    assert _declares(top, "p1_clk") and _declares(top, "c1_clk")


# --- #142: a boundary agent consumed by reference -----------------------------

_VIP = """project: {name: iovip}
kind: vip
layout: packaged
clock: {period: 10, unit: ns}
agents:
  - name: io
    interface: io_if
    sequence_item: io_item
    ports:
      inputs:  [{name: din,  width: 8}]
      outputs: [{name: dout, width: 8, randomize: false}]
"""
_IO_REF = "  - {name: io, from_vip: vip/gen/iovip.qvip}\n"


def _make_vip(tmp_path):
    """Generate the VIP next to the consumer: `vip/gen/iovip.qvip` + `io_pkg.f`."""
    vip = tmp_path / "vip"
    vip.mkdir()
    (vip / "iovip.yaml").write_text(_VIP)
    Generator(ProjectConfig.from_yaml(vip / "iovip.yaml")).generate_all(
        vip / "gen", backup=False
    )
    assert (vip / "gen" / "iovip.qvip").exists()
    assert (vip / "gen" / "io_driver.svh").exists()


@pytest.mark.parametrize("subenvs", [False, True], ids=["bench", "composition"])
def test_from_vip_boundary_agent_is_referenced_not_regenerated(tmp_path, subenvs):
    # the bench is the control: a composition's top must do what a bench does
    _make_vip(tmp_path)
    out = _gen(tmp_path, more_agents=_IO_REF, subenvs=subenvs)
    local = sorted(f.name for f in out.iterdir() if f.name.startswith("io_"))
    assert local == [], f"the VIP agent was generated again in the bench: {local}"
    filelist = _read(out, "soc_test_pkg.f" if subenvs else "soc_env_pkg.f")
    refs = [ln for ln in filelist.splitlines() if ln.startswith("-F ")]
    assert len(refs) == 1 and refs[0].endswith("vip/gen/io_pkg.f"), filelist
    assert "-f io_pkg.f" not in filelist
    # the agents the bench owns are still its own
    assert "-f cmd_pkg.f" in filelist
    assert (out / "cmd_driver.svh").exists()


def test_from_vip_boundary_agent_is_still_wired(tmp_path):
    # referenced, not dropped: imported, instantiated, on the virtual sequencer
    _make_vip(tmp_path)
    out = _gen(tmp_path, more_agents=_IO_REF)
    assert "import io_pkg::*;" in _read(out, "soc_test_pkg.sv")
    assert "  io_if io_if_inst (clk);\n" in _read(out, "tb_top.sv")
    assert "io_agent io_agnt;" in _read(out, "soc_env.svh")
    assert "io_seq_h.start(p_sequencer.io_sqr);" in _read(out, "soc_vseq.svh")


# --- #143: the `sim:` block ---------------------------------------------------

_SIM_FILES = ("compile.f", "sim_xcelium.sh", "sim_vcs.sh", "sim_questa.sh")


def test_sim_block_emits_the_core_and_the_requested_wrappers(tmp_path):
    out = _gen(tmp_path, extra="sim: {tools: [xcelium, questa]}\n")
    assert (out / "compile.f").exists()
    assert (out / "sim_xcelium.sh").exists()
    assert (out / "sim_questa.sh").exists()
    assert not (out / "sim_vcs.sh").exists()  # not requested
    assert (out / "run.f").exists()  # the subsystem's own run list stays


def test_no_sim_block_emits_none_of_them(tmp_path):
    out = _gen(tmp_path)
    for f in _SIM_FILES:
        assert not (out / f).exists()


def test_subsystem_compile_list_has_the_top_package_and_no_dut_stub(tmp_path):
    core = _read(_gen(tmp_path, extra="sim: {tools: [xcelium]}\n"), "compile.f")
    lines = [ln for ln in core.splitlines() if ln and not ln.startswith("//")]
    assert lines == ["+incdir+.", "-f soc_test_pkg.f", "clkgen.sv", "tb_top.sv"]
    # a subsystem has no generated DUT stub to list — and says where the RTL goes
    assert "soc.sv" not in core
    assert "NO per-block DUT stubs" in core
    assert "pragma quickuvm custom extra_compile_files begin" in core
    # switch-free, like the flat core
    for sw in ("-uvm", "-timescale", "-top", "-access"):
        assert sw not in "\n".join(lines)


def test_subsystem_compile_list_references_the_rtl_filelist(tmp_path):
    out = _gen(tmp_path, extra="sim: {tools: [xcelium], rtl_filelist: ../rtl/soc.f}\n")
    core = _read(out, "compile.f")
    assert "-f ../rtl/soc.f\n" in core
    assert core.index("-f ../rtl/soc.f") < core.index("-f soc_test_pkg.f")
    assert "NO per-block DUT stubs" not in core  # the filelist is the answer


def test_subsystem_wrapper_runs_the_core_on_the_subsystem_top(tmp_path):
    out = _gen(tmp_path, clocked=(True, True), extra="sim: {tools: [xcelium]}\n")
    sh = _read(out, "sim_xcelium.sh")
    assert "-top tb_top" in sh
    assert "-timescale 1ns/1ns" in sh
    assert "-f compile.f" in sh
    assert "reference_model.c" not in sh


def test_bender_is_refused_on_a_subsystem_as_on_any_packaged_bench(tmp_path):
    cfg = ProjectConfig.from_yaml(
        _write_top(tmp_path, extra="sim: {tools: [xcelium], bender: true}\n")
    )
    with pytest.raises(ValueError, match="sim.bender currently supports only"):
        Generator(cfg).generate_all(tmp_path / "gen", backup=False)


# --- #126 / #141: what the config says about sequences ------------------------

_VSEQ = """virtual_sequences:
  - name: both_vseq
    mode: parallel
    body:
      - {agent: cmd, sequence: cmd_seq}
      - {agent: rsp, sequence: rsp_seq}
"""
_LIB = "    sequences:\n      - {name: cmd_burst, kind: random, count: 4}\n"


def _starts(out, test="soc_t"):
    """(the class the test creates, what it is started on)"""
    body = _read(out, f"{test}.svh")
    created = [ln for ln in body.splitlines() if '::type_id::create("seq")' in ln]
    started = [ln for ln in body.splitlines() if "seq.start(" in ln]
    assert len(created) == 1 and len(started) == 1, body
    cls = created[0].split("=")[1].split("::")[0].strip()
    return cls, started[0].strip()


@pytest.mark.parametrize("subenvs", [False, True], ids=["bench", "composition"])
def test_a_declared_virtual_sequence_is_a_class_the_test_starts(tmp_path, subenvs):
    out = _gen(
        tmp_path,
        extra=_VSEQ,
        tests="tests: [{name: soc_t, vseq: both_vseq}]\n",
        subenvs=subenvs,
    )
    vs = _read(out, "both_vseq.svh")
    assert "class both_vseq extends soc_base_vseq;" in vs
    assert "cmd_seq1.start(p_sequencer.cmd_sqr);" in vs
    assert "rsp_seq2.start(p_sequencer.rsp_sqr);" in vs
    assert _starts(out) == ("both_vseq", "seq.start(e.vsqr);")
    pkg = _read(out, "soc_test_pkg.sv" if subenvs else "soc_env_pkg.sv")
    assert '`include "both_vseq.svh"' in pkg


def test_a_declared_virtual_sequence_comes_after_what_it_extends(tmp_path):
    pkg = _read(
        _gen(tmp_path, extra=_VSEQ, tests="tests: [{name: soc_t, vseq: both_vseq}]\n"),
        "soc_test_pkg.sv",
    )
    order = [
        pkg.index(f'`include "{f}"')
        for f in (
            "soc_virtual_sequencer.svh",
            "soc_base_vseq.svh",
            "soc_vseq.svh",
            "both_vseq.svh",
            "soc_t.svh",
        )
    ]
    assert order == sorted(order), pkg


def test_the_top_sequence_stays_and_a_plain_test_still_starts_it(tmp_path):
    # unlike a flat bench, a declared virtual sequence does not REPLACE the
    # automatic one: `<top>_vseq` is how the composed blocks get their stimulus
    out = _gen(
        tmp_path,
        extra=_VSEQ,
        tests="tests: [{name: soc_t, vseq: both_vseq}, {name: plain_t}]\n",
    )
    assert (out / "soc_vseq.svh").exists()
    assert _starts(out, "plain_t") == ("soc_vseq", "seq.start(e.vsqr);")
    assert _starts(out, "soc_t")[0] == "both_vseq"


@pytest.mark.parametrize("subenvs", [False, True], ids=["bench", "composition"])
def test_a_tests_own_sequence_is_started_on_its_agent(tmp_path, subenvs):
    out = _gen(
        tmp_path,
        cmd_extra=_LIB,
        tests="tests: [{name: soc_t, sequence: {agent: cmd, name: cmd_burst}}]\n",
        subenvs=subenvs,
    )
    assert _starts(out) == ("cmd_burst", "seq.start(e.cmd_agnt.sqr);")
    assert "seq.count" not in _read(out, "soc_t.svh")


def test_a_tests_sequence_count_override_is_rendered(tmp_path):
    out = _gen(
        tmp_path,
        cmd_extra=_LIB,
        tests="tests: [{name: soc_t, sequence: {agent: cmd, name: cmd_burst, count: 9}}]\n",
    )
    assert "    seq.count = 9;" in _read(out, "soc_t.svh")


def test_a_test_may_name_the_top_sequence(tmp_path):
    # always there on a subsystem top, so always nameable — the flat rule (two
    # stimulus agents, no declared vseq) does not decide it here
    out = _gen(tmp_path, agents=False, tests="tests: [{name: soc_t, vseq: soc_vseq}]\n")
    assert _starts(out) == ("soc_vseq", "seq.start(e.vsqr);")


def test_a_declared_virtual_sequence_may_not_take_the_top_sequences_name(tmp_path):
    taken = _VSEQ.replace("both_vseq", "soc_vseq")
    with pytest.raises(ValidationError, match="is the subsystem top's own"):
        ProjectConfig.from_yaml(_write_top(tmp_path, extra=taken))


def test_a_test_may_not_name_an_undeclared_virtual_sequence(tmp_path):
    with pytest.raises(ValidationError, match="is not a declared vsequence"):
        ProjectConfig.from_yaml(
            _write_top(tmp_path, tests="tests: [{name: soc_t, vseq: nope}]\n")
        )


def test_default_output_is_unchanged(tmp_path):
    # nothing declared: the test and the top sequence are what they always were
    out = _gen(tmp_path)
    assert _starts(out) == ("soc_vseq", "seq.start(e.vsqr);")
    assert '`uvm_info("soc_t", "about to start soc_vseq", UVM_FULL)' in _read(
        out, "soc_t.svh"
    )
    vs = _read(out, "soc_vseq.svh")
    assert "all concurrently" in vs
    assert "    // Run every block's stimulus concurrently\n    fork\n" in vs
    assert "      p1_pa_seq.start(p_sequencer.p1_pa_sqr);\n" in vs
    assert "      cmd_seq_h.start(p_sequencer.cmd_sqr);\n" in vs
    assert "    join\n" in vs


def test_auto_vseq_mode_sequential_starts_them_one_after_another(tmp_path):
    vs = _read(_gen(tmp_path, extra="auto_vseq_mode: sequential\n"), "soc_vseq.svh")
    assert "fork" not in vs and "join" not in vs
    assert "one after another" in vs
    a = vs.index("    p1_pa_seq.start(p_sequencer.p1_pa_sqr);\n")
    b = vs.index("    cmd_seq_h.start(p_sequencer.cmd_sqr);\n")
    c = vs.index("    rsp_seq_h.start(p_sequencer.rsp_sqr);\n")
    assert a < b < c
    # the pragma regions around the starts are where they were
    assert vs.index("vseq_body_pre end") < a and c < vs.index("vseq_body_post begin")


@pytest.mark.parametrize("subenvs", [False, True], ids=["bench", "composition"])
def test_auto_virtual_sequences_off_a_plain_test_starts_the_first_agent(
    tmp_path, subenvs
):
    out = _gen(tmp_path, extra="auto_virtual_sequences: false\n", subenvs=subenvs)
    assert _starts(out) == ("cmd_seq", "seq.start(e.cmd_agnt.sqr);")


def test_auto_virtual_sequences_off_keeps_the_top_sequence_and_its_name(tmp_path):
    # still generated — a parent composition starts it — and a test may name it
    out = _gen(
        tmp_path,
        extra="auto_virtual_sequences: false\n",
        tests="tests: [{name: soc_t}, {name: all_t, vseq: soc_vseq}]\n",
    )
    assert (out / "soc_vseq.svh").exists()
    assert _starts(out, "all_t") == ("soc_vseq", "seq.start(e.vsqr);")
    assert _starts(out, "soc_t")[0] == "cmd_seq"


def test_auto_virtual_sequences_off_with_nothing_to_fall_back_on_is_refused(tmp_path):
    with pytest.raises(ValidationError, match="with nothing to\\s+start"):
        ProjectConfig.from_yaml(
            _write_top(tmp_path, agents=False, extra="auto_virtual_sequences: false\n")
        )
    # every test names what it starts: nothing is left idle, nothing to refuse
    ProjectConfig.from_yaml(
        _write_top(
            tmp_path,
            agents=False,
            extra="auto_virtual_sequences: false\n",
            tests="tests: [{name: soc_t, vseq: soc_vseq}]\n",
        )
    )
    # and no test at all (`tests: []`; an absent key is the default `test1`, which
    # would be left idle like any other)
    ProjectConfig.from_yaml(
        _write_top(
            tmp_path,
            agents=False,
            extra="auto_virtual_sequences: false\n",
            tests="tests: []\n",
        )
    )


def test_auto_vseq_mode_is_each_levels_own(tmp_path):
    # examples/nested: a top over two clusters, each over two blocks. One cluster
    # goes sequential; its own sequence follows, the top's and the other's do not.
    for f in _NESTED.glob("*.yaml"):
        shutil.copy(f, tmp_path / f.name)
    with open(tmp_path / "clusterA.yaml", "a") as fh:
        fh.write("auto_vseq_mode: sequential\n")
    cfg = ProjectConfig.from_yaml(tmp_path / "nested.yaml")
    out = tmp_path / "gen"
    Generator(cfg).generate_all(out, backup=False)
    assert "fork" not in _read(out, "clusterA_vseq.svh")
    assert "fork" in _read(out, "clusterB_vseq.svh")
    assert "fork" in _read(out, "nested_vseq.svh")
