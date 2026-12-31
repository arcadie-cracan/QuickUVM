"""A generated section body follows the configuration; an edited one never does.

Some marked sections ship a GENERATED default body that depends on the
configuration: the DUT instance in ``tb_top.sv`` (``dut_connections``), the DUT
stub (``dut_logic``), the predictor (``prediction_logic``), the clock and reset
generators. ``docs/code_preservation.md`` promises that "an untouched default is
regenerated" — but the merger could only compare the body on disk with the NEW
default, and a default generated for an older configuration differs from it
exactly as a hand edit does. So it was carried over verbatim: a bench generated
with one agent and generated again after a second was added kept the one-agent
DUT instance (the new agent's ports unconnected, exit 0).

The generator now keeps, next to the generated files, the fingerprint of the body
it wrote in each such section (``quickuvm_sections.json``). A body that still
carries it was never edited, and the new default flows through; anything else is
the user's and is kept, as before.
"""

import json
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from quick_uvm.cli import main
from quick_uvm.generator import SECTIONS_RECORD, Generator, read_sections_record
from quick_uvm.merger import (
    MergeError,
    analyze,
    fingerprint,
    merge,
    section_fingerprints,
)
from quick_uvm.models import ProjectConfig


def _fenced(name: str, body: str = "") -> str:
    return (
        f"// pragma quickuvm custom {name} begin\n"
        f"{body}"
        f"// pragma quickuvm custom {name} end\n"
    )


OLD = "  dut u (.a(a_if.a));\n"
NEW = "  dut u (.a(a_if.a), .b(b_if.b));\n"


def _on_disk(tmp_path: Path, body: str, name: str = "x") -> Path:
    dest = tmp_path / "f.sv"
    dest.write_text(_fenced(name, body))
    return dest


# ---------------------------------------------------------------------------
# merge(): the four cases of a body that differs from the new default
# ---------------------------------------------------------------------------


def test_untouched_generated_body_is_refreshed(tmp_path):
    dest = _on_disk(tmp_path, OLD)
    result = merge(dest, _fenced("x", NEW), generated_before={"x": fingerprint(OLD)})
    assert NEW in result.text and OLD not in result.text
    assert result.refreshed == ["x"]
    assert result.preserved == [] and result.stale == []


def test_edited_body_is_kept_and_reported_stale_when_the_default_changed(tmp_path):
    mine = "  dut u (.a(my_wire));\n"
    dest = _on_disk(tmp_path, mine)
    result = merge(dest, _fenced("x", NEW), generated_before={"x": fingerprint(OLD)})
    assert mine in result.text and NEW not in result.text
    assert result.preserved == ["x"] and result.stale == ["x"]
    assert result.refreshed == []


def test_edited_body_is_kept_silently_while_the_default_is_the_same(tmp_path):
    mine = "  dut u (.a(my_wire));\n"
    dest = _on_disk(tmp_path, mine)
    result = merge(dest, _fenced("x", OLD), generated_before={"x": fingerprint(OLD)})
    assert mine in result.text
    assert result.preserved == ["x"] and result.stale == []


def test_a_deleted_line_is_an_edit_not_a_stale_default(tmp_path):
    """Removing a connection from the generated instance is a deliberate edit
    (test_sampled_clock relies on it). It is a SUBSET of the default, so only the
    fingerprint — not a comparison of the texts — tells it from an old default."""
    default = "  dut u (\n    .a(a_if.a),\n    .clk(clk)  );\n"
    mine = "  dut u (\n    .a(a_if.a)  );\n"
    dest = _on_disk(tmp_path, mine)
    result = merge(
        dest,
        _fenced("x", default),
        generated_before={"x": fingerprint(default)},
    )
    assert mine in result.text
    assert result.preserved == ["x"] and result.refreshed == []


@pytest.mark.parametrize("before", [None, {}, {"other": "abc"}])
def test_without_a_record_the_body_is_kept_as_before(tmp_path, before):
    """An output folder of an older QuickUVM: nothing is known, nothing is taken. A
    record that does not name the section says it was generated empty: the body is kept
    then too, and named, because QuickUVM has one of its own for it now."""
    dest = _on_disk(tmp_path, OLD)
    result = merge(dest, _fenced("x", NEW), generated_before=before)
    assert OLD in result.text
    assert result.preserved == ["x"] and result.refreshed == []
    assert result.stale == ([] if before is None else ["x"])


