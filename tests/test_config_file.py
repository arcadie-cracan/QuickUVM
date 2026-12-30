"""How a configuration file is read: its encoding, and a key written twice.

Both used to be read in silence: a second `agents:` block replaced the first (exit 0,
half the bench missing), and on Windows a UTF-8 file was read in the code page, so that
an accented author came out as another name, and a byte-order mark refused the file.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from quick_uvm.cli import main as cli
from quick_uvm.config_file import ConfigFileError, read_config_file
from quick_uvm.models import ProjectConfig

ROOT = Path(__file__).resolve().parent.parent

BENCH = """\
project: {name: d, author: AUTHOR}
dut: {name: d, reset: ''}
agents:
  - name: a
    interface: a_if
    sequence_item: a_item
    ports: {inputs: [{name: x}], outputs: [{name: y}]}
"""


def _file(tmp_path: Path, text: str, encoding: str = "utf-8") -> Path:
    path = tmp_path / "d.yaml"
    path.write_bytes(text.encode(encoding))
    return path


def _run(*args: object):
    return CliRunner().invoke(cli, [str(a) for a in args])


# ---------------------------------------------------------------------------
# A key written twice
# ---------------------------------------------------------------------------

SECOND = """\
agents:
  - name: b
    interface: b_if
    sequence_item: b_item
    ports: {inputs: [{name: w}], outputs: [{name: z}]}
"""


def test_a_second_block_of_agents_is_refused_with_both_lines(tmp_path):
    path = _file(tmp_path, BENCH + SECOND)
    with pytest.raises(ConfigFileError) as e:
        ProjectConfig.from_yaml(path)
    assert "line 8: `agents:` is written a second time" in str(e.value)
    assert "the first is on line 3" in str(e.value)
    r = _run("generate", "-c", path, "-o", tmp_path / "tb")
    assert r.exit_code == 1 and "Error: Invalid config: line 8:" in r.output
    assert not (tmp_path / "tb").exists()
    # the legal neighbour: both agents under one key
    both = BENCH + SECOND.replace("agents:\n", "")
    assert len(ProjectConfig.from_yaml(_file(tmp_path, both)).agents) == 2


@pytest.mark.parametrize(
    "text, line",
    [
        ("a: 1\nb:\n  c: 1\n  c: 2\n", 4),
        ("l:\n  - {n: 1, w: 2, n: 3}\n", 2),
        ("a: 1\n'a': 2\n", 2),
        ("e: {on: 1, yes: 2}\n", 1),  # both are `true` to YAML: one of them was lost
    ],
)
def test_a_repeated_key_is_refused_at_any_depth(tmp_path, text, line):
    with pytest.raises(ConfigFileError, match=f"^line {line}: .*second time"):
        read_config_file(_file(tmp_path, text))


@pytest.mark.parametrize(
    "text",
    [
        "b: &b {w: 1, r: 2}\nc: {<<: *b, w: 3}\n",  # overrides a merged key
        "b: &b {w: 1}\nd: &d {<<: *b, w: 2}\ne: {<<: *d, w: 3}\n",  # twice over
        "b: &b {w: 1}\nd: &d {w: 2}\ne: {<<: [*b, *d], z: 3}\n",
        "l: [{n: 1}, {n: 1}]\nm: {l: 1}\n",  # the same key in two blocks
        "e: {1: a, '1': b}\n",
    ],
)
def test_what_is_no_repetition_reads_as_it_did(tmp_path, text):
    assert read_config_file(_file(tmp_path, text)).data == yaml.safe_load(text)


def test_a_repeated_key_in_a_block_and_in_a_manifest(tmp_path):
    (tmp_path / "b.yaml").write_text(BENCH + SECOND, encoding="utf-8")
    (tmp_path / "ok.yaml").write_text(BENCH, encoding="utf-8")
    top = _file(
        tmp_path,
        "project: {name: s}\ndut: {name: s, combinational: true, reset: ''}\n"
        "layout: packaged\n"
        "subenvs: [{name: u0, config: ok.yaml}, {name: u1, config: b.yaml}]\n",
    )
    with pytest.raises(ValueError, match=r"^subenv 'u1' \(b\.yaml\): line 8: `agents:"):
        ProjectConfig.from_yaml(top)

    (tmp_path / "v.qvip").write_text("agents: {}\nagents: {}\n", encoding="utf-8")
    con = _file(
        tmp_path,
        "project: {name: s}\ndut: {name: s, reset: ''}\nlayout: packaged\n"
        "agents: [{name: io, from_vip: v.qvip}]\n",
    )
    with pytest.raises(ValueError, match="agent 'io': the VIP manifest .*v.qvip") as e:
        ProjectConfig.from_yaml(con)
    assert "`agents:` is written a second time" in str(e.value)


def test_a_range_is_not_a_number_in_base_60(tmp_path):
    text = BENCH.replace("{name: x}", "{name: x, width: 7:0}")
    r = _run("list", "-c", _file(tmp_path, text))
    assert r.exit_code == 1  # it was a port of 420 bits
    assert "not `7:0`" in r.output and "`width: 8`" in r.output


def test_the_shipped_examples_read_as_they_did():
    paths = sorted(ROOT.glob("examples/*/*.yaml"))
    assert paths
    for path in paths:
        assert read_config_file(path).data == yaml.safe_load(path.read_bytes()), path


# ---------------------------------------------------------------------------
# Encodings
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "utf-16-be"])
def test_unicode_is_read_with_or_without_a_byte_order_mark(tmp_path, encoding):
    text = BENCH.replace("AUTHOR", "Ștefan Părău")
    if encoding == "utf-16-be":
        text = "\ufeff" + text
    cfg = ProjectConfig.from_yaml(_file(tmp_path, text, encoding))
    assert cfg.project.author == "Ștefan Părău"
    assert cfg.load_notes == []


def test_a_windows_code_page_is_read_and_said(tmp_path):
    path = _file(tmp_path, BENCH.replace("AUTHOR", "José"), "cp1252")
    r = _run("generate", "-c", path, "-o", tmp_path / "tb")
    assert r.exit_code == 0, r.output
    assert "d.yaml is not a UTF-8 file" in r.output
    assert "on line 1" in r.output and "Save it as UTF-8" in r.output
    text = (tmp_path / "tb" / "a_if.sv").read_text(encoding="utf-8")
    assert "// Author:   José\n" in text


def test_a_block_in_a_code_page_is_said_once(tmp_path):
    block = BENCH.replace("AUTHOR", "José")
    (tmp_path / "b.yaml").write_bytes(block.encode("cp1252"))
    top = _file(
        tmp_path,
        "project: {name: s}\ndut: {name: s, combinational: true, reset: ''}\n"
        "layout: packaged\n"
        "subenvs: [{name: u0, config: b.yaml}, {name: u1, config: b.yaml}]\n",
    )
    notes = ProjectConfig.from_yaml(top).load_notes
    assert len(notes) == 1 and notes[0].startswith("b.yaml is not a UTF-8 file")


def test_what_is_no_text_at_all_is_refused_with_the_line(tmp_path):
    path = tmp_path / "d.yaml"
    path.write_bytes(b"project: {name: d}\n# \x81\n")  # no character in cp1252 either
    with pytest.raises(ConfigFileError, match="not a UTF-8 file .line 2 "):
        read_config_file(path)


def test_a_syntax_error_says_its_line_first(tmp_path):
    r = _run("list", "-c", _file(tmp_path, "project:\n\tname: d\n"))
    first = r.output.splitlines()[0]
    assert first.startswith("Error: Invalid config: line 2, column 1: not valid YAML")
    assert "indented with spaces" in first
