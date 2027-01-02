"""
QuickUVM CLI — entry point: quick-uvm
"""

from __future__ import annotations

import codecs
import datetime
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

import click
import yaml
from pydantic import ValidationError

from . import __version__
from .config_errors import explain
from .config_file import ConfigFileError, read_config_file, with_tests
from .generator import (
    SECTIONS_RECORD,
    GenerationError,
    Generator,
    next_backup_path,
)
from .merger import MergeError
from .models import ProjectConfig

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


# What the messages are written with and a stream of another encoding may not have.
_PLAIN = {"→": "->", "—": "-", "–": "-", "…": "...", "“": '"', "”": '"', "’": "'"}


def _plain(exc: UnicodeError) -> tuple[str, int]:
    """The codec error handler of our output: a character the stream cannot take is
    written as its ASCII likeness, else as `?`."""
    if not isinstance(exc, UnicodeEncodeError):
        raise exc
    lost = exc.object[exc.start : exc.end]
    return "".join(_PLAIN.get(c, "?") for c in lost), exc.end


codecs.register_error("quickuvm_plain", _plain)


def _make_streams_safe() -> None:
    """A redirected or piped stream has the locale's encoding, on Windows a code page
    without `→`: the first line of `generate > log.txt` ended the run with a
    UnicodeEncodeError, and nothing was generated."""
    for stream in (sys.stdout, sys.stderr):
        encoding = (getattr(stream, "encoding", None) or "").lower().replace("-", "")
        if hasattr(stream, "reconfigure") and not encoding.startswith("utf"):
            stream.reconfigure(errors="quickuvm_plain")


class _Cli(click.Group):
    """The command group; `--help` prints before any command's own code runs, so the
    streams are looked after here."""

    def main(self, *args: Any, **kwargs: Any) -> Any:
        _make_streams_safe()
        return super().main(*args, **kwargs)


def _status_icon(status: str) -> str:
    return {
        "created": "[+]",
        "updated": "[~]",
        "unchanged": "[ ]",
        "dry-run": "[?]",
        "kept": "[=]",
    }.get(status, status)


def _echo_ignored_num_items(cfg: ProjectConfig) -> None:
    """#132 — on a composition a test's `num_items` is not what it sends."""
    for name in cfg.ignored_num_items:
        click.echo(
            f"  [!]  test '{name}': num_items is not what it sends on a "
            f"composition — {cfg.num_items_note}",
            err=True,
        )


def _echo_idle_register_accesses(cfg: ProjectConfig) -> None:
    """`register_model.coverage` counts what the bus agent's monitor publishes."""
    if cfg.reg_coverage_counts_idle and cfg.reg_bus_agent is not None:
        click.echo(
            f"\n  [!]  register_model.coverage counts idle bus cycles: agent "
            f"'{cfg.reg_bus_agent.name}' has no `emit_when:`, so its monitor publishes "
            f"an item on every clock and each is an access to the register whose "
            f"address is on the bus. Give the agent `emit_when: <its valid>`, or an "
            f"idle item an address that is no register's in the adapter's bus2reg.",
            err=True,
        )


def _relative(path: Path, start: Path) -> str:
    """`path` as it is written in a filelist of the folder `start`."""
    try:
        return Path(os.path.relpath(path.resolve(), start.resolve())).as_posix()
    except ValueError:  # another drive
        return path.resolve().as_posix()


def _echo_missing_filelist(
    gen: Generator, out_dir: Path, results: list[tuple[str, str]]
) -> None:
    """The Makefile elaborates from a filelist the user writes: say so while it is not
    there, and what goes in it. Without one `make` stops at "No rule to make target"."""
    cfg = gen.config
    written = [Path(path).resolve() for _, path in results]
    if cfg.regress is None or (out_dir / "Makefile").resolve() not in written:
        return
    filelist = out_dir / cfg.regress.filelist
    if filelist.exists() or filelist.resolve() in written:
        return
    if cfg.is_selftest:
        rtl = ""
    elif cfg.subenvs:
        rtl = ", with the RTL of the blocks before the last"
    else:
        rtl = f", with your RTL in place of the stub {cfg.dut.name}.sv"
    unit = cfg.subsystem_timescale_unit
    # what a list of the .sv files alone would leave out
    start = filelist.parent
    vips = {a.ref_filelist: None for a, _ in gen.vip_agents() if a.ref_filelist}
    lists = ", ".join(f"-F {_relative(Path(f), start)}" for f in vips)
    if lists:
        lists += " (what the bench takes from a VIP), "
    models = [s.output for s in gen.files_to_generate() if s.output.endswith(".c")]
    also = f"; and {', '.join(models)}, the C model" if models else ""
    click.echo(
        f"\n  [!]  the Makefile elaborates from {cfg.regress.filelist} "
        f"(`regress.filelist`), which does not exist: `make` stops until you write it. "
        f"It holds the switches -uvm, -access +rwc, -timescale 1{unit}/1{unit} and "
        f"-top {cfg.top_name}, then {lists}+incdir+{_relative(out_dir, start)} and "
        f"the .sv files of that folder in the order its run.f compiles them"
        f"{rtl}{also}. Paths start at the filelist's own folder.",
        err=True,
    )


