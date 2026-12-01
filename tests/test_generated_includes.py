"""The generated tree is closed: what is included exists, what exists is used.

Two bugs were the same sentence said twice: `generate` exited 0 (or crashed) on
a legal configuration, and nothing looked at the files it wrote as a SET.

- #125: `replicas` + `layout: packaged` wrote an env package that includes four
  files that are not generated, and twelve files nothing includes.
- #124: a composition with `tests: []` crashed in the template of `run.f`.

The property below is the cheap part of what a compiler would say: every
`` `include`` in a generated file names a generated file, every generated `.svh`
is included by something, and every generated `.sv` / `.c` is named in a
generated filelist. It is NOT a compile -- it knows nothing about a class used
without its file, or a filelist that is never chained with `-f`. It is checked on
the top configuration of every example directory, and on the shapes these two
issues are about.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from quick_uvm.generator import Generator
from quick_uvm.models import ProjectConfig

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
_INCLUDE = re.compile(r'^\s*`include\s+"([^"]+)"', re.M)
_CLEAN: tuple[list[str], list[str], list[str]] = ([], [], [])


def _example_configs() -> list[Path]:
    return sorted(
        d / f"{d.name}.yaml"
        for d in EXAMPLES.iterdir()
        if (d / f"{d.name}.yaml").exists()
    )


def _closure_findings(out: Path) -> tuple[list[str], list[str], list[str]]:
    """(includes of a file that was not generated,
    generated .svh nothing includes,
    generated .sv / .c no generated filelist names)"""
    files = [p for p in out.rglob("*") if p.is_file()]
    names = [p.name for p in files]
    # the generator writes one flat directory; if that ever changes, comparing
    # by basename below would silently stop meaning anything
    assert len(set(names)) == len(names), "two generated files share a name"
    included: set[str] = set()
    missing: list[str] = []
    listed: set[str] = set()
    for p in files:
        text = p.read_text(encoding="utf-8")
        if p.suffix in (".sv", ".svh"):
            for inc in _INCLUDE.findall(text):
                included.add(inc)
                # the one include that is the simulator's, not ours
                if inc not in names and inc != "uvm_macros.svh":
                    missing.append(f"{p.name} -> {inc}")
        elif p.suffix == ".f":
            for line in text.splitlines():
                for token in line.split("//")[0].split():
                    listed.add(Path(token.replace("\\", "/")).name)
    orphans = sorted(n for n in names if n.endswith(".svh") and n not in included)
    unlisted = sorted(n for n in names if n.endswith((".sv", ".c")) and n not in listed)
    return missing, orphans, unlisted


def _generate(config: Path, out: Path) -> Path:
    Generator(ProjectConfig.from_yaml(config)).generate_all(out)
    return out


def test_the_example_list_is_not_empty():
    # a glob that matches nothing would turn the parametrized test below into
    # zero tests, all of them passing
    assert len(_example_configs()) >= 40


@pytest.mark.parametrize("config", _example_configs(), ids=lambda p: p.parent.name)
def test_the_generated_tree_of_an_example_is_closed(config, tmp_path):
    missing, orphans, unlisted = _closure_findings(_generate(config, tmp_path))
    assert missing == [], "a generated file includes a file that is not generated"
    assert orphans == [], "a generated .svh is included by nothing"
    assert unlisted == [], "a generated .sv / .c is named in no generated filelist"


# ---- the shapes of #124 / #125 (no committed example has them) --------------------

_REPLICAS = """\
project: {{name: pipe}}
clock: {{period: 10, unit: ns}}
{extra}dut: {{name: pipe, clock: clk, reset: rst_n}}
reset: {{external: true}}
agents:
  - name: cmd
    interface: cmd_if
    sequence_item: cmd_seq_item
    replicas: 3
    ports:
      inputs: [{{name: d, width: 8}}]
      outputs: [{{name: q, width: 8, randomize: false}}]
"""

_PRODUCER = """\
project: {name: producer}
dut: {name: producer, clock: clk, reset: "", combinational: true}
agents:
  - name: prod
    interface: prod_if
    sequence_item: prod_item
    ports:
      inputs: [{name: pin, width: 8}]
      outputs: [{name: dout, width: 8, randomize: false}]
"""

_CONSUMER = """\
project: {name: consumer}
dut: {name: consumer, clock: clk, reset: "", combinational: true}
agents:
  - name: cons
    interface: cons_if
    sequence_item: cons_item
    active: false
    ports:
      inputs: [{name: din, width: 8}]
      outputs: [{name: cout, width: 8, randomize: false}]
"""

_TOP = """\
project: {{name: sys_top}}
clock: {{period: 10, unit: ns}}
layout: packaged
dut: {{name: sys_top, clock: clk, reset: "", combinational: true}}
subenvs:
  - {{name: p1, config: {first}}}
  - {{name: c1, config: consumer.yaml}}
"""

_WIRE = "connections:\n  - {from: p1.dout, to: c1.din}\n"

_BOUNDARY_REPLICAS = """\
reset: {external: true}
agents:
  - name: bnd
    interface: bnd_if
    sequence_item: bnd_item
    replicas: 2
    ports:
      inputs: [{name: z, width: 8}]
      outputs: [{name: zq, width: 8, randomize: false}]
