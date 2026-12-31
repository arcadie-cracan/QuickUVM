"""`quick-uvm add-test` writes one entry into a file the user wrote, and nothing else.

It used to load the YAML and dump it back: every comment and the layout went, on
Windows the encoding too, without a word. A configuration without `tests:` lost the
test it has by default; one with `regress:` kept a Makefile that never ran the new one.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from quick_uvm.cli import main as cli
from quick_uvm.config_file import read_config_file, with_tests
from quick_uvm.models import ProjectConfig

BENCH = """\
# Lab 3: my adder.
project: {name: d}
dut:
  name: d   # the RTL module
agents:
  - name: a
    interface: a_if
    sequence_item: a_item
    ports:
      inputs: [{name: x, width: 8}]   # 0..255
      outputs: [{name: y, width: 8}]
"""
NEW = {"name": "t2", "num_items": 7}


def _run(*args: object):
    return CliRunner().invoke(cli, [str(a) for a in args])


def _add(cfg: Path, name: str = "t2", *more: str):
    return _run("add-test", "-c", cfg, "-n", name, "-o", cfg.parent / "tb", *more)


def _file(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "d.yaml"
    path.write_bytes(text.encode("utf-8"))
    return path


@pytest.mark.parametrize(
    "tests, after",
    [
        pytest.param(
            "tests:\n  - name: t1\n    num_items: 3   # quick\n\n# the end\n",
            "tests:\n  - name: t1\n    num_items: 3   # quick\n"
            "  - name: t2\n    num_items: 7\n\n# the end\n",
            id="block",
        ),
        pytest.param(
            "tests:\n- {name: t1}  # smoke\nlayout: flat\n",
            "tests:\n- {name: t1}  # smoke\n- {name: t2, num_items: 7}\nlayout: flat\n",
            id="entries-in-braces",
        ),
        pytest.param(
            "tests: [{name: t1}]  # one\n",
            "tests: [{name: t1}, {name: t2, num_items: 7}]  # one\n",
            id="a-list-in-brackets",
        ),
        pytest.param(
            "tests: [\n  {name: t1},\n]\n",
            "tests: [\n  {name: t1}, {name: t2, num_items: 7}\n]\n",
            id="a-trailing-comma",
        ),
        pytest.param(
            "tests: []\n", "tests: [{name: t2, num_items: 7}]\n", id="an-empty-list"
        ),
        pytest.param(
            "tests:\n  - name: t1", "tests:\n  - name: t1\n  - name: t2\n"
            "    num_items: 7\n", id="no-line-end-at-the-end"
        ),
        pytest.param(
            "tests:\n  - name: t1\n    sequence:\n      agent: a\n      name: a_seq\n"
            "  # - name: old\nlayout: flat\n",
            "tests:\n  - name: t1\n    sequence:\n      agent: a\n      name: a_seq\n"
            "  - name: t2\n    num_items: 7\n  # - name: old\nlayout: flat\n",
            id="a-nested-block-last",
        ),
    ],
)  # fmt: skip
@pytest.mark.parametrize("nl", ["\n", "\r\n"], ids=["LF", "CRLF"])
def test_the_entry_is_written_into_the_text(tmp_path, tests, after, nl):
    path = _file(tmp_path, (BENCH + tests).replace("\n", nl))
    content, kept = with_tests(read_config_file(path), [NEW])
    assert kept
    assert content.decode("utf-8") == (BENCH + after).replace("\n", nl)


@pytest.mark.parametrize(
    "text",
    [
        "{project: {name: d}, tests: [{name: t1}]}  # all in braces\n",
        # the tests are another key's too: writing there would change both
        "keep: &t\n  - {name: t1}\ntests: *t\n",
        "tests: &t\n  - {name: t1}\nkeep: *t\n",
        "base: &b\n  tests: [{name: t1}]\n<<: *b\n",
    ],
)
def test_no_plain_place_the_data_is_written_out_and_says_so(tmp_path, text):
    path = _file(tmp_path, text)
    before = yaml.safe_load(text)
    content, kept = with_tests(read_config_file(path), [NEW])
    after = yaml.safe_load(content)
    assert after["tests"] == [{"name": "t1"}, NEW]
    assert {k: v for k, v in after.items() if k != "tests"} == {
        k: v for k, v in before.items() if k != "tests"
    }
    assert not kept


def test_comments_survive_the_command(tmp_path):
    path = _file(tmp_path, BENCH + "tests:\n  - {name: t1}  # smoke\n")
    r = _add(path)
    assert r.exit_code == 0, r.output
    assert path.read_text(encoding="utf-8") == (
        BENCH + "tests:\n  - {name: t1}  # smoke\n  - {name: t2, num_items: 100}\n"
    )
    assert not list(tmp_path.glob("*.bak*"))


def test_a_name_yaml_reads_as_something_else_is_quoted(tmp_path):
    path = _file(tmp_path, BENCH + "tests: [{name: t1}]\n")
    assert _add(path, "on").exit_code == 0
    assert [t.name for t in ProjectConfig.from_yaml(path).tests] == ["t1", "on"]


def test_a_lost_layout_is_said_and_the_file_kept(tmp_path):
    text = BENCH + "<<: {tests: [{name: t1}]}\n"
    path = _file(tmp_path, text)
    r = _add(path)
    assert r.exit_code == 0, r.output
    assert "without its comments" in r.output and "d.yaml.bak.0" in r.output
    assert (tmp_path / "d.yaml.bak.0").read_text(encoding="utf-8") == text
    assert [t.name for t in ProjectConfig.from_yaml(path).tests] == ["t1", "t2"]


def test_the_default_test_stays_in_the_bench(tmp_path):
    path = _file(tmp_path, BENCH)
    assert _run("generate", "-c", path, "-o", tmp_path / "tb").exit_code == 0
    r = _add(path)
    assert r.exit_code == 0, r.output
    assert path.read_text(encoding="utf-8") == BENCH + (
        "tests:\n  - name: test1\n    num_items: 100\n"
        "  - name: t2\n    num_items: 100\n"
    )
    assert "'test1'" in r.output
    pkg = (tmp_path / "tb" / "d_tb_pkg.sv").read_text(encoding="utf-8")
    assert '`include "test1.svh"' in pkg and '`include "t2.svh"' in pkg


@pytest.mark.parametrize(
    "more",
    [
        "tests: [{name: t1}]\nregress: {seeds: 2}\n",
        "tests: [{name: t1}]\nregress: {seeds: 2}\nlayout: packaged\n",
        "tests: [{name: t1}]\nsim: {tools: [xcelium], bender: true}\n",
        "regress: {seeds: 2}\n",
    ],
)
def test_nothing_is_left_for_the_next_generation(tmp_path, more):
    """`make regress` ran the old list: the Makefile was not generated again."""
    path, out = _file(tmp_path, BENCH + more), tmp_path / "tb"
    assert _run("generate", "-c", path, "-o", out).exit_code == 0
    r = _add(path, "t2", "--num-items", "9")
    assert r.exit_code == 0, r.output
    if "regress" in more:
        assert "t2:2" in (out / "Makefile").read_text(encoding="utf-8")
    again = _run("generate", "-c", path, "-o", out)
    assert " 0 created, 0 updated," in again.output, again.output


def test_a_refused_name_leaves_the_file_as_it_was(tmp_path):
    path = _file(tmp_path, BENCH + "tests: [{name: t1}]  # é\n")
    before = path.read_bytes()
    r = _add(path, "a_driver")
    assert r.exit_code != 0 and "was not added" in r.output
    assert path.read_bytes() == before and not list(tmp_path.glob("*.bak*"))


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16", "cp1252"])
def test_the_encoding_of_the_file_is_kept(tmp_path, encoding):
    text = "# é\n" + BENCH + "tests:\n  - {name: t1}\n"
    path = tmp_path / "d.yaml"
    path.write_bytes(text.encode(encoding))
    r = _add(path)
    assert r.exit_code == 0, r.output
    assert path.read_bytes() == (text + "  - {name: t2, num_items: 100}\n").encode(
        encoding
    )
