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
{dut}clock: {{period: {period}, unit: {unit}}}
agents:
  - name: {a}
    interface: {a}_if
    sequence_item: {a}_item
{passive}    ports:
      inputs:  [{{name: din,  width: 8}}]
      outputs: [{{name: dout, width: 8, randomize: false}}]
tests: [{{name: {n}_t}}]
{extra}"""

_CMD = """  - name: cmd
    interface: cmd_if
    sequence_item: cmd_item
{cmd_extra}    ports:
      inputs: [{{name: x, width: 8}}]
"""
_RSP = """  - name: rsp
    interface: rsp_if
    sequence_item: rsp_item
{rsp_extra}    ports:
      inputs: [{{name: r, width: 8}}]
      outputs: [{{name: y, width: 8, randomize: false}}]
"""
_PASSIVE = "    active: false\n"


def _leaf(n, a, clocked, active=True, clock=(10, "ns"), extra=""):
    return _LEAF.format(
        n=n,
        a=a,
        dut=(_CLOCKED if clocked else _COMB).format(n=n),
        passive="" if active else _PASSIVE,
        period=clock[0],
        unit=clock[1],
        extra=extra,
    )


def _write_top(
    tmp_path,
    *,
    clocked=(False, False),
    agents=True,
    extra="",
    tests="tests: [{name: soc_t}]\n",
    cmd_extra="",
    rsp_extra="",
    more_agents="",
    subenvs=True,
    leaf_clock=(10, "ns"),
    top_clock=(10, "ns"),
    producer_extra="",
):
    """A top with two blocks (`p1` produces, `c1` consumes) and, by default, two
    boundary agents `cmd` and `rsp`. `subenvs=False` writes the same top as an
    ordinary bench — the control for "on a bench it IS generated"."""
    (tmp_path / "producer.yaml").write_text(
        _leaf("producer", "pa", clocked[0], clock=leaf_clock, extra=producer_extra)
    )
    (tmp_path / "consumer.yaml").write_text(
        _leaf("consumer", "ca", clocked[1], active=False, clock=leaf_clock)
    )
    text = (
        "project: {name: soc}\n"
        "layout: packaged\n"
        "dut: {name: soc, clock: clk, reset: '', combinational: true}\n"
        f"clock: {{period: {top_clock[0]}, unit: {top_clock[1]}}}\n" + tests + extra
    )
    if agents:
        text += (
            "agents:\n"
            + _CMD.format(cmd_extra=cmd_extra)
            + _RSP.format(rsp_extra=rsp_extra)
            + more_agents
        )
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
    # #145 — over a clocked block (with a reset) they take the top's boundary
    # reset too; over combinational blocks only, nothing changed
    conns = ".clk(clk), .rst_n(rst_n)" if any(clocked) else "clk"
    assert f"  cmd_if cmd_if_inst ({conns});\n" in top
    assert f"  rsp_if rsp_if_inst ({conns});\n" in top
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
    assert refs == ["-F ../vip/gen/io_pkg.f"], filelist  # RELATIVE to the output dir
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


@pytest.mark.parametrize("subenvs", [False, True], ids=["bench", "composition"])
def test_bender_is_refused_when_the_config_is_loaded(tmp_path, subenvs):
    # a validation error — it used to be a bare ValueError out of `generate`,
    # `list` and `manifest` (a traceback), on a packaged bench too
    top = _write_top(
        tmp_path, extra="sim: {tools: [xcelium], bender: true}\n", subenvs=subenvs
    )
    with pytest.raises(ValidationError, match="sim.bender currently supports only"):
        ProjectConfig.from_yaml(top)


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
    with pytest.raises(ValueError, match="with nothing to\\s+start"):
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


# =============================================================================
# From the adversarial review of the first cut. Each of these was either a
# regression of it, a hole inside what it claimed, or a break its tests let by.
# =============================================================================

# --- a declared virtual sequence is a FILE: its name is one of the bench's ------

_LEAF_VSEQ = """virtual_sequences:
  - name: {name}
    body: [{{agent: pa, sequence: pa_seq}}]