"""

_FLAT_ONLY = "on the default `layout: flat` only"


def _write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def _composition(tmp_path: Path, tail: str = "", first: str = "producer.yaml") -> Path:
    _write(tmp_path, "producer.yaml", _PRODUCER)
    _write(tmp_path, "consumer.yaml", _CONSUMER)
    wire = _WIRE if first == "producer.yaml" else ""
    return _write(tmp_path, "top.yaml", _TOP.format(first=first) + wire + tail)


# ---- #125: per-instance scoreboards and the packaged env package ------------------


def test_replicas_on_the_flat_layout_is_closed(tmp_path):
    cfg = _write(tmp_path, "pipe.yaml", _REPLICAS.format(extra=""))
    out = _generate(cfg, tmp_path / "tb")
    assert (out / "pipe_cmd_2_scoreboard.svh").exists()
    assert _closure_findings(out) == _CLEAN


@pytest.mark.parametrize(
    "extra", ["layout: packaged\n", "layout: packaged\nkind: selftest\n"]
)
def test_replicas_on_a_packaged_env_is_refused(extra, tmp_path):
    """the env package has no per-instance branch; refuse, as `instances` does,
    rather than write a package that includes files that are not there"""
    cfg = _write(tmp_path, "pipe.yaml", _REPLICAS.format(extra=extra))
    with pytest.raises(Exception, match=_FLAT_ONLY):
        ProjectConfig.from_yaml(cfg)


def test_a_replicated_vip_generates_and_its_consumer_is_refused(tmp_path):
    """A VIP emits agent packages and a manifest -- no env package to get wrong.
    Its by-reference consumer is packaged, so it meets the fence: the message
    must name that case, because "use the flat layout" is not open to it."""
    vip = _write(
        tmp_path, "pipe.yaml", _REPLICAS.format(extra="layout: packaged\nkind: vip\n")
    )
    out = _generate(vip, tmp_path / "vip")
    assert not (out / "pipe_env_pkg.sv").exists()
    assert _closure_findings(out) == _CLEAN

    consumer = _write(
        tmp_path,
        "con.yaml",
        "project: {name: con}\nlayout: packaged\nclock: {period: 10, unit: ns}\n"
        "dut: {name: con, clock: clk, reset: rst_n}\nreset: {external: true}\n"
        "agents:\n  - {name: cmd, from_vip: vip/pipe.qvip}\n",
    )
    with pytest.raises(Exception, match=r"by reference \(`from_vip`\)"):
        ProjectConfig.from_yaml(consumer)


def test_a_replicated_block_is_refused_as_a_composition_child(tmp_path):
    """the second route to the same package: a composed block is emitted as an
    env package whatever its own layout says -- a FLAT child reached it"""
    _write(tmp_path, "rep.yaml", _REPLICAS.format(extra=""))
    top = _composition(tmp_path, first="rep.yaml")
    with pytest.raises(
        Exception, match="block 'pipe' uses agent `replicas`/`instances`"
    ):
        ProjectConfig.from_yaml(top)


def test_an_instanced_block_is_refused_as_a_composition_child(tmp_path):
    twowidth = (EXAMPLES / "twowidth" / "twowidth.yaml").read_text(encoding="utf-8")
    assert "instances:" in twowidth
    _write(tmp_path, "twowidth.yaml", twowidth)
    top = _composition(tmp_path, first="twowidth.yaml")
    with pytest.raises(Exception, match="uses agent `replicas`/`instances`"):
        ProjectConfig.from_yaml(top)


def test_a_replicated_boundary_agent_keeps_its_own_message(tmp_path):
    """a `subenvs` top is packaged by rule: "use the flat layout" would be advice
    it cannot follow, and the boundary-agent wall already says what is wrong"""
    top = _composition(tmp_path, _BOUNDARY_REPLICAS)
    with pytest.raises(Exception) as err:
        ProjectConfig.from_yaml(top)
    assert "not supported at a subsystem top" in str(err.value)
    assert _FLAT_ONLY not in str(err.value)


# ---- #124: a composition with no test ----------------------------------------------


def _run_f_head(out: Path) -> list[str]:
    return (out / "run.f").read_text(encoding="utf-8").splitlines()[:3]


def test_a_composition_with_no_tests_generates(tmp_path):
    """`tests: []` is legal; the subsystem run.f named `tests[0]`"""
    out = _generate(_composition(tmp_path, "tests: []\n"), tmp_path / "tb")
    head = _run_f_head(out)
    # the one test class a test-less composition generates -- and what it does
    assert head[1].endswith("+UVM_TESTNAME=sys_top_base_test")
    assert "starts no sequence" in head[2]
    assert "sys_top_base_test" in (out / "sys_top_test_pkg.sv").read_text("utf-8")
    assert "`uvm_component_utils(sys_top_base_test)" in (
        out / "sys_top_base_test.svh"
    ).read_text("utf-8")
    assert _closure_findings(out) == _CLEAN


def test_a_composition_with_a_test_still_names_it(tmp_path):
    out = _generate(_composition(tmp_path, "tests: [{name: smoke}]\n"), tmp_path / "tb")
    head = _run_f_head(out)
    assert head[1].endswith("+UVM_TESTNAME=smoke")
    assert head[2].startswith("-timescale")
    assert _closure_findings(out) == _CLEAN


def test_a_composition_with_the_default_test_keeps_its_head(tmp_path):
    out = _generate(_composition(tmp_path), tmp_path / "tb")
    head = _run_f_head(out)
    assert head[1] == "//   xrun -uvm -access +rwc -f run.f +UVM_TESTNAME=test1"
    assert head[2].startswith("-timescale")
