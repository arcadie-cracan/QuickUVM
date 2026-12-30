"""Code the user wrote in a file the configuration no longer generates, and `status`.

Rename an agent in the YAML and the next generation writes `cmd_driver.svh` with the
default body: the protocol written in `a_driver.svh` stays there, compiled by nothing,
and nothing said so. `status` skipped every file that is not on disk, so a folder where
nothing was generated was "clean", and called a change of the YAML an edit of the files.
"""

from __future__ import annotations

import re
from pathlib import Path

from click.testing import CliRunner

from quick_uvm.cli import main as cli

MINE = "    vif.sent = 1;  // mine\n"


def _run(*args: object):
    return CliRunner().invoke(cli, [str(a) for a in args])


def _bench(
    tmp_path: Path,
    *agents: str,
    test: str = "t1",
    project: str = "p",
    dut: str = "d",
    more: str = "",
) -> Path:
    text = f"project: {{name: {project}}}\ndut: {{name: {dut}, reset: ''}}\nagents:\n"
    for a in agents:
        text += (
            f"  - name: {a}\n    interface: {a}_if\n    sequence_item: {a}_item\n"
            f"    ports: {{inputs: [{{name: {a}x}}], outputs: [{{name: {a}y}}]}}\n"
        )
    path = tmp_path / f"{project}_{dut}.yaml"
    path.write_text(text + f"tests: [{{name: {test}}}]\n{more}", encoding="utf-8")
    return path


def _generate(cfg: Path, *more: str) -> str:
    r = _run("generate", "-c", cfg, "-o", cfg.parent / "tb", *more)
    assert r.exit_code == 0, r.output
    return r.output


def _status(cfg: Path, out: str = "tb") -> str:
    r = _run("status", "-c", cfg, "-o", cfg.parent / out)
    assert r.exit_code == 0, r.output
    return r.output


def _write_in(path: Path, section: str, code: str = MINE) -> None:
    text = path.read_text(encoding="utf-8")
    begin = f"// pragma quickuvm custom {section} begin\n"
    assert begin in text
    path.write_text(text.replace(begin, begin + code), encoding="utf-8")


# ---------------------------------------------------------------------------
# Files that are no longer generated
# ---------------------------------------------------------------------------


def test_a_renamed_agent_leaves_its_driver_behind_and_it_is_said(tmp_path):
    tb = tmp_path / "tb"
    _generate(_bench(tmp_path, "a"))
    _write_in(tb / "a_driver.svh", "drive_item_additional")
    cfg = _bench(tmp_path, "cmd")
    for said in (_generate(cfg), _generate(cfg)):  # until it is dealt with
        lines = [x for x in said.splitlines() if "no longer generated" in x]
        assert len(lines) == 1  # the other files of `a` hold nothing of the user's
        assert lines[0].startswith("  [!]  a_driver.svh is no longer generated")
        assert "(drive_item_additional)" in lines[0]
    status = _status(cfg)
    assert "  a_driver.svh\n      - no longer generated" in status
    assert "a_monitor.svh" not in status and "Clean" not in status
    (tb / "a_driver.svh").unlink()
    assert "no longer" not in _generate(cfg)
    assert "Clean: every file matches the generator" in _status(cfg)


def test_a_renamed_test_and_a_second_scoreboard(tmp_path):
    tb = tmp_path / "tb"
    _generate(_bench(tmp_path, "a", test="t2"))
    _write_in(tb / "t2.svh", "run_phase_additional")
    _write_in(tb / "d_reference_model.svh", "prediction_logic")
    said = _generate(
        _bench(
            tmp_path,
            "a",
            "b",
            test="burst",
            more="analysis: {scoreboards: [{name: s1, source: a}, "
            "{name: s2, source: b}]}\n",
        )
    )
    assert "t2.svh is no longer generated" in said
    assert "d_reference_model.svh is no longer generated" in said


def test_a_body_quickuvm_wrote_is_not_the_user_s(tmp_path):
    # the unfilled model of the bench's one scoreboard, replaced by two named ones
    _generate(_bench(tmp_path, "a", "b"))
    more = "analysis: {scoreboards: [{name: s1, source: a}, {name: s2, source: b}]}\n"
    cfg = _bench(tmp_path, "a", "b", more=more)
    model = (tmp_path / "tb" / "d_reference_model.svh").read_text(encoding="utf-8")
    assert "UNFILLED_PREDICTOR" in model
    for _ in range(2):  # the second time from the record of the first
        assert "no longer generated" not in _generate(cfg)
    assert "Clean" in _status(cfg)


def test_one_file_is_not_the_moment_to_say_it(tmp_path):
    _generate(_bench(tmp_path, "a"))
    _write_in(tmp_path / "tb" / "a_driver.svh", "drive_item_additional")
    cfg = _bench(tmp_path, "cmd")
    assert "no longer generated" not in _generate(cfg, "--only", "tb_top.sv")
    assert "no longer generated" in _generate(cfg, "--dry-run")


