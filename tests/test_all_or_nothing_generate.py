"""A generation is refused before it writes, and the user's design is not a stub.

Two things a `generate` did to the output folder that nobody asked for:

* **It wrote, then refused.** Files were rendered, merged and written one by one,
  so a refusal about the twentieth left the nineteen before it replaced — among
  them the DUT's file (the next entry). Every file is planned first now: a
  refused generation leaves the folder, and the record of its sections, exactly
  as they were.

* **#136 — it put the stub back.** The generated `<dut>.sv` says "replace with
  your actual DUT". A design copied over it had no marked section to keep, so it
  was rewritten as the stub at the next generation (exit 0, one `[~]` line, the
  design in a `.bak`), and the bench compiled a module whose outputs drive
  themselves. A `<dut>.sv` without the stub's `dut_logic` section is the user's
  now: left alone, reported as ``kept``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from quick_uvm.cli import main as cli
from quick_uvm.generator import (
    SECTIONS_RECORD,
    GenerationError,
    Generator,
    is_users_design,
    read_sections_record,
)
from quick_uvm.merger import MergeError
from quick_uvm.models import ProjectConfig

REAL = (
    "module one (\n"
    "  output logic [7:0] ay,\n"
    "  input  [7:0] ax,\n"
    "  input  clk,\n"
    "  input  rst_n);\n"
    "  // the real design\n"
    "  assign ay = ax;\n"
    "endmodule\n"
)


def _agent(name: str) -> dict:
    return {
        "name": name,
        "interface": f"{name}_if",
        "sequence_item": f"{name}_item",
        "ports": {
            "inputs": [{"name": f"{name}x", "width": 8}],
            "outputs": [{"name": f"{name}y", "width": 8, "randomize": False}],
        },
    }


def _config(tmp_path: Path, *agents: str, **extra) -> Path:
    raw = {
        "project": {"name": "one"},
        "dut": {"name": "one", "clock": "clk", "reset": "rst_n"},
        "reset": {"external": True},
        "agents": [_agent(a) for a in agents or ("a",)],
        **extra,
    }
    path = tmp_path / "one.yaml"
    path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    return path


def _generate(cfg: Path, out: Path, **kwargs) -> list[tuple[str, str]]:
    return Generator(ProjectConfig.from_yaml(cfg)).generate_all(out, **kwargs)


def _snapshot(out: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(out.iterdir())}


def _fenced(name: str, body: str) -> str:
    return (
        f"// pragma quickuvm custom {name} begin\n"
        f"{body}"
        f"// pragma quickuvm custom {name} end\n"
    )


# ---------------------------------------------------------------------------
# A refused generation writes nothing
# ---------------------------------------------------------------------------


def _orphan_in_a_late_file(out: Path) -> None:
    """User code in a section the next render does not have — in the LAST file
    the generator lists, so that every other file was written before it once."""
    late = out / "tb_top.sv"
    late.write_text(
        late.read_text(encoding="utf-8") + _fenced("mine_alone", "  int x;\n"),
        encoding="utf-8",
    )


def test_a_refused_generation_writes_nothing(tmp_path):
    out = tmp_path / "tb"
    _generate(_config(tmp_path, "a"), out)
    _orphan_in_a_late_file(out)
    was = _snapshot(out)
    # a second agent: nearly every aggregate file would be rewritten
    with pytest.raises(MergeError, match="mine_alone"):
        _generate(_config(tmp_path, "a", "b"), out)
    assert _snapshot(out) == was  # no file changed, none created, no `.bak`


def test_the_control_the_same_change_is_written_when_nothing_is_refused(tmp_path):
    # ...so the test above is about the refusal, not about a no-op generation
    out = tmp_path / "tb"
    _generate(_config(tmp_path, "a"), out)
    was = _snapshot(out)
    results = _generate(_config(tmp_path, "a", "b"), out)
    statuses = {s for s, _ in results}
    assert {"created", "updated"} <= statuses
    assert _snapshot(out) != was


def test_a_refusal_about_the_generated_text_writes_nothing_either(
    tmp_path, monkeypatch
):
    # the generator's own checks of a merged file (`_check_shared_clock_once`,
    # `_check_clocks_are_connected`) are raised from the same place
    out = tmp_path / "tb"
    _generate(_config(tmp_path, "a"), out)
    was = _snapshot(out)

    def refuse(self, path, text):
        if path.name == "tb_top.sv":
            raise GenerationError("no")

    monkeypatch.setattr(Generator, "_check_shared_clock_once", refuse)
    with pytest.raises(GenerationError):
        _generate(_config(tmp_path, "a", "b"), out)
    assert _snapshot(out) == was


def test_a_refused_first_generation_leaves_no_folder_behind(tmp_path, monkeypatch):
    out = tmp_path / "tb"

    def refuse(self, path, text):
        if path.name == "tb_top.sv":
            raise GenerationError("no")

    monkeypatch.setattr(Generator, "_check_shared_clock_once", refuse)
    with pytest.raises(GenerationError):
        _generate(_config(tmp_path, "a"), out)
    assert not out.exists()


def test_the_cli_says_that_nothing_was_written(tmp_path):
    out = tmp_path / "tb"
    cfg = _config(tmp_path, "a")
    _generate(cfg, out)
    _orphan_in_a_late_file(out)
    was = _snapshot(out)
    r = CliRunner().invoke(cli, ["generate", "-c", str(cfg), "-o", str(out)])
    assert r.exit_code != 0
    assert "Nothing was written." in r.output
    assert _snapshot(out) == was


def test_allow_drop_still_proceeds_and_backs_the_file_up(tmp_path):
    out = tmp_path / "tb"
    cfg = _config(tmp_path, "a")
    _generate(cfg, out)
    _orphan_in_a_late_file(out)
    _generate(cfg, out, allow_drop=True)
    assert "mine_alone" not in (out / "tb_top.sv").read_text(encoding="utf-8")
    assert "mine_alone" in (out / "tb_top.sv.bak.0").read_text(encoding="utf-8")


def test_a_dry_run_plans_everything_and_writes_nothing(tmp_path):
    out = tmp_path / "tb"
    results = _generate(_config(tmp_path, "a"), out, dry_run=True)
    assert results and {s for s, _ in results} == {"dry-run"}
    assert not out.exists()
    # a dry run meets the refusal a real one would (it always did)
    _generate(_config(tmp_path, "a"), out)
    _orphan_in_a_late_file(out)
    with pytest.raises(MergeError):
        _generate(_config(tmp_path, "a", "b"), out, dry_run=True)


def test_a_refused_run_reports_no_merge_it_did_not_make(tmp_path):
    # `section_notes` is what the merge DID: after a refusal it did nothing
    out = tmp_path / "tb"
    _generate(_config(tmp_path, "a"), out)
    _orphan_in_a_late_file(out)
    gen = Generator(ProjectConfig.from_yaml(_config(tmp_path, "a", "b")))
    with pytest.raises(MergeError):
        gen.generate_all(out)
    assert gen.section_notes == [] and gen.untracked_sections == []
    # the control: the same change, not refused, has notes to give
    (out / "tb_top.sv").unlink()
    gen.generate_all(out)
    assert gen.section_notes


def test_the_merge_error_does_not_promise_a_backup_it_cannot_know_of(tmp_path):
    out = tmp_path / "tb"
    cfg = _config(tmp_path, "a")
    _generate(cfg, out)
    _orphan_in_a_late_file(out)
    with pytest.raises(MergeError, match="unless backups are off"):
        _generate(cfg, out, backup=False)
    _generate(cfg, out, allow_drop=True, backup=False)
    assert not list(out.glob("*.bak*"))


# ---------------------------------------------------------------------------
# `add-test`: one generation, so one refusal
# ---------------------------------------------------------------------------


def _add_test(cfg: Path, out: Path, name: str = "t2"):
    return CliRunner().invoke(
        cli, ["add-test", "-c", str(cfg), "-n", name, "-o", str(out)]
    )


@pytest.mark.parametrize("layout", ["flat", "packaged"])
def test_add_test_regenerates_the_package_the_layout_has(tmp_path, layout):
    # the package was `<dut>_tb_pkg.sv` whatever the layout: on a packaged bench
    # it matched no file, and the new test was compiled by nothing (exit 0)
    out = tmp_path / "tb"
    cfg = _config(tmp_path, "a", layout=layout)
    _generate(cfg, out)
    r = _add_test(cfg, out)
    assert r.exit_code == 0, r.output
    pkg = out / ("one_tb_pkg.sv" if layout == "flat" else "one_test_pkg.sv")
    assert '`include "t2.svh"' in pkg.read_text(encoding="utf-8")
    assert (out / "t2.svh").exists()


def test_add_test_refused_writes_nothing_and_puts_the_yaml_back(tmp_path):
    # the test's file was written by a first run, the package refused by a second
    out = tmp_path / "tb"
    cfg = _config(tmp_path, "a")
    _generate(cfg, out)
    pkg = out / "one_tb_pkg.sv"
    pkg.write_text(
        pkg.read_text(encoding="utf-8") + _fenced("mine_alone", "  int x;\n"),
        encoding="utf-8",
    )
    was, yaml_was = _snapshot(out), cfg.read_bytes()
    r = _add_test(cfg, out)
    assert r.exit_code != 0
    assert "was not added: nothing was written" in r.output
    assert "Traceback" not in r.output
    assert _snapshot(out) == was and cfg.read_bytes() == yaml_was


# ---------------------------------------------------------------------------
# #136: the design copied over the stub
# ---------------------------------------------------------------------------


def test_the_real_design_is_not_replaced_by_the_stub(tmp_path):
    out = tmp_path / "tb"
    cfg = _config(tmp_path, "a")
    first = _generate(cfg, out)
    assert ("created", str(out / "one.sv")) in first
    (out / "one.sv").write_text(REAL, encoding="utf-8")

    results = _generate(cfg, out)
    assert (out / "one.sv").read_text(encoding="utf-8") == REAL
    assert ("kept", str(out / "one.sv")) in results
    assert not list(out.glob("*.bak*"))
    # every other file is as it was
    assert {s for s, p in results if not p.endswith("one.sv")} == {"unchanged"}


def test_the_design_is_kept_when_the_configuration_changes_too(tmp_path):
    # the stub would have new ports: the user's file is still the user's
    out = tmp_path / "tb"
    _generate(_config(tmp_path, "a"), out)
    (out / "one.sv").write_text(REAL, encoding="utf-8")
    results = _generate(_config(tmp_path, "a", "b"), out)
    assert (out / "one.sv").read_text(encoding="utf-8") == REAL
    assert ("kept", str(out / "one.sv")) in results
    assert not (out / "one.sv.bak.0").exists()


def test_a_stub_edited_in_place_is_still_merged(tmp_path):
    # the other thing the header invites: fill the stub in. It keeps its marked
    # section, so its ports follow the configuration and its body is kept
    out = tmp_path / "tb"
    _generate(_config(tmp_path, "a"), out)
    stub = out / "one.sv"
    text = stub.read_text(encoding="utf-8")
    begin = "  // pragma quickuvm custom dut_logic begin\n"
    end = "  // pragma quickuvm custom dut_logic end\n"
    mine = "  assign ay = ~ax; // mine\n"
    stub.write_text(
        text.split(begin)[0] + begin + mine + end + text.split(end)[1],
        encoding="utf-8",
    )
    assert not is_users_design(stub)

    results = _generate(_config(tmp_path, "a", "b"), out)
    after = stub.read_text(encoding="utf-8")
    assert ("updated", str(stub)) in results
    assert mine in after and "bx" in after  # the body kept, agent b's ports added


def test_deleting_the_file_gets_the_stub_back(tmp_path):
    out = tmp_path / "tb"
    cfg = _config(tmp_path, "a")
    _generate(cfg, out)
    stub = (out / "one.sv").read_text(encoding="utf-8")
    (out / "one.sv").write_text(REAL, encoding="utf-8")
    _generate(cfg, out)
    (out / "one.sv").unlink()
    results = _generate(cfg, out)
    assert ("created", str(out / "one.sv")) in results
    assert (out / "one.sv").read_text(encoding="utf-8") == stub


def test_the_record_keeps_the_stub_that_was_there(tmp_path):
    # the record is of what QuickUVM last generated in each marked section. A
    # kept design changes none of that: should the old stub come back (a
    # `git checkout`), its untouched body still follows the configuration
    out = tmp_path / "tb"
    _generate(_config(tmp_path, "a"), out)
    stub = (out / "one.sv").read_text(encoding="utf-8")
    was = (read_sections_record(out) or {})["one.sv"]
    (out / "one.sv").write_text(REAL, encoding="utf-8")
    _generate(_config(tmp_path, "a", "b"), out)
    assert (read_sections_record(out) or {})["one.sv"] == was
    assert (out / SECTIONS_RECORD).exists()

    (out / "one.sv").write_text(stub, encoding="utf-8")
    gen = Generator(ProjectConfig.from_yaml(_config(tmp_path, "a", "b")))
    gen.generate_all(out)
    assert ("refreshed", str(out / "one.sv"), "dut_logic") in gen.section_notes
    fresh = tmp_path / "fresh"
    _generate(_config(tmp_path, "a", "b"), fresh)
    assert (out / "one.sv").read_text(encoding="utf-8") == (fresh / "one.sv").read_text(
        encoding="utf-8"
    )


@pytest.mark.parametrize(
    "text, users",
    [
        (REAL, True),
        # the generated header kept, the body pasted under it: still no stub
        ("// Generated by: QuickUVM\n" + REAL, True),
        # nothing to keep, and what a failed write leaves: the stub comes back
        ("", False),
        ("  \n\n", False),
        ("module one;\n" + _fenced("dut_logic", "") + "endmodule\n", False),
        # a stub with a mistake in its markers is still a stub: the merge says so
        ("module one;\n// pragma quickuvm custom dut_logic begin\nendmodule\n", False),
        ("module one;\n// pragma quickuvm custom dut_logic end\nendmodule\n", False),
        ("module one;\n" + _fenced("dut_logik", "") + "endmodule\n", False),
        ("module one;\n// Pragma  QuickUVM custom dut_logic begin\n", False),
        ("module one;\n// pragam quickuvm custom dut_logic begin\n", False),
        # a design that quotes a whole marker goes to the merge, which refuses it
        ("// was: // pragma quickuvm custom dut_logic begin\n" + REAL, False),
        # one that merely mentions the words is a design (it was a "stub", and
        # written over)
        ("// the pragma quickuvm stub was replaced\n" + REAL, True),
        ("/* pragma quickuvm custom dut_logic begin */\n" + REAL, True),
        ('initial $display("# pragma quickuvm");\n' + REAL, True),
    ],
)
def test_what_is_taken_for_the_users_design(tmp_path, text, users):
    f = tmp_path / "one.sv"
    f.write_text(text, encoding="utf-8")
    assert is_users_design(f) is users
    assert is_users_design(tmp_path / "absent.sv") is False


@pytest.mark.parametrize(
    "old, new",
    [
        ("  // pragma quickuvm custom dut_logic end\n", ""),
        ("  // pragma quickuvm custom dut_logic begin\n", ""),
        ("custom dut_logic begin", "custom dut_logik begin"),
    ],
    ids=["no end", "no begin", "a typo in begin"],
)
def test_a_stub_with_a_broken_marker_is_refused_not_kept(tmp_path, old, new):
    # 1.5.0 refused each of these as malformed; taking the file for a design
    # would have turned the refusal into an exit 0 with stale ports
    out = tmp_path / "tb"
    cfg = _config(tmp_path, "a")
    _generate(cfg, out)
    stub = out / "one.sv"
    text = stub.read_text(encoding="utf-8")
    assert old in text
    stub.write_text(text.replace(old, new), encoding="utf-8")
    was = _snapshot(out)
    with pytest.raises(MergeError, match="one.sv"):
        _generate(_config(tmp_path, "a", "b"), out)
    assert _snapshot(out) == was


def test_an_empty_file_is_written_as_the_stub_again(tmp_path):
    out = tmp_path / "tb"
    cfg = _config(tmp_path, "a")
    _generate(cfg, out)
    stub = (out / "one.sv").read_text(encoding="utf-8")
    (out / "one.sv").write_text("", encoding="utf-8")
    assert ("updated", str(out / "one.sv")) in _generate(cfg, out)
    assert (out / "one.sv").read_text(encoding="utf-8") == stub


def test_only_the_duts_file_is_kept_this_way(tmp_path):
    # any other generated file without its markers is still a generated file:
    # rewritten, with a backup, as before
    out = tmp_path / "tb"
    cfg = _config(tmp_path, "a")
    _generate(cfg, out)
    (out / "clkgen.sv").write_text("module clkgen; endmodule\n", encoding="utf-8")
    results = _generate(cfg, out)
    assert ("updated", str(out / "clkgen.sv")) in results
    assert (out / "clkgen.sv.bak.0").exists()


def test_only_names_the_duts_file(tmp_path):
    out = tmp_path / "tb"
    cfg = _config(tmp_path, "a")
    _generate(cfg, out)
    (out / "one.sv").write_text(REAL, encoding="utf-8")
    assert _generate(cfg, out, only="one.sv") == [("kept", str(out / "one.sv"))]
    assert (out / "one.sv").read_text(encoding="utf-8") == REAL


def test_the_cli_says_what_it_kept(tmp_path):
    out = tmp_path / "tb"
    cfg = _config(tmp_path, "a")
    args = ["generate", "-c", str(cfg), "-o", str(out)]
    r = CliRunner().invoke(cli, args)
    assert r.exit_code == 0, r.output
    # nothing kept: the summary line is the one it always was
    assert " created, 0 updated, 0 unchanged.\n" in r.output
    assert " kept." not in r.output and "[=]" not in r.output

    (out / "one.sv").write_text(REAL, encoding="utf-8")
    r = CliRunner().invoke(cli, args)
    assert r.exit_code == 0, r.output
    assert "[=]" in r.output
    assert "one.sv has none of QuickUVM's markers" in r.output
    assert "Delete it to get the stub back." in r.output
    assert "0 created, 0 updated" in r.output and ", 1 kept.\n" in r.output

    r = CliRunner().invoke(cli, ["status", "-c", str(cfg), "-o", str(out)])
    assert r.exit_code == 0, r.output
    assert "one.sv" in r.output and "none of QuickUVM's markers" in r.output
    assert "Clean:" not in r.output


def test_a_design_that_mentions_the_words_is_kept_and_one_that_quotes_a_marker_is_refused(
    tmp_path,
):
    out = tmp_path / "tb"
    cfg = _config(tmp_path, "a")
    _generate(cfg, out)
    mentions = "// the pragma quickuvm stub was replaced\n" + REAL
    (out / "one.sv").write_text(mentions, encoding="utf-8")
    assert ("kept", str(out / "one.sv")) in _generate(cfg, out)
    assert (out / "one.sv").read_text(encoding="utf-8") == mentions

    quotes = "// was: // pragma quickuvm custom dut_logic begin\n" + REAL
    (out / "one.sv").write_text(quotes, encoding="utf-8")
    was = _snapshot(out)
    with pytest.raises(MergeError, match="reads like a marker"):
        _generate(cfg, out)
    assert _snapshot(out) == was
