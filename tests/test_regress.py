"""R1 — the regression + coverage runner (opt-in `regress:` block)."""

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner
from pydantic import ValidationError

from quick_uvm.cli import main
from quick_uvm.generator import Generator
from quick_uvm.models import ProjectConfig

_BASE = {
    "project": {"name": "r_tb", "author": "a@b.c"},
    "dut": {"name": "r", "clock": "clk", "reset": "", "combinational": True},
    "agents": [
        {
            "name": "io",
            "interface": "io_if",
            "sequence_item": "io_seq_item",
            "ports": {
                "inputs": [{"name": "a", "width": 8, "randomize": True}],
                "outputs": [{"name": "y", "width": 8}],
            },
        }
    ],
    "tests": [{"name": "rand_test"}],
}


def _gen(tmp_path, **over):
    cfg = ProjectConfig.model_validate({**_BASE, **over})
    Generator(cfg).generate_all(tmp_path, backup=False)
    return cfg


def test_absent_emits_no_makefile(tmp_path):
    """Opt-in: no `regress:` => no Makefile => existing benches byte-identical."""
    _gen(tmp_path)
    assert not (tmp_path / "Makefile").exists()


def test_present_emits_makefile(tmp_path):
    _gen(tmp_path, regress={})
    mk = (tmp_path / "Makefile").read_text()
    assert "JOBS      ?= rand_test:1" in mk
    assert "TEST      ?= rand_test" in mk
    # Drives the REAL-RTL filelist, not the generated DUT stub.
    assert "FILELIST ?= ../sim/xrun.f" in mk


def test_seeds_and_per_test_override(tmp_path):
    _gen(
        tmp_path,
        regress={"seeds": 2},
        tests=[{"name": "rand_test", "seeds": 5}, {"name": "smoke_test"}],
    )
    mk = (tmp_path / "Makefile").read_text()
    # rand_test overrides; smoke_test inherits regress.seeds.
    assert "JOBS      ?= rand_test:5 smoke_test:2" in mk


def test_testlist_includes_ral_and_csr_tests(tmp_path):
    """The RAL reg_test's CLASS is the bare `reg_test` — only its FILE is prefixed.

    A testlist that emitted `r_reg_test` would hand +UVM_TESTNAME an unregistered
    name and the run would die in the UVM factory.
    """
    cfg = _gen(
        tmp_path,
        regress={},
        register_model={
            "package": "r_ral_pkg",
            "block": "r_reg_block",
            "bus_agent": "io",
            "csr_tests": ["hw_reset", "rw"],
        },
    )
    names = [j["name"] for j in cfg.regress_jobs]
    assert names == ["rand_test", "reg_test", "r_csr_hw_reset_test", "r_csr_rw_test"]
    assert "r_reg_test" not in names
    mk = (tmp_path / "Makefile").read_text()
    assert "reg_test:1" in mk and "r_csr_rw_test:1" in mk


def test_coverage_off_omits_the_merge_flow(tmp_path):
    """No half-wired coverage: with coverage off there is no `cov` target and no
    dangling -coverage flags referencing undefined COVWORK/COVSCOPE vars."""
    _gen(tmp_path, regress={"coverage": False})
    mk = (tmp_path / "Makefile").read_text()
    assert "imc -exec" not in mk
    assert "-coverage all" not in mk
    assert "COVWORK" not in mk


def test_coverage_on_emits_imc_merge_and_report(tmp_path):
    _gen(tmp_path, regress={})
    mk = (tmp_path / "Makefile").read_text()
    assert "-coverage all" in mk
    # imc's -batch/-exec are mutually exclusive; a command file passed to -exec alone.
    assert "imc -exec" in mk
    assert "imc -batch" not in mk
    # Text report needs the legacy `report -summary -text` (report_metrics is HTML-only).
    assert "report -summary -text" in mk