def _echo_section_notes(gen: Generator) -> None:
    """Say what the merge did with generated section bodies (see merger.merge)."""
    notes = gen.section_notes
    if notes:
        click.echo("")
    for kind, path, name in notes:
        where = f'{Path(path).name}: section "{name}"'
        if kind == "refreshed":
            click.echo(f"  [=]  {where} follows the configuration (never edited)")
        elif kind == "dropped":
            click.echo(f"  [=]  {where} is gone with its generated body (never edited)")
        else:
            click.echo(
                f"  [!]  {where} is kept as you edited it, but what QuickUVM "
                "generates there has changed — review it, or empty the section "
                "and generate again to take the new content",
                err=True,
            )
    if gen.untracked_sections:
        kept = ", ".join(f"{Path(p).name}:{n}" for p, n in gen.untracked_sections)
        click.echo(
            f"\n  [!]  kept as found: {kept}. This output folder has no record "
            f"of what QuickUVM generated in its sections ({SECTIONS_RECORD}), so "
            "a body generated for an older configuration cannot be told from "
            "one you edited — compare these with a fresh generation if the "
            "configuration has changed. The record is kept from now on.",
            err=True,
        )


def _echo_leftovers(gen: Generator) -> None:
    """Name the files this configuration does not write that hold code which may be
    the user's. The folder does not say whose they are: another bench of the project
    may be generated here too, so nothing is to be deleted without that being known."""
    if gen.leftovers:
        click.echo("", err=True)
    for name, sections, known in gen.leftovers:
        code = ", ".join(sections)
        click.echo(
            f"  [!]  {name} is not generated by this configuration, and "
            + (
                f"holds code that QuickUVM did not write ({code})."
                if known
                else f"holds code ({code}). The record of this folder does not say "
                f"whether you wrote it or QuickUVM did."
            ),
            err=True,
        )
    if gen.leftovers:
        click.echo(
            "       Such a file may belong to another bench of the same project that "
            "is generated in this folder: leave it then. If it belonged to something "
            "you renamed or removed in this configuration, move the code you need to "
            "the new file, and then the old one can be deleted.",
            err=True,
        )


def _why_invalid(exc: Exception, path: str | Path) -> str:
    """Why the configuration in `path` is refused, in the words of the file."""
    if isinstance(exc, ValidationError):
        try:
            return explain(exc, read_config_file(path), ProjectConfig)
        except (OSError, ConfigFileError):
            pass  # the file changed meanwhile: what pydantic says is still true
    return str(exc)


def _load_config(config: str) -> ProjectConfig:
    try:
        cfg = ProjectConfig.from_yaml(config)
    except FileNotFoundError:
        raise click.ClickException(f"Config file not found: {config}")
    except Exception as exc:
        # The first line names the first thing wrong: a tool that shows one line of
        # this output (QuickUVM Architect does) shows that one.
        raise click.ClickException(f"Invalid config: {_why_invalid(exc, config)}")
    for note in cfg.load_notes:
        click.echo(f"  [!]  {note}", err=True)
    return cfg


# ---------------------------------------------------------------------------
# CLI root
# ---------------------------------------------------------------------------


