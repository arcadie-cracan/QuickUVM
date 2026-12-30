"""What the command writes, on a machine whose encoding is not UTF-8.

On Windows a redirected stream has the code page, which has no `→`: the first line of
`generate > log.txt` ended the run with a UnicodeEncodeError. And a generated file that
an editor saved in the code page ended the next run with a traceback.
"""

from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from quick_uvm.cli import main as cli

ROOT = Path(__file__).resolve().parent.parent

BENCH = """\
project: {name: d}
dut: {name: d, reset: ''}
agents:
  - name: a
    interface: a_if
    sequence_item: a_item
    ports: {inputs: [{name: x}], outputs: [{name: y}]}
"""


def _file(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "d.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def _run(*args: object):
    return CliRunner().invoke(cli, [str(a) for a in args])


def test_init_writes_utf8(tmp_path, monkeypatch):
    # the starter is written as UTF-8 text, not in the locale's encoding
    seen = []
    write_text = Path.write_text

    def spy(self, data, encoding=None, *args, **kwargs):
        seen.append(encoding)
        return write_text(self, data, encoding, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", spy)
    assert _run("init", "-n", "d", "-o", tmp_path / "d.yaml").exit_code == 0
    assert seen and set(seen) == {"utf-8"}


def _process(*args: object, encoding: str, cwd: Path):
    env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONIOENCODING": encoding}
    env.pop("PYTHONUTF8", None)
    return subprocess.run(
        [
            sys.executable,
            "-c",
            "from quick_uvm.cli import main; main()",
            *map(str, args),
        ],
        cwd=cwd,
        env=env,
        capture_output=True,
    )


@pytest.mark.parametrize("encoding", ["cp1252", "latin-1", "cp850"])
def test_a_redirected_stream_without_the_arrow(tmp_path, encoding):
    """`generate > log.txt` on Windows ended in a UnicodeEncodeError, nothing
    generated; so did `--help`, which prints before any command runs."""
    path = _file(tmp_path, BENCH)
    r = _process("generate", "-c", path, "-o", "tb", encoding=encoding, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert b"  ->  " in r.stdout and (tmp_path / "tb" / "tb_top.sv").exists()
    r = _process("manifest", "--help", encoding=encoding, cwd=tmp_path)
    assert r.returncode == 0 and b"->" in r.stdout


def test_a_utf8_stream_is_left_as_it_is(tmp_path):
    path = _file(tmp_path, BENCH)
    r = _process("generate", "-c", path, "-o", "tb", encoding="utf-8", cwd=tmp_path)
    assert r.returncode == 0 and "  →  " in r.stdout.decode("utf-8")


def test_a_character_without_a_likeness_becomes_a_question_mark():
    raw = io.BytesIO()
    out = io.TextIOWrapper(raw, encoding="cp1252", errors="quickuvm_plain")
    out.write("a → Ț — é")
    out.flush()
    assert raw.getvalue().decode("cp1252") == "a -> ? — é"


@pytest.mark.parametrize("command", ["generate", "status"])
def test_a_generated_file_saved_in_another_encoding(tmp_path, command):
    cfg = _file(tmp_path, BENCH)
    assert _run("generate", "-c", cfg, "-o", tmp_path / "tb").exit_code == 0
    path = tmp_path / "tb" / "a_driver.svh"
    text = path.read_text(encoding="utf-8")
    begin = "// pragma quickuvm custom drive_item_additional begin\n"
    assert begin in text
    path.write_bytes(text.replace(begin, begin + "    // é\n").encode("cp1252"))
    before = {p.name: p.read_bytes() for p in (tmp_path / "tb").iterdir()}
    r = _run(command, "-c", cfg, "-o", tmp_path / "tb")
    assert r.exit_code == 1 and "a_driver.svh is not a UTF-8 file any more" in r.output
    assert {p.name: p.read_bytes() for p in (tmp_path / "tb").iterdir()} == before