def test_verdict_does_not_trust_the_exit_code(tmp_path):
    """xrun exits 0 even with UVM_ERRORs, so the verdict MUST parse the severity
    block, and must NOT parse the (always-zero) report-catcher count."""
    _gen(tmp_path, regress={})
    mk = (tmp_path / "Makefile").read_text()
    assert "Report counts by severity" in mk
    # `$$finish` is make-escaping: the recipe hands the shell a literal `$finish`.
    assert "grep -qF 'Simulation complete via $$finish'" in mk
    # The catcher count is named in a comment (explaining why it is a trap), but no
    # recipe line may actually parse it — that is what marks failing runs PASS.
    recipes = [ln for ln in mk.splitlines() if not ln.lstrip().startswith("#")]
    assert not any("Number of caught" in ln for ln in recipes)


def test_run_clears_stale_artifacts_first(tmp_path):
    """If xrun fails to LAUNCH it writes no log. Unless the previous run's log is
    cleared first, the verdict parses THAT and reports its stale PASS."""
    _gen(tmp_path, regress={})
    mk = (tmp_path / "Makefile").read_text()
    run1 = mk.split("run1:")[1].split("\nrun:")[0]
    assert "rm -f" in run1 and "sim.log" in run1
    # ...and the clear must precede the xrun invocation.
    assert run1.index("rm -f") < run1.index("xrun -R")


def test_regress_drops_previous_coverage_dbs(tmp_path):
    """Merging every DB ever written would fold in an older regression's runs — of
    possibly older code — and report coverage this run never achieved."""
    _gen(tmp_path, regress={})
    mk = (tmp_path / "Makefile").read_text()
    assert "rm -rf $(COVWORK)/$(COVSCOPE)/*/" in mk


def test_empty_joblist_cannot_report_green(tmp_path):
    """xargs without -r would invoke run1 once with the default TEST/SEED, so a
    regression that ran none of its tests would report '1/1 passed'."""
    _gen(tmp_path, regress={})
    mk = (tmp_path / "Makefile").read_text()
    assert "xargs -r " in mk
    assert "NO RUNS" in mk


def test_cov_zero_skips_coverage_instead_of_aborting(tmp_path):
    """`make regress COV=0` is advertised as a quick pass — it must not die in `cov`
    with 'no coverage runs'."""
    _gen(tmp_path, regress={})
    mk = (tmp_path / "Makefile").read_text()
    assert 'if [ "$(COV)" = 1 ]; then $(MAKE) --no-print-directory cov ||' in mk


def test_snapshot_rebuilds_when_sources_change(tmp_path):
    """The elaboration stamp MUST depend on the filelist's sources.

    Without this, `make regress` reuses a stale snapshot after an RTL edit and
    reports PASS for code it never compiled — a false green, the worst outcome a
    regression runner can produce.
    """
    _gen(tmp_path, regress={})
    mk = (tmp_path / "Makefile").read_text()
    assert "SRCS :=" in mk
    assert "$(ELAB_OK): $(FILELIST) $(SRCS)" in mk


def test_seeds_override_is_a_real_variable(tmp_path):
    """`make regress SEEDS=10` must actually override the per-test counts — the
    READMEs advertise it, and a documented flag that silently does nothing is worse
    than no flag."""
    _gen(tmp_path, regress={})
    mk = (tmp_path / "Makefile").read_text()
    assert "SEEDS     ?=" in mk
    assert 'if [ -n "$(SEEDS)" ]; then n=$(SEEDS); fi' in mk


def test_seed_is_explicit_never_random(tmp_path):
    """A regression you cannot replay is not a regression."""
    _gen(tmp_path, regress={})
    mk = (tmp_path / "Makefile").read_text()
    assert "-svseed $(SEED)" in mk
    assert "-svseed random" not in mk
    assert "reproduce: make run TEST=%s SEED=%s" in mk


# --- fail-closed validation -------------------------------------------------


