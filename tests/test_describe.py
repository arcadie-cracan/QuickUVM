"""`quick-uvm describe`: `manifest`, `resolve` and `status` in one answer.

A tool that draws the bench asks all three after every change of the file, and each
was a start of Python. The first two parts are held to be what those commands print;
the third is the facts `status` prints, as data.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from quick_uvm.cli import main as cli

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
DUT = "// my design\nmodule d(input logic ax, output logic ay); endmodule\n"


def _run(*args: object):
    return CliRunner().invoke(cli, [str(a) for a in args])


def _bench(tmp_path: Path, *agents: str) -> Path:
    text = "project: {name: p}\ndut: {name: d, reset: ''}\nagents:\n"
    for a in agents:
        text += (
            f"  - name: {a}\n    interface: {a}_if\n    sequence_item: {a}_item\n"
            f"    ports: {{inputs: [{{name: {a}x}}], outputs: [{{name: {a}y}}]}}\n"
        )
    path = tmp_path / "d.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def _describe(cfg: Path, out: Path) -> dict:
    r = _run("describe", "-c", cfg, "-o", out)
    assert r.exit_code == 0, r.output
    return json.loads(r.stdout)


def _files(answer: dict) -> dict[str, dict]:
    return {f["file"]: f for f in answer["status"]["files"]}


@pytest.mark.parametrize(
    "name", ["alu", "soc", "nested", "f2_con", "wbx", "vip", "dsoc"]
)
def test_the_parts_are_what_the_commands_print(name):
    cfg = EXAMPLES / name / f"{name}.yaml"
    out = EXAMPLES / name / "gen"
    answer = _describe(cfg, out)
    assert answer["manifest"] == json.loads(
        _run("manifest", "-c", cfg, "-o", out).stdout
    )
    assert answer["resolved"] == json.loads(_run("resolve", "-c", cfg).stdout)
    assert answer["version"] == answer["manifest"]["version"]
    # the same files as `status` names, in the same order
    printed = [
        line.strip()
        for line in _run("status", "-c", cfg, "-o", out).stdout.splitlines()
        if line.startswith("  ") and line[2] not in " C"
    ]
    assert [f["file"] for f in answer["status"]["files"]] == printed
    assert answer["status"]["generated"] is True


def test_a_folder_with_nothing_of_this_bench(tmp_path):
    answer = _describe(_bench(tmp_path, "a"), tmp_path / "tb")
    assert answer["status"] == {"generated": False, "files": []}
    assert not any(
        f["exists"] for e in answer["manifest"]["elements"] for f in e["files"]
    )
    assert not (tmp_path / "tb").exists()


def test_every_state_of_a_file(tmp_path):
    tb = tmp_path / "tb"
    cfg = _bench(tmp_path, "a", "b")
    assert _run("generate", "-c", cfg, "-o", tb).exit_code == 0
    assert _describe(cfg, tb)["status"] == {"generated": True, "files": []}

    driver = tb / "a_driver.svh"
    text = driver.read_text(encoding="utf-8")
    mark = "  // pragma quickuvm custom class_item_additional begin\n"
    assert mark in text
    driver.write_text(text.replace(mark, mark + "  int mine;\n"), encoding="utf-8")
    (tb / "a_monitor.svh").unlink()
    (tb / "d.sv").write_text(DUT, encoding="utf-8")
    (tb / "a_if.sv").write_bytes(b"// caf\xe9\n")
    item = tb / "a_item.svh"
    item.write_text(item.read_text(encoding="utf-8") + "// by hand\n", "utf-8")
    left = tb / "b_driver.svh"
    body = "// pragma quickuvm custom drive_item_additional begin\n"
    text = left.read_text(encoding="utf-8")
    assert body in text
    left.write_text(text.replace(body, body + "    int mine;\n"), encoding="utf-8")

    files = _files(_describe(_bench(tmp_path, "a"), tb))
    found = files["a_driver.svh"]["found"]
    assert files["a_driver.svh"]["state"] == "differs"
    assert found["user_modified"] == ["class_item_additional"]
    assert not found["structure_changed"]
    assert files["a_monitor.svh"] == {"file": "a_monitor.svh", "state": "missing"}
    assert files["d.sv"] == {"file": "d.sv", "state": "design"}
    assert files["a_item.svh"]["found"]["structure_changed"] is True
    assert files["a_if.sv"]["state"] == "unreadable"
    assert "not a UTF-8 file" in files["a_if.sv"]["error"]
    assert files["b_driver.svh"] == {
        "file": "b_driver.svh",
        "state": "leftover",
        "sections": ["drive_item_additional"],
        "yours": True,
    }
    # `status` stops at the file it cannot read, as before
    r = _run("status", "-c", cfg, "-o", tb)
    assert r.exit_code == 1 and "not a UTF-8 file" in r.output


def test_a_refused_configuration_is_refused_as_by_the_others(tmp_path):
    cfg = tmp_path / "bad.yaml"
    cfg.write_text("project: {name: p}\ndut: {nam: d}\n", encoding="utf-8")
    r, m = (_run(c, "-c", cfg) for c in ("describe", "manifest"))
    assert r.exit_code == m.exit_code == 1
    assert r.stdout == m.stdout == ""
    assert r.stderr == m.stderr


def test_a_file_that_cannot_be_opened_hides_no_other(tmp_path):
    """One closed file (no permission, or held by an editor) left the whole list empty,
    which reads as "nothing to change"."""
    tb = tmp_path / "tb"
    cfg = _bench(tmp_path, "a")
    assert _run("generate", "-c", cfg, "-o", tb).exit_code == 0
    for name in ("d.sv", "a_driver.svh"):  # a folder there: as unreadable, for root too
        (tb / name).unlink()
        (tb / name).mkdir()
    (tb / "a_monitor.svh").unlink()
    item = tb / "a_item.svh"
    item.write_text(item.read_text(encoding="utf-8") + "// by hand\n", "utf-8")
    answer = _describe(cfg, tb)
    files = _files(answer)
    assert {name: f["state"] for name, f in files.items()} == {
        "d.sv": "unreadable",
        "a_driver.svh": "unreadable",
        "a_monitor.svh": "missing",
        "a_item.svh": "differs",
    }
    assert str(tb / "a_driver.svh") in files["a_driver.svh"]["error"]
    assert answer["manifest"]["elements"] and answer["resolved"]["agents"]
    # `status` says the same and stops there: it ended in a traceback
    r = _run("status", "-c", cfg, "-o", tb)
    assert r.exit_code == 1 and "cannot be read: " in r.output
    assert isinstance(r.exception, SystemExit)
    # and so does `generate`, before it writes anything
    left = {p.name: p.read_bytes() for p in tb.iterdir() if p.is_file()}
    for more in ((), ("--dry-run",), ("--only", "a_driver.svh")):
        r = _run("generate", "-c", cfg, "-o", tb, *more)
        assert r.exit_code == 1 and isinstance(r.exception, SystemExit), r.output
        assert "cannot be read: " in r.output and "Nothing was written." in r.output
    assert {p.name: p.read_bytes() for p in tb.iterdir() if p.is_file()} == left


@pytest.mark.parametrize("closed", [True, False], ids=["a folder", "no UTF-8"])
def test_a_record_that_cannot_be_read_stops_generate_before_it_writes(tmp_path, closed):
    """It wrote the bench first, every generated body taken for the user's (the new
    agent was not connected to the DUT), and then ended in a traceback."""
    tb = tmp_path / "tb"
    assert _run("generate", "-c", _bench(tmp_path, "a"), "-o", tb).exit_code == 0
    record = tb / "quickuvm_sections.json"
    record.unlink()
    record.mkdir() if closed else record.write_bytes(b'{"about": "\x81"}')
    left = {p.name: p.read_bytes() for p in tb.iterdir() if p.is_file()}
    r = _run("generate", "-c", _bench(tmp_path, "a", "b"), "-o", tb)
    assert r.exit_code == 1 and isinstance(r.exception, SystemExit), r.output
    assert str(record) in r.output and "Nothing was written." in r.output
    assert {p.name: p.read_bytes() for p in tb.iterdir() if p.is_file()} == left
    # lost: deleted, every section is kept and the bench is written
    record.rmdir() if closed else record.unlink()
    assert _run("generate", "-c", _bench(tmp_path, "a"), "-o", tb).exit_code == 0