def test_files_of_others_are_not_spoken_of(tmp_path):
    """Two benches in one folder, a file of the user's, a copy, a backup."""
    tb = tmp_path / "tb"
    _generate(_bench(tmp_path, "a", project="p", dut="one"))
    _write_in(tb / "a_driver.svh", "drive_item_additional")
    text = (tb / "a_driver.svh").read_text(encoding="utf-8")
    (tb / "my_driver.svh").write_text(text, encoding="utf-8")
    (tb / "a_driver.svh.bak.0").write_text(text, encoding="utf-8")
    (tb / "notes.svh").write_text(
        "// pragma quickuvm custom x begin\nint x;\n// pragma quickuvm custom x end\n",
        encoding="utf-8",
    )
    other = _bench(tmp_path, "b", project="q", dut="two")
    assert "no longer generated" not in _generate(other)
    assert "no longer generated" not in _status(other)
    # …while the same project's bench is heard about, and only the file itself
    said = _generate(_bench(tmp_path, "b", project="p", dut="one"))
    assert re.findall(r"(\S+) is no longer generated", said) == ["a_driver.svh"]


def test_a_block_s_file_is_its_subsystem_s(tmp_path):
    for name in ("m", "n"):
        cfg = _bench(tmp_path, name, project=name, dut=f"{name}_dut")
        cfg.rename(tmp_path / f"{name}.yaml")
    top = tmp_path / "s.yaml"
    top.write_text(
        "project: {name: s}\ndut: {name: s, combinational: true, reset: ''}\n"
        "layout: packaged\n"
        "subenvs: [{name: u0, config: m.yaml}, {name: u1, config: n.yaml}]\n",
        encoding="utf-8",
    )
    _generate(top)
    _write_in(tmp_path / "tb" / "m_driver.svh", "drive_item_additional")
    renamed = _bench(tmp_path, "mm", project="m", dut="m_dut")
    (tmp_path / "m.yaml").unlink()
    renamed.rename(tmp_path / "m.yaml")
    assert "m_driver.svh is no longer generated" in _generate(top)


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------


def _changed_as_architect_reads_it(output: str) -> set[str]:
    """QuickUVM Architect's `changedFiles`: a file name indented by two spaces, then
    its `- note` lines. Its M badges are what this returns."""
    out: set[str] = set()
    file = None
    for line in output.splitlines():
        note = re.match(r"^\s+- (.*)$", line)
        if not note:
            m = re.match(r"^ {2}(\S.*)$", line)
            file = m.group(1).strip() if m else None
        elif file and re.search(
            "regen will overwrite|regen will refresh|content has changed since|"
            "will be LOST",
            note.group(1),
        ):
            out.add(file)
    return out


def test_status_where_nothing_is_generated(tmp_path):
    cfg = _bench(tmp_path, "a")
    status = _status(cfg, "nowhere")
    assert "Nothing is generated in " in status and "nowhere" in status
    assert "Clean" not in status
    assert _changed_as_architect_reads_it(status) == set()


def test_status_names_the_files_that_are_not_there(tmp_path):
    cfg = _bench(tmp_path, "a")
    _generate(cfg, "--only", "a_if.sv")
    status = _status(cfg)
    assert "Clean" not in status and "  a_if.sv\n" not in status
    assert "  tb_top.sv\n      - not generated yet" in status
    assert _changed_as_architect_reads_it(status) == set()  # the U badge, not the M


def test_status_after_a_change_of_the_configuration(tmp_path):
    cfg = _bench(tmp_path, "a")
    _generate(cfg)
    assert _changed_as_architect_reads_it(_status(cfg)) == set()
    _write_in(tmp_path / "tb" / "a_driver.svh", "drive_item_additional")
    assert _changed_as_architect_reads_it(_status(cfg)) == set()
    status = _status(_bench(tmp_path, "a", "b"))
    changed = _changed_as_architect_reads_it(status)
    assert "tb_top.sv" in changed and "d_env.svh" in changed
    assert "a_driver.svh" not in changed and "b_driver.svh" not in changed
    # nobody edited those files: the sentence names the likelier cause first
    assert "out-of-band" not in status
    assert "the configuration has changed, or the file was edited outside" in status
    assert "  b_driver.svh\n      - not generated yet" in status


def test_status_names_a_makefile_with_the_line_ends_of_windows(tmp_path):
    """`generate` writes it again with LF; `status` said "Clean"."""
    cfg = _bench(tmp_path, "a", more="regress: {}\nsim: {tools: [xcelium]}\n")
    _generate(cfg)
    assert "Clean" in _status(cfg)
    for name in ("Makefile", "sim_xcelium.sh", "tb_top.sv"):
        path = tmp_path / "tb" / name
        lf = path.read_bytes().replace(b"\r\n", b"\n")
        path.write_bytes(lf.replace(b"\n", b"\r\n"))
    status = _status(cfg)
    assert "Clean" not in status and "has CRLF line ends" in status
    # a source may have either: a regeneration leaves it alone
    assert _changed_as_architect_reads_it(status) == {"Makefile", "sim_xcelium.sh"}
    assert "2 updated" in _generate(cfg)
    assert "Clean" in _status(cfg)