def test_rejects_zero_seeds():
    with pytest.raises(ValidationError, match="seeds must be >= 1"):
        ProjectConfig.model_validate({**_BASE, "regress": {"seeds": 0}})


def test_rejects_empty_testlist():
    """A regression that runs nothing must not report success."""
    with pytest.raises(ValidationError, match="at least one runnable test"):
        ProjectConfig.model_validate({**_BASE, "regress": {}, "tests": []})


def test_empty_tests_without_regress_still_generates(tmp_path):
    """`tests: []` is a legal config. R1 must not crash a bench that doesn't use it —
    that would break the opt-in guarantee for configs that never asked for R1."""
    _gen(tmp_path, tests=[])
    assert not (tmp_path / "Makefile").exists()


def test_rejects_empty_filelist():
    with pytest.raises(ValidationError, match="non-empty path"):
        ProjectConfig.model_validate({**_BASE, "regress": {"filelist": "  "}})


def test_rejects_unknown_simulator():
    with pytest.raises(ValidationError):
        ProjectConfig.model_validate({**_BASE, "regress": {"simulator": "questa"}})


def test_rejects_duplicate_test_name_colliding_with_reg_test():
    """A user test literally named `reg_test` would collide with the RAL one."""
    with pytest.raises(ValidationError, match="duplicate \\+UVM_TESTNAME"):
        ProjectConfig.model_validate(
            {
                **_BASE,
                "regress": {},
                "tests": [{"name": "reg_test"}],
                "register_model": {
                    "package": "p",
                    "block": "b",
                    "bus_agent": "io",
                },
            }
        )


def test_snapshot_depends_on_included_class_files(tmp_path):
    """The rebuild trigger must cover `.svh` class files, not just the filelist.

    The filelist names only COMPILATION UNITS (packages, interfaces, modules). Every
    UVM class — driver, monitor, predictor, reference model, scoreboard, sequences,
    tests — is a `.svh` `include`d by the tb package, so none of them appear in it.
    Deriving the snapshot's prerequisites from the filelist alone therefore leaves
    them untracked, and `make regress` re-runs a STALE snapshot and verdicts PASS on
    code it never compiled. Caught for real on the spi bench: a mutated reference
    model reported 8/8 PASS with a warm snapshot, 7/8 (correctly red) when forced to
    rebuild. The `.svh` files live in the `+incdir` dirs by construction.
    """
    _gen(tmp_path, regress={})
    mk = (tmp_path / "Makefile").read_text()

    assert "INCDIRS" in mk, "the include dirs are not extracted from the filelist"
    # NB the grep pattern bracket-escapes the plus: `[+]incdir[+]`, not `+incdir+`.
    assert "incdir" in mk, "INCDIRS must be derived from the filelist's +incdir entries"
    assert "*.svh" in mk, (
        "the .svh class files are not tracked as snapshot prerequisites"
    )
    assert "SRCS += $(wildcard $(addsuffix /*.svh,$(INCDIRS)))" in mk

    # ...and they must actually reach the snapshot rule, not just be computed.
    assert "$(ELAB_OK): $(FILELIST) $(SRCS)" in mk


def test_srcs_drops_whole_option_lines_not_words(tmp_path):
    """`-top tb_top` must not leave `tb_top` looking like a source file.

    The filter is line-based for exactly this reason: an option's ARGUMENT is not a
    source, and a bogus prerequisite with no rule to build it aborts make.
    """
    mk = (_gen(tmp_path, regress={}), (tmp_path / "Makefile").read_text())[1]
    # the source list drops any line STARTING with - or + (the option's args go with it)
    assert "grep -vE '^[[:space:]]*[-+]'" in mk


# --- regress.runs: a test again, with plusargs of its own ---------------------

_RUN = {"name": "mode3", "test": "rand_test", "plusargs": {"CPOL": 1, "CPHA": 1}}