def test_an_empty_recorded_default_never_makes_user_code_untouched(tmp_path):
    """A hook that was generated EMPTY has no fingerprint: code in it is the user's."""
    mine = "  int user_field;\n"
    dest = _on_disk(tmp_path, mine)
    assert fingerprint("") == "" and fingerprint("  \n") == ""
    result = merge(dest, _fenced("x", NEW), generated_before={"x": ""})
    assert mine in result.text and result.refreshed == []


def test_fingerprint_is_of_the_exact_body():
    assert fingerprint(OLD) == fingerprint(OLD)
    assert fingerprint(OLD) != fingerprint(OLD + " ")
    assert section_fingerprints(_fenced("x", OLD) + _fenced("y")) == {
        "x": fingerprint(OLD),
        "y": "",
    }


# ---------------------------------------------------------------------------
# merge(): a section that no longer exists
# ---------------------------------------------------------------------------


def test_untouched_body_of_a_removed_section_is_dropped_without_a_refusal(tmp_path):
    """The generated stub of a section the new template no longer has is not the
    user's code: nothing is lost, so nothing is refused (it was, as "orphaned")."""
    dest = _on_disk(tmp_path, OLD, name="gone")
    result = merge(
        dest, _fenced("present"), generated_before={"gone": fingerprint(OLD)}
    )
    assert result.dropped == ["gone"] and result.orphaned == []
    assert OLD not in result.text


def test_edited_body_of_a_removed_section_is_still_refused(tmp_path):
    dest = _on_disk(tmp_path, "  int user_field;\n", name="gone")
    with pytest.raises(MergeError, match="gone"):
        merge(dest, _fenced("present"), generated_before={"gone": fingerprint(OLD)})


# ---------------------------------------------------------------------------
# analyze(): what `quick-uvm status` says before a regeneration
# ---------------------------------------------------------------------------


def test_status_tells_a_refreshable_body_from_a_user_edit(tmp_path):
    before = {"x": fingerprint(OLD)}
    untouched = analyze(_on_disk(tmp_path, OLD), _fenced("x", NEW), before)
    assert untouched is not None
    assert untouched.refreshable == ["x"] and untouched.user_modified == []
    assert not untouched.clean

    edited = analyze(_on_disk(tmp_path, "  mine;\n"), _fenced("x", NEW), before)
    assert edited is not None
    assert edited.user_modified == ["x"] and edited.stale == ["x"]
    assert edited.refreshable == []

    # without a record: the historical classification
    legacy = analyze(_on_disk(tmp_path, OLD), _fenced("x", NEW))
    assert legacy is not None
    assert legacy.user_modified == ["x"] and legacy.refreshable == []


# ---------------------------------------------------------------------------
# The generator: a real bench, an agent added, generated again in place
# ---------------------------------------------------------------------------


def _agent(name: str, width: int) -> dict:
    return {
        "name": name,
        "interface": f"{name}_if",
        "sequence_item": f"{name}_item",
        "ports": {
            "inputs": [{"name": f"{name}x", "width": width}],
            "outputs": [{"name": f"{name}y", "width": width, "randomize": False}],
        },
    }


def _config(tmp_path: Path, *agents: str, **extra) -> Path:
    raw = {
        "project": {"name": "two"},
        "dut": {"name": "two", "clock": "clk", "reset": "rst_n"},
        "reset": {"external": True},
        "agents": [_agent(a, 4 * (i + 1)) for i, a in enumerate(agents)],
        **extra,
    }
    path = tmp_path / f"{'_'.join(agents)}.yaml"
    path.write_text(yaml.safe_dump(raw, sort_keys=False))
    return path


def _generate(cfg: Path, out: Path, **kwargs) -> Generator:
    gen = Generator(ProjectConfig.from_yaml(cfg))
    gen.generate_all(out, **kwargs)
    return gen


def _dut_instance(out: Path) -> str:
    text = (out / "tb_top.sv").read_text()
    return text.split("dut_connections begin")[1].split("dut_connections end")[0]


