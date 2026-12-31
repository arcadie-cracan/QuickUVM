"""What is wrong with a configuration, said in the words of the file.

The reader wrote `widht: 8`. pydantic answered `agents.0.ports.inputs.0.widht / Extra
inputs are not permitted [type=extra_forbidden, input_value=8, …]` and a link to its
manual. And what was wrong in a composed block read as a remark on the top's file.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from quick_uvm.cli import main as cli
from quick_uvm.models import ProjectConfig

BENCH = """\
project: {name: d}
dut:
  name: d
  reset: ''
agents:
  - name: cmd
    interface: cmd_if
    sequence_item: cmd_item
    ports:
      inputs:
        - name: x
          width: 8
      outputs:
        - {name: y}
"""


def _list(path: Path):
    return CliRunner().invoke(cli, ["list", "-c", str(path)])


def _said(tmp_path: Path, text: str) -> list[str]:
    """The lines of the refusal, the `Error: Invalid config: ` of the first cut."""
    path = tmp_path / "d.yaml"
    path.write_text(text, encoding="utf-8")
    r = _list(path)
    assert r.exit_code == 1, r.output
    assert r.output.startswith("Error: Invalid config: "), r.output
    for tag in ("pydantic", "[type=", "input_value", "Value error", "validation error"):
        assert tag not in r.output
    lines = r.output.removeprefix("Error: Invalid config: ").splitlines()
    return [line.strip() for line in lines]


def test_the_bench_of_these_tests_is_legal(tmp_path):
    (tmp_path / "d.yaml").write_text(BENCH, encoding="utf-8")
    assert _list(tmp_path / "d.yaml").exit_code == 0


@pytest.mark.parametrize(
    "old, new, said",
    [
        (
            "width: 8",
            "widht: 8",
            "line 12, agent 'cmd', input 'x': unknown key `widht`. "
            "Did you mean `width`?",
        ),
        (
            "    interface: cmd_if\n",
            "",
            "line 6, agent 'cmd': `interface:` is missing.",
        ),
        ("  name: d\n", "", "line 2: `name:` is missing under `dut:`."),
        ("project: {name: d}\n", "", "`project:` is missing."),
        (
            "agents:",
            "agent:",
            "line 5: unknown key `agent`. Did you mean `agents`?",
        ),
        (
            "inputs:",
            "input:",
            "line 10, agent 'cmd': unknown key `input` under `ports:`. "
            "Did you mean `inputs` or `inouts`?",
        ),
        (
            "width: 8",
            "width: [7:0]",
            "line 12, agent 'cmd', input 'x': `width:` must be a whole number, not the "
            "list `[7:0]`. A width is a number of bits: `[7:0]` is `width: 8`.",
        ),
        (
            "name: x",
            "name: on",
            "line 11, agent 'cmd', input 'on': `name:` must be text: YAML reads on "
            "without quotes as true (as it does on, off, yes and no) — write \"on\", in "
            "quotes.",
        ),
        (
            "- {name: y}",
            "- y",
            "line 14, agent 'cmd', entry 1 of `outputs:`: it must be a block of "
            "`key: value` lines, not `y`.",
        ),
        (
            "- {name: y}",
            "-",
            "line 14, agent 'cmd', entry 1 of `outputs:`: this entry is empty (a dash "
            "with nothing after it).",
        ),
        (
            "dut:",
            "layout: flatt\ndut:",
            "line 2: `layout:` must be 'flat' or 'packaged', not `flatt`. "
            "Did you mean 'flat'?",
        ),
        (
            "dut:",
            "clock: {period: 10ns}\ndut:",
            "line 2: `period:` must be a whole number, not `10ns`.",
        ),
        (
            "dut:",
            "tests: t1\ndut:",
            "line 2: `tests:` must be a list, each entry after a dash (`- `), not "
            "`t1`.",
        ),
        (
            "dut:",
            "reset: {active_low: low}\ndut:",
            "line 2: `active_low:` must be true or false, not `low`.",
        ),
    ],
)  # fmt: skip
def test_the_line_the_name_and_the_way_out(tmp_path, old, new, said):
    assert old in BENCH
    assert _said(tmp_path, BENCH.replace(old, new, 1))[0] == said


def test_on_and_off_as_names_of_an_enumeration(tmp_path):
    text = BENCH.replace("width: 8", "enum:\n            OFF: 0\n            ON: 1")
    off, on = _said(tmp_path, text)
    assert off.startswith("line 13, agent 'cmd', input 'x': a name under `enum:`")
    assert 'write "OFF", in quotes' in off
    assert on.startswith("line 14, ") and 'write "ON", in quotes' in on
    quoted = text.replace("OFF", '"OFF"').replace("ON:", '"ON":')
    (tmp_path / "q.yaml").write_text(quoted, encoding="utf-8")
    assert _list(tmp_path / "q.yaml").exit_code == 0


def test_a_name_where_a_block_belongs(tmp_path):
    said = _said(tmp_path, "reset: rst_n\n" + BENCH)[0]  # `reset` is a known key
    assert "got 'rst_n'" in said and "`dut: {reset: rst_n}`" in said
    said = _said(tmp_path, "clock: clk\n" + BENCH)[0]
    assert "got 'clk'" in said and "`dut: {clock: clk}`" in said
    # what they say to write is legal
    legal = "reset: {active_low: true}\nclock: {period: 10, unit: ns}\n" + BENCH
    (tmp_path / "l.yaml").write_text(legal, encoding="utf-8")
    assert _list(tmp_path / "l.yaml").exit_code == 0


def test_our_own_sentences_are_left_as_they_are(tmp_path):
    said = _said(tmp_path, BENCH.replace("width: 8", "width: 0"))
    # the port is in the sentence already, the agent is not
    assert said == ["line 11, agent 'cmd': port 'x': width must be >= 1 (got 0)."]
    path = tmp_path / "d.yaml"
    path.write_text(BENCH.split("agents:")[0], encoding="utf-8")
    assert _said(tmp_path, BENCH.split("agents:")[0]) == [
        "At least one agent must be defined."
    ]


def test_every_error_has_its_line_and_none_is_said_twice(tmp_path):
    text = BENCH.replace("width: 8", "widht: 8").replace("{name: y}", "{nam: y}")
    text = "clock: [{name: clk, periode: 5}]\n" + text
    assert [line.split(":")[0] for line in _said(tmp_path, text)] == [
        "line 1, clock 'clk'",
        "line 13, agent 'cmd', input 'x'",
        "line 15, agent 'cmd', entry 1 of `outputs",
        "line 15, agent 'cmd', entry 1 of `outputs",
    ]


def test_an_entry_that_may_be_written_two_ways_is_judged_as_written(tmp_path):
    text = BENCH + (
        "analysis:\n  coverage:\n    - agent: cmd\n"
        "      coverpoints: [{field: x}]\n      crosses:\n        - {feilds: [x]}\n"
    )
    said = _said(tmp_path, text)
    assert any("unknown key `feilds`. Did you mean `fields`?" in s for s in said)
    assert not any("must be a list" in s or "list[" in s for s in said)


@pytest.mark.parametrize("text", ["", "# nothing yet\n"])
def test_an_empty_file(tmp_path, text):
    assert _said(tmp_path, text)[0].startswith("the file is empty")


# ---------------------------------------------------------------------------
# Composed blocks
# ---------------------------------------------------------------------------


def _top(tmp_path: Path, name: str, *blocks: str) -> Path:
    path = tmp_path / name
    path.write_text(
        f"project: {{name: {path.stem}}}\n"
        f"dut: {{name: {path.stem}, combinational: true, reset: ''}}\n"
        "layout: packaged\nsubenvs:\n"
        + "".join(f"  - {{name: u{i}, config: {b}}}\n" for i, b in enumerate(blocks)),
        encoding="utf-8",
    )
    return path


def _refused(path: Path) -> str:
    with pytest.raises(ValueError) as e:
        ProjectConfig.from_yaml(path)
    r = _list(path)
    assert r.exit_code == 1 and r.output == f"Error: Invalid config: {e.value}\n"
    return str(e.value)


def test_an_error_in_a_block_names_the_block_and_its_file(tmp_path):
    (tmp_path / "ok.yaml").write_text(BENCH, encoding="utf-8")
    empty = BENCH.split("agents:")[0]
    (tmp_path / "e.yaml").write_text(empty, encoding="utf-8")
    assert _refused(_top(tmp_path, "s.yaml", "ok.yaml", "e.yaml")) == (
        "subenv 'u1' (e.yaml): At least one agent must be defined."
    )
    # the line is the block's file's
    bad = BENCH.replace("width: 8", "widht: 8")
    (tmp_path / "w.yaml").write_text(bad, encoding="utf-8")
    assert _refused(_top(tmp_path, "s.yaml", "w.yaml", "ok.yaml")) == (
        "subenv 'u0' (w.yaml): line 12, agent 'cmd', input 'x': unknown key `widht`. "
        "Did you mean `width`?"
    )


def test_a_missing_block_file_is_not_the_top_s(tmp_path):
    (tmp_path / "ok.yaml").write_text(BENCH, encoding="utf-8")
    said = _refused(_top(tmp_path, "s.yaml", "ok.yaml", "gone.yaml"))
    assert said.startswith("subenv 'u1': its configuration file gone.yaml does not ")
    # the top's own file is still said as before
    r = _list(tmp_path / "nowhere.yaml")
    assert "Config file not found: " in r.output


def test_nested_blocks_chain(tmp_path):
    (tmp_path / "ok.yaml").write_text(BENCH, encoding="utf-8")
    _top(tmp_path, "in.yaml", "ok.yaml", "gone.yaml")
    said = _refused(_top(tmp_path, "s.yaml", "ok.yaml", "in.yaml"))
    assert said.startswith("subenv 'u1' (in.yaml): subenv 'u1': its configuration file")


def test_a_bench_that_composes_itself(tmp_path):
    (tmp_path / "ok.yaml").write_text(BENCH, encoding="utf-8")
    said = _refused(_top(tmp_path, "s.yaml", "ok.yaml", "s.yaml"))
    assert said.startswith("subenv 'u1': its configuration, s.yaml, is the file")
    _top(tmp_path, "in.yaml", "ok.yaml", "s.yaml")
    said = _refused(_top(tmp_path, "s.yaml", "ok.yaml", "in.yaml"))
    assert said.startswith("subenv 'u1' (in.yaml): subenv 'u1': its configuration, ")


# ---------------------------------------------------------------------------
# What YAML reads as something else
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "label, read",
    [("NULL", "nothing"), ("1.5", "a number"), ("2020-01-01", "a date")],
)
def test_a_label_that_is_no_text_to_yaml(tmp_path, label, read):
    # it was: a name under `None:` must be text, not `None`
    text = BENCH.replace("width: 8", f"enum: {{A: 1, {label}: 0}}")
    assert _said(tmp_path, text) == [
        "line 12, agent 'cmd', input 'x': a name under `enum:` must be text: YAML reads "
        f'{label} without quotes as {read} — write "{label}", in quotes.'
    ]
    # and as a key of QuickUVM's own
    text = BENCH.replace("width: 8", f"{label}: 8")
    assert _said(tmp_path, text) == [
        "line 12, agent 'cmd', input 'x': a name must be text: YAML reads "
        f'{label} without quotes as {read} — write "{label}", in quotes.'
    ]


def test_a_name_that_is_nothing_to_yaml(tmp_path):
    # it was: `name:` has no value. Give it one, or leave the key out.
    assert _said(tmp_path, BENCH.replace("name: x", "name: NULL")) == [
        "line 11, agent 'cmd', input 'NULL': `name:` must be text: YAML reads NULL "
        'without quotes as nothing — write "NULL", in quotes.'
    ]
    (said,) = _said(tmp_path, BENCH.replace("name: x", "name:"))
    assert said.endswith("`name:` has no value. Give it one, or leave the key out.")


@pytest.mark.parametrize(
    "written, said",
    [
        (
            "1.2",
            'must be text: YAML reads 1.2 without quotes as a number — write "1.2"',
        ),
        ("1.1", """not `1.1`. Did you mean "1.1d", in quotes?"""),
        ("'1.3'", "not `1.3`. Did you mean '1.2'?"),
    ],
)
def test_a_version_without_its_quotes(tmp_path, written, said):
    # it was: must be '1.1d' or '1.2', not `1.2`. Did you mean '1.2'?
    text = BENCH.replace("{name: d}", f"{{name: d, uvm_version: {written}}}")
    line = _said(tmp_path, text)[0]
    assert line.startswith("line 1: `uvm_version:` must be") and said in line


@pytest.mark.parametrize("written", ["[4]", "[]", "[1, 2, 3]", "4"])
def test_a_range_is_two_numbers(tmp_path, written):
    # it was: `1:` is missing
    text = BENCH + (
        "analysis: {coverage: [{agent: cmd, coverpoints: [{field: x, bins: "
        f"[{{name: lo, range: {written}}}]}}]}}]}}\n"
    )
    said = _said(tmp_path, text)
    assert len(said) == 1
    assert "bin 'lo': `range:` must be a list of two whole numbers" in said[0]
    assert f"`{written}`" in said[0]