def test_runs_add_to_the_testlist(tmp_path):
    _gen(
        tmp_path,
        regress={"seeds": 2, "runs": [_RUN, {**_RUN, "name": "fast", "seeds": 5}]},
    )
    mk = (tmp_path / "Makefile").read_text()
    assert "JOBS      ?= rand_test:2 mode3:2 fast:5" in mk
    assert "RUN_TEST_mode3 := rand_test\nRUN_ARGS_mode3 := +CPOL=1 +CPHA=1\n" in mk
    # two runs of one test with one seed: nothing they write may share a name
    assert "$(TEST).$(SEED)" not in mk


def test_without_runs_the_makefile_knows_no_run(tmp_path):
    _gen(tmp_path, regress={})
    mk = (tmp_path / "Makefile").read_text()
    assert "RUN" not in re.sub(r"COV_RUN|NO RUNS|a RUN-time", "", mk)
    assert "$(PLUSARGS) $(COV_RUN)" in mk


@pytest.mark.parametrize(
    "value, text",
    [(None, "+K"), (0, "+K=0"), ("a,b", "+K=a,b"), ("0x10", "+K=0x10")],
)
def test_a_plusargs_text(tmp_path, value, text):
    _gen(tmp_path, regress={"runs": [{**_RUN, "plusargs": {"K": value}}]})
    assert f"RUN_ARGS_mode3 := {text}\n" in (tmp_path / "Makefile").read_text()


@pytest.mark.parametrize(
    "run, message",
    [
        ({"name": "rand_test"}, "has the name of test 'rand_test'"),
        ({"name": "Rand_Test"}, "has the name of test 'rand_test'"),
        ({"name": "a b"}, "cannot name a run"),
        ({"test": "nope"}, "there is no test 'nope'"),
        ({"plusargs": {}}, "`plusargs` is empty"),
        ({"plusargs": {"+K": 1}}, "cannot name a plusarg"),
        ({"plusargs": {"UVM_TESTNAME": "x"}}, "name the test with `test:`"),
        ({"plusargs": {"K": True}}, "must be an integer or a text"),
        ({"plusargs": {"K": 1.5}}, "must be an integer or a text"),
        ({"plusargs": {"K": "$(X)"}}, "read by the shell"),
        ({"plusargs": {"K": "a b"}}, "read by the shell"),
        ({"plusargs": {"K": "a\n"}}, "read by the shell"),
        ({"seeds": 0}, "seeds must be >= 1"),
    ],
)
def test_a_run_that_cannot_work_is_refused(run, message):
    with pytest.raises(ValidationError, match=re.escape(message)):
        ProjectConfig.model_validate({**_BASE, "regress": {"runs": [{**_RUN, **run}]}})


def test_two_runs_of_one_name_are_refused():
    with pytest.raises(ValidationError, match="has the name of run 'mode3'"):
        ProjectConfig.model_validate({**_BASE, "regress": {"runs": [_RUN, _RUN]}})


_XRUN = """#!/bin/bash
# stands in for the simulator: writes what it was called with, fails when CPHA is 1
echo "$*" >> "$CALLS"
errors=0
while [ $# -gt 0 ]; do
  case "$1" in -l) log=$2;; +CPHA=1) errors=1;; esac
  shift
done
printf '%s\\n' 'Report counts by severity' "UVM_ERROR :    $errors" \\
  'UVM_FATAL :    0' 'Report counts by id' 'Simulation complete via $finish' > "$log"
"""


_needs_make = pytest.mark.skipif(
    not (shutil.which("make") and shutil.which("bash")), reason="needs make and bash"
)


def _short(path: Path) -> Path:
    """`path` without a space, which make cannot take: on Windows, its 8.3 name."""
    if " " in str(path) and sys.platform == "win32":
        import ctypes

        buf = ctypes.create_unicode_buffer(1024)
        ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, 1024)
        path = Path(buf.value or path)
    if " " in str(path):
        pytest.skip("make takes no path with a space")
    return path