def test_an_agent_added_later_is_connected_to_the_dut(tmp_path):
    """The bug: generate, add an agent, generate again — the DUT instance was the
    one-agent instance, kept as if it were a hand edit."""
    out = tmp_path / "tb"
    _generate(_config(tmp_path, "a"), out)
    assert ".bx(" not in _dut_instance(out)

    gen = _generate(_config(tmp_path, "a", "b"), out)
    assert ".bx(b_if_inst.bx)" in _dut_instance(out)
    assert ".by(b_if_inst.by)" in _dut_instance(out)
    assert ("refreshed", str(out / "tb_top.sv"), "dut_connections") in gen.section_notes

    # ... and the tree is the one a fresh folder gets, file for file
    fresh = tmp_path / "fresh"
    _generate(_config(tmp_path, "a", "b"), fresh)
    for path in sorted(fresh.iterdir()):
        assert (out / path.name).read_text() == path.read_text(), path.name


def test_an_agent_removed_later_is_disconnected_from_the_dut(tmp_path):
    out = tmp_path / "tb"
    _generate(_config(tmp_path, "a", "b"), out)
    assert ".bx(" in _dut_instance(out)
    _generate(_config(tmp_path, "a"), out, backup=False)
    assert ".bx(" not in _dut_instance(out)


def test_an_edited_dut_instance_is_kept_and_reported(tmp_path):
    out = tmp_path / "tb"
    _generate(_config(tmp_path, "a"), out)
    top = out / "tb_top.sv"
    top.write_text(top.read_text().replace(".ax(a_if_inst.ax)", ".ax(my_ax)"))

    gen = _generate(_config(tmp_path, "a", "b"), out)
    assert ".ax(my_ax)" in _dut_instance(out)
    assert ".bx(" not in _dut_instance(out)
    assert ("stale", str(top), "dut_connections") in gen.section_notes

    # reported once, at the change: the next run finds the default as recorded
    again = _generate(_config(tmp_path, "a", "b"), out)
    assert again.section_notes == []
    assert ".ax(my_ax)" in _dut_instance(out)


def test_emptying_a_section_takes_the_new_default(tmp_path):
    """The way out the warning names: an empty section carries nothing."""
    out = tmp_path / "tb"
    _generate(_config(tmp_path, "a"), out)
    top = out / "tb_top.sv"
    top.write_text(top.read_text().replace(".ax(a_if_inst.ax)", ".ax(my_ax)"))
    _generate(_config(tmp_path, "a", "b"), out)
    text = top.read_text()
    head, rest = text.split("// pragma quickuvm custom dut_connections begin\n")
    _body, tail = rest.split("  // pragma quickuvm custom dut_connections end")
    top.write_text(
        head
        + "// pragma quickuvm custom dut_connections begin\n"
        + "  // pragma quickuvm custom dut_connections end"
        + tail
    )
    _generate(_config(tmp_path, "a", "b"), out)
    assert ".bx(b_if_inst.bx)" in _dut_instance(out)
    assert "my_ax" not in _dut_instance(out)


def test_a_folder_without_a_record_keeps_what_it_has_and_starts_one(tmp_path):
    """An output folder generated by an older QuickUVM: the old instance cannot be
    told from an edit, so it is kept (as before) — and said."""
    out = tmp_path / "tb"
    _generate(_config(tmp_path, "a"), out)
    (out / SECTIONS_RECORD).unlink()
    # user code in a hook that is generated EMPTY: plainly the user's
    driver = out / "a_driver.svh"
    marker = "// pragma quickuvm custom class_item_additional begin\n"
    driver.write_text(driver.read_text().replace(marker, marker + "  int sent;\n"))

    gen = _generate(_config(tmp_path, "a", "b"), out)
    assert ".bx(" not in _dut_instance(out)
    assert (str(out / "tb_top.sv"), "dut_connections") in gen.untracked_sections
    # ... named only where a generated body could be mistaken for an edit
    assert "int sent;" in driver.read_text()
    assert not [p for p, _n in gen.untracked_sections if p == str(driver)]
    assert gen.section_notes == []
    assert (out / SECTIONS_RECORD).exists()

    # from the next change on the kept body is reported (it is not the recorded default)
    later = _generate(_config(tmp_path, "a", "b", "c"), out)
    assert ("stale", str(out / "tb_top.sv"), "dut_connections") in later.section_notes
    assert later.untracked_sections == []


# ---------------------------------------------------------------------------
# The record itself
# ---------------------------------------------------------------------------