"""


def _named(name):
    return _VSEQ.replace("both_vseq", name)


def test_a_declared_vseq_may_not_take_a_composed_blocks_vseq_name(tmp_path):
    # the block's `smoke.svh` and the top's were ONE file: the top's won, exit 0,
    # and the block's env package included a class extending `soc_base_vseq`
    top = _write_top(
        tmp_path,
        extra=_named("smoke"),
        producer_extra=_LEAF_VSEQ.format(name="smoke"),
    )
    with pytest.raises(ValueError, match="'smoke' is also the name of another"):
        ProjectConfig.from_yaml(top)
    # the same two declarations under different names are two files
    out = _gen(
        tmp_path,
        extra=_named("top_smoke"),
        producer_extra=_LEAF_VSEQ.format(name="smoke"),
    )
    assert "extends producer_base_vseq;" in _read(out, "smoke.svh")
    assert "extends soc_base_vseq;" in _read(out, "top_smoke.svh")


@pytest.mark.parametrize(
    "name",
    [
        "soc_t",  # a test
        "soc_env",  # the top's env
        "soc_base_vseq",  # what it would extend
        "soc_virtual_sequencer",
        "cmd_seq",  # a boundary agent's default sequence
        "cmd_driver",
        "pa_seq",  # a composed block's agent's
        "producer_env",  # a composed block's env
    ],
)
def test_a_declared_vseq_may_not_take_another_generated_files_name(tmp_path, name):
    with pytest.raises(ValueError, match="is also the name of another generated file"):
        ProjectConfig.from_yaml(_write_top(tmp_path, extra=_named(name)))


def test_a_blocks_own_vseq_name_is_not_the_tops_business(tmp_path):
    # loaded as a child the rule does not run: the block alone decides its names.
    # `producer_t` is the block's own TEST — a file only when the block is
    # generated alone, so the composition has one `producer_t.svh`
    top = _write_top(tmp_path, producer_extra=_LEAF_VSEQ.format(name="producer_t"))
    ProjectConfig.from_yaml(top)
    with pytest.raises(ValueError, match="named 'producer_t.svh'"):
        ProjectConfig.from_yaml(tmp_path / "producer.yaml")


def test_a_blocks_vseq_may_not_take_a_name_the_top_generates(tmp_path):
    # …but a name the TOP generates is one file for two classes (#129): this
    # shape was this file's "not the top's business" fixture, and generated
    # `soc_t.svh` twice — the test over the block's virtual sequence, which the
    # block's env package then included
    top = _write_top(tmp_path, producer_extra=_LEAF_VSEQ.format(name="soc_t"))
    with pytest.raises(ValueError, match="Two generated files are named 'soc_t.svh'"):
        ProjectConfig.from_yaml(top)


def test_a_declared_vseq_no_test_names_is_still_compiled(tmp_path):
    out = _gen(tmp_path, extra=_VSEQ)  # the only test names nothing
    assert (out / "both_vseq.svh").exists()
    assert '`include "both_vseq.svh"' in _read(out, "soc_test_pkg.sv")
    assert _starts(out) == ("soc_vseq", "seq.start(e.vsqr);")


# --- the rules about the generated bench are the TOP's, never a loaded block's --


def _nested(tmp_path, cluster_extra="", top_extra=""):
    for f in _NESTED.glob("*.yaml"):
        shutil.copy(f, tmp_path / f.name)
    with open(tmp_path / "clusterA.yaml", "a") as fh:
        fh.write(cluster_extra)
    with open(tmp_path / "nested.yaml", "a") as fh:
        fh.write(top_extra)
    return tmp_path / "nested.yaml"


def test_a_clusters_automatic_sequence_off_does_not_fail_its_parent(tmp_path):
    # a cluster's tests are never generated when it is composed, and it may have
    # no boundary agent: the "nothing to start" refusal fired for it, and named a
    # test of the cluster's that this composition does not have
    cfg = ProjectConfig.from_yaml(
        _nested(tmp_path, cluster_extra="auto_virtual_sequences: false\n")
    )
    out = tmp_path / "gen"
    Generator(cfg).generate_all(out, backup=False)
    assert "cA_seq.start(p_sequencer.cA_vsqr);" in _read(out, "nested_vseq.svh")
    # the same cluster, generated as the top of its own bench, IS refused
    with pytest.raises(ValueError, match="with nothing to\\s+start"):
        ProjectConfig.from_yaml(tmp_path / "clusterA.yaml")


def test_sequential_above_a_cluster_starts_the_clusters_sequence(tmp_path):
    cfg = ProjectConfig.from_yaml(
        _nested(tmp_path, top_extra="auto_vseq_mode: sequential\n")
    )
    out = tmp_path / "gen"
    Generator(cfg).generate_all(out, backup=False)
    vs = _read(out, "nested_vseq.svh")
    assert "fork" not in vs
    a = vs.index("    cA_seq.start(p_sequencer.cA_vsqr);\n")
    b = vs.index("    cB_seq.start(p_sequencer.cB_vsqr);\n")
    assert a < b
    assert "fork" in _read(out, "clusterA_vseq.svh")  # the cluster's own setting


def test_all_passive_boundary_agents_still_get_their_clock(tmp_path):
    # a passive agent's monitor samples on the interface's clock as well
    out = _gen(tmp_path, clocked=(True, True), cmd_extra=_PASSIVE, rsp_extra=_PASSIVE)
    top = _read(out, "tb_top.sv")
    assert _declares(top, "clk") and "  clkgen ck (clk);\n" in top


def test_automatic_off_starts_the_first_agent_that_sends_stimulus(tmp_path):
    # NOT agents[0]: a passive agent builds no sequencer
    out = _gen(tmp_path, extra="auto_virtual_sequences: false\n", cmd_extra=_PASSIVE)
    assert _starts(out) == ("rsp_seq", "seq.start(e.rsp_agnt.sqr);")


def test_automatic_off_with_passive_agents_only_is_refused_not_crashed(tmp_path):
    top = _write_top(
        tmp_path,
        extra="auto_virtual_sequences: false\n",
        cmd_extra=_PASSIVE,
        rsp_extra=_PASSIVE,
    )
    with pytest.raises(ValueError, match="no active boundary agent"):
        ProjectConfig.from_yaml(top)


# --- the shared clock's unit --------------------------------------------------


def test_the_tops_clock_unit_must_be_its_clocked_blocks(tmp_path):
    # `clk` is generated from the top's `clock:` under the blocks' -timescale:
    # 10 ns became 10 ps, a period of 1 a zero-delay loop
    top = _write_top(tmp_path, clocked=(True, True), leaf_clock=(4000, "ps"))
    with pytest.raises(ValueError, match="Give the top its clock in `ps`"):
        ProjectConfig.from_yaml(top)
    # a combinational block is on `clk` as well
    top = _write_top(
        tmp_path, clocked=(True, False), agents=False, leaf_clock=(4000, "ps")
    )
    with pytest.raises(ValueError, match="the combinational blocks"):
        ProjectConfig.from_yaml(top)


def test_units_that_agree_give_the_boundary_clock_the_tops_period(tmp_path):
    out = _gen(
        tmp_path,
        clocked=(True, True),
        leaf_clock=(4000, "ps"),
        top_clock=(20000, "ps"),
    )
    assert "-timescale 1ps/1ps" in _read(out, "run.f")
    assert "PERIOD = 20000" in _read(out, "clkgen.sv")
    top = _read(out, "tb_top.sv")
    assert "clkgen #(4000) ck_p1_clk (p1_clk);" in top and "clkgen ck (clk);" in top


def test_a_top_with_nothing_on_its_clock_keeps_any_unit(tmp_path):
    # no boundary agent, every block clocked: the top's `clock:` is not used, and
    # the wrappers take the blocks' unit, not the top's
    out = _gen(
        tmp_path,
        clocked=(True, True),
        agents=False,
        leaf_clock=(4000, "ps"),
        extra="sim: {tools: [xcelium, vcs, questa]}\n",
    )
    assert "-timescale 1ps/1ps" in _read(out, "run.f")
    assert "-timescale 1ps/1ps" in _read(out, "sim_xcelium.sh")
    assert "-timescale=1ps/1ps" in _read(out, "sim_vcs.sh")
    assert "-timescale 1ps/1ps" in _read(out, "sim_questa.sh")


# --- a VIP and its consumer agree on the interface's reset --------------------

_VIP_RESET = _VIP.replace(
    "clock: {period: 10, unit: ns}\n",
    "clock: {period: 10, unit: ns}\n"
    "dut: {name: iovip, clock: clk, reset: rst_n}\n"
    "reset: {external: true}\n",
)


def _make_vip_with_reset(tmp_path):
    vip = tmp_path / "vip"
    vip.mkdir()
    (vip / "iovip.yaml").write_text(_VIP_RESET)
    Generator(ProjectConfig.from_yaml(vip / "iovip.yaml")).generate_all(
        vip / "gen", backup=False
    )
    assert "interface io_if (input clk, input rst_n);" in _read(vip / "gen", "io_if.sv")
    return vip / "gen" / "iovip.qvip"


def test_the_vip_manifest_records_the_interfaces_reset(tmp_path):
    import yaml

    with_reset = yaml.safe_load(_make_vip_with_reset(tmp_path).read_text())
    assert with_reset["agents"]["io"]["reset"] == "rst_n"
    other = tmp_path / "plain"
    other.mkdir()
    _make_vip(other)
    plain = yaml.safe_load((other / "vip" / "gen" / "iovip.qvip").read_text())
    assert "reset" not in plain["agents"]["io"]  # no reset: no key (byte-identical)
    assert "interface io_if (input clk);" in _read(other / "vip" / "gen", "io_if.sv")


def test_a_vip_with_a_reset_takes_the_boundary_reset_on_a_subsystem_top(tmp_path):
    # the top instantiated `io_if io_if_inst (clk);` on a two-port interface whose
    # driver waits for the reset: every sequence on the agent hung, exit 0. #144
    # refused it; since #145 the top generates a reset of its own for its boundary
    # agents and connects it — over combinational blocks, released after 5 edges
    _make_vip_with_reset(tmp_path)
    cfg = ProjectConfig.from_yaml(_write_top(tmp_path, more_agents=_IO_REF))
    out = tmp_path / "gen"
    Generator(cfg).generate_all(out, backup=False)
    top = _read(out, "tb_top.sv")
    assert "  io_if io_if_inst (.clk(clk), .rst_n(rst_n));\n" in top
    assert "  logic rst_n;\n" in top
    assert "    repeat (5) @(posedge clk);\n    rst_n = 1'b1;" in top


def test_a_vip_with_a_reset_needs_a_consumer_that_drives_one(tmp_path):
    _make_vip_with_reset(tmp_path)
    top = _write_top(tmp_path, more_agents=_IO_REF, subenvs=False)  # a reset-less bench
    with pytest.raises(ValueError, match="no top-driven reset to\\s+connect"):
        ProjectConfig.from_yaml(top)
    # the bench that agrees with it: a top-driven reset into every interface
    text = top.read_text().replace(
        "dut: {name: soc, clock: clk, reset: '', combinational: true}\n",
        "dut: {name: soc, clock: clk, reset: rst_n}\nreset: {external: true}\n",
    )
    top.write_text(text)
    cfg = ProjectConfig.from_yaml(top)
    out = tmp_path / "gen"
    Generator(cfg).generate_all(out, backup=False)
    assert "io_if io_if_inst (.clk(clk), .rst_n(rst_n));" in _read(out, "tb_top.sv")


def test_an_older_manifest_is_read_from_the_vips_interface(tmp_path):
    # a VIP generated before the manifest recorded the reset: its interface,
    # generated next to the manifest, says it — and the mismatch is refused
    man = _make_vip_with_reset(tmp_path)
    text = man.read_text()
    assert "    reset_active_low: true\n" in text
    man.write_text(
        text.replace("    reset: rst_n\n", "").replace(
            "    reset_active_low: true\n", ""
        )
    )
    # ...and, older than 1.8.0, it does not say the reset's level, which a
    # subsystem top must drive (#145)
    with pytest.raises(ValueError, match="does not say whether that reset is active"):
        ProjectConfig.from_yaml(_write_top(tmp_path, more_agents=_IO_REF))
    # neither the manifest nor the interface: unknown is not a refusal
    (man.parent / "io_if.sv").unlink()
    ProjectConfig.from_yaml(_write_top(tmp_path, more_agents=_IO_REF))


_DRIVES_A_RESET = {
    "external": "dut: {name: soc, clock: clk, reset: rst_n}\nreset: {external: true}\n",
    "inferred": "dut: {name: soc, clock: clk, reset: rst_n}\n",
    "a list": "dut: {name: soc, clock: clk, reset: rst_n}\n"
    "reset: [{name: rst_n, clock: clk}]\n",
}


@pytest.mark.parametrize("shape", sorted(_DRIVES_A_RESET))
def test_a_vip_without_a_reset_is_refused_on_a_bench_that_drives_one(tmp_path, shape):
    # tb_top instantiated `io_if io_if_inst (.clk(clk), .rst_n(rst_n));` on the
    # VIP's `interface io_if (input clk);` and connected the DUT's reset to
    # `io_if_inst.rst_n`: a port and a signal that do not exist, exit 0
    _make_vip(tmp_path)
    top = _write_top(tmp_path, more_agents=_IO_REF, subenvs=False)
    top.write_text(
        top.read_text().replace(
            "dut: {name: soc, clock: clk, reset: '', combinational: true}\n",
            _DRIVES_A_RESET[shape],
        )
    )
    with pytest.raises(ValueError, match="whose interface takes no reset, but this"):
        ProjectConfig.from_yaml(top)


def _consumer(tmp_path, head):
    """A flat bench (or selftest) consuming `io` from `vip/gen/iovip.qvip`."""
    top = tmp_path / "con.yaml"
    top.write_text(
        "project: {name: con}\nlayout: packaged\nclock: {period: 10, unit: ns}\n"
        + head
        + "tests: [{name: con_t}]\nagents:\n"
        + _IO_REF
    )
    return top


@pytest.mark.parametrize("shape", ["external", "a list"])
def test_a_vip_and_its_consumer_agree_on_the_resets_name(tmp_path, shape):
    # the VIP's interface takes `rst_n`; the bench's reset is `arst_n`: tb_top
    # wrote `.arst_n(arst_n)` on `(input clk, input rst_n)`, exit 0
    _make_vip_with_reset(tmp_path)
    reset = (
        "reset: {external: true}\n"
        if shape == "external"
        else "reset: [{name: arst_n, clock: clk}]\n"
    )
    top = _consumer(tmp_path, "dut: {name: con, clock: clk, reset: arst_n}\n" + reset)
    with pytest.raises(ValueError, match="takes the reset 'rst_n', but this bench"):
        ProjectConfig.from_yaml(top)
    # the same name: generated, the interface on the bench's reset
    top.write_text(top.read_text().replace("arst_n", "rst_n"))
    out = tmp_path / "gen"
    Generator(ProjectConfig.from_yaml(top)).generate_all(out, backup=False)
    assert "io_if io_if_inst (.clk(clk), .rst_n(rst_n));" in _read(out, "tb_top.sv")


def test_a_selftest_connects_no_reset_list_to_a_vips_interface(tmp_path):
    # selftest_top.sv.j2 has no multi-domain path: under a reset LIST it writes
    # `io_if io_if_inst (clk);` — a VIP without a reset agrees with that, and a
    # VIP with one would float (the forward check used `agent_reset`, which
    # answers the list's entry, and let it through)
    head = (
        "kind: selftest\ndut: {name: con, clock: clk, reset: rst_n}\n"
        "reset: [{name: rst_n, clock: clk}]\n"
    )
    plain = tmp_path / "plain"
    plain.mkdir()
    _make_vip(plain)
    out = plain / "gen"
    Generator(ProjectConfig.from_yaml(_consumer(plain, head))).generate_all(
        out, backup=False
    )
    assert "io_if io_if_inst (clk);" in _read(out, "tb_top.sv")
    _make_vip_with_reset(tmp_path)
    with pytest.raises(ValueError, match="no top-driven reset to\\s+connect"):
        ProjectConfig.from_yaml(_consumer(tmp_path, head))


def test_a_vip_without_a_reset_agrees_with_a_bench_without_one(tmp_path):
    # the control: the reset-less bench instantiates the interface on its clock
    _make_vip(tmp_path)
    for subenvs in (False, True):
        out = _gen(tmp_path, more_agents=_IO_REF, subenvs=subenvs)
        top = _read(out, "tb_top.sv")
        assert (
            "io_if io_if_inst (clk);" in top or "io_if io_if_inst (.clk(clk));" in top
        ), top


def test_the_interface_header_is_read_with_its_parameters_and_comments():
    from quick_uvm.models import _interface_header_ports as ports

    assert ports("interface io_if (input clk);", "io_if") == ["clk"]
    assert ports(
        "// interface io_if (input clk);\n"
        "interface io_if #(parameter int W = $clog2(8), int N = (2)) /* x */\n"
        "  (input clk, input logic [0:0] arst_ni);",
        "io_if",
    ) == ["clk", "arst_ni"]
    assert ports("interface io_iface (input clk, input rst_n);", "io_if") is None
    assert ports("interface io_if;", "io_if") is None


# --- what is already in the output folder -------------------------------------


def test_a_stale_local_copy_of_a_vip_agent_stops_the_generation(tmp_path):
    # the released generator wrote the agent's files into the bench; the VIP's
    # package then includes THOSE (`+incdir+.`), not the VIP's — simulated
    from quick_uvm.generator import GenerationError

    _make_vip(tmp_path)
    cfg = ProjectConfig.from_yaml(_write_top(tmp_path, more_agents=_IO_REF))
    out = tmp_path / "gen"
    out.mkdir()
    for name in ("io_driver.svh", "io_pkg.sv", "io_seq.svh"):
        (out / name).write_text("// what an older generator left here\n")
    with pytest.raises(GenerationError) as exc:
        Generator(cfg).generate_all(out, backup=False)
    msg = str(exc.value)
    assert "io_driver.svh" in msg and "io_pkg.sv" in msg and "io_seq.svh" in msg
    assert "delete them" in msg
    assert not (out / "tb_top.sv").exists(), "refused BEFORE anything is written"
    # nothing was deleted for the user; once they are gone the bench generates
    for name in ("io_driver.svh", "io_pkg.sv", "io_seq.svh"):
        assert (out / name).exists()
        (out / name).unlink()
    Generator(cfg).generate_all(out, backup=False)
    assert "-F ../vip/gen/io_pkg.f" in _read(out, "soc_test_pkg.f")


def test_a_vip_generated_into_the_output_folder_is_not_a_stale_copy(tmp_path):
    out = tmp_path / "gen"
    (tmp_path / "iovip.yaml").write_text(_VIP)
    Generator(ProjectConfig.from_yaml(tmp_path / "iovip.yaml")).generate_all(
        out, backup=False
    )
    ref = "  - {name: io, from_vip: gen/iovip.qvip}\n"
    cfg = ProjectConfig.from_yaml(_write_top(tmp_path, more_agents=ref))
    Generator(cfg).generate_all(out, backup=False)  # the VIP's files ARE these
    assert "-F io_pkg.f" in _read(out, "soc_test_pkg.f")


_HAND_CLK = "  logic clk;                 // by hand\n  clkgen #(10) ck (clk);\n"


def test_a_hand_declared_clk_from_before_the_fix_is_named_not_duplicated(tmp_path):
    # the way around #140 was a hand-written `logic clk; clkgen … ck (clk);` in a
    # marked region of the top; the region is preserved, the top declares it now
    from quick_uvm.generator import GenerationError

    cfg = ProjectConfig.from_yaml(_write_top(tmp_path, clocked=(True, True)))
    out = tmp_path / "gen"
    Generator(cfg).generate_all(out, backup=False)
    top = out / "tb_top.sv"
    marker = "  // pragma quickuvm custom reset_generator_p1_rst_n begin\n"
    text = top.read_text()
    assert marker in text
    top.write_text(text.replace(marker, marker + _HAND_CLK))
    with pytest.raises(GenerationError, match="`clk` is declared or driven twice"):
        Generator(cfg).generate_all(out, backup=False)
    assert _HAND_CLK in top.read_text(), "the file is left as the user wrote it"
    # a comment that mentions it is not a declaration
    top.write_text(
        text.replace(marker, marker + "  // was: logic clk; clkgen ck (clk);\n")
    )
    Generator(cfg).generate_all(out, backup=False)


def test_the_vip_path_survives_another_drive(tmp_path, monkeypatch):
    # Windows: no relative path joins two drives, and `list` / `manifest` / a dry
    # run died in os.path.relpath. The absolute path is written instead.
    import os

    _make_vip(tmp_path)
    cfg = ProjectConfig.from_yaml(_write_top(tmp_path, more_agents=_IO_REF))

    def other_drive(path, start=None):
        raise ValueError("path is on mount 'C:', start on mount 'D:'")

    monkeypatch.setattr(os.path, "relpath", other_drive)
    gen = Generator(cfg)
    gen._output_dir = tmp_path / "gen"
    paths = gen._agent_ref_filelists()
    assert paths["io"].endswith("/vip/gen/io_pkg.f") and "\\" not in paths["io"]
    assert Path(paths["io"]).is_absolute()


def _short_path(p):
    """The Windows 8.3 spelling of an existing folder, or None (not Windows, or
    the volume has no short names)."""
    import sys

    if sys.platform != "win32":
        return None
    import ctypes

    buf = ctypes.create_unicode_buffer(32768)
    n = ctypes.windll.kernel32.GetShortPathNameW(str(p), buf, len(buf))
    short = buf.value if 0 < n < len(buf) else ""
    return Path(short) if short and short.lower() != str(p).lower() else None


@pytest.mark.parametrize("spelling", ["symlink", "8.3 short name"])
def test_the_vip_path_is_relative_to_the_folder_whatever_its_spelling(
    tmp_path, spelling
):
    # The VIP's filelist is resolved when the manifest is read; the output folder
    # was not. Two spellings of one folder made a `-F` that climbed to their common
    # root and came down the other spelling — right on the machine that generated
    # it, wrong once the bench is copied (seen with a Windows short path).
    real = tmp_path / "real bench"
    real.mkdir()
    _make_vip(real)
    top = _write_top(real, more_agents=_IO_REF, subenvs=False)
    if spelling == "symlink":
        other = tmp_path / "link"
        try:
            other.symlink_to(real, target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("no symbolic links here")
    else:
        other = _short_path(real)
        if other is None:
            pytest.skip("no 8.3 short names here")
    cfg = ProjectConfig.from_yaml(other / top.name)
    gen = Generator(cfg)
    gen._output_dir = other / "gen"
    assert gen._agent_ref_filelists()["io"] == "../vip/gen/io_pkg.f"


# --- a composed block's C reference model -------------------------------------

_C_MODEL = (
    "analysis:\n"
    "  scoreboards:\n"
    "    - {name: sbd, source: pa, reference_model: {language: c}}\n"
)


def test_a_blocks_c_reference_model_is_compiled_by_the_run_commands(tmp_path):
    out = _gen(
        tmp_path,
        producer_extra=_C_MODEL,
        extra="sim: {tools: [xcelium, vcs, questa]}\n",
    )
    assert (out / "producer_reference_model.c").exists()
    assert "\nproducer_reference_model.c\n" in _read(out, "run.f")
    for sh in ("sim_xcelium.sh", "sim_vcs.sh", "sim_questa.sh"):
        assert "  producer_reference_model.c \\\n" in _read(out, sh), sh


def test_no_c_model_no_line(tmp_path):
    out = _gen(tmp_path, extra="sim: {tools: [xcelium]}\n")
    assert "reference_model.c" not in _read(out, "run.f")
    assert "reference_model.c" not in _read(out, "sim_xcelium.sh")


# --- `resolve` and `manifest` say what is generated ---------------------------


def test_resolve_says_what_each_test_starts(tmp_path):
    cfg = ProjectConfig.from_yaml(
        _write_top(
            tmp_path,
            extra=_VSEQ,
            cmd_extra=_LIB,
            tests=(
                "tests:\n"
                "  - {name: plain_t}\n"
                "  - {name: vseq_t, vseq: both_vseq}\n"
                "  - {name: seq_t, sequence: {agent: cmd, name: cmd_burst}}\n"
                "  - {name: top_t, vseq: soc_vseq}\n"
            ),
        )
    )
    starts = {t["name"]: t["starts"] for t in cfg.resolved()["tests"]}
    assert starts == {
        "plain_t": "soc_vseq",
        "vseq_t": "both_vseq",
        "seq_t": "cmd_burst",
        "top_t": "soc_vseq",
    }
    # and it is the generated tests' answer, one rule for both
    out = tmp_path / "gen"
    Generator(cfg).generate_all(out, backup=False)
    for name, cls in starts.items():
        assert _starts(out, name)[0] == cls


def test_resolve_follows_the_automatic_sequences_settings(tmp_path):
    cfg = ProjectConfig.from_yaml(
        _write_top(
            tmp_path,
            extra="auto_virtual_sequences: false\nauto_vseq_mode: sequential\n",
        )
    )
    r = cfg.resolved()
    assert r["tests"] == [{"name": "soc_t", "origin": "declared", "starts": "cmd_seq"}]
    # the top sequence is still generated — and in the mode the config names
    assert r["virtual_sequences"] == [
        {"name": "soc_vseq", "origin": "inferred", "mode": "sequential"}
    ]


def test_a_flat_bench_reports_no_starts(tmp_path):
    cfg = ProjectConfig.from_yaml(_write_top(tmp_path, subenvs=False))
    assert all("starts" not in t for t in cfg.resolved()["tests"])


def test_manifest_owns_a_declared_vseq_by_its_name(tmp_path):
    cfg = ProjectConfig.from_yaml(_write_top(tmp_path, extra=_VSEQ))
    owners = {
        e["owner"]: [f["file"] for f in e["files"]]
        for e in Generator(cfg).manifest(output_dir=tmp_path / "gen")["elements"]
    }
    assert owners["vseq:both_vseq"] == ["both_vseq.svh"]


# --- #145: the boundary agents' reset --------------------------------------------
#
# A subsystem top is a combinational shell: its boundary agents had no reset, and
# started at the first edge of `clk` while every clocked block was held in reset
# for five edges of its own clock (simulated: a test that ran a boundary sequence
# ended at 35 ns, the blocks left reset at 45 ns). Now a boundary agent names the
# block whose clock and reset it runs on (`block:`), and one that names none takes
# a reset the top generates, released once every clocked block is out of reset.


def _gen_cfg(tmp_path, top_path):
    cfg = ProjectConfig.from_yaml(top_path)
    out = tmp_path / "gen"
    Generator(cfg).generate_all(out, backup=False)
    return out


def test_boundary_reset_waits_for_every_clocked_block(tmp_path):
    out = _gen(tmp_path, clocked=(True, True))
    top = _read(out, "tb_top.sv")
    assert "  logic rst_n;\n" in top
    assert "    wait (p1_rst_n === 1'b1 && c1_rst_n === 1'b1);\n" in top
    assert "    @(posedge clk);\n    rst_n = 1'b1;   // deassert\n" in top
    # in a marked section of its own, as each block's reset generator is
    assert "// pragma quickuvm custom reset_generator_rst_n begin" in top
    # the agents take it and wait for it, as a block's agents wait for theirs
    assert "interface cmd_if (input clk, input rst_n);" in _read(out, "cmd_if.sv")
    assert "wait (vif.rst_n === 1'b1);" in _read(out, "cmd_driver.svh")
    assert "wait (vif.rst_n === 1'b1);" in _read(out, "cmd_monitor.svh")


def test_boundary_reset_waits_only_for_the_blocks_that_have_one(tmp_path):
    top = _read(_gen(tmp_path, clocked=(True, False)), "tb_top.sv")
    assert "    wait (p1_rst_n === 1'b1);\n" in top
    assert "c1_rst_n" not in top


def test_boundary_reset_waits_for_an_active_high_block_at_its_level(tmp_path):
    top_path = _write_top(tmp_path, clocked=(True, True))
    prod = tmp_path / "producer.yaml"
    prod.write_text(
        prod.read_text().replace(
            "reset: {external: true}", "reset: {external: true, active_low: false}"
        )
    )
    top = _read(_gen_cfg(tmp_path, top_path), "tb_top.sv")
    assert "    wait (p1_rst_n === 1'b0 && c1_rst_n === 1'b1);\n" in top


def test_no_boundary_reset_over_combinational_blocks(tmp_path):
    # nothing to wait for: the output is what it was (byte-identical)
    out = _gen(tmp_path, clocked=(False, False))
    top = _read(out, "tb_top.sv")
    assert "rst_n" not in top
    assert "interface cmd_if (input clk);" in _read(out, "cmd_if.sv")


_LISTED = "reset: [{name: arst_n}]\n"
_DUT_DRIVEN = "clock: [{name: clk}, {name: sck, source: dut}]\n"


def _beside_a_combinational_block(tmp_path, domains, active=True, nested=False):
    """A composition whose block `p1` is combinational and has `domains` in its file."""
    text = _leaf("producer", "pa", False, active)
    clock = "clock: {period: 10, unit: ns}\n"
    assert clock in text
    domains = domains if "clock:" in domains else clock + domains
    path = _write_top(tmp_path, clocked=(False, True))
    (tmp_path / "producer.yaml").write_text(text.replace(clock, domains))
    if nested:
        path.rename(tmp_path / "mid.yaml")
        path.write_text(
            "project: {name: o}\nlayout: packaged\n"
            + _COMB.format(n="o")
            + "subenvs:\n"
            "  - {name: m0, config: mid.yaml}\n  - {name: m1, config: mid.yaml}\n"
            "tests: [{name: o_t}]\n"
        )
        mid = (tmp_path / "mid.yaml").read_text()
        (tmp_path / "mid.yaml").write_text(
            mid[: mid.index("agents:")] + mid[mid.index("subenvs:") :]
        )
    return path


@pytest.mark.parametrize("nested", [False, True], ids=["flat", "nested"])
@pytest.mark.parametrize("active", [True, False], ids=["active", "passive"])
@pytest.mark.parametrize(
    ("domains", "said"),
    [
        (_LISTED, r"'producer' is combinational and its `reset:` lists 'arst_n'"),
        (_DUT_DRIVEN, r"'producer' is combinational and its DUT drives .*'sck'"),
    ],
    ids=["reset", "dut-clock"],
)
def test_a_combinational_block_has_only_the_clock_of_the_top(
    tmp_path, domains, said, active, nested
):
    """Simulated as they were generated: the interfaces' reset port was unconnected, so
    an active agent's test never ended, and with a passive agent it passed with no
    sample; the clock path had no clock to make its own from."""
    path = _beside_a_combinational_block(tmp_path, domains, active, nested)
    with pytest.raises(ValueError, match=said):
        ProjectConfig.from_yaml(path)
    # alone, the block is what it was: its own tb_top has the net
    Generator(ProjectConfig.from_yaml(tmp_path / "producer.yaml")).generate_all(
        tmp_path / "own"
    )


def test_a_combinational_blocks_own_clocks_are_the_tops(tmp_path):
    """Clocks that a bench generates are only a cadence to such a block."""
    for domains in ("", "clock: [{name: fast}, {name: slow, period: 40}]\n"):
        path = _beside_a_combinational_block(tmp_path, domains)
        out = tmp_path / "gen"
        Generator(ProjectConfig.from_yaml(path)).generate_all(out, backup=False)
        assert "pa_if p1_pa_if_inst (clk);" in _read(out, "tb_top.sv")


def test_a_boundary_agent_runs_on_its_blocks_clock_and_reset(tmp_path):
    out = _gen(tmp_path, clocked=(True, True), cmd_extra="    block: c1\n")
    top = _read(out, "tb_top.sv")
    assert "  cmd_if cmd_if_inst (.clk(c1_clk), .rst_n(c1_rst_n));\n" in top
    # the other agent names no block: it takes the top's boundary reset
    assert "  rsp_if rsp_if_inst (.clk(clk), .rst_n(rst_n));\n" in top
    assert "wait (vif.rst_n === 1'b1);" in _read(out, "cmd_driver.svh")


def test_every_agent_in_a_block_needs_no_boundary_reset(tmp_path):
    out = _gen(
        tmp_path,
        clocked=(True, True),
        cmd_extra="    block: c1\n",
        rsp_extra="    block: p1\n",
    )
    top = _read(out, "tb_top.sv")
    assert "  logic rst_n;" not in top
    assert "  rsp_if rsp_if_inst (.clk(p1_clk), .rst_n(p1_rst_n));\n" in top


def _skew(out, agent):
    line = next(
        ln for ln in _read(out, f"{agent}_if.sv").splitlines() if "output #" in ln
    )
    return line.strip()


def test_a_boundary_agent_takes_its_blocks_clock_period(tmp_path):
    # the drive skew of its clocking block is 20% of the BLOCK's period (20 ns),
    # where the agent on the top's `clk` (10 ns) gets 20% of that
    out = _gen(
        tmp_path,
        clocked=(True, True),
        cmd_extra="    block: c1\n",
        leaf_clock=(20, "ns"),
    )
    assert _skew(out, "cmd") == "default input #1step output #4;"
    assert _skew(out, "rsp") == "default input #1step output #2;"


def test_agents_that_all_name_a_block_need_no_shared_clock_nor_its_unit(tmp_path):
    # nothing runs on `clk`: the top's `clock:` is not used, so its unit need not
    # be the blocks' (#140's refusal is about what runs on `clk`), and a block
    # agent's period is read in the blocks' unit — 20% of 10 ps under 1 ps
    out = _gen(
        tmp_path,
        clocked=(True, True),
        cmd_extra="    block: c1\n",
        rsp_extra="    block: p1\n",
        leaf_clock=(10, "ps"),
    )
    top = _read(out, "tb_top.sv")
    assert not _declares(top, "clk")
    assert "clkgen ck (clk);" not in top
    assert _skew(out, "cmd") == "default input #1step output #2;"
    assert "-timescale 1ps/1ps" in _read(out, "run.f")


def test_an_agent_on_the_shared_clock_still_needs_its_unit(tmp_path):
    with pytest.raises(ValueError, match="its boundary agents"):
        ProjectConfig.from_yaml(
            _write_top(
                tmp_path,
                clocked=(True, True),
                cmd_extra="    block: c1\n",
                leaf_clock=(10, "ps"),
            )
        )


@pytest.mark.parametrize(
    ("kw", "match"),
    [
        (dict(cmd_extra="    block: c1\n", subenvs=False), "this bench composes none"),
        (
            dict(cmd_extra="    block: nope\n", clocked=(True, True)),
            "names no composed",
        ),
        (
            dict(cmd_extra="    block: c1\n    clock: clk\n", clocked=(True, True)),
            "remove its\\s+`clock:`",
        ),
        (dict(cmd_extra="    block: c1\n", clocked=(True, False)), "combinational"),
    ],
    ids=["no-subenvs", "unknown", "with-clock", "combinational"],
)
def test_block_is_refused_where_it_cannot_say_anything(tmp_path, kw, match):
    with pytest.raises(ValueError, match=match):
        ProjectConfig.from_yaml(_write_top(tmp_path, **kw))


def _agent_driven_consumer(tmp_path):
    # the consumer's reset is driven by an agent of its own (an active one: `ca` is
    # passive): no `reset: {external: true}`, the reset among that agent's inputs
    c = tmp_path / "consumer.yaml"
    c.write_text(
        c.read_text()
        .replace("reset: {external: true}\n", "")
        .replace(
            "tests:",
            "  - {name: ra, interface: ra_if, sequence_item: ra_item, "
            "ports: {inputs: [{name: rst_n}], outputs: [{name: up}]}}\ntests:",
        )
    )


def test_block_names_no_block_whose_reset_its_own_agent_drives(tmp_path):
    # the top has no net of that reset, nor a time it is released at: the agent
    # would take the block's clock and no reset, and start inside it
    top_path = _write_top(tmp_path, clocked=(True, True), cmd_extra="    block: c1\n")
    _agent_driven_consumer(tmp_path)
    with pytest.raises(ValueError, match="one of its own agents drives"):
        ProjectConfig.from_yaml(top_path)


def test_the_boundary_reset_does_not_wait_for_an_agent_driven_block_reset(tmp_path):
    # what the top can wait for is the reset it generates; an agent-driven one is
    # released by a sequence that a test may not start (said in the CHANGELOG)
    top_path = _write_top(tmp_path, clocked=(True, True))
    _agent_driven_consumer(tmp_path)
    top = _read(_gen_cfg(tmp_path, top_path), "tb_top.sv")
    assert "    wait (p1_rst_n === 1'b1);\n" in top


def test_a_port_named_like_the_reset_is_refused(tmp_path):
    top_path = _write_top(tmp_path, clocked=(True, True))
    top_path.write_text(
        top_path.read_text().replace(
            "inputs: [{name: x, width: 8}]", "inputs: [{name: rst_n, width: 1}]"
        )
    )
    with pytest.raises(ValueError, match="has a port named 'rst_n'"):
        ProjectConfig.from_yaml(top_path)


def test_the_vip_manifest_records_the_resets_level(tmp_path):
    import yaml

    man = yaml.safe_load(_make_vip_with_reset(tmp_path).read_text())
    assert man["agents"]["io"]["reset_active_low"] is True


def test_a_vip_in_a_block_takes_the_blocks_reset_at_its_own_level(tmp_path):
    man = _make_vip_with_reset(tmp_path)
    ref = "  - {name: io, from_vip: vip/gen/iovip.qvip, block: c1}\n"
    out = _gen(tmp_path, clocked=(True, True), more_agents=ref)
    assert "  io_if io_if_inst (.clk(c1_clk), .rst_n(c1_rst_n));\n" in _read(
        out, "tb_top.sv"
    )
    # a VIP that waits for a HIGH level is driven the block's reset inverted
    man.write_text(
        man.read_text().replace("reset_active_low: true", "reset_active_low: false")
    )
    (tmp_path / "hi").mkdir()
    out = _gen(
        tmp_path / "hi",
        clocked=(True, True),
        more_agents=ref.replace("vip/", "../vip/"),
    )
    assert "  io_if io_if_inst (.clk(c1_clk), .rst_n(!c1_rst_n));\n" in _read(
        out, "tb_top.sv"
    )


def test_a_vip_in_a_block_without_a_reset_is_refused(tmp_path):
    _make_vip_with_reset(tmp_path)
    top_path = _write_top(
        tmp_path,
        clocked=(True, True),
        more_agents="  - {name: io, from_vip: vip/gen/iovip.qvip, block: c1}\n",
    )
    cons = tmp_path / "consumer.yaml"
    cons.write_text(
        cons.read_text()
        .replace("reset: rst_n}", "reset: ''}")
        .replace("reset: {external: true}\n", "")
    )
    with pytest.raises(ValueError, match="block 'c1' has none to\\s+give it"):
        ProjectConfig.from_yaml(top_path)


def test_no_boundary_reset_where_no_boundary_agent_takes_it(tmp_path):
    # a reset-less VIP is instantiated on `clk` alone: a boundary reset beside it
    # would be a net nothing reads (the top is what 1.7.0 generated)
    _make_vip(tmp_path)
    top = _read(
        _gen(tmp_path, clocked=(True, True), agents=False, extra="agents:\n" + _IO_REF),
        "tb_top.sv",
    )
    assert "  io_if io_if_inst (clk);\n" in top
    assert "rst_n;" not in top.replace("p1_rst_n;", "").replace("c1_rst_n;", "")
    assert "reset_generator_rst_n" not in top


_VIP_TWO_DOMAINS = """project: {name: iovip}
kind: vip
layout: packaged
clock:
  - {name: clk, period: 10, unit: ns}
  - {name: clk_b, period: 20, unit: ns}