def _maker(tmp_path, monkeypatch):
    """`make` in tmp_path/gen, with a stand-in for the simulator that records its calls
    in tmp_path/calls."""
    xrun = tmp_path / "bin" / "xrun"
    xrun.parent.mkdir()
    xrun.write_bytes(_XRUN.encode())
    xrun.chmod(0o755)
    monkeypatch.setenv("PATH", f"{xrun.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CALLS", (tmp_path / "calls").as_posix())

    def make(*args, **env):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        return subprocess.run(
            ["make", "MAKE=make", *args],
            cwd=tmp_path / "gen",
            capture_output=True,
            text=True,
            encoding="utf-8",
        )

    return make


@_needs_make
def test_the_makefile_runs_them(tmp_path, monkeypatch):
    tmp_path = _short(tmp_path)
    _gen(tmp_path / "gen", regress={"coverage": False, "runs": [_RUN]})
    (tmp_path / "sim").mkdir()
    (tmp_path / "sim" / "xrun.f").write_text("-timescale 1ns/1ps\n")
    make = _maker(tmp_path, monkeypatch)

    done = make("regress", "PLUSARGS=+X=1 +Y=2")
    calls = (tmp_path / "calls").read_text()
    assert "+UVM_TESTNAME=rand_test -svseed 1 +X=1 +Y=2 -l" in calls
    # the first match wins on a command line: what is given by hand comes first
    assert "+UVM_TESTNAME=rand_test -svseed 1 +X=1 +Y=2 +CPOL=1 +CPHA=1 -l" in calls
    runs = tmp_path / "gen" / "out" / "runs"
    assert sorted(p.name for p in runs.iterdir()) == ["mode3.1", "rand_test.1"]
    one = {p.name: p.read_text() for p in (runs / "mode3.1").iterdir()}
    assert one["test.txt"] == "rand_test\n" and one["run.txt"] == "mode3\n"
    assert one["plusargs.txt"] == "+CPOL=1 +CPHA=1\n+X=1 +Y=2\n"
    assert one["status"] == "FAIL\n"
    assert (runs / "rand_test.1" / "status").read_text() == "PASS\n"
    # a red run says how to run it again, with what was given by hand
    assert done.returncode != 0
    assert "make run RUN=mode3 SEED=1 PLUSARGS='+X=1 +Y=2'" in done.stdout

    # quotes, a dollar and a semicolon are the value's, and come back as they were given
    odd = "+M='a b;c' +D=\\$$HOME"
    done = make("run", "RUN=mode3", f"PLUSARGS={odd}")
    assert "+M=a b;c +D=$HOME +CPOL=1" in (tmp_path / "calls").read_text()
    one = (runs / "mode3.1" / "plusargs.txt").read_text()
    assert one == "+CPOL=1 +CPHA=1\n+M='a b;c' +D=\\$HOME\n"
    again = "PLUSARGS='" + odd.replace("'", "'\\''") + "'"
    assert again in make("summary").stdout
    # a run of a bench that had no `runs` yet has no run.txt
    (runs / "rand_test.1" / "run.txt").unlink()
    assert "  PASS  rand_test seed=1\n" in make("summary").stdout
    # RUN next to TEST is a contradiction, but for a regression with a default TEST; a
    # RUN in the environment is used, as TEST and SEED are, unless TEST is given
    both = make("regress", "TEST=rand_test")
    assert "running 2 runs" in both.stdout and "mode3 seed=1" in both.stdout
    assert "  mode3 seed=1" in make("run", RUN="mode3").stdout
    assert "  rand_test seed=1" in make("run", "TEST=rand_test").stdout
    assert "give RUN or TEST" in make("run", "RUN=mode3", "TEST=rand_test").stderr