def test_the_record_lists_generated_bodies_only_and_is_deterministic(tmp_path):
    out = tmp_path / "tb"
    _generate(_config(tmp_path, "a"), out)
    record = read_sections_record(out)
    assert record is not None
    assert record["tb_top.sv"]["dut_connections"]
    # empty hooks have nothing to refresh and are not listed
    assert all(fp for sections in record.values() for fp in sections.values())
    assert "a_driver.svh" not in record

    text = (out / SECTIONS_RECORD).read_text()
    data = json.loads(text)
    assert data["version"] == 1 and list(data["files"]) == sorted(data["files"])
    # no timestamp, no path: a second folder gets the same bytes
    other = tmp_path / "other"
    _generate(_config(tmp_path, "a"), other)
    assert (other / SECTIONS_RECORD).read_text() == text

    # and an unchanged regeneration does not rewrite it
    stamp = (out / SECTIONS_RECORD).stat().st_mtime_ns
    _generate(_config(tmp_path, "a"), out)
    assert (out / SECTIONS_RECORD).stat().st_mtime_ns == stamp


def test_dry_run_writes_no_record(tmp_path):
    out = tmp_path / "tb"
    _generate(_config(tmp_path, "a"), out, dry_run=True)
    assert not (out / SECTIONS_RECORD).exists()


def test_only_updates_the_files_it_regenerates(tmp_path):
    out = tmp_path / "tb"
    _generate(_config(tmp_path, "a"), out)
    before = read_sections_record(out)
    assert before is not None

    _generate(_config(tmp_path, "a", "b"), out, only="tb_top.sv")
    after = read_sections_record(out)
    assert after is not None
    assert ".bx(b_if_inst.bx)" in _dut_instance(out)
    assert after["tb_top.sv"] != before["tb_top.sv"]
    # the files it did not touch keep their entry
    assert after["two.sv"] == before["two.sv"]


def test_a_file_that_is_no_longer_generated_leaves_the_record_when_deleted(tmp_path):
    # while it is there, what was generated in it is what tells the user's code from
    # ours (tests/test_leftover_files.py)
    out = tmp_path / "tb"
    _generate(_config(tmp_path, "a", "b"), out)
    was = (read_sections_record(out) or {})["b_item.svh"]
    _generate(_config(tmp_path, "a"), out)
    assert (read_sections_record(out) or {}).get("b_item.svh") == was
    (out / "b_item.svh").unlink()
    _generate(_config(tmp_path, "a"), out)
    assert "b_item.svh" not in (read_sections_record(out) or {})


def test_user_code_in_an_empty_hook_is_not_a_missing_record(tmp_path):
    """A file whose sections were all generated EMPTY has no entry in the record.
    That is not "no record": code written in such a hook is plainly the user's,
    kept silently on every run."""
    out = tmp_path / "tb"
    _generate(_config(tmp_path, "a"), out)
    assert "a_driver.svh" not in (read_sections_record(out) or {})
    driver = out / "a_driver.svh"
    text = driver.read_text()
    marker = "// pragma quickuvm custom class_item_additional begin\n"
    assert text.count(marker) == 1
    driver.write_text(text.replace(marker, marker + "  int unsigned sent;\n"))

    gen = _generate(_config(tmp_path, "a", "b"), out)
    assert "int unsigned sent;" in driver.read_text()
    assert gen.untracked_sections == []
    assert not [n for n in gen.section_notes if n[1] == str(driver)]


@pytest.mark.parametrize("junk", ["", "not json", "[]", '{"files": 5}'])
def test_an_unreadable_record_is_no_record(tmp_path, junk):
    out = tmp_path / "tb"
    _generate(_config(tmp_path, "a"), out)
    (out / SECTIONS_RECORD).write_text(junk)
    assert read_sections_record(out) is None
    # nothing is taken from the user: the old instance is kept, and said
    gen = _generate(_config(tmp_path, "a", "b"), out)
    assert ".bx(" not in _dut_instance(out)
    assert gen.untracked_sections
    assert read_sections_record(out) is not None


def test_a_refused_merge_leaves_the_record_describing_the_disk(tmp_path):
    """The record must describe what is on disk, also when a file is refused.
    Nothing is written by a refused generation (it wrote the files before the
    refused one, once), so the record is the one that was there."""
    out = tmp_path / "tb"
    _generate(_config(tmp_path, "a"), out)
    # user code in a section the next render no longer has
    item = out / "a_item.svh"
    item.write_text(item.read_text() + _fenced("no_longer_there", "  int mine;\n"))
    was = (out / SECTIONS_RECORD).read_bytes()
    with pytest.raises(MergeError, match="no_longer_there"):
        _generate(_config(tmp_path, "a", "b"), out)
    assert (out / SECTIONS_RECORD).read_bytes() == was
    record = read_sections_record(out) or {}
    for name, sections in record.items():
        text = (out / name).read_text()
        for section, fp in sections.items():
            body = text.split(f"custom {section} begin\n")[1].split(
                f"pragma quickuvm custom {section} end"
            )[0]
            body = body[: body.rfind("\n") + 1]
            assert fp in (fingerprint(body), record[name][section])