@click.group(cls=_Cli, context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(__version__, "-V", "--version")
def main() -> None:
    """QuickUVM — UVM testbench generator (Paradigm Works style).\n
    User-written code inside '// pragma quickuvm custom … begin/end' blocks
    is preserved across regenerations.
    """


# ---------------------------------------------------------------------------
# generate
# ---------------------------------------------------------------------------


@main.command()
@click.option(
    "-c",
    "--config",
    required=True,
    metavar="YAML",
    help="Path to the project config file.",
)
@click.option(
    "-o",
    "--output",
    default=None,
    metavar="DIR",
    help="Output directory (default: ./tb).",
)
@click.option(
    "--dry-run", is_flag=True, help="Show what would be written without writing."
)
@click.option(
    "--only",
    multiple=True,
    metavar="FILENAME",
    help="Generate only the specified output filename(s). Repeatable — pass "
    "--only once per file to regenerate one element (see the `manifest` command).",
)
@click.option(
    "--allow-drop",
    is_flag=True,
    help="Proceed even if user code would be lost (orphaned pragma "
    "sections). Default: fail closed.",
)
@click.option(
    "--no-backup",
    is_flag=True,
    help="Do not write <file>.bak copies before overwriting.",
)
def generate(
    config: str,
    output: str | None,
    dry_run: bool,
    only: tuple[str, ...],
    allow_drop: bool,
    no_backup: bool,
) -> None:
    """Generate (or regenerate) the testbench files."""
    cfg = _load_config(config)
    out_dir = Path(output) if output else Path("tb")
    gen = Generator(cfg)

    click.echo(f"QuickUVM  {__version__}  →  {out_dir.resolve()}")
    if dry_run:
        click.echo("  (dry-run mode — no files written)\n")

    # Warn on any --only value that matches no generated file (a renamed element +
    # a stale name would otherwise regenerate NOTHING silently).
    if only:
        gen._output_dir = out_dir
        produced = {spec.output for spec in gen.files_to_generate()}
        for name in only:
            if name not in produced:
                click.echo(
                    f"  [!]  --only '{name}' matches no generated file", err=True
                )

    try:
        results = gen.generate_all(
            out_dir,
            dry_run=dry_run,
            only=only,
            allow_drop=allow_drop,
            backup=not no_backup,
        )
    except MergeError as exc:
        raise click.ClickException(
            f"{exc}\n\nRefusing to overwrite to avoid losing hand-written code. "
            "Fix the markers, or re-run with --allow-drop to proceed. "
            "Nothing was written."
        )
    except GenerationError as exc:
        # about what is already in the output folder: nothing was written
        raise click.ClickException(str(exc))

    for status, path in results:
        click.echo(f"  {_status_icon(status)}  {path}")

    _echo_section_notes(gen)
    _echo_leftovers(gen)

    _echo_ignored_num_items(cfg)

    _echo_idle_register_accesses(cfg)

    _echo_missing_filelist(gen, out_dir, results)

    kept = [Path(p).name for s, p in results if s == "kept"]
    for name in kept:
        click.echo(
            f"\n  [=]  {name} has none of QuickUVM's markers: it is taken for "
            "your design and left as it is. Delete it to get the stub back."
        )

    if not dry_run:
        created = sum(1 for s, _ in results if s == "created")
        updated = sum(1 for s, _ in results if s == "updated")
        unchanged = sum(1 for s, _ in results if s == "unchanged")
        # said only when there is one: the line is unchanged otherwise
        also = f", {len(kept)} kept" if kept else ""
        click.echo(
            f"\n  {created} created, {updated} updated, {unchanged} unchanged{also}."
        )


# ---------------------------------------------------------------------------
# init
# ---------------------------------------------------------------------------


@main.command("init")
@click.option(
    "-n",
    "--name",
    required=True,
    metavar="NAME",
    help=(
        "Project name: `project.name` (the generated files' headers) and the "
        "starter agent's names (`<name>_agt`, `<name>_if`). The bench's own "
        "file and class names (`<dut>_env`, `<dut>_base_test`) come from the "
        "DUT name (--dut)."
    ),
)
@click.option(
    "-o",
    "--output",
    default=None,
    metavar="FILE",
    help="Write config to FILE (default: <name>.yaml).",
)
@click.option(
    "--dut",
    "dut_name",
    default=None,
    metavar="MODULE",
    help="DUT module name (default: same as project name).",
)
def init_cmd(name: str, output: str | None, dut_name: str | None) -> None:
    """Scaffold a starter YAML configuration file.

    The starter generates as written (`quick-uvm generate` on it exits 0 —
    tests/test_cli_init.py): one clocked DUT whose active-low reset the
    testbench top drives, one agent on its data ports, one test.
    """
    dut_name = dut_name or name
    dest = Path(output) if output else Path(f"{name}.yaml")

    starter = {
        "project": {
            "name": name,
            "author": "",
            "year": datetime.date.today().year,
        },
        "dut": {
            "name": dut_name,
            "clock": "clk",
            "reset": "rst_n",
        },
        "clock": {
            "period": 10,
            "unit": "ns",
            "drive_offset_pct": 20,
        },
        # the reset's polarity and driver live here, not on `dut` (1.0.0).
        # No agent declares `rst_n`, so the testbench top drives it.
        "reset": {
            "active_low": True,
        },
        "agents": [
            {
                "name": f"{name}_agt",
                "interface": f"{name}_if",
                "sequence_item": f"{name}_seq_item",
                "ports": {
                    "inputs": [
                        {"name": "din", "width": 16},
                    ],
                    "outputs": [
                        {"name": "dout", "width": 16},
                    ],
                },
            }
        ],
        "tests": [
            {"name": "test1", "num_items": 100},
        ],
    }

    text = yaml.dump(
        starter, default_flow_style=False, sort_keys=False, allow_unicode=True
    )

    # The starter must generate as written: a name that cannot be a SystemVerilog
    # name (`--name my-proj` gives the agent `my-proj_agt`), or one a generated
    # file already has (`--name clkgen`), is refused here, not by the `generate`
    # the next line of output recommends. Loaded the way `generate` loads it —
    # from a file, so the rules about the generated bench are asked too.
    reason = None
    with tempfile.TemporaryDirectory() as tmp:
        probe = Path(tmp) / "starter.yaml"
        probe.write_text(text, encoding="utf-8")
        try:
            ProjectConfig.from_yaml(probe)
        except ValidationError as exc:
            reason = exc.errors()[0]["msg"].removeprefix("Value error, ")
        except ValueError as exc:
            reason = str(exc)
    if reason is not None:
        raise click.ClickException(
            f"cannot write a starter from --name {name!r}"
            + (f" and --dut {dut_name!r}" if dut_name != name else "")
            + f": {reason} Nothing was written."
        )

    if dest.exists():
        click.confirm(f"{dest} already exists. Overwrite?", abort=True)

    dest.write_text(text, encoding="utf-8")
    click.echo(f"Created {dest}")
    click.echo(f"  Edit it, then run:  quick-uvm generate --config {dest}")


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------


@main.command("list")
@click.option(
    "-c",
    "--config",
    required=True,
    metavar="YAML",
    help="Path to the project config file.",
)
@click.option(
    "-o",
    "--output",
    default=None,
    metavar="DIR",
    help="Output directory used to check existence (default: ./tb).",
)
def list_cmd(config: str, output: str | None) -> None:
    """List files that would be generated without writing anything."""
    cfg = _load_config(config)
    out_dir = Path(output) if output else Path("tb")
    gen = Generator(cfg)
    gen._output_dir = out_dir  # F2': relative -F path for referenced VIP filelists
    specs = gen.files_to_generate()

    click.echo(f"{'Template':<40}  {'Output file':<35}  Exists")
    click.echo("-" * 80)
    for spec in specs:
        dest = out_dir / spec.output
        exists = "yes" if dest.exists() else "no "
        click.echo(f"  {spec.template:<38}  {spec.output:<35}  {exists}")


# ---------------------------------------------------------------------------
# manifest
# ---------------------------------------------------------------------------


@main.command("manifest")
@click.option(
    "-c",
    "--config",
    required=True,
    metavar="YAML",
    help="Path to the project config file.",
)
@click.option(
    "-o",
    "--output",
    default=None,
    metavar="DIR",
    help="Output directory used for the per-file `exists` flags (default: ./tb).",
)
def manifest_cmd(config: str, output: str | None) -> None:
    """Emit a JSON map of config ELEMENT → generated files.

    Groups the would-be-generated files by owning element (`agent:<name>`,
    `scoreboard:<name>`, `test:<name>`, `vseq:<name>`, `register_model`, `probes`,
    `vip`) plus an `aggregate` group (the whole-config files — packages, filelists,
    top, env, clkgen, DUT stub — that must be co-regenerated on any structural
    add/remove/rename). Powers per-item incremental regen (`generate --only …`) and
    QuickUVM Architect's "not generated" decorations.
    """
    cfg = _load_config(config)
    gen = Generator(cfg)
    out_dir = Path(output) if output else None
    click.echo(json.dumps(gen.manifest(output_dir=out_dir), indent=2))


# ---------------------------------------------------------------------------
# resolve
# ---------------------------------------------------------------------------


@main.command("resolve")
@click.option(
    "-c",
    "--config",
    required=True,
    metavar="YAML",
    help="Path to the project config file.",
)
@click.option(
    "-o",
    "--output",
    default=None,
    metavar="FILE",
    help="Write the JSON here instead of stdout.",
)
def resolve_cmd(config: str, output: str | None) -> None:
    """Emit the EFFECTIVE topology — defaults applied, with provenance.

    The config understates the artifact: an implicit scoreboard and coverage collector
    on the primary agent, the auto virtual sequence, the default `test1` and each
    agent's `<agent>_seq` can all appear in a bench without appearing in the YAML. This
    reports what the config actually MEANS, each entry marked `declared` (you wrote it)
    or `inferred` (QuickUVM supplies it), plus the runtime `guards` it arms.

    The answer follows the bench's shape. An agent with `replicas` / `instances` has
    no implicit pair: its per-instance scoreboards are listed under `instances`. A
    composition (`subenvs`) has no implicit pair either; it always has its top
    virtual sequence (reported with its `mode`), next to the ones it declares; each
    of its tests says what it `starts`; and its guards name the active boundary
    agents no scoreboard names. Only the top level of a composition is described --
    resolve a block's own config for the block. `kind: vip` has no tests, virtual
    sequences or guards.

    An entry that is in the YAML, accepted, and rendered as no component is marked
    `wired: false`: a scoreboard declared next to `replicas`, a coverage entry on a
    VIP.

    A bench with declared fields (`knobs:`; its own, or those of a block's agents
    and environment) has the key `configuration` too; without one the key is absent:

    \b
      settable    false for `kind: vip`: its consumers give the values
      containers  the agents and environments that have fields, and `test`:
        name, kind   the address without the field; env, agent or test
        declared_in  here, block (`file`: its configuration) or vip
        objects      `class`, and the `path` that a test reads, one for each copy
        fields       address, name, `width`, `type` or `enum`, default, description
      tests       for each test of a run, the values its `knobs:` gives, by address;
                  any other field has its default

    Every value is a text ("18446744073709551615", "slow"), because a reader of JSON
    may not hold 64 bits. It is the value configured here: the test's own code and the
    command line can still change it.

    Distinct from `manifest`, which maps files to owning elements: that answers "which
    files", this answers "what topology". Notably `manifest` is byte-identical with and
    without an `analysis:` block, while the wiring it produces is not.

    Read-only. Useful for reviewing a config, diffing what an edit really changed (a
    mode switch can add or remove components you never named), and for tools that must
    show the resolved bench without reimplementing these rules.
    """
    cfg = _load_config(config)
    text = json.dumps(cfg.resolved(), indent=2)
    if output:
        Path(output).write_text(text + "\n", encoding="utf-8")
        click.echo(f"resolved config written to {output}")
    else:
        click.echo(text)


# ---------------------------------------------------------------------------
# describe
# ---------------------------------------------------------------------------


@main.command("describe")
@click.option(
    "-c",
    "--config",
    required=True,
    metavar="YAML",
    help="Path to the project config file.",
)
@click.option(
    "-o",
    "--output",
    default=None,
    metavar="DIR",
    help="Directory of the generated bench (default: ./tb).",
)
def describe_cmd(config: str, output: str | None) -> None:
    """Emit `manifest`, `resolve` and `status` in one JSON answer.

    For a tool that needs all three after every change of the configuration
    (QuickUVM Architect does): one start of QuickUVM instead of three, and one
    reading of the configuration, so that the three parts are about the same text.

    `manifest` and `resolved` are what the commands of those names print. `status` has
    what `quick-uvm status` says, as data:

    \b
      generated   false when none of this configuration's files is in DIR;
                  `files` is empty then
      files       one entry for each file `status` would name:
        file      its name in DIR
        state     missing    a generation creates it
                  differs    `found` says in what
                  design     your design in the place of the DUT stub: kept
                  leftover   not generated by this configuration, holds code
                             in `sections` (`yours`: false when it may be
                             QuickUVM's)
                  unreadable `error` says why
        refused   why `generate` refuses the file, and writes nothing: a field of
                  `knobs:` is typed by hand in the class too (`differs` only)
        found     user_modified, orphaned, refreshable, stale, emptied: names of
                  sections; marker_errors: messages; structure_changed,
                  wrong_line_ends: true or false

    Read-only. A file that cannot be read is one entry of the answer, where `status`
    stops at it.
    """
    cfg = _load_config(config)
    gen = Generator(cfg)
    out_dir = Path(output) if output else Path("tb")
    manifest = gen.manifest(output_dir=out_dir)
    generated = gen.anything_generated(out_dir)
    entries = gen.status(out_dir) if generated else ()
    status = {"generated": generated, "files": [entry.as_data() for entry in entries]}
    answer = {
        "version": __version__,
        "manifest": manifest,
        "resolved": cfg.resolved(),
        "status": status,
    }
    click.echo(json.dumps(answer, indent=2))


# ---------------------------------------------------------------------------
# add-test
# ---------------------------------------------------------------------------


@main.command("add-test")
@click.option(
    "-c",
    "--config",
    required=True,
    metavar="YAML",
    help="Path to the project config file.",
)
@click.option(
    "-n", "--name", required=True, metavar="NAME", help="Name of the new test class."
)
@click.option(
    "--num-items",
    default=100,
    show_default=True,
    help="Number of sequence items the test will run.",
)
@click.option(
    "-o",
    "--output",
    default=None,
    metavar="DIR",
    help="Output directory (default: ./tb).",
)
def add_test(config: str, name: str, num_items: int, output: str | None) -> None:
    """Add a new test to the project config and regenerate the files that list it.

    The test is written at the end of `tests:`; the rest of the file, its comments and
    its layout, stays as it is. A configuration without `tests:` has one all the same,
    `test1`: it is written out before the new one, so that it is still generated.
    """
    cfg_path = Path(config)
    cfg = _load_config(config)

    if any(t.name == name for t in cfg.tests):
        raise click.ClickException(f"Test '{name}' already exists in config.")

    before = cfg_path.read_bytes()
    before_cfg = cfg
    source = read_config_file(cfg_path)
    # A configuration that lists no tests has the default ones: listing the new one
    # alone would take them out of the bench.
    unwritten = [] if "tests" in source.data else cfg.tests
    entries = [{"name": t.name, "num_items": t.num_items} for t in unwritten]
    entries.append({"name": name, "num_items": num_items})
    content, kept_comments = with_tests(source, entries)
    cfg_path.write_bytes(content)

    # Reload and regenerate only the affected files. A name the configuration
    # cannot take (another generated file's — the test would be written over it)
    # is refused here: the file is put back as it was, not left unloadable.
    try:
        cfg = ProjectConfig.from_yaml(cfg_path)
    except Exception as exc:
        reason = _why_invalid(exc, cfg_path)
        cfg_path.write_bytes(before)
        raise click.ClickException(
            f"Test '{name}' was not added ({cfg_path} is unchanged): {reason}"
        )
    out_dir = Path(output) if output else Path("tb")
    gen = Generator(cfg)

    # The test's file and the package that includes it — `<dut>_tb_pkg.sv` in the
    # flat layout, `<dut>_test_pkg.sv` where the tests have a package of their own
    # (it was the flat name only: elsewhere the test was written and compiled by
    # nothing). ONE generation for both, so a refusal about either writes neither
    # — and the YAML goes back with them.
    gen._output_dir = out_dir
    produced = {spec.output for spec in gen.files_to_generate()}
    dut = cfg.dut.name
    # …and the Makefile of a bench with `regress:`, which lists the tests it runs
    lists = {f"{dut}_tb_pkg.sv", f"{dut}_test_pkg.sv", "Makefile"}
    only = {f"{name}.svh"} | (lists & produced)
    # #132 — the new test's count opens the gate: every default sequence starts
    # reading the config DB and every other test starts setting it, in the same
    # generation (the test alone would set a count nothing reads)
    if cfg.per_test_items and not before_cfg.per_test_items:
        only |= {f"{a.default_seq_name}.svh" for a in cfg.agents} & produced
        only |= {f"{t.name}.svh" for t in cfg.tests} & produced
    try:
        results = gen.generate_all(out_dir, only=only)
    except (MergeError, GenerationError) as exc:
        cfg_path.write_bytes(before)
        raise click.ClickException(
            f"{exc}\n\nTest '{name}' was not added: nothing was written, and "
            f"{cfg_path} is unchanged."
        )
    click.echo(f"Added test '{name}' to {cfg_path}")
    for t in unwritten:
        click.echo(
            f"  [=]  '{t.name}', the test of a configuration without `tests:`, is "
            "written there too: it stays in the bench"
        )
    if not kept_comments:
        backup = next_backup_path(cfg_path)
        backup.write_bytes(before)
        click.echo(
            f"  [!]  {cfg_path.name} is written in a way that leaves no plain place "
            "for a new entry: it was written out anew, without its comments and its "
            f"layout. The file as it was is in {backup.name}.",
            err=True,
        )

    for status, path in results:
        click.echo(f"  {_status_icon(status)}  {path}")
    _echo_ignored_num_items(cfg)


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------


@main.command("status")
@click.option(
    "-c",
    "--config",
    required=True,
    metavar="YAML",
    help="Path to the project config file.",
)
@click.option(
    "-o",
    "--output",
    default=None,
    metavar="DIR",
    help="Directory to inspect (default: ./tb).",
)
def status(config: str, output: str | None) -> None:
    """Show how on-disk files differ from what a regen would produce.

    Tells the code you wrote, which a regen keeps, from code that would be LOST
    (orphaned) and from malformed markers; names the files a regen would create or
    change, because the configuration has changed or because the file was edited
    outside its sections; and the files this configuration does not generate that hold
    code which may be yours.
    """
    cfg = _load_config(config)
    out_dir = Path(output) if output else Path("tb")
    gen = Generator(cfg)
    gen._output_dir = out_dir  # F2': relative -F path for referenced VIP filelists

    any_findings = False
    if not gen.anything_generated(out_dir):
        click.echo(
            f"  Nothing is generated in {out_dir.resolve()} yet: none of the "
            f"{len(gen.files_to_generate())} files of this configuration is there."
        )
        return
    for entry in gen.status(out_dir):
        any_findings = True
        if entry.error:
            raise click.ClickException(entry.error)
        if entry.state == "missing":
            click.echo(f"  {entry.file}")
            click.echo("      - not generated yet (regen will create it)")
            continue
        if entry.state == "design":
            # not a difference from the generator: `generate` leaves it alone
            click.echo(f"  {entry.file}")
            click.echo(
                "      - none of QuickUVM's markers: your design, which "
                "`generate` leaves as it is"
            )
            continue
        if entry.state == "leftover":
            click.echo(f"  {entry.file}")
            whose = "QuickUVM did not write" if entry.yours else "you or QuickUVM wrote"
            click.echo(
                "      - not generated by this configuration, and holds code that "
                f"{whose}: {', '.join(entry.sections)} (left from something renamed or "
                "removed, or a file of another bench in this folder)"
            )
            continue
        st = entry.found
        assert st is not None  # "differs"
        notes: list[str] = []
        if st.marker_errors:
            notes.append(
                f"MALFORMED MARKERS ({len(st.marker_errors)}) — run will fail closed"
            )
        if entry.refused:
            notes.append(
                f"`generate` REFUSES this, and writes nothing: {entry.refused}"
            )
        if st.orphaned:
            notes.append(f"ORPHANED (will be LOST): {', '.join(st.orphaned)}")
        if st.user_modified:
            notes.append(f"user-modified: {', '.join(st.user_modified)}")
        if st.stale:
            notes.append(
                "user-modified, and the generated content has changed since "
                f"(review): {', '.join(st.stale)}"
            )
        if st.refreshable:
            notes.append(
                "generated content, never edited (regen will refresh): "
                f"{', '.join(st.refreshable)}"
            )
        if st.emptied:
            notes.append(
                "empty (regen will refresh it with the generated content; a comment "
                f"in it keeps it without): {', '.join(st.emptied)}"
            )
        if st.structure_changed:
            notes.append(
                "differs from what this configuration generates: the configuration "
                "has changed, or the file was edited outside its sections (regen "
                "will overwrite)"
            )
        if st.wrong_line_ends:
            notes.append(
                "has CRLF line ends, which a shell and make do not take (regen will "
                "overwrite it with LF, and keep your sections)"
            )
        click.echo(f"  {entry.file}")
        for n in notes:
            click.echo(f"      - {n}")

    if not any_findings:
        click.echo(
            "  Clean: every file matches the generator (no user edits, no drift)."
        )