def test_the_users_variables_see_the_test_that_runs(tmp_path):
    """`$(TEST)` in `extra_make_vars` named the default test for every run."""
    _gen(tmp_path, regress={"runs": [_RUN]})
    mk = (tmp_path / "Makefile").read_text()
    section = mk.index("custom extra_make_vars begin")
    assert mk.index("override TEST := $(or $(RUN_TEST_$(RUN)),$(RUN))") < section
    # a default of the user's for PLUSARGS comes first, so it holds
    assert section < mk.index("PLUSARGS  ?=")


# --- the snapshot is of the sources as they are -------------------------------


def _elaborations(tmp_path):
    calls = tmp_path / "calls"
    lines = calls.read_text().splitlines() if calls.exists() else []
    return [c for c in lines if "-elaborate" in c]


def _touch(path, ahead):
    """`path` changed `ahead` seconds from now: no wait for the clock of the disk"""
    when = time.time() + ahead
    os.utime(path, (when, when))


@_needs_make
@pytest.mark.parametrize("filelist", ["wrap.f", "run.f", "compile.f"])
def test_an_edit_of_any_generated_source_elaborates_again(
    tmp_path, monkeypatch, filelist
):
    """`-f run.f` in a list of one's own, or run.f itself, named none of the classes:
    an edited driver gave PASS for the code before the edit."""
    tmp_path = _short(tmp_path)
    regress = {"filelist": filelist, "coverage": False}
    _gen(tmp_path / "gen", regress=regress, sim={"tools": ["xcelium"]})
    # line ends of Windows: generated there, or by an editor there
    (tmp_path / "gen" / "wrap.f").write_bytes(b"-uvm\r\n-top tb_top\r\n-f run.f\r\n")
    make = _maker(tmp_path, monkeypatch)
    assert make("build").returncode == 0
    assert len(_elaborations(tmp_path)) == 1
    make("build")
    assert len(_elaborations(tmp_path)) == 1  # nothing changed: the snapshot serves
    names = ["io_driver.svh", "io_if.sv", "pkg.f", "Makefile"]
    for n, name in enumerate(names, start=1):
        for p in (tmp_path / "gen").iterdir():
            if p.is_file():
                _touch(p, -1000)
        _touch(tmp_path / "gen" / name, 0)
        _touch(tmp_path / "gen" / "out" / ".elaborated", -100)
        done = make("build")
        assert done.returncode == 0, done.stderr
        assert len(_elaborations(tmp_path)) == 1 + n, name


@_needs_make
def test_a_pass_without_coverage_leaves_no_snapshot_to_one_with(tmp_path, monkeypatch):
    tmp_path = _short(tmp_path)
    _gen(tmp_path / "gen", regress={"filelist": "run.f"})
    make = _maker(tmp_path, monkeypatch)
    make("build", "COV=0")
    make("build")
    make("build")
    without, with_cov = _elaborations(tmp_path)
    assert "-coverage" not in without and "-coverage all" in with_cov
    one, other = (re.search(r"-xmlibdirname (\S+)", c)[1] for c in (without, with_cov))
    assert one != other
    # and a run is of the snapshot of its own kind
    make("run", "TEST=rand_test", "COV=0")
    assert f"-R -xmlibdirname {one} " in (tmp_path / "calls").read_text()


@_needs_make
def test_the_results_are_printed_when_the_coverage_step_fails(tmp_path, monkeypatch):
    """the stand-in writes no coverage: the regression fails, with its table"""
    tmp_path = _short(tmp_path)
    _gen(tmp_path / "gen", regress={"filelist": "run.f"})
    make = _maker(tmp_path, monkeypatch)
    done = make("regress")
    assert "no coverage runs under" in done.stdout
    assert "---- 1/1 passed" in done.stdout and "COVERAGE FAILED" in done.stdout
    assert done.returncode != 0
    quick = make("regress", "COV=0")
    assert "---- 1/1 passed" in quick.stdout and "COVERAGE" not in quick.stdout
    assert quick.returncode == 0


# --- the filelist nobody has written yet --------------------------------------