# ---------------------------------------------------------------------------
# The predictor's language (the same mechanism, the other direction)
# ---------------------------------------------------------------------------


def _with_language(tmp_path: Path, language: str) -> Path:
    return _config(
        tmp_path,
        "a",
        analysis={
            "scoreboards": [
                {"name": "sb", "source": "a", "reference_model": {"language": language}}
            ]
        },
    )


def test_switching_an_untouched_predictor_to_c_is_not_refused(tmp_path):
    """The SystemVerilog stub has a `prediction_logic` section the C bridge has no
    place for. Its body was GENERATED and never edited: nothing of the user's is
    lost, so the switch is no longer refused as orphaned code."""
    out = tmp_path / "tb"
    _generate(_with_language(tmp_path, "sv"), out)
    gen = _generate(_with_language(tmp_path, "c"), out)
    assert (out / "two_reference_model.c").exists()
    assert any(kind == "dropped" for kind, _p, _n in gen.section_notes)
    # ... and what is left is the bench a fresh folder gets
    fresh = tmp_path / "fresh"
    _generate(_with_language(tmp_path, "c"), fresh)
    for path in sorted(fresh.iterdir()):
        assert (out / path.name).read_text() == path.read_text(), path.name


def test_switching_an_edited_predictor_to_c_is_still_refused(tmp_path):
    out = tmp_path / "tb"
    _generate(_with_language(tmp_path, "sv"), out)
    model = out / "two_reference_model.svh"
    text = model.read_text()
    assert "prediction_logic begin" in text
    head, rest = text.split("prediction_logic begin\n")
    model.write_text(head + "prediction_logic begin\n    // my prediction\n" + rest)
    with pytest.raises(MergeError, match="prediction_logic"):
        _generate(_with_language(tmp_path, "c"), out)


# ---------------------------------------------------------------------------
# The command line: what the user is told
# ---------------------------------------------------------------------------


def _run(*args: str):
    return CliRunner().invoke(main, list(args), catch_exceptions=False)


def test_cli_says_what_followed_the_configuration_and_what_did_not(tmp_path):
    out = tmp_path / "tb"
    one, two, three = (
        _config(tmp_path, "a"),
        _config(tmp_path, "a", "b"),
        _config(tmp_path, "a", "b", "c"),
    )
    assert _run("generate", "-c", str(one), "-o", str(out)).exit_code == 0

    r = _run("generate", "-c", str(two), "-o", str(out))
    assert r.exit_code == 0
    assert 'tb_top.sv: section "dut_connections" follows the configuration' in r.output
    # the summary stays the last line
    assert r.output.rstrip().splitlines()[-1].endswith("unchanged.")

    top = out / "tb_top.sv"
    top.write_text(top.read_text().replace(".ax(a_if_inst.ax)", ".ax(my_ax)"))
    status = _run("status", "-c", str(three), "-o", str(out))
    assert "generated content has changed since" in status.output
    assert "dut_connections" in status.output

    r = _run("generate", "-c", str(three), "-o", str(out))
    assert r.exit_code == 0
    assert 'tb_top.sv: section "dut_connections" is kept as you edited it' in r.output


def test_cli_names_what_it_kept_in_a_folder_without_a_record(tmp_path):
    out = tmp_path / "tb"
    one, two = _config(tmp_path, "a"), _config(tmp_path, "a", "b")
    assert _run("generate", "-c", str(one), "-o", str(out)).exit_code == 0
    (out / SECTIONS_RECORD).unlink()
    status = _run("status", "-c", str(two), "-o", str(out))
    assert "user-modified" in status.output and "dut_connections" in status.output
    r = _run("generate", "-c", str(two), "-o", str(out))
    assert r.exit_code == 0
    assert "kept as found:" in r.output and "tb_top.sv:dut_connections" in r.output
    assert SECTIONS_RECORD in r.output