dut: {name: iovip, clock: clk, reset: rst_n}
reset: [{name: rst_n, clock: clk}, {name: rst_b_n, clock: clk_b}]
agents:
  - name: io
    interface: io_if
    sequence_item: io_item
    clock: clk_b
    ports:
      inputs:  [{name: din,  width: 8}]
      outputs: [{name: dout, width: 8, randomize: false}]
  - name: io2
    interface: io2_if
    sequence_item: io2_item
    ports:
      inputs:  [{name: d2,  width: 8}]
"""


def test_a_vip_agent_of_another_domain_takes_the_block_it_is_put_in(tmp_path):
    # the VIP's own `clock:` / `reset:` named ITS domains; `block` says where the
    # consumer runs it, and its interface's reset port keeps the VIP's name
    vip = tmp_path / "vip"
    vip.mkdir()
    (vip / "iovip.yaml").write_text(_VIP_TWO_DOMAINS)
    Generator(ProjectConfig.from_yaml(vip / "iovip.yaml")).generate_all(
        vip / "gen", backup=False
    )
    ref = "  - {name: io, from_vip: vip/gen/iovip.qvip, block: c1}\n"
    out = _gen(tmp_path, clocked=(True, True), more_agents=ref)
    assert "  io_if io_if_inst (.clk(c1_clk), .rst_b_n(c1_rst_n));\n" in _read(
        out, "tb_top.sv"
    )


def test_a_vip_without_a_reset_in_a_block_takes_only_its_clock(tmp_path):
    _make_vip(tmp_path)
    ref = "  - {name: io, from_vip: vip/gen/iovip.qvip, block: c1}\n"
    out = _gen(tmp_path, clocked=(True, True), more_agents=ref)
    assert "  io_if io_if_inst (.clk(c1_clk));\n" in _read(out, "tb_top.sv")