def _cli(folder, *args, **over):
    folder.mkdir(parents=True, exist_ok=True)
    config = folder / "c.yaml"
    config.write_text(yaml.safe_dump({**_BASE, **over}))
    out = ["generate", "-c", str(config), "-o", str(folder / "tb"), *args]
    done = CliRunner().invoke(main, out)
    assert done.exit_code == 0, done.output
    return done.output


def test_generate_says_when_the_makefiles_filelist_is_not_there(tmp_path):
    said = _cli(tmp_path, regress={})
    assert "elaborates from ../sim/xrun.f" in said
    for part in (
        "-uvm",
        "-access +rwc",
        "-timescale 1ns/1ns",
        "-top tb_top",
        "stub r.sv",
    ):
        assert part in said
    assert "elaborates from" in _cli(tmp_path / "dry", "--dry-run", regress={})
    # written: nothing to say
    (tmp_path / "sim").mkdir()
    (tmp_path / "sim" / "xrun.f").write_text("-uvm\n")
    assert "elaborates from" not in _cli(tmp_path, regress={})


def _bare_note(tmp_path, monkeypatch, out, text) -> str:
    (tmp_path / "tb").mkdir(exist_ok=True)
    (tmp_path / "tb" / "c.yaml").write_text(text)
    monkeypatch.chdir(tmp_path / "tb")
    done = CliRunner().invoke(main, ["generate", "-c", "c.yaml", "-o", out])
    assert done.exit_code == 0, done.output
    return next(x for x in done.output.splitlines() if "elaborates from" in x)


def test_the_note_names_the_c_model_and_the_folder(tmp_path, monkeypatch):
    """A list of the .sv files alone leaves `d_predict` undefined; and with `-o .` the
    folder had no name (`a +incdir+ of , and the .sv files of `)."""
    model = {"language": "c"}
    board = {"name": "s", "source": "io", "reference_model": model}
    over = {"regress": {}, "analysis": {"scoreboards": [board]}}
    text = yaml.safe_dump({**_BASE, **over})
    said = _bare_note(tmp_path, monkeypatch, ".", text)
    assert "+incdir+../tb and the .sv files of that folder" in said
    assert "r_reference_model.c, the C model" in said
    without = _bare_note(
        tmp_path, monkeypatch, "sub", yaml.safe_dump({**_BASE, "regress": {}})
    )
    assert "+incdir+../tb/sub" not in without  # from tb/sim, where the list is
    assert "+incdir+../sub" in without and "C model" not in without


def test_the_note_names_the_filelist_of_a_vip(tmp_path, monkeypatch):
    vip = {k: v for k, v in _BASE.items() if k not in ("dut", "tests")}
    vip.update(kind="vip", layout="packaged")
    (tmp_path / "vip.yaml").write_text(yaml.safe_dump(vip))
    args = ["-c", str(tmp_path / "vip.yaml"), "-o", str(tmp_path / "vip")]
    done = CliRunner().invoke(main, ["generate", *args])
    assert done.exit_code == 0, done.output
    manifest = next((tmp_path / "vip").glob("*.qvip")).name
    ref = {"name": "io", "from_vip": f"../vip/{manifest}"}
    con = {**_BASE, "layout": "packaged", "agents": [ref], "regress": {}}
    said = _bare_note(tmp_path, monkeypatch, ".", yaml.safe_dump(con))
    assert "then -F ../vip/io_pkg.f (what the bench takes from a VIP), " in said


@pytest.mark.parametrize(
    "args, over",
    [
        ((), {}),  # no regression
        ((), {"regress": {"filelist": "run.f"}}),  # a generated one
        (("--dry-run",), {"regress": {"filelist": "./run.f"}}),
        (("--only", "io_driver.svh"), {"regress": {}}),  # not about the Makefile
    ],
)
def test_no_filelist_note_where_there_is_nothing_to_write(tmp_path, args, over):
    assert "elaborates from" not in _cli(tmp_path, *args, **over)
