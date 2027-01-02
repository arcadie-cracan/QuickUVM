"""
Generator — orchestrates Jinja2 rendering and output file management.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import textwrap
from collections.abc import Collection, Iterable, Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml
from jinja2 import Environment, PackageLoader, StrictUndefined

from . import __version__
from .config_file import ConfigFileError, read_config_file
from .merger import (
    FileStatus,
    MergeError,
    analyze,
    extract_user_sections,
    fingerprint,
    has_marker_lines,
    has_wrong_line_ends,
    lf_only,
    merge,
    section_fingerprints,
)
from .models import (
    AgentConfig,
    ClockConfig,
    InstanceView,
    PortConfig,
    ProjectConfig,
    ScoreboardSpec,
    TestConfig,
)
from .svcheck import declared_members
from .template_cache import template_cache

# ---------------------------------------------------------------------------
# Jinja2 environment
# ---------------------------------------------------------------------------


# How the templates are read. A change here changes the compiled code, so it is part
# of where that is kept (`template_cache`).
_JINJA_SYNTAX: dict[str, Any] = {
    "keep_trailing_newline": True,
    "trim_blocks": True,
    "lstrip_blocks": True,
}


def _make_jinja_env() -> Environment:
    options = hashlib.sha256(repr(sorted(_JINJA_SYNTAX.items())).encode()).hexdigest()
    env = Environment(
        loader=PackageLoader("quick_uvm", "templates"),
        undefined=StrictUndefined,
        bytecode_cache=template_cache(options[:8]),
        **_JINJA_SYNTAX,
    )
    env.filters["constraint_statement"] = constraint_statement
    env.filters["sv_string"] = sv_string
    env.globals["sv_line"] = sv_line
    return env


def sv_line(pad: str, head: str, tail: str, end: str = "") -> str:
    """`head`, `tail` and `end`, indented by `pad`: on two lines where one is too long,
    with `end` on a third where two are."""
    last = f" {end}" if end else ""
    one = f"{pad}{head} {tail}{last}"
    if len(one) <= 100:
        return one
    two = f"{pad}    {tail}{last}"
    if end and len(two) > 100:
        two = f"{pad}    {tail}\n{pad}        {end}"
    return f"{pad}{head}\n{two}"


def sv_string(text: str, pad: str) -> str:
    """`text` as a SystemVerilog string: in pieces, one on a line, where it is long."""
    pieces = textwrap.wrap(text, 76, drop_whitespace=False) or [""]
    if len(pieces) == 1:
        return f'"{text}"'
    between = f'",\n{pad} "'
    return f'{{"{between.join(pieces)}"}}'


# What stands before the `{` of a constraint SET: `if (…)`, `foreach (…)`, an
# implication's `->` (not the equivalence `<->`, an ordinary operator) or `else`.
_BEFORE_A_CONSTRAINT_SET = re.compile(r"(?:\)|(?<!<)->|\belse)$")


def constraint_statement(text: str) -> str:
    """One entry of `constraints:` / a port's `constraint:` as a STATEMENT of a
    constraint block: the entry, with the `;` it needs — and only then (#131).

    The template wrote `{{ c }};` whatever the entry was, which is right for the
    plain case (`ax != 0`) and wrong, with exit 0, for every other:

    - an entry that ends with its own `;` became `ax != 0;;` — an empty statement,
      which a constraint block does not have (`*E,ILLPRI`);
    - an entry that ends with a block — `if (…) { … }`, `foreach (…) { … }`,
      `a -> { … }`, `else { … }` — could not be written at all: the block ends the
      statement, and the `;` after its `}` is the same empty statement;
    - after a trailing `//` comment the appended `;` was part of the comment, so
      there the statement had no `;` unless the user wrote one.

    So the entry is read as code — comments, string literals and escaped
    identifiers apart — and asked what its last token is. `;` and a
    constraint-set `}` end the statement themselves. A `}` that closes an
    EXPRESSION (`x inside { … }`, `x dist { … }`, `unique { … }`, a concatenation,
    also after `<->`) does not, and is told apart by the code that stands before
    its `{`: a constraint set follows `)`, `->` or `else`. Anything else gets the
    `;` — after the code, so before a trailing `//` comment.

    A plain entry renders exactly as it always did (`text + ";"`).
    """
    n = len(text)
    i = 0
    end = 0  # index just past the last character of CODE
    last = ""  # that character
    code: list[str] = []  # the code alone: no comments, a literal as `""`
    opens: list[int] = []  # for each `{` still open, the length of `code` before it
    before_set = -1  # …and for the `{` matched by the last code `}`
    after_line_comment = False  # a `//` comment follows the last code
    while i < n:
        c = text[i]
        two = text[i : i + 2]
        if two == "//":
            j = text.find("\n", i)
            i = n if j < 0 else j
            after_line_comment = True
            continue
        if two == "/*":
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            code.append(" ")
            continue
        if c == '"' or c == "\\":
            j = i + 1
            if c == '"':  # a string literal, to its closing quote
                while j < n and text[j] != '"':
                    j += 2 if text[j] == "\\" else 1
                j = min(j + 1, n)
                code.append('""')
            else:  # an escaped identifier, to the next white space
                while j < n and not text[j].isspace():
                    j += 1
                code.append("x")
            i = j
            end, last = i, text[i - 1]
            after_line_comment = False
            continue
        if not c.isspace():
            if c == "{":
                opens.append(len(code))
            elif c == "}":
                before_set = opens.pop() if opens else -1
            end, last = i + 1, c
            after_line_comment = False
        code.append(c)
        i += 1
    if not last or last == ";":
        # nothing to end (an empty or comment-only entry), or ended by the user
        return text.rstrip()
    if last == "}" and before_set >= 0:
        before = "".join(code[:before_set]).rstrip()
        if _BEFORE_A_CONSTRAINT_SET.search(before):
            return text.rstrip()
    if after_line_comment:
        return (text[:end] + ";" + text[end:]).rstrip()
    return text + ";"


def _filelist_path(path: str, sep: str = os.sep) -> str:
    """A path as it must be WRITTEN INTO a simulator filelist: forward slashes.

    `os.path.relpath` returns OS-NATIVE separators, so on Windows the F2' `-F` chain
    came out `-F ..\\..\\f2_iovip\\gen\\io_pkg.f` where the checked-in golden has
    `-F ../../f2_iovip/gen/io_pkg.f`. Two things break: the byte-identity gate fails
    on a Windows regeneration, and the filelist itself is consumed by xrun/qrun/vcs,
    which expect forward slashes on every platform (a backslash is an escape there,
    not a separator).

    `sep` is injectable so the Windows behaviour is testable from a POSIX CI run —
    on POSIX `os.sep` is already "/", so the bug is invisible to a plain call.
    """
    return path if sep == "/" else path.replace(sep, "/")


def _boundary_conns(cfg: ProjectConfig, agent: AgentConfig) -> str:
    """#145 — the port list of a boundary agent's interface instance at a subsystem
    top: the clock alone (positional, as before) when it takes no reset on the shared
    clock; otherwise named, with the reset port driven at the level the interface
    waits for (a VIP's level is its manifest's)."""
    clk, rnet, r = cfg.boundary_nets(agent)
    port = agent.ref_reset if agent.is_reference else (r.name if r else "")
    if not (port and rnet and r):
        return f".clk({clk})" if agent.block else clk
    low = agent.ref_reset_active_low if agent.is_reference else r.active_low
    expr = rnet if low == r.active_low else f"!{rnet}"
    return f".clk({clk}), .{port}({expr})"


def _skew_literal(pct: int, period_ts: int) -> str:
    """The clocking-block drive-skew delay (`pct`% of `period_ts` after posedge) as an
    EXACT literal: an integer when `pct*period_ts` divides 100, else an exact 2-decimal
    fraction. Computed here (not via `%g` in the template) because M1 mixed-unit scaling
    can make the skew large, and `%g` would silently round/scientific-notate it."""
    num = pct * period_ts
    if num % 100 == 0:
        return str(num // 100)
    q, r = divmod(num, 100)
    return f"{q}.{r:02d}".rstrip("0").rstrip(".")


def _manifest_config(agent: AgentConfig) -> dict:
    """An agent's configuration as a VIP's manifest records it: the keys that are not
    at their default, and the `width:` of every port with a `type:`. There no width
    means "the type's", so `{type: int, width: 1}` without its 1 is 32 wires."""
    config = agent.model_dump(mode="json", exclude_defaults=True, exclude_none=True)
    for ports in (config.get("ports") or {}).values():
        for port in ports:
            if "type" in port:
                port.setdefault("width", 1)
    return config


# ---------------------------------------------------------------------------
# FileSpec — describes one file to generate
# ---------------------------------------------------------------------------


@dataclass
class FileSpec:
    template: str  # name inside quick_uvm/templates/
    output: str  # filename to write in output_dir
    context: dict  # extra context variables for this file
    # The config ELEMENT this file belongs to, for the `manifest` command (which
    # powers per-item incremental regen and QuickUVM Architect's "not generated"
    # decoration). Values: `agent:<name>`, `scoreboard:<name>`, `test:<name>`,
    # `vseq:<name>`, `register_model`, `probes`, `vip`, or `aggregate` (the
    # whole-config files — packages, filelists, top, env, clkgen, DUT stub,
    # Makefile — that reference every element and so must be co-regenerated on any
    # structural add/remove/rename). Defaults to `aggregate` (the safe, always-
    # co-regenerated bucket); per-element files are stamped in `files_to_generate`.
    owner: str = "aggregate"


def _own(specs: list[FileSpec], owner: str) -> list[FileSpec]:
    """Stamp `owner` on every spec and return the list (for inline `extend`)."""
    for s in specs:
        s.owner = owner
    return specs


def _owner_text(owner: str) -> str:
    """A generated file's owner (`FileSpec.owner`: `agent:<name>`, `test:<name>`,
    `vseq:<name>`, `scoreboard:<name>`, `register_model`, `probes`, `vip`,
    `aggregate`) as words for an error message."""
    kind, _, name = owner.partition(":")
    words = {
        "agent": "agent",
        "test": "test",
        "vseq": "virtual sequence",
        "scoreboard": "scoreboard",
    }
    if name and kind in words:
        return f"{words[kind]} '{name}'"
    return {
        "aggregate": "the bench's own files",
        "register_model": "the register model",
        "probes": "the probes",
        "vip": "the VIP",
    }.get(owner, owner)


def _spec_text(spec: FileSpec, top: str) -> str:
    """What a generated file IS, as words for a refusal: the user's own name for
    it where it has one (a test, a sequence, an agent's interface), else its
    owner. `top` is the bench's DUT name — a composed block is named when the
    file is another level's."""
    c, t = spec.context, spec.template
    agent = c.get("agent")
    dut = c.get("dut")
    block = f" of block '{dut.name}'" if dut is not None and dut.name != top else ""
    if agent is not None and t.startswith("agent_"):
        if t == "agent_seq_lib.svh.j2":
            return f"sequence '{c['sequence'].name}' of agent '{agent.name}'"
        if t == "agent_if.sv.j2":
            return f"the interface of agent '{agent.name}'"
        if t == "agent_trans.svh.j2":
            return f"the sequence item of agent '{agent.name}'"
        return f"a class of agent '{agent.name}'"
    if t in ("test.svh.j2", "subenv_top_test.svh.j2") and "test" in c:
        return f"test '{c['test'].name}'"
    if t == "env_vseq.svh.j2" and "vseq" in c:
        return f"virtual sequence '{c['vseq'].name}'{block}"
    return _owner_text(spec.owner) + block


def is_users_design(path: Path) -> bool:
    """Is the DUT's file on disk the user's own design, and not the stub (#136)?

    The generated `<dut>.sv` is a stub whose header says "replace with your actual
    DUT". A user who did — copied the real design over it — got the stub back at
    the next generation: the file had no marked section to keep, so it was
    rewritten whole (exit 0, one `[~]` line, the design in a `.bak`), and the bench
    then compiled and simulated a module whose outputs drive themselves.

    The user's design is a file with something in it and no marker line — none
    written right, and none that reads like one (`merger.has_marker_lines`, the
    lines the merge itself judges). A stub with its `dut_logic` section whole or
    damaged (one marker deleted, its name or a word mistyped) is a stub, which
    goes to the merge as it always did: its ports follow the configuration, its
    body is kept, and a damaged marker is refused there, loudly — taking it for a
    design would turn that refusal into a silent exit 0. A comment that merely
    mentions the words makes nothing a stub. An empty file has nothing to keep,
    and is what a write that failed leaves behind: the stub is written again.

    The generated header alone does not make a stub: a design pasted under it is
    still a design. To get the stub back, delete the file."""
    if not path.is_file():
        return False
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return bool(text.strip()) and not has_marker_lines(text)


# The two lines of a generated file's header that say what it is, and whose.
_HEADER_FILE = re.compile(r"\bThis File: +(\S+)[ \t]*$", re.MULTILINE)
_HEADER_PROJECT = re.compile(r"\bProject: +(.*?)[ \t]*$", re.MULTILINE)
_HEADER_SUFFIXES = {".sv", ".svh", ".c"}
# The files whose header says their name without the `<dut>_` it begins with.
_SHORT_HEADERS = {"tb_pkg.sv", "reg_test.svh"}

# The one generated body that names its agent: elsewhere the same section holds the
# same text whatever the agent, and one file's record tells another's.
_DEFAULT_BODY = re.compile(r"\s*`uvm_declare_p_sequencer\([^\n]*\)\s*")

# The sections that QuickUVM fills with code (`reset_generator_<reset>` too). In any
# other section code is the user's, whatever the record knows of the file.
_FILLED_SECTIONS = {
    "body",
    "class_item_additional",
    "clock_generator",
    "convert2string_additional",
    "dut_connections",
    "dut_logic",
    "prediction_logic",
    "reference_model",
    "window_verdict",
}


def _is_filled(section: str) -> bool:
    return section in _FILLED_SECTIONS or section.startswith("reset_generator")


# The filelists that compile nothing by themselves: those of the packages. What a tool
# is given is `run.f`, or a list of the user's, and that one names them.
_PACKAGE_LIST = re.compile(r"(?:\w+_)?pkg\.f")
_PACKAGE_LIST_SECTION = re.compile(
    r"custom (?:(?:agent|env|test)_pkg_extra_files|extra_pkg_files) begin"
)
_TEST_LIST = "_test_pkg.f"  # `<dut>_test_pkg.f`: the first one of a packaged bench


def _header(text: str) -> tuple[str, str] | None:
    """(file name, project) from the header QuickUVM writes on a file, or None."""
    top = "\n".join(text.split("\n", 12)[:12])
    name, project = _HEADER_FILE.search(top), _HEADER_PROJECT.search(top)
    return (name.group(1), project.group(1)) if name and project else None


def _is_name_of(said: str, name: str) -> bool:
    """Whether the name *said* in a header is that of the file: one under another name
    is a copy the user made."""
    return said == name or (said in _SHORT_HEADERS and name.endswith(f"_{said}"))


def _read_filelist_sources(path: Path) -> tuple[list[str], list[str]]:
    """Read a simple `.f` filelist into (files, include_dirs) for a Bender.yml.

    Bender needs actual file PATHS, so a referenced RTL filelist is flattened:
    plain lines are files, `+incdir+<dir>` becomes an include dir, and `//`/`#`
    comments are skipped. Nested `-f`/`-F` and other tool directives are NOT
    expanded (a documented limitation — Bender.yml is the composable-package path,
    not a general filelist parser); the simulator wrappers consume the filelist
    directly and are unaffected.
    """
    files: list[str] = []
    incdirs: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith(("//", "#")):
            continue
        if line.startswith("+incdir+"):
            incdirs.append(line[len("+incdir+") :])
        elif line.startswith(("-", "+")):
            continue  # -f/-F nested filelists + other directives: not expanded
        else:
            files.append(line)
    return files, incdirs


# The record of what was generated inside each marked section, kept next to the
# generated files (see `merger.merge`): {output file: {section: fingerprint}}.
SECTIONS_RECORD = "quickuvm_sections.json"
_SECTIONS_ABOUT = (
    "QuickUVM: fingerprints of the body it generated inside each marked "
    "(pragma) section. Keep this file with the generated files: it is what tells "
    "a body you edited from one that was generated and is safe to refresh."
)


def read_sections_record(output_dir: Path) -> dict[str, dict[str, str]] | None:
    """The record kept in *output_dir*, or None when there is none (an output
    folder of an older QuickUVM) or it cannot be read — then nothing is known,
    and every body that differs from the new default is kept, as before."""
    path = Path(output_dir) / SECTIONS_RECORD
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, dict):
        return None
    return {
        str(name): {str(k): str(v) for k, v in sections.items()}
        for name, sections in files.items()
        if isinstance(sections, dict)
    }


def _write_sections_record(output_dir: Path, files: dict[str, dict[str, str]]) -> None:
    """Write the record (sorted, no timestamp: it must regenerate byte-identical)."""
    # Only bodies that WERE generated: an empty section has nothing to refresh,
    # and most sections are empty hooks — the record stays a short file.
    kept = {}
    for name in sorted(files):
        marked = {k: v for k, v in files[name].items() if v}
        if marked:
            kept[name] = marked
    text = (
        json.dumps(
            {"about": _SECTIONS_ABOUT, "version": 1, "files": kept},
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
    path = Path(output_dir) / SECTIONS_RECORD
    if path.exists() and path.read_text(encoding="utf-8") == text:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def not_utf8(path: Path, exc: UnicodeDecodeError) -> str:
    """What to say of a generated file an editor saved in another encoding."""
    line = exc.object.count(b"\n", 0, exc.start) + 1
    return (
        f"{path} is not a UTF-8 file any more (line {line} has a byte that is no "
        f"UTF-8 character): an editor saved it in another encoding, and the code in "
        f"its sections cannot be read. Save it as UTF-8, then generate again. "
        f"Nothing was written."
    )


def not_read(path: Path, exc: OSError) -> str:
    """The same of one that may not be read, or that another program holds."""
    return f"{path} cannot be read: {exc.strerror or exc}"


def _check_record_is_read(output_dir: Path) -> None:
    """A record that is there and cannot be read stops the generation before it writes:
    without it every generated body would be taken for the user's and kept, and the
    record could not be written again."""
    path = Path(output_dir) / SECTIONS_RECORD
    try:
        if path.exists():
            path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        said = not_read(path, exc) if isinstance(exc, OSError) else f"{path} is no text"
        raise GenerationError(
            f"{said}. It says what QuickUVM wrote in the sections, which tells your "
            f"code from it. Make it readable or restore it; if it is lost, delete it, "
            f"and every section is kept as it is. Nothing was written."
        ) from exc


def next_backup_path(path: Path) -> Path:
    """Return the first free rolling backup path ``<file>.bak.<N>``.

    Existing backups are never overwritten: ``N`` increments until an unused
    name is found, so the full history of pre-regeneration versions is kept.
    """
    n = 0
    while True:
        candidate = path.with_name(f"{path.name}.bak.{n}")
        if not candidate.exists():
            return candidate
        n += 1


# ---------------------------------------------------------------------------
# Generator
# ---------------------------------------------------------------------------


class GenerationError(Exception):
    """A bench that must not be written, for a reason found in the OUTPUT folder
    (what is already there), not in the configuration. Distinct from
    :class:`~quick_uvm.merger.MergeError`, whose advice — fix the markers, or
    `--allow-drop` — does not apply."""


# The `sim:` block's vendor wrappers: tool -> (template, output file).
_SIM_WRAPPERS = {
    "xcelium": ("sim_xcelium.sh.j2", "sim_xcelium.sh"),
    "vcs": ("sim_vcs.sh.j2", "sim_vcs.sh"),
    "questa": ("sim_questa.sh.j2", "sim_questa.sh"),
}

_BENDER_FLAT_ONLY = (
    "sim.bender currently supports only `layout: flat` — the "
    "packaged layout's multi-package source graph is a follow-up."
)


@dataclass
class StatusEntry:
    """What a regeneration would meet in one file of the output folder: what
    `quick-uvm status` prints, and `quick-uvm describe` gives as data."""

    file: str
    state: str  # missing | differs | design | leftover | unreadable
    found: FileStatus | None = None  # differs: in what
    sections: list[str] = field(default_factory=list)  # leftover: with the user's code
    yours: bool = True  # leftover: False where it may be a body QuickUVM wrote
    error: str = ""  # unreadable: why
    refused: str = ""  # differs: why `generate` refuses it, and writes nothing

    def as_data(self) -> dict[str, Any]:
        out: dict[str, Any] = {"file": self.file, "state": self.state}
        if self.found is not None:
            out["found"] = asdict(self.found)
        if self.state == "leftover":
            out |= {"sections": self.sections, "yours": self.yours}
        if self.error:
            out["error"] = self.error
        if self.refused:
            out["refused"] = self.refused
        return out


class Generator:
    def __init__(self, config: ProjectConfig) -> None:
        self.config = config
        self._env = _make_jinja_env()
        # F2' — output dir (set by generate_all) so a referenced VIP's filelist is
        # emitted RELATIVE to it (Cadence -F). None for list/status/dry-run without
        # an -o → the absolute path from the manifest is used as-is.
        self._output_dir: Path | None = None
        # Set for the generator of a composed block (`_of_block`).
        self._composed = False
        # What the last generate_all did with GENERATED section bodies, for the
        # caller to report: (kind, path, section), kind = refreshed | stale |
        # dropped (merger.MergeResult) — and the bodies (path, section) kept in
        # a folder that has no record of what was generated in them.
        self.section_notes: list[tuple[str, str, str]] = []
        self.untracked_sections: list[tuple[str, str]] = []
        # Files a whole generation found that it no longer writes, with the
        # sections of them that hold the user's code (`leftover_files`).
        self.leftovers: list[tuple[str, list[str], bool]] = []

    # ------------------------------------------------------------------
    # Build the ordered list of files to generate
    # ------------------------------------------------------------------

    @staticmethod
    def _sb_set_ctx(base_ctx: dict, cfg: ProjectConfig, sb: ScoreboardSpec) -> dict:
        """Per-scoreboard render context for a multi-scoreboard bench: its own class
        prefix (<dut>_<sbname>) plus its source→monitor types and match strategy."""
        by_name = {a.name: a for a in cfg.agents}
        in_agent = by_name[sb.source]
        out_agent = by_name[sb.monitor] if sb.monitor else in_agent
        return {
            **base_ctx,
            "sb_prefix": f"{cfg.dut.name}_{sb.name}",
            "sb_owner": f"scoreboard:{sb.name}",
            "sb_in_item": in_agent.sequence_item + in_agent.param_args_values,
            "sb_out_item": out_agent.sequence_item + out_agent.param_args_values,
            "sb_in_agent": in_agent,
            "sb_out_agent": out_agent,
            # M1 — the reference model excludes the SOURCE agent's agent-driven reset.
            "sb_in_reset": cfg.agent_driven_reset(in_agent),
            # does the source agent's monitor start only after a reset?
            "sb_in_waits": cfg.agent_reset(in_agent) is not None,
            # do their monitors pair inputs and outputs as an active agent's does?
            "sb_in_pairs": Generator._pairs_at_cb1(cfg, in_agent),
            "sb_out_pairs": Generator._pairs_at_cb1(cfg, out_agent),
            "sb_two_stream": sb.monitor is not None,
            "sb_match": sb.match,
            "sb_match_key": sb.match_key,
            "sb_max_latency": sb.max_latency,
            # Windowed scoreboard (opt-in): the boundary strobe + window length, or None
            # for the plain predictor (byte-identical when unused).
            "sb_window": sb.window,
            # M1 — the window is measured on the MONITOR (response) lane, so scale by
            # that agent's clock period (== the sole clock for a single-domain bench)
            # and emit the literal in that lane's time unit.
            "sb_max_lat_time": (
                sb.max_latency * cfg.agent_clock(out_agent).period
                if sb.max_latency
                else None
            ),
            "sb_clock_unit": cfg.agent_clock(out_agent).unit,
        }

    @staticmethod
    def _inst_sb_ctx(base_ctx: dict, cfg: ProjectConfig, iv: InstanceView) -> dict:
        """Per-instance scoreboard context (C3 multi-instantiation): a concrete,
        single-stream scoreboard set typed on this instance's transaction
        specialization (io_seq_item#(16)), prefixed <dut>_<instance>."""
        item = iv.agent.sequence_item + iv.pav
        return {
            **base_ctx,
            "sb_prefix": f"{cfg.dut.name}_{iv.name}",
            "sb_owner": f"scoreboard:{iv.name}",
            "sb_in_item": item,
            "sb_out_item": item,
            "sb_in_agent": iv.agent,
            "sb_out_agent": iv.agent,
            "sb_in_reset": cfg.agent_driven_reset(iv.agent),
            "sb_in_waits": cfg.agent_reset(iv.agent) is not None,
            "sb_in_pairs": Generator._pairs_at_cb1(cfg, iv.agent),
            "sb_out_pairs": Generator._pairs_at_cb1(cfg, iv.agent),
            "sb_two_stream": False,
            "sb_match": "in_order",
            "sb_match_key": None,
            "sb_max_latency": None,
            "sb_max_lat_time": None,
            "sb_clock_unit": cfg.agent_clock(iv.agent).unit,
            "sb_window": None,  # C3 instances are never windowed
        }

    @staticmethod
    def _stub_source(port: PortConfig, inputs: list[str]) -> str | None:
        return next((n for n in inputs if n == port.name or "in" in n), None)

    def _dut_stub_domains(self) -> list[dict]:
        """The registers of a multi-domain DUT stub, by domain: each agent's outputs on
        the clock and the reset that agent runs on.

        An agent on an OBSERVED clock samples what the DUT itself clocks out, so its
        outputs are registered on the DUT's own first clock, like the observed clock."""
        cfg = self.config
        port_of = {c.name: port for port, c in cfg.dut_clock_ports}
        first = next(c for c in cfg.effective_clocks if not c.observed)

        def clock_of(agent: AgentConfig) -> ClockConfig:
            c = cfg.agent_clock(agent)
            return first if c.observed else c

        domains: dict[tuple[str, str], dict] = {}
        for agent in cfg.agents:
            clock = clock_of(agent)
            reset = cfg.agent_reset(agent)
            name, low = (reset.name, reset.active_low) if reset else ("", True)
            if reset is None and cfg.dut.reset:  # an agent drives it
                name, low = cfg.dut.reset, cfg.dut.reset_active_low
            dom = domains.setdefault(
                (clock.name, name),
                {
                    "clock": port_of.get(clock.name, clock.name),
                    "reset": name,
                    "active_low": low,
                    "registers": [],
                },
            )
            # what the placeholder echoes: an input of the same agent, or of another
            # one on the same clock — never one that crosses clocks
            others = [
                a
                for a in cfg.agents
                if a is not agent and clock_of(a).name == clock.name
            ]
            inputs = [p.name for a in [agent, *others] for p in a.input_ports]
            for port in agent.output_ports:
                dom["registers"].append((port, self._stub_source(port, inputs)))
        return [d for d in domains.values() if d["registers"]]

    def _knob_ctx(self) -> dict:
        """What the environment and the tests need of the declared fields (`knobs:`).
        A composed block has the fields of its environment and its agents, and no more:
        the top bench reads the command line for all, and the block's tests, whose
        fields the others are, do not run."""
        cfg, alone = self.config, not self._composed
        return {
            "env_knobs": cfg.knobs.env,
            "test_knobs": cfg.knobs.test if alone else [],
            "knob_views": cfg.knob_views if alone else [],
            "knob_settings": cfg.knob_settings,
        }

    def _knob_specs(self, ctx: dict) -> list[FileSpec]:
        """The files of the bench that has declared fields, next to `<dut>_env_cfg`."""
        dut = self.config.dut.name
        specs = []
        if ctx["test_knobs"]:
            specs.append(FileSpec("test_cfg.svh.j2", f"{dut}_test_cfg.svh", ctx))
        if ctx["knob_views"]:
            specs.append(FileSpec("plusargs.svh.j2", f"{dut}_plusargs.svh", ctx))
        return specs

    def _flat_base_ctx(self) -> dict:
        """The flat-bench render context. Extracted so the subsystem path can
        reuse it for BOUNDARY agents: their packages are generated exactly like
        a flat packaged bench's, so an agent's files are byte-identical however
        it is hosted."""
        cfg = self.config
        return {
            "project": cfg.project,
            "dut": cfg.dut,
            "clock": cfg.clock,
            # M1 — every clock/reset domain (single-domain → one element that renders
            # byte-identical to the legacy scalar wiring).
            "clocks": cfg.effective_clocks,
            "observed_clocks": cfg.observed_clocks,
            "resets": cfg.effective_resets,
            # M1 — the multi-domain tb_top/clkgen path is taken iff the user explicitly
            # declared a `clock:` LIST or a `resets:` list; a scalar `clock:` + the
            # legacy external/agent reset stays on the byte-identical single-clock path.
            "multi_domain": cfg.multi_domain,
            "dut_clock_ports": cfg.dut_clock_ports,
            # M1 mixed-unit — one -timescale at the finest unit; each clock's period
            # scaled into it. Single-unit → the unit unchanged + periods unchanged.
            "timescale_unit": cfg.timescale_unit,
            "clock_periods_ts": {
                c.name: cfg.clock_period_ts(c) for c in cfg.effective_clocks
            },
            "odd_clock_period": cfg.odd_clock_period,
            # M1 — per-agent resolved clock net + external reset, keyed by agent name,
            # for the multi-domain tb_top wiring.
            "agent_clocks": {a.name: cfg.agent_clock(a).name for a in cfg.agents},
            "agent_resets": {a.name: cfg.agent_reset(a) for a in cfg.agents},
            "agents": cfg.agents,
            "tests": cfg.tests,
            "analysis": cfg.analysis,
            "register_model": cfg.register_model,
            "reg_bus_agent": cfg.reg_bus_agent,
            "virtual_sequences": cfg.effective_virtual_sequences,
            "auto_vseq": cfg.auto_vseq_name,
            "reference_model": cfg.reference_model,
            "layout": cfg.layout,
            "top_name": cfg.top_name,
            # K2 — whitebox probes (empty => no probe wiring emitted, byte-identical).
            "probes": cfg.probes,
            "probe_clock": cfg.probe_clock,
            "probe_reset": cfg.probe_reset,
            "cover_probes": any(p.coverage for p in cfg.probes),
            # Reactive agent — a responder's sequencer is owned by its forever responder
            # sequence, so the test must not start stimulus there. `responder_only`
            # means no TB-initiated stimulus at all (the DUT initiates).
            "responder_only": cfg.responder_only,
            # every agent passive: the tests wait too, and say so
            "passive_only": cfg.passive_only,
            "primary_cfg_field": cfg.primary_cfg_field if cfg.agents else None,
            # #132 — each test's `num_items` through the config DB (False =>
            # byte-identical: every test sends the same count)
            "per_test_items": cfg.per_test_items,
            "primary_agent": cfg.primary_agent if cfg.agents else None,
            # the UNCHECKED_AGENT hole seen from the other side: declaring `analysis:`
            # drops the implicit coverage collector, silently (see uncovered_agents)
            "uncovered_agents": cfg.uncovered_agents,
            "primary_clock_observed": cfg.primary_clock_observed,
            "primary_clock_period_ts": cfg.primary_clock_period_ts,
            "stimulus_primary": cfg.stimulus_primary,
            "any_responder": any(a.is_responder for a in cfg.agents),
            # R1 — regression runner (None => no Makefile emitted, byte-identical).
            # NB `tests: []` is a legal config, so never index regress_jobs blindly —
            # that would crash EVERY bench with no tests, including ones not using R1.
            # A `regress:` block with no runnable test is rejected in validate_regress.
            "regress": cfg.regress,
            # Multi-vendor sim filelists + the coding-assistance core (opt-in).
            "sim": cfg.sim,
            "regress_jobs": cfg.regress_jobs,
            "regress_default_test": (
                cfg.regress_jobs[0]["name"] if cfg.regress_jobs else ""
            ),
            # C3 — multi-instantiation: per-instance views for the env/top/scoreboard.
            # Empty for a bench without `instances` → the legacy per-agent wiring
            # runs unchanged (byte-identical).
            "instances": cfg.instance_views,
            "has_instances": bool(cfg.instance_views),
            # I-9 — `count` replicas share ONE vectored DUT (vs C3 per-instance DUTs).
            "shared_dut": cfg.shared_dut,
            "replicas_agent": cfg.replicas_agent,
            # Checking-scales-with-stimulus guard: agents given stimulus that no
            # scoreboard checks (empty with an `analysis:` block, and with one
            # agent — byte-identical for every committed example).
            "unchecked_agents": cfg.unchecked_stimulus_agents,
            **self._knob_ctx(),
            # compile.f.j2 is shared with the subsystem top, which has no DUT stub
            "is_subsystem": False,
            # the C reference models the run commands compile (the sim wrappers)
            "c_models": (
                [f"{cfg.dut.name}_reference_model.c"]
                if cfg.reference_model.language == "c"
                else []
            ),
        }

    @staticmethod
    def _sim_core_specs(ctx: dict, tools: Iterable[str]) -> list[FileSpec]:
        """The `sim:` block's files that every bench shape gets: the portable core
        `compile.f` and one thin wrapper per requested tool (`sim.tools`). Shared
        by the flat bench and the subsystem top (#143: a subsystem's `sim:` block
        validated and produced none of them)."""
        specs = [FileSpec("compile.f.j2", "compile.f", ctx)]
        for tool in tools:
            template, out = _SIM_WRAPPERS[tool]
            specs.append(FileSpec(template, out, ctx))
        return specs

    def _agent_ref_filelists(self) -> dict[str, str]:
        """F2' — each referenced VIP's package filelist, RELATIVE to the output dir
        (where the consumer's filelists live, so Cadence `-F` resolves it). Absolute
        fallback when no output dir is known. Empty for a bench that references
        none. One rule for the flat bench and for a subsystem top's boundary
        agents (#142)."""
        out: dict[str, str] = {}
        for a in self.config.referenced_agents:
            path = a.ref_filelist
            if self._output_dir and path:
                try:
                    # `ref_filelist` is RESOLVED (the loader resolves the manifest
                    # path), so the output folder is resolved too: two spellings of
                    # one folder — a Windows 8.3 short name, a symbolic link — made
                    # a path that climbed to their common root and came back down
                    # the other spelling (`../../…/John Doe/…/io_pkg.f`). Right on
                    # the machine that wrote it, wrong anywhere the bench is copied.
                    path = os.path.relpath(path, Path(self._output_dir).resolve())
                except ValueError:
                    # Windows: the VIP and the output folder are on different
                    # drives, and no relative path joins them — `list`, `manifest`
                    # and a dry run died with a traceback. The absolute path it is.
                    pass
                path = _filelist_path(path)
            out[a.name] = path
        return out

    def files_to_generate(self, subenv: bool = False) -> list[FileSpec]:
        cfg = self.config
        # H1 — a subsystem (top) bench composes child block envs (plus optional
        # top-level BOUNDARY agents), so it takes a dedicated composition path.
        if cfg.subenvs:
            return self._subenv_composition_files()
        base_ctx = self._flat_base_ctx()

        # A2 — scoreboard stream types. Single-stream (default): predict(src) -> src
        # (sb_in_item == sb_out_item == the source agent's item — the first agent's
        # for the implicit scoreboard). Two-stream: predict(source_item) ->
        # monitor_item; comparator/expected typed on monitor.
        two_stream_sb = None
        if cfg.analysis is not None:
            two_stream_sb = next(
                (s for s in cfg.analysis.scoreboards if s.monitor is not None), None
            )
        if two_stream_sb is not None:
            assert two_stream_sb.monitor is not None  # selected via `if s.monitor`
            by_name = {a.name: a for a in cfg.agents}
            sb_in_agent = by_name[two_stream_sb.source]
            sb_out_agent = by_name[two_stream_sb.monitor]
        else:
            # The SOLE single-stream scoreboard is typed with its `source` agent's
            # item, as the two-stream branch above and the per-scoreboard sets
            # below already are (#137: it took `agents[0]` whatever `source` said,
            # while the env connected the source agent's port — exit 0, and
            # `*E,TYCMPAT` at elaboration). With no `analysis:` (the implicit
            # scoreboard) or with several scoreboards (each typed in its own set)
            # this context is the first agent's, as before.
            sb_in_agent = cfg.sole_scoreboard_source
            sb_out_agent = sb_in_agent
        # C3: the scoreboard connects to the agent's ap at concrete param values, so
        # its expected/actual type is the parameterized transaction (io_seq_item#(8));
        # param_args_values is empty for a non-parameterized agent → byte-identical.
        base_ctx["sb_in_item"] = (
            sb_in_agent.sequence_item + sb_in_agent.param_args_values
        )
        base_ctx["sb_out_item"] = (
            sb_out_agent.sequence_item + sb_out_agent.param_args_values
        )
        base_ctx["sb_in_agent"] = sb_in_agent
        base_ctx["sb_out_agent"] = sb_out_agent
        # M1 — the reference model excludes the source agent's agent-driven reset input.
        base_ctx["sb_in_reset"] = cfg.agent_driven_reset(sb_in_agent)
        base_ctx["sb_in_waits"] = cfg.agent_reset(sb_in_agent) is not None
        base_ctx["sb_in_pairs"] = self._pairs_at_cb1(cfg, sb_in_agent)
        base_ctx["sb_out_pairs"] = self._pairs_at_cb1(cfg, sb_out_agent)
        base_ctx["sb_two_stream"] = two_stream_sb is not None
        base_ctx["sb_match"] = two_stream_sb.match if two_stream_sb else "in_order"
        base_ctx["sb_match_key"] = two_stream_sb.match_key if two_stream_sb else None
        # Latency window: cycles → sim time via the clock period (the comparator
        # measures $realtime). None unless set on the (out-of-order) scoreboard.
        max_lat = two_stream_sb.max_latency if two_stream_sb else None
        base_ctx["sb_max_latency"] = max_lat
        # M1 — scale on the monitor lane's clock period (the sole clock, single-domain)
        # and emit the literal in that lane's time unit.
        base_ctx["sb_max_lat_time"] = (
            max_lat * cfg.agent_clock(sb_out_agent).period if max_lat else None
        )
        base_ctx["sb_clock_unit"] = cfg.agent_clock(sb_out_agent).unit
        # Multi-transaction-type: with >=2 scoreboards each gets its OWN typed
        # predictor/comparator/scoreboard/reference_model, prefixed <dut>_<sbname>.
        # With <=1 the single set stays <dut>_* (byte-identical).
        sb_multi = cfg.analysis is not None and len(cfg.analysis.scoreboards) >= 2
        base_ctx["sb_multi"] = sb_multi
        base_ctx["sb_prefix"] = cfg.dut.name
        # manifest owner for the single (or implicit) scoreboard set: its config name
        # (default "sbd"), NOT the DUT-prefixed filename — Architect keys elements by
        # the scoreboard's name. Multi-sb / C3 sets override this in their own ctx.
        _sole_sb_name = (
            cfg.analysis.scoreboards[0].name
            if cfg.analysis is not None and cfg.analysis.scoreboards
            else "sbd"
        )
        base_ctx["sb_owner"] = f"scoreboard:{_sole_sb_name}"
        # Windowed scoreboard (opt-in): the sole scoreboard's window, if set. Multi-sb
        # sets it per-set in _sb_set_ctx; here for the single-scoreboard reference model
        # (sb_sets == [base_ctx]). None => the plain predictor (byte-identical unused).
        _sole_sb = (
            cfg.analysis.scoreboards[0]
            if cfg.analysis is not None and len(cfg.analysis.scoreboards) == 1
            else None
        )
        base_ctx["sb_window"] = _sole_sb.window if _sole_sb is not None else None
        base_ctx["agent_ref_filelists"] = self._agent_ref_filelists()
        base_ctx["is_selftest"] = cfg.is_selftest

        # DUT stub — ALL agents' ports deduped by name (first occurrence wins), so the
        # <dut>.sv placeholder is complete for a multi-agent bench (not just agents[0]);
        # and a separate reset port only when dut.reset isn't already an agent port (so
        # an agent-driven reset isn't listed twice). Single-agent → the primary's ports.
        _seen: set[str] = set()
        _dut_ports: list[tuple[str, PortConfig]] = []
        for _ag in cfg.agents:
            for _kind, _p in _ag.all_ports:
                if _p.name not in _seen:
                    _seen.add(_p.name)
                    _dut_ports.append((_kind, _p))
        base_ctx["dut_ports_all"] = _dut_ports
        base_ctx["dut_ports_out"] = [p for k, p in _dut_ports if k == "output"]
        base_ctx["dut_ports_in"] = [p for k, p in _dut_ports if k == "input"]
        base_ctx["dut_ports_inout"] = [p for k, p in _dut_ports if k == "inout"]
        # what the placeholder echoes on each output: an input, if one looks like it
        # The stub's register of output `q` is `r_q`, unless the DUT has a port of that
        # name: then every register takes the first prefix that gives none.
        taken = {p.name for _, p in _dut_ports} | {cfg.dut.clock, cfg.dut.reset}
        taken |= {port for port, _ in cfg.dut_clock_ports}
        taken |= {r.name for r in cfg.effective_resets}
        taken |= {q.name for a in cfg.agents for q in a.parameters}
        base_ctx["dut_stub_reg"] = next(
            pre
            for pre in ("r_", *(f"stub{n or ''}_r_" for n in range(len(taken) + 1)))
            if not any(pre + p.name in taken for p in base_ctx["dut_ports_out"])
        )
        base_ctx["dut_stub_sources"] = {
            p.name: self._stub_source(p, [q.name for q in base_ctx["dut_ports_in"]])
            for p in base_ctx["dut_ports_out"]
        }
        base_ctx["dut_stub_reset"] = bool(cfg.dut.reset) and cfg.dut.reset not in _seen
        if cfg.multi_domain:
            base_ctx["dut_stub_domains"] = self._dut_stub_domains()
            base_ctx["dut_input_clock"] = next(
                (port for port, c in cfg.dut_clock_ports if not c.observed), ""
            )

        # F2' — a VIP-only generation: just the reusable agent package(s) + a manifest.
        if cfg.is_vip:
            return self._vip_files(base_ctx)

        specs: list[FileSpec] = []

        # ---- global files ------------------------------------------------
        # In subenv (composed-child) mode the top provides the clock + real DUTs,
        # so a child emits only its reusable env layer (no clkgen / DUT stub).
        if not subenv:
            specs.append(FileSpec("clkgen.sv.j2", "clkgen.sv", base_ctx))
            # F2' — a self-test has no DUT; the top wires a loopback instead of a stub.
            if not cfg.is_selftest:
                specs.append(FileSpec("dut.sv.j2", f"{cfg.dut.name}.sv", base_ctx))

        # ---- per-agent files (interface + TB components) -----------------
        for agent in cfg.generated_agents:
            specs.extend(
                _own(self._agent_source_specs(agent, base_ctx), f"agent:{agent.name}")
            )

        # ---- scoreboard(s) (prefixed by the DUT/block name) --------------
        dut = cfg.dut.name
        # Each scoreboard "set" is a (predictor, comparator, scoreboard) triple typed
        # to one source→monitor pair. With <=1 effective scoreboard the set is named
        # <dut>_* (base_ctx, byte-identical). With >=2, one <dut>_<sbname>_* set per
        # scoreboard, each carrying its own types/match.
        if cfg.instance_views:
            # C3 multi-instantiation: one concrete scoreboard set per instance,
            # <dut>_<instance>_*, typed on that instance's transaction width.
            sb_sets = [
                self._inst_sb_ctx(base_ctx, cfg, iv) for iv in cfg.instance_views
            ]
        elif sb_multi:
            assert cfg.analysis is not None  # sb_multi implies an analysis block
            sb_sets = [
                self._sb_set_ctx(base_ctx, cfg, sb) for sb in cfg.analysis.scoreboards
            ]
        else:
            sb_sets = [base_ctx]
        for sbx in sb_sets:
            p = sbx["sb_prefix"]
            o = sbx["sb_owner"]
            specs.append(FileSpec("sb_predictor.svh.j2", f"{p}_predictor.svh", sbx, o))
            specs.append(
                FileSpec("sb_comparator.svh.j2", f"{p}_comparator.svh", sbx, o)
            )
            specs.append(
                FileSpec("tb_scoreboard.svh.j2", f"{p}_scoreboard.svh", sbx, o)
            )

        # ---- environment -------------------------------------------------
        specs.append(FileSpec("env_config.svh.j2", f"{dut}_env_cfg.svh", base_ctx))
        specs.extend(self._knob_specs(base_ctx))
        specs.append(FileSpec("env.svh.j2", f"{dut}_env.svh", base_ctx))

        # ---- per-agent sequences -----------------------------------------
        for agent in cfg.generated_agents:
            specs.extend(
                _own(self._agent_seq_specs(agent, base_ctx), f"agent:{agent.name}")
            )

        # ---- C2: virtual sequencer + virtual sequences -------------------
        # `effective_virtual_sequences` = the explicit ones, or an auto-default
        # (one base sequence per active agent) for a >=2-active-agent subsystem.
        effective_vseqs = cfg.effective_virtual_sequences
        if effective_vseqs:
            specs.append(
                FileSpec("env_vsqr.svh.j2", f"{dut}_virtual_sequencer.svh", base_ctx)
            )
            specs.append(
                FileSpec("env_vseq_base.svh.j2", f"{dut}_base_vseq.svh", base_ctx)
            )
            for vseq in effective_vseqs:
                vctx = {**base_ctx, "vseq": vseq}
                specs.append(
                    FileSpec(
                        "env_vseq.svh.j2", f"{vseq.name}.svh", vctx, f"vseq:{vseq.name}"
                    )
                )

        # ---- tests -------------------------------------------------------
        # A composed child has no test/top of its own — the top bench drives it.
        if not subenv:
            specs.append(FileSpec("test_base.svh.j2", f"{dut}_base_test.svh", base_ctx))
            for test in cfg.tests:
                ctx = {**base_ctx, "test": test}
                specs.append(
                    FileSpec(
                        "test.svh.j2", f"{test.name}.svh", ctx, f"test:{test.name}"
                    )
                )

        # ---- register model (optional, front-door) -----------------------
        if cfg.register_model is not None:
            rm = "register_model"
            specs.append(
                FileSpec(
                    "reg_adapter.svh.j2",
                    f"{cfg.register_model.adapter}.svh",
                    base_ctx,
                    rm,
                )
            )
            if cfg.register_model.coverage:
                specs.append(
                    FileSpec("reg_cov.svh.j2", f"{dut}_reg_cov.svh", base_ctx, rm)
                )
            if cfg.register_model.frontdoor:
                specs.append(
                    FileSpec(
                        "reg_frontdoor.svh.j2",
                        f"{cfg.register_model.frontdoor}.svh",
                        base_ctx,
                        rm,
                    )
                )
            if cfg.register_model.reg_test:
                specs.append(
                    FileSpec("reg_test.svh.j2", f"{dut}_reg_test.svh", base_ctx, rm)
                )
            # C5 — one runnable CSR test per selected kind (UVM built-in reg seqs).
            for csr in cfg.register_model.csr_test_specs:
                specs.append(
                    FileSpec(
                        "csr_test.svh.j2",
                        f"{dut}_csr_{csr['kind']}_test.svh",
                        {**base_ctx, "csr": csr},
                        rm,
                    )
                )

        # ---- reference model(s): SV predict() body, or DPI-C bridge + C stub (K0).
        # Multi-scoreboard is two-stream → SV only (one predict per pair). C3 multi-
        # instantiation likewise emits one concrete SV predict per instance width.
        # The reference model belongs to the scoreboard it types (single/multi/C3).
        if sb_multi or cfg.instance_views:
            for sbx in sb_sets:
                specs.append(
                    FileSpec(
                        "sb_reference_model.svh.j2",
                        f"{sbx['sb_prefix']}_reference_model.svh",
                        sbx,
                        sbx["sb_owner"],
                    )
                )
        elif cfg.reference_model.language == "c":
            ro = base_ctx["sb_owner"]
            specs.append(
                FileSpec(
                    "sb_reference_model_dpi.svh.j2",
                    f"{dut}_reference_model.svh",
                    base_ctx,
                    ro,
                )
            )
            specs.append(
                FileSpec(
                    "sb_reference_model.c.j2", f"{dut}_reference_model.c", base_ctx, ro
                )
            )
        else:
            specs.append(
                FileSpec(
                    "sb_reference_model.svh.j2",
                    f"{dut}_reference_model.svh",
                    base_ctx,
                    base_ctx["sb_owner"],
                )
            )

        # ---- K2 whitebox probes (opt-in; nothing emitted when empty) ------
        if cfg.probes:
            specs.append(
                FileSpec("probe_if.sv.j2", f"{dut}_probe_if.sv", base_ctx, "probes")
            )
            if any(p.coverage for p in cfg.probes):
                specs.append(
                    FileSpec(
                        "probe_monitor.svh.j2",
                        f"{dut}_probe_monitor.svh",
                        base_ctx,
                        "probes",
                    )
                )

        # ---- top + package(s) + filelists --------------------------------
        if subenv:
            # Composed child: emit only the reusable env layer — the agent VIP
            # package(s) + the env package. No top/test package, no tb_top, no
            # run.f (the top bench supplies those and composes this env_pkg).
            for agent in cfg.generated_agents:
                actx = {**base_ctx, "agent": agent}
                ao = f"agent:{agent.name}"
                specs.append(
                    FileSpec("agent_pkg.sv.j2", f"{agent.name}_pkg.sv", actx, ao)
                )
                specs.append(
                    FileSpec("agent_pkg.f.j2", f"{agent.name}_pkg.f", actx, ao)
                )
            specs.append(FileSpec("env_pkg.sv.j2", f"{dut}_env_pkg.sv", base_ctx))
            specs.append(FileSpec("env_pkg.f.j2", f"{dut}_env_pkg.f", base_ctx))
            return specs
        top_template = "selftest_top.sv.j2" if cfg.is_selftest else "top.sv.j2"
        specs.append(FileSpec(top_template, f"{cfg.top_name}.sv", base_ctx))
        if cfg.layout == "packaged":
            # F2: a standalone <agent>_pkg per agent + a <dut>_env_pkg + a
            # <dut>_test_pkg, each with its own .f filelist.
            for agent in cfg.generated_agents:
                actx = {**base_ctx, "agent": agent}
                ao = f"agent:{agent.name}"
                specs.append(
                    FileSpec("agent_pkg.sv.j2", f"{agent.name}_pkg.sv", actx, ao)
                )
                specs.append(
                    FileSpec("agent_pkg.f.j2", f"{agent.name}_pkg.f", actx, ao)
                )
            specs.append(FileSpec("env_pkg.sv.j2", f"{dut}_env_pkg.sv", base_ctx))
            specs.append(FileSpec("env_pkg.f.j2", f"{dut}_env_pkg.f", base_ctx))
            specs.append(FileSpec("test_pkg.sv.j2", f"{dut}_test_pkg.sv", base_ctx))
            specs.append(FileSpec("test_pkg.f.j2", f"{dut}_test_pkg.f", base_ctx))
        else:
            specs.append(FileSpec("tb_pkg.sv.j2", f"{dut}_tb_pkg.sv", base_ctx))
            specs.append(FileSpec("pkg.f.j2", "pkg.f", base_ctx))
        specs.append(FileSpec("run.f.j2", "run.f", base_ctx))
        # R1 — the regression runner. Opt-in: no `regress:` block => no Makefile.
        if cfg.regress is not None:
            specs.append(FileSpec("Makefile.j2", "Makefile", base_ctx))

        # Multi-vendor sim filelists. Opt-in: no `sim:` block => nothing emitted
        # (byte-identical). The portable core is always emitted when `sim:` is
        # present; each requested vendor gets its thin wrapper.
        if cfg.sim is not None:
            specs.extend(self._sim_core_specs(base_ctx, cfg.sim.tools))

            # Bender.yml — the composable-package / long-tail path (opt-in). Bender
            # needs actual file PATHS (not a `-f` reference), so the referenced RTL
            # filelist is read and inlined; `bender script <target>` then fans out to
            # vsim/vcs/verilator/vivado/flist (no native xcelium — use sim_xcelium.sh).
            if cfg.sim.bender:
                if cfg.layout != "flat":
                    raise ValueError(_BENDER_FLAT_ONLY)
                # the TB sources QuickUVM owns, in compile-order (package,
                # interfaces, clkgen, [probe if], top) — the set compile.f pulls
                # via `-f pkg.f`.
                tb_sources = [f"{dut}_tb_pkg.sv"]
                tb_sources += [f"{a.interface}.sv" for a in cfg.agents]
                tb_sources.append("clkgen.sv")
                if cfg.probes:
                    tb_sources.append(f"{dut}_probe_if.sv")
                tb_sources.append(f"{cfg.top_name}.sv")
                # the real RTL — read the referenced filelist (bender can't follow -f);
                # no filelist => the generated DUT stub, mirroring compile.f.
                rtl_files: list[str] = []
                rtl_incdirs: list[str] = []
                if cfg.sim.rtl_filelist:
                    fl = (self._output_dir or Path(".")) / cfg.sim.rtl_filelist
                    if fl.exists():
                        rtl_files, rtl_incdirs = _read_filelist_sources(fl)
                else:
                    rtl_files = [f"{dut}.sv"]
                bender_ctx = {
                    **base_ctx,
                    "bender_files": rtl_files + tb_sources,
                    "bender_incdirs": ["."] + rtl_incdirs,
                }
                specs.append(FileSpec("Bender.yml.j2", "Bender.yml", bender_ctx))

        return specs

    def _stream_compared(self, agent: AgentConfig) -> bool:
        """Whether a scoreboard may compare what this agent's monitor publishes, item by
        item. True unless it is known that none does: a VIP and a composed block do not
        know who uses them, and a scoreboard of a composition can sit a level higher."""
        cfg = self.config
        if cfg.is_vip or cfg.subenvs or cfg.instance_views or self._composed:
            return True
        if cfg.implicit_analysis_wired:
            return agent.name == cfg.agents[0].name
        boards = cfg.analysis.scoreboards if cfg.analysis else []
        return any(agent.name in (sb.source, sb.monitor) for sb in boards)

    def _paired_stream(self, agent: AgentConfig) -> bool:
        """Whether a scoreboard may pair what this agent's monitor publishes with the
        stream of an ordinary agent on a clock of the testbench: that monitor waits for
        two edges after the reset, and both must start on the same item. So does the
        monitor of a VIP, wherever it is used: its file is written before this one. A
        responder's waits for one, a monitor on the DUT's clock does what this one
        does, and with `emit_when:` the items are not counted in edges.

        As in `_stream_compared`, a VIP and a composed block do not know who uses them,
        except that a single-stream scoreboard of the block's own pairs the agent with
        itself."""
        cfg = self.config
        boards = cfg.analysis.scoreboards if cfg.analysis and not cfg.subenvs else []
        pairs = [{sb.source, sb.monitor} for sb in boards if sb.monitor]
        if any(agent.name in p for p in pairs):
            plain = [a for a in cfg.agents if not (a.is_responder or a.emit_when)]
            fixed = {
                a.name
                for a in plain
                if a.is_reference or not cfg.agent_clock(a).observed
            }
            # this monitor, and those that must start with it
            level = {agent.name}
            moved = {a.name for a in plain} - fixed
            for _ in pairs:
                level = level.union(*(p & moved for p in pairs if p & level))
            return any(p & level and p & fixed for p in pairs)
        if any(sb.source == agent.name for sb in boards) or cfg.instance_views:
            return False
        if cfg.implicit_analysis_wired and agent.name == cfg.agents[0].name:
            return False
        return bool(cfg.is_vip or cfg.subenvs or self._composed)

    @staticmethod
    def _pairs_at_cb1(cfg: ProjectConfig, agent: AgentConfig) -> bool:
        """Whether the monitor of a PASSIVE agent reads the inputs through `cb1`, so
        that an item pairs the inputs the DUT takes at one edge with the outputs it
        shows at the next. Only where that pair is what is compared: the agent is the
        source of a SINGLE-stream scoreboard of its own bench or block. A two-stream
        scoreboard (a composition's too) compares it with another agent's stream, so
        WHEN the item is published counts, and the raw read has the inputs of the edge
        it is published at. A VIP does not know who uses it, and keeps the raw read."""
        if (
            agent.active
            or cfg.is_vip
            or agent.is_reference
            or not agent.input_ports
            or not (agent.output_ports or agent.inout_ports)
        ):
            return False
        if any(iv.agent.name == agent.name for iv in cfg.instance_views):
            return True  # one single-stream scoreboard per instance
        if cfg.implicit_analysis_wired:
            return agent.name == cfg.agents[0].name
        boards = cfg.analysis.scoreboards if cfg.analysis and not cfg.subenvs else []
        return any(sb.source == agent.name and not sb.monitor for sb in boards)

    def _agent_source_specs(self, agent: AgentConfig, base_ctx: dict) -> list[FileSpec]:
        """The interface + TB-component source of ONE agent (the reusable VIP body).
        Shared by the ordinary bench path and the F2' VIP-only path, so an agent's files
        are byte-identical however it is generated."""
        cfg = self.config
        ctx = {
            **base_ctx,
            "agent": agent,
            "coverage_model": cfg.coverage_model_for(agent.name),
            # M1 — this agent's resolved clock domain + external reset (None if none).
            # For a single-domain bench these equal the global clock / the dut reset, so
            # the agent templates render byte-identical.
            "agent_clock": cfg.agent_clock(agent),
            "agent_reset": cfg.agent_reset(agent),
            "stream_compared": self._stream_compared(agent),
            "paired_stream": self._paired_stream(agent),
            "pairs_at_cb1": self._pairs_at_cb1(cfg, agent),
            "agent_clock_period_ts": cfg.agent_clock_period_ts(agent),
            # a VIP is generated before the bench that uses it, which may have a
            # register model although this file has none
            "bench_kind": cfg.kind,
            # M1 multi agent-driven reset — this agent's own reset port + polarity (None
            # on the external/combinational path). Falls back to dut.reset.
            "agent_driven_reset": cfg.agent_driven_reset(agent),
            # M1 mixed-unit — this agent's exact clocking-block drive skew.
            "agent_clock_skew": _skew_literal(
                cfg.agent_clock(agent).drive_offset_pct,
                cfg.agent_clock_period_ts(agent),
            ),
        }
        return [
            FileSpec("agent_if.sv.j2", f"{agent.interface}.sv", ctx),
            FileSpec("agent_trans.svh.j2", f"{agent.sequence_item}.svh", ctx),
            FileSpec("agent_config.svh.j2", f"{agent.name}_cfg.svh", ctx),
            FileSpec("agent_sequencer.svh.j2", f"{agent.name}_sequencer.svh", ctx),
            FileSpec("agent_driver.svh.j2", f"{agent.name}_driver.svh", ctx),
            FileSpec("agent_monitor.svh.j2", f"{agent.name}_monitor.svh", ctx),
            FileSpec("agent_agent.svh.j2", f"{agent.name}_agent.svh", ctx),
            FileSpec("agent_cover.svh.j2", f"{agent.name}_cov.svh", ctx),
        ]

    def _agent_seq_specs(self, agent: AgentConfig, base_ctx: dict) -> list[FileSpec]:
        """The default + responder + library sequences of ONE agent (part of its VIP
        package). Shared by the bench and VIP-only paths."""
        cfg = self.config
        # #132 — the count of the first test that may START the default sequence
        # (a test that selects a library sequence does not); the first test of
        # all when every test selects one, as before
        first_test = (cfg.default_seq_tests or cfg.tests or [TestConfig(name="test1")])[
            0
        ]
        adr = cfg.agent_driven_reset(agent)
        ctx = {
            **base_ctx,
            "agent": agent,
            "test": first_test,
            "agent_driven_reset": adr,
        }
        out = [FileSpec("agent_sequence.svh.j2", f"{agent.default_seq_name}.svh", ctx)]
        # Reactive agent — the forever responder sequence (opt-in; byte-identical when
        # an initiator).
        if agent.has_responder_seq:
            out.append(
                FileSpec(
                    "agent_responder_seq.svh.j2",
                    f"{agent.responder_seq_name}.svh",
                    ctx,
                )
            )
        # S2 — the per-agent sequence library (one class per declared sequence).
        for seq in agent.sequences:
            seq_ctx = {
                **base_ctx,
                "agent": agent,
                "sequence": seq,
                "agent_driven_reset": adr,
            }
            out.append(FileSpec("agent_seq_lib.svh.j2", f"{seq.name}.svh", seq_ctx))
        return out

    def _vip_files(self, base_ctx: dict) -> list[FileSpec]:
        """F2' — a VIP-only generation: the reusable agent package(s) + a `.qvip`
        manifest, with NO DUT stub, env, scoreboard, test or top. Each agent yields its
        interface + component sources, its sequences, and an `<agent>_pkg` (+ `.f`); one
        shared `<project>.qvip` records their identity + version + filelists so a
        by-reference consumer can wire them in without regenerating them."""
        cfg = self.config
        specs: list[FileSpec] = []
        for agent in cfg.generated_agents:
            ao = f"agent:{agent.name}"
            specs.extend(_own(self._agent_source_specs(agent, base_ctx), ao))
            specs.extend(_own(self._agent_seq_specs(agent, base_ctx), ao))
            actx = {**base_ctx, "agent": agent}
            specs.append(FileSpec("agent_pkg.sv.j2", f"{agent.name}_pkg.sv", actx, ao))
            specs.append(FileSpec("agent_pkg.f.j2", f"{agent.name}_pkg.f", actx, ao))
        # The manifest records the VIP's identity + version + each agent's package,
        # filelist and full config (so a by-reference consumer can reconstruct the agent
        # without seeing the source). yaml.safe_dump here, emitted verbatim by the
        # template; the config round-trips through AgentConfig on the consumer side.
        manifest = {
            "qvip_version": 1,
            "project": cfg.project.name,
            "version": cfg.project.version,
            "uvm_version": cfg.project.uvm_version,
            "agents": {
                a.name: {
                    "package": f"{a.name}_pkg",
                    "filelist": f"{a.name}_pkg.f",
                    "interface": a.interface,
                    "sequence_item": a.sequence_item,
                    # the reset PORT of `<agent>_if`, when it has one: the consumer
                    # instantiates the interface and must connect it (see
                    # `ProjectConfig._check_vip_resets`). Absent when there is none.
                    # #145 — and the level its driver and monitor wait for: a
                    # subsystem top drives the port from a reset of its own.
                    **(
                        {"reset": r.name, "reset_active_low": r.active_low}
                        if (r := cfg.agent_reset(a)) is not None
                        else {}
                    ),
                    # the delay in the interface's `output #<n>`, and the unit it is
                    # meant in: the consumer compiles that number under ITS
                    # -timescale (see `ProjectConfig._check_drive_delays`)
                    "drive_skew": yaml.safe_load(
                        _skew_literal(
                            cfg.agent_clock(a).drive_offset_pct,
                            cfg.agent_clock_period_ts(a),
                        )
                    ),
                    "timescale_unit": cfg.timescale_unit,
                    "config": _manifest_config(a),
                }
                for a in cfg.generated_agents
            },
        }
        mctx = {
            **base_ctx,
            "manifest_yaml": yaml.safe_dump(manifest, sort_keys=False).rstrip(),
        }
        specs.append(
            FileSpec("vip_manifest.qvip.j2", f"{cfg.project.name}.qvip", mctx, "vip")
        )
        return specs

    @staticmethod
    def _subenv_level_ctx(cfg: ProjectConfig) -> tuple[dict, list[dict]]:
        """Render context for ONE composition level (top or a nested cluster): its
        own subenv views + cross-block scoreboards (resolved to src/monitor)."""
        name = cfg.dut.name
        xsbs = []
        for sb in cfg.subenv_scoreboards:
            sblk, sagent, mblk, magent = cfg.cross_block_sb_endpoints(sb)
            xsbs.append(
                {
                    "name": sb.name,
                    "cls": f"{name}_{sb.name}_scoreboard",
                    "src_handle": sblk,
                    "src_agent": sagent.name,
                    "mon_handle": mblk,
                    "mon_agent": magent.name,
                }
            )
        ctx = {
            "project": cfg.project,
            "dut": cfg.dut,
            "clock": cfg.clock,
            # M1 clocked-subenv — the subsystem tb_top generates a per-leaf clock +
            # reset for every CLOCKED leaf (combinational leaves keep the shared cadence
            # `clk`). `multi_domain` (any clocked leaf) drives clkgen.sv.j2's
            # parameterized branch + the subenv_top clock/reset block; a fully
            # combinational subsystem stays False → byte-identical single-clock output.
            "clocks": cfg.effective_clocks,
            "observed_clocks": cfg.observed_clocks,
            "multi_domain": any(lv.clocked for lv in cfg.leaf_views),
            "clock_periods_ts": {
                c.name: cfg.clock_period_ts(c) for c in cfg.effective_clocks
            },
            "odd_clock_period": cfg.odd_clock_period,
            # M1 clocked-subenv — the -timescale unit is the clocked leaves' shared unit
            # (or the top's own when none clocked → byte-identical).
            "timescale_unit": cfg.subsystem_timescale_unit,
            "tests": cfg.tests,
            "subenvs": cfg.subenv_views,
            "layout": cfg.layout,
            "top_name": cfg.top_name,
            "connections": cfg.resolved_connections,
            "subenv_scoreboards": xsbs,
            # H2 — boundary agents (the top's own): wired at the top alongside the
            # composed blocks. Empty for every existing example (byte-identical).
            "boundary_agents": cfg.agents,
            # #145 — each boundary interface's connections (its block's clock and
            # reset, or the top's `clk` + boundary reset), and the boundary reset
            # the top generates for the agents that name no block (None: none).
            "boundary_conns": {a.name: _boundary_conns(cfg, a) for a in cfg.agents},
            "boundary_reset": cfg.boundary_reset,
            # the shared `clk`: for the agents on it and the combinational blocks
            "shared_clk": cfg.has_shared_clock,
            "boundary_reset_waits": cfg.boundary_reset_waits,
            # Boundary stimulus agents no cross-block scoreboard touches: the
            # driven-but-unchecked shape — the env raises UNCHECKED_AGENT for each.
            # ONE rule, in the model, read here and by `resolved()` (#121).
            "unchecked_boundary": cfg.unchecked_boundary_agents,
            # the FLAT templates' key, kept empty: nothing here is the flat bench's
            # "explicit ones or the auto default" list. A level's own virtual-
            # sequence layer is always there (`<name>_vseq`, the conductor of the
            # blocks' stimulus), and what the config DECLARES comes on top of it:
            "virtual_sequences": [],
            "auto_vseq": f"{name}_vseq",
            # #126 / #141 — what the config says about sequences is rendered, as on
            # a flat bench: the mode of `<name>_vseq` here; the declared virtual
            # sequences by `_subenv_env_classes`; what each test starts by
            # `ProjectConfig.subsystem_test_start` (one rule with `resolve`).
            "auto_vseq_mode": cfg.auto_vseq_mode,
        }
        return ctx, xsbs

    def _subenv_env_classes(self, cfg: ProjectConfig) -> list[FileSpec]:
        """The composition CLASSES for one level: its cross-block scoreboard set +
        env_cfg / env / virtual_sequencer / base_vseq / vseq. Emitted for the top
        AND every nested cluster (a cluster's are included by the top test_pkg)."""
        ctx, _ = self._subenv_level_ctx(cfg)
        name = cfg.dut.name
        # a nested level is a composed block, as a leaf is
        gen = self if cfg is self.config else self._of_block(cfg)
        ctx |= gen._knob_ctx()
        specs: list[FileSpec] = []
        for sb in cfg.subenv_scoreboards:
            sblk, sagent, mblk, magent = cfg.cross_block_sb_endpoints(sb)
            p = f"{name}_{sb.name}"
            sbx = {
                **ctx,
                "sb_prefix": p,
                "sb_in_item": sagent.sequence_item + sagent.param_args_values,
                "sb_out_item": magent.sequence_item + magent.param_args_values,
                "sb_in_agent": sagent,
                "sb_out_agent": magent,
                # subenv tops are combinational (leaf resets are external/top-driven),
                # so the cross-block reference model has no agent-driven reset.
                "sb_in_reset": None,
                "sb_in_waits": cfg.agent_reset(sagent) is not None,
                # asked by the stub of a clocked DUT only; a top is combinational
                "sb_in_pairs": False,
                "sb_out_pairs": False,
                "sb_two_stream": True,
                "sb_match": "in_order",
                "sb_match_key": None,
                "sb_max_latency": None,
                "sb_max_lat_time": None,
                "sb_clock_unit": cfg.clock.unit,
                "sb_window": None,  # cross-block subenv scoreboards are two-stream
            }
            specs.append(FileSpec("sb_predictor.svh.j2", f"{p}_predictor.svh", sbx))
            specs.append(FileSpec("sb_comparator.svh.j2", f"{p}_comparator.svh", sbx))
            specs.append(FileSpec("tb_scoreboard.svh.j2", f"{p}_scoreboard.svh", sbx))
            specs.append(
                FileSpec("sb_reference_model.svh.j2", f"{p}_reference_model.svh", sbx)
            )
        specs.append(FileSpec("subenv_top_env_cfg.svh.j2", f"{name}_env_cfg.svh", ctx))
        specs.extend(gen._knob_specs(ctx))
        specs.append(FileSpec("subenv_top_env.svh.j2", f"{name}_env.svh", ctx))
        specs.append(
            FileSpec("subenv_top_vsqr.svh.j2", f"{name}_virtual_sequencer.svh", ctx)
        )
        specs.append(FileSpec("env_vseq_base.svh.j2", f"{name}_base_vseq.svh", ctx))
        specs.append(FileSpec("subenv_top_vseq.svh.j2", f"{name}_vseq.svh", ctx))
        # the DECLARED virtual sequences of this level: the flat bench's template,
        # which fits as it is — `<name>_base_vseq` and the `<agent>_sqr` handles of
        # this level's virtual sequencer are what it reads (#126: they were given
        # no file, at any level)
        for vseq in cfg.virtual_sequences:
            specs.append(
                FileSpec(
                    "env_vseq.svh.j2",
                    f"{vseq.name}.svh",
                    {**ctx, "vseq": vseq},
                    f"vseq:{vseq.name}",
                )
            )
        return specs

    def _of_block(self, cfg: ProjectConfig) -> Generator:
        """The generator of a composed block's files: they go where this one's go, and
        a VIP's filelist is chained relative to that folder there too."""
        gen = Generator(cfg)
        gen._output_dir = self._output_dir
        gen._composed = True
        return gen

    def _prefix_note(self, output: str) -> str:
        """Where a name in a message has a block's prefix, which no file of the user's
        has: whose it is."""
        found: list[tuple[str, str]] = []
        if self.config.subenvs:
            for level in self.config.composition_levels:
                for name, prefix in level.subenv_namespaces.items():
                    if prefix and output.startswith(f"{prefix}_"):
                        found.append((prefix, name))
        if not found:
            return ""
        prefix, name = max(found, key=lambda f: len(f[0]))
        return (
            f" (`{prefix}_` is the prefix of block '{name}': in the block's own "
            f"configuration the names do not have it.)"
        )

    def vip_agents(self) -> list[tuple[AgentConfig, list[str]]]:
        """Every agent of the bench that is consumed by reference (`from_vip`), a
        composed block's included, with the names of its files."""
        cfgs = [self.config]
        if self.config.subenvs:
            cfgs += [lv.sv.cfg for lv in self.config.leaf_views]
        out: list[tuple[AgentConfig, list[str]]] = []
        for cfg in cfgs:
            if cfg.referenced_agents:
                gen = self._of_block(cfg)
                ctx = gen._flat_base_ctx()
                for a in cfg.referenced_agents:
                    out.append((a, gen._vip_agent_files(a, ctx)))
        return out

    def _subenv_composition_files(self) -> list[FileSpec]:
        """H1 — a subsystem (top) bench: every LEAF block's reusable env layer, the
        composition classes for the top AND every nested cluster, plus the top-only
        bench layer (base_test / tests / tb_top / test_pkg / clkgen / run.f). Nested
        subsystems compose recursively; a flat single-level top is byte-identical."""
        cfg = self.config
        if not cfg.subenv_views:
            raise ValueError(
                "subenv child configs are not loaded — build the top via "
                "ProjectConfig.from_yaml() so `subenvs` are resolved before "
                "generation."
            )
        specs: list[FileSpec] = []

        # 1. Recursive walk: leaf env-layers + composition classes for every level.
        def walk(c: ProjectConfig) -> None:
            for sv in c.subenv_views:
                if sv.is_subsystem:
                    walk(sv.cfg)  # nested cluster
                else:
                    specs.extend(self._of_block(sv.cfg).files_to_generate(subenv=True))
            specs.extend(self._subenv_env_classes(c))

        walk(cfg)

        # 1b. H2 — BOUNDARY agents: the top's own agents, generated exactly like a
        # flat packaged bench's (same specs, same ctx builder), so an agent's files
        # are byte-identical whether it lives on a flat bench or a subsystem top.
        # `generated_agents`, as on the flat bench: an agent consumed BY REFERENCE
        # (`from_vip`) is the VIP's source, never regenerated here — the top test
        # package's filelist chains the VIP's own instead (#142: this loop walked
        # `cfg.agents`, and the bench compiled a fresh skeleton of the VIP agent).
        if cfg.generated_agents:
            flat_ctx = self._flat_base_ctx()
            for agent in cfg.generated_agents:
                specs.extend(self._agent_source_specs(agent, flat_ctx))
                specs.extend(self._agent_seq_specs(agent, flat_ctx))
                actx = {**flat_ctx, "agent": agent}
                specs.append(FileSpec("agent_pkg.sv.j2", f"{agent.name}_pkg.sv", actx))
                specs.append(FileSpec("agent_pkg.f.j2", f"{agent.name}_pkg.f", actx))

        # 2. The top-only bench layer (walks the whole tree via the model helpers).
        top = cfg.dut.name
        ctx, _ = self._subenv_level_ctx(cfg)
        ctx = {
            **ctx,
            **self._knob_ctx(),
            # tb_top emits EVERY level's wires (cross-cluster wires are declared at the
            # top; a nested cluster's own wires resolve with its path prefix). Flat
            # single-level → identical to the top's own resolved_connections.
            "connections": cfg.all_resolved_connections,
            "leaf_views": cfg.leaf_views,
            "config_ops": cfg.config_build_ops,
            "composition_levels": cfg.composition_levels,
            "leaf_env_pkgs": cfg.leaf_env_pkgs,
            "leaf_agent_pkgs": cfg.leaf_agent_pkgs,
            "agent_ref_filelists": self._agent_ref_filelists(),
            # what compile.f.j2 and the sim wrappers read (shared with the flat
            # bench): a subsystem top has no DUT stub, no probes of its own (its blocks'
            # come with `leaf_views`) and — its scoreboards being SystemVerilog-only
            # — no C reference model.
            "sim": cfg.sim,
            "is_subsystem": True,
            "is_selftest": False,
            "probes": [],
            "reference_model": cfg.reference_model,
            # ...of its own. A composed BLOCK may have one (the sole single-stream
            # scoreboard of a leaf), and its `.c` file is generated with the block's
            # env layer: the run commands must compile it, or the block's
            # `import "DPI-C"` is unresolved. `run.f` listed none either.
            "c_models": [
                f"{lv.sv.cfg.dut.name}_reference_model.c"
                for lv in cfg.leaf_views
                if lv.sv.cfg.reference_model.language == "c"
            ],
        }
        specs.append(FileSpec("clkgen.sv.j2", "clkgen.sv", ctx))
        specs.append(
            FileSpec("subenv_top_base_test.svh.j2", f"{top}_base_test.svh", ctx)
        )
        for test in cfg.tests:
            tctx = {
                **ctx,
                "test": test,
                # (sequence class, sequencer): `ProjectConfig.subsystem_test_start`
                "test_start": cfg.subsystem_test_start(test),
            }
            specs.append(FileSpec("subenv_top_test.svh.j2", f"{test.name}.svh", tctx))
        specs.append(FileSpec("subenv_top.sv.j2", f"{cfg.top_name}.sv", ctx))
        specs.append(FileSpec("subenv_test_pkg.sv.j2", f"{top}_test_pkg.sv", ctx))
        specs.append(FileSpec("subenv_test_pkg.f.j2", f"{top}_test_pkg.f", ctx))
        specs.append(FileSpec("subenv_run.f.j2", "run.f", ctx))

        # Multi-vendor sim filelists — the same opt-in core + wrappers as on a flat
        # bench. Bender stays flat-only (a subsystem is packaged by construction).
        if cfg.sim is not None:
            if cfg.sim.bender:
                raise ValueError(_BENDER_FLAT_ONLY)
            specs.extend(self._sim_core_specs(ctx, cfg.sim.tools))
        return specs

    # ------------------------------------------------------------------
    # Render a single template
    # ------------------------------------------------------------------

    def render(self, spec: FileSpec) -> str:
        tpl = self._env.get_template(spec.template)
        return tpl.render(**spec.context)

    # ------------------------------------------------------------------
    # Write (or merge) a single file
    # ------------------------------------------------------------------

    def definition_clash(self, specs: list[FileSpec] | None = None) -> str | None:
        """Two definitions that would be ONE generated file, as a refusal's text —
        or None (#129, #138).

        Everything a bench generates goes into one folder, a file per definition,
        named after it: two definitions of one name are one file, and the second
        was written over the first within the run — exit 0, "1 updated" and a
        `.bak.0` in an empty output folder, a bench with one of the two missing.
        The ways in are many and none was asked about: a library sequence named
        like a sequence of another agent, like a test, a virtual sequence, another
        agent's `<agent>_seq` or one of its classes; two agents that name one
        `interface` or one `sequence_item` (an entry copied by hand); an agent
        named so that one of its classes is another definition's name; in a
        composition, any of these across blocks.

        Names are compared WITHOUT letter case: on Windows and macOS `Bus_if.sv`
        written after `bus_if.sv` IS that file, and a configuration travels. One
        name for two files — a class `a_if` in `a_if.svh` next to the interface
        `a_if` in `a_if.sv` — is not this defect.

        One exception, on purpose narrow: ONE sequence item with one content for
        two agents that each have a package of their own (two boundary agents of a
        subsystem top with the same ports) is one definition, included once by
        each package. Nothing else is: the same file listed twice for ONE package
        (two tests of one name) is the class defined twice there, and a `.sv` is a
        design unit the top instantiates by its name — two agents on one
        `interface` are two `<interface>_inst`, whatever the file's text.

        Two kinds of name that no second file gives away are asked too: a file
        of a VIP agent this bench consumes by reference (the VIP's package would
        include the bench's file in place of its own), and a class the register
        model generates under another file's name.

        Asked where a configuration is loaded (`ProjectConfig.from_yaml`), so that
        every command refuses, and again by `generate_all` before it writes
        anything — a configuration built in memory never met the first.
        """
        cfg = self.config
        if specs is None:
            specs = self.files_to_generate()
        top = cfg.dut.name
        a_package_per_agent = bool(cfg.subenvs) or cfg.layout == "packaged"
        first: dict[str, FileSpec] = {}
        for spec in specs:
            other = first.setdefault(spec.output.casefold(), spec)
            if other is spec:
                continue
            same_name = spec.output == other.output
            if (
                same_name
                and a_package_per_agent
                and spec.template == other.template == "agent_trans.svh.j2"
                and spec.context["agent"] is not other.context["agent"]
                and self.render(spec) == self.render(other)
            ):
                continue
            a, b = _spec_text(other, top), _spec_text(spec, top)
            whose = f"{a}, twice" if a == b else f"{a}, and {b}"
            if same_name:
                what = f"Two generated files are named '{spec.output}': {whose}"
            else:
                what = (
                    f"Two generated files are named '{other.output}' and "
                    f"'{spec.output}' — one file wherever letter case is not told "
                    f"apart (Windows, macOS): {whose}"
                )
            return (
                f"{what}. Each definition is written to the file named after it, in "
                f"the one folder the whole bench is generated into: the second "
                f"would replace the first, and the bench would be compiled with one "
                f"definition missing. These names share that folder — the library "
                f"`sequences:` of every agent, the tests, the virtual sequences, "
                f"each agent's `interface`, `sequence_item` and `<agent>_*` classes "
                f"(`_seq`, `_driver`, `_monitor`, `_sequencer`, `_agent`, `_cfg`, "
                f"`_cov`, `_pkg`), and the bench's own files (`<dut>_*`, the DUT "
                f"stub, the top, `clkgen`). Rename one of the two."
                f"{self._prefix_note(spec.output)}"
            )
        # A file of a VIP agent consumed by reference (`from_vip`) is not generated
        # here, so no second spec names it — but the bench's folder is first on the
        # include path (`+incdir+.`): a file of that name here is what the VIP's
        # package includes, and an interface of that name is defined twice.
        for agent, names in self.vip_agents():
            for name in names:
                mine = first.get(name.casefold())
                if mine is not None:
                    return (
                        f"'{mine.output}' ({_spec_text(mine, top)}) is also a "
                        f"file of agent '{agent.name}', which this bench "
                        f"consumes by reference (`from_vip`). The VIP's own "
                        f"`{name}` is compiled from the VIP's folder, and this "
                        f"bench's folder comes first on the include path: the "
                        f"two definitions of one name would meet. Rename it."
                    )
        # A class that is NOT named after its file is found by no file name: the
        # register model's basic test is `class reg_test` in `<dut>_reg_test.svh`,
        # and its coverage file holds `<dut>_reg_cg` and `<dut>_reg_cb` too. A test
        # of that name is a second class of it in the tests' package, and in a
        # flat bench — one package for everything — so is a sequence.
        hidden: dict[str, str] = {}
        for spec in specs:
            if spec.template == "reg_test.svh.j2":
                hidden["reg_test"] = spec.output
            elif spec.template == "reg_cov.svh.j2":
                hidden[f"{top}_reg_cg"] = spec.output
                hidden[f"{top}_reg_cb"] = spec.output
        for spec in specs:
            stem, _, ext = spec.output.rpartition(".")
            if ext != "svh" or stem not in hidden:
                continue
            if a_package_per_agent:
                # the register test is in the tests' package, its coverage in the
                # environment's, with the virtual sequences
                here = "test.svh.j2" if stem == "reg_test" else "env_vseq.svh.j2"
                if spec.template != here:
                    continue
            return (
                f"'{stem}' ({_spec_text(spec, top)}) is also the name of a class "
                f"the register model generates, in '{hidden[stem]}': the bench "
                f"would define the class twice in one package. Rename it."
            )
        return None

    def _vip_agent_files(self, agent: AgentConfig, base_ctx: dict) -> list[str]:
        """The file names of an agent consumed by reference (`from_vip`), as its
        VIP generated them: the bench generates none of them."""
        return [
            s.output
            for s in self._agent_source_specs(agent, base_ctx)
            + self._agent_seq_specs(agent, base_ctx)
        ] + [f"{agent.name}_pkg.sv", f"{agent.name}_pkg.f"]

    def _check_no_stale_vip_copy(self, output_dir: Path) -> None:
        """Refuse to generate next to a stale local copy of a referenced VIP agent.

        An agent consumed by reference (`from_vip`) is the VIP's source: the bench's
        filelist chains the VIP's own with `-F`. If the output folder also holds
        that agent's files — a subsystem top always wrote them before #142, and any
        bench does after an agent is switched from declared to `from_vip` — the VIP's
        `<agent>_pkg.sv` is compiled from the VIP's folder, and its `` `include``s
        resolve to the copies HERE: the bench's filelists put `+incdir+.` first and
        the simulator runs in this folder. Simulated (Xcelium 25.09): the package
        came from the VIP, the sequence that ran from the stale copy. Nothing is
        deleted for the user — those files may hold hand-written sections.
        """
        if not output_dir.is_dir():
            return
        for agent, names in self.vip_agents():
            if agent.ref_filelist and Path(agent.ref_filelist).parent.resolve() == (
                output_dir.resolve()
            ):
                continue  # the VIP was generated into this very folder
            stale = sorted({n for n in names if (output_dir / n).exists()})
            if stale:
                raise GenerationError(
                    f"agent '{agent.name}' is consumed by reference (`from_vip`), but "
                    f"{output_dir} holds a generated copy of it:\n  "
                    + "\n  ".join(stale)
                    + f"\nThe bench compiles the VIP's `{agent.name}_pkg.sv`, whose "
                    f"`include`s would resolve to THESE files first (`+incdir+.`, and "
                    f"the simulator runs in this folder) — the VIP's package around a "
                    f"stale copy of its classes. Move anything hand-written in them "
                    f"into the VIP, then delete them and generate again."
                )

    def _check_shared_clock_once(self, path: Path, text: str) -> None:
        """A subsystem top declares and drives the shared `clk` (the top's
        `clock.name`) itself (#140).

        Before that fix it did not when every block was clocked, and the way out
        was to write `logic clk; clkgen #(10) ck (clk);` by hand in a marked region
        of the top. That region is preserved, so after the fix the merged top
        declares the net and the generator twice — a compile error whose message
        points at generated code. Said here instead, with what to remove."""
        if not self.config.subenvs or path.name != f"{self.config.top_name}.sv":
            return
        clk = self.config.clock.name
        ck = "ck" if clk == "clk" else f"ck_{clk}"  # as the template names it
        live = [ln for ln in text.splitlines() if not ln.strip().startswith("//")]
        nets = sum(
            1
            for ln in live
            if re.search(rf"^\s*(logic|wire|bit|reg)\b[^;]*\b{clk}\s*;", ln)
        )
        gens = sum(1 for ln in live if re.search(rf"\b{ck}\s*\(\s*{clk}\s*\)", ln))
        if nets > 1 or gens > 1:
            raise GenerationError(
                f"{path.name}: `{clk}` is declared or driven twice — once by the "
                f"generated top, once in a marked (`pragma quickuvm custom`) region. "
                f"A subsystem top now declares and drives the shared `{clk}` whenever "
                f"its boundary agents or a combinational block need it, so a "
                f"hand-written `logic {clk};` / `clkgen … {ck} ({clk});` (the "
                f"way around the missing clock before this version) is a duplicate: "
                f"remove it from the region and generate again."
            )

    @staticmethod
    def _declared_in(spec: FileSpec) -> set[str]:
        """What `knobs:` declares in the configuration class this file holds:
        the fields, their types and the values of these."""
        c, knobs, names = spec.context, [], set()
        if spec.template == "agent_config.svh.j2":
            knobs = c["agent"].knobs
        elif spec.template in ("env_config.svh.j2", "subenv_top_env_cfg.svh.j2"):
            knobs = c["env_knobs"]
            names = {"test_cfg"} if c["test_knobs"] else set()
        elif spec.template == "test_cfg.svh.j2":
            knobs = c["test_knobs"]
        for k in knobs:
            names |= {k.name, f"{k.name}_e", *k.enum} if k.enum else {k.name}
        return names

    @staticmethod
    def _field_twice(path: Path, text: str, names: Collection[str]) -> str | None:
        """A field declared in the YAML that the class already has, typed by hand in
        its marked section: two declarations of one name do not compile. The user's
        code is never touched, so the generation is refused, with this message."""
        for section, body in extract_user_sections(text).items() if names else ():
            for name in declared_members(body):
                if name in names:
                    return (
                        f"{path.name}, section '{section}', already declares '{name}'. "
                        f"Remove it there, or take the knob out of the YAML."
                    )
        return None

    def _refused_field(self, spec: FileSpec, path: Path) -> str | None:
        """The same of the file as it is on disk, for `status`."""
        text = path.read_text(encoding="utf-8")
        return self._field_twice(path, text, self._declared_in(spec))

    def _check_no_old_clock_net(self, path: Path, text: str) -> None:
        """A top whose clock is NAMED has no net `clk` — but a preserved section may
        still use it: written while the clock had its default name, or while the
        name was dropped. In a port connection an undeclared `clk` is an implicit,
        undriven net: the bench elaborates and that part of it has no clock."""
        cfg = self.config
        net = cfg.clock.name
        if path.name != f"{cfg.top_name}.sv" or net == "clk":
            return
        if cfg.clocks or cfg.resets or (cfg.subenvs and not cfg.has_shared_clock):
            return
        code = re.sub(r'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\\n])*"', " ", text, flags=re.S)
        if re.search(r"\b(?:logic|wire|bit|reg|input)\b[^;=()]*?\bclk\b", code):
            return
        used = re.search(r"[^\n]*(?<![.\w$])clk(?![\w$])[^\n]*", code)
        if used is None:
            return
        raise MergeError(
            f"{path.name}: a marked (`pragma quickuvm custom`) section uses `clk`, "
            f"and this top has no such net: `clock: {{name: {net}}}` names it "
            f"`{net}`. Left alone, `clk` would be an undriven net.\n"
            f"  {used.group(0).strip()}\n"
            f"Write `{net}` there and generate again."
        )

    def _check_clocks_are_connected(self, path: Path, text: str) -> None:
        """Refuse to emit a tb_top whose clock the DUT is not actually on.

        A bench is timed against its clock. If the DUT is not connected to it, every
        transfer is measured against a clock the DUT never sees — the bench elaborates,
        runs, PASSES, and measures nothing. That is the worst outcome this generator can
        produce, so it is a REFUSAL rather than a warning.

        It is reachable because the DUT connection lives inside the `dut_connections`
        PRAGMA, which is hand-written and preserved across regeneration. The known
        path in:
        declare a clock the DUT actually OUTPUTS (an SPI sck) as a normal TB clock, hit
        Xcelium's *E,MULDRN (the clkgen fights the DUT's output driver), and "fix" it by
        deleting the port from the pragma. Elaboration then goes clean — on a phantom
        clock.

        Anchored on `.<name>(<something>)`: an empty `.sck()` is not a connection, and a
        commented-out one is not either.
        """
        # A COMBINATIONAL DUT has no clock port at all — the clock exists only to pace
        # the TB. There is nothing to connect, and nothing to be a phantom OF. (One that
        # DRIVES a clock has ports for it: see `dut_clock_ports`.)
        if not self.config.dut_clock_ports or path.name != (
            f"{self.config.top_name}.sv"
        ):
            return
        start = text.find("pragma quickuvm custom dut_connections begin")
        end = text.find("pragma quickuvm custom dut_connections end")
        if start < 0 or end < 0:
            return
        live = "\n".join(
            ln for ln in text[start:end].splitlines() if not ln.strip().startswith("//")
        )
        for port, c in self.config.dut_clock_ports:
            # Look for the clock NET being USED as a connection — `.<port>(<net>)`
            # — not for a port that happens to share its name. Real RTL almost never
            # does: OpenTitan names it `clk_i`, others `i_clk` or `aclk`. Matching on
            # `.clk(` rejected a perfectly correct bench for every DUT that did not
            # name its port after our net.
            if re.search(rf"\.\w+\s*\([^)]*\b{re.escape(c.name)}\b", live):
                continue
            if c.observed:
                why = (
                    f"'{c.name}' is `source: dut`, so the DUT is its ONLY driver. "
                    f"Unconnected, nothing drives it at all."
                )
            else:
                why = (
                    f"The TB GENERATES '{c.name}', but the DUT never receives it, so "
                    f"it "
                    f"is a PHANTOM clock. If the DUT actually OUTPUTS this clock (an "
                    f"SPI "
                    f"sck, an I2C scl), declare `source: dut` — do not delete the "
                    f"connection to silence *E,MULDRN."
                )
            raise MergeError(
                f"{path.name}: clock '{c.name}' is not connected to the DUT — there is "
                f"no `.{port}({c.name})` inside the `dut_connections` pragma.\n"
                f"{why}\n"
                f"Either way the bench would elaborate, run, and measure NOTHING: "
                f"every "
                f"transfer is timed against a clock the DUT is not on.\n"
                f"Connect it, e.g.  .{port}({c.name})  inside the pragma."
            )

    def _plan(
        self,
        output_path: Path,
        content: str,
        allow_drop: bool = False,
        generated_before: dict[str, str] | None = None,
        declared: Collection[str] = (),
    ) -> str:
        """What *output_path* would hold after this generation: *content* with the
        user's sections of the file on disk merged in. Reads, checks, writes
        nothing — every refusal a generation can make about a file is made here,
        so that all of them come before the first write (see `generate_all`).

        *generated_before* is the record of what was generated in this file's
        sections last time (see :func:`~quick_uvm.merger.merge`); what the merge
        did with it is appended to ``self.section_notes``. Raises
        :class:`~quick_uvm.merger.MergeError` if the merge would be unsafe and
        *allow_drop* is False. *declared*: the names `knobs:` gives to the class of
        this file.
        """
        result = merge(
            output_path,
            content,
            allow_drop=allow_drop,
            generated_before=generated_before,
        )
        merged = result.text
        for kind, names in (
            ("refreshed", result.refreshed),
            ("stale", result.stale),
            ("dropped", result.dropped),
        ):
            self.section_notes.extend((kind, str(output_path), n) for n in names)
        if generated_before is None:
            # Ambiguous only where QuickUVM generates a body: there the one on
            # disk may be an older generated body. Code in a hook that is
            # generated empty is plainly the user's.
            fresh = section_fingerprints(content)
            self.untracked_sections.extend(
                (str(output_path), n) for n in result.preserved if fresh.get(n)
            )

        twice = self._field_twice(output_path, merged, declared)
        if twice is not None:
            raise GenerationError(twice)
        self._check_no_old_clock_net(output_path, merged)
        self._check_clocks_are_connected(output_path, merged)
        self._check_shared_clock_once(output_path, merged)
        return merged

    def _commit(
        self, output_path: Path, merged: str, backup: bool = True
    ) -> tuple[str, str]:
        """Write the text `_plan` returned. Returns (status, output_path_str) where
        status is one of 'created', 'updated', 'unchanged'.

        Before overwriting an existing file a rolling ``<file>.bak.<N>`` copy is
        written (unless *backup* is False), keeping every prior version so any
        regen mishap is recoverable.

        A text file gets the line ends of the platform; one that only a shell or make
        reads always gets LF (`lf_only`), also in place of a copy that has CRLF.
        """
        output_path.parent.mkdir(parents=True, exist_ok=True)

        lf = lf_only(output_path.name)
        if output_path.exists() and output_path.read_text(encoding="utf-8") == merged:
            if not has_wrong_line_ends(output_path):
                return ("unchanged", str(output_path))

        existed = output_path.exists()
        if existed and backup:
            shutil.copy2(output_path, next_backup_path(output_path))
        output_path.write_text(merged, encoding="utf-8", newline="\n" if lf else None)
        return ("updated" if existed else "created", str(output_path))

    # ------------------------------------------------------------------
    # Generate all files
    # ------------------------------------------------------------------

    def _project_names(self) -> set[str]:
        """The project names the headers of this bench's files carry: its own and,
        on a subsystem, its blocks'."""
        names: set[str] = set()
        todo = [self.config]
        while todo:
            cfg = todo.pop()
            names.add(cfg.project.name.strip())
            todo.extend(cfg.subenv_configs.values())
        return names

    def _in_use(
        self, output_dir: Path, here: list[Path], produced: set[str]
    ) -> set[str]:
        """The files of the folder that a filelist in it names, or that such a file
        `include`s: another bench's, or a VIP's that was generated into this folder.

        A file of this configuration (*produced*) is asked only what the user wrote in
        its sections: the rest is about to be, or has just been, written anew. And the
        filelist of a package (`_PACKAGE_LIST`) counts where another list or a manifest
        names it. Alone, it is as much left behind as the files it names: a DUT renamed
        leaves `<dut>_test_pkg.f`, which names all the others. That one counts too where
        the bench still has its configuration, next to this one (`_is_configured`).
        """
        folder = output_dir.resolve()
        there = {p.name: p for p in here}
        used = {name for _, names in self.vip_agents() for name in names}
        todo = sorted(used)
        texts: dict[str, str] = {}

        def text_of(name: str) -> str:
            if name not in texts:
                try:
                    text = there[name].read_text(encoding="utf-8", errors="replace")
                except (OSError, KeyError):
                    text = ""
                if name in produced:
                    text = "\n".join(extract_user_sections(text).values())
                texts[name] = text
            return texts[name]

        for path in here:
            if path.suffix == ".f":
                if (
                    not _PACKAGE_LIST.fullmatch(path.name)
                    or not _PACKAGE_LIST_SECTION.search(text_of(path.name))
                    or path.name.endswith(_TEST_LIST)
                    and path.name not in produced
                    and self._is_configured(path.name.removesuffix(_TEST_LIST))
                ):
                    todo.append(path.name)
            elif path.suffix == ".qvip" and path.name not in produced:
                todo += re.findall(r"^ +filelist: *(\S+)", text_of(path.name), re.M)
        while todo:
            name = todo.pop()
            text = re.sub(r"//.*|^[ \t]*#.*", "", text_of(name), flags=re.M)
            if name.endswith(".f"):
                named = []
                for word in text.split():
                    if word[0] in "-+":
                        continue
                    path = Path(os.path.normpath(folder / word.strip("\"'")))
                    if path.parent == folder:
                        named.append(path.name)
            else:
                named = re.findall(r'`include\s+"([^"/]+)"', text)
            for one in named:
                if one in there and one not in used:
                    used.add(one)
                    todo.append(one)
        return used

    def _is_configured(self, dut: str) -> bool:
        """Whether another configuration of the project, in the folder of this one, is
        the bench of `dut`: two benches generated into one folder, not one renamed."""
        own = self.config.source_path
        if own is None:
            return False
        projects = self._project_names()
        for path in sorted(own.parent.glob("*.y*ml")):
            try:
                if path.samefile(own) or dut.encode() not in path.read_bytes():
                    continue
                data = read_config_file(path).data
            except (OSError, ConfigFileError):
                continue
            match data:
                case {"dut": {"name": str(name)}, "project": {"name": str(project)}}:
                    if name == dut and project.strip() in projects:
                        return True
        return False

    def leftover_files(
        self,
        output_dir: Path,
        produced: set[str],
        record: dict[str, dict[str, str]] | None,
    ) -> list[tuple[str, list[str], bool]]:
        """(file, sections, known?) of what an EARLIER configuration generated here,
        this one does not, and holds code that is not the one QuickUVM wrote.

        An agent renamed in the YAML gets new files, with the default bodies: the
        code written in the old `<agent>_driver.svh` stayed there, in a file this bench
        no longer compiles, and nothing said so. A file is looked at when its header
        says its own name, and the project of this configuration or of one of its
        blocks: another project's bench in the same folder is not spoken of, nor a
        file that has no header (the filelists). Nor one that is in use (`_in_use`).

        What is left may still be another bench's of the same project, whose filelists
        this one has replaced: the notes must say so. A body that is still the one
        QuickUVM wrote (*record*) is not the user's. Where the record has no entry for
        the file (a folder generated before the record existed, a file that 1.12 or
        older took out of it, one with nothing but empty sections) and the section is
        one QuickUVM fills, the two cannot be told apart, and `known` is False.
        """
        found: list[tuple[str, list[str], bool]] = []
        projects = self._project_names()
        try:
            here = sorted(Path(output_dir).iterdir())
        except OSError:
            return found
        # a body QuickUVM wrote in the section of that name of any file here
        written: dict[str, set[str]] = {}
        for sections in (record or {}).values():
            for section, mark in sections.items():
                written.setdefault(section, set()).add(mark)
        for path in here:
            if path.name in produced or path.suffix not in _HEADER_SUFFIXES:
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            header = _header(text)
            if (
                header is None
                or header[1] not in projects
                or not _is_name_of(header[0], path.name)
            ):
                continue
            recorded = path.name in (record or {})
            mine = [
                name
                for name, body in extract_user_sections(text).items()
                if fingerprint(body) not in written.get(name, ())
                and not _DEFAULT_BODY.fullmatch(body)
                # comments alone: an example QuickUVM wrote there, most often
                and (recorded or re.sub(r"//.*", "", body).strip())
            ]
            if mine:
                known = recorded or not any(_is_filled(name) for name in mine)
                found.append((path.name, mine, known))
        if found:
            used = self._in_use(Path(output_dir), here, produced)
            found = [one for one in found if one[0] not in used]
        return found

    def anything_generated(self, output_dir: Path) -> bool:
        """Is any file of this configuration in `output_dir`?"""
        out_dir = Path(output_dir)
        self._output_dir = out_dir  # F2': relative -F path for VIP filelists
        return any(
            (out_dir / spec.output).exists() for spec in self.files_to_generate()
        )

    def status(self, output_dir: Path) -> Iterator[StatusEntry]:
        """The files of `output_dir` a regeneration would not find as it writes them,
        in the order it writes them, then the ones an earlier configuration left. A
        file that needs no word has no entry. Lazy: a caller may stop at the first
        one it cannot accept."""
        out_dir = Path(output_dir)
        self._output_dir = out_dir
        record = read_sections_record(out_dir)
        specs = self.files_to_generate()
        for spec in specs:
            dest = out_dir / spec.output
            if not dest.exists():
                yield StatusEntry(spec.output, "missing")
                continue
            new = self.render(spec)
            try:
                if spec.template == "dut.sv.j2" and is_users_design(dest):
                    yield StatusEntry(spec.output, "design")
                    continue
                found = analyze(
                    dest, new, None if record is None else record.get(spec.output, {})
                )
                broken = found is None or found.marker_errors  # no sections to read
                refused = "" if broken else self._refused_field(spec, dest) or ""
            except UnicodeDecodeError as exc:
                yield StatusEntry(spec.output, "unreadable", error=not_utf8(dest, exc))
                continue
            except OSError as exc:  # no permission, or held by another program
                yield StatusEntry(spec.output, "unreadable", error=not_read(dest, exc))
                continue
            if found is not None and not found.clean:
                yield StatusEntry(spec.output, "differs", found=found, refused=refused)
        produced = {spec.output for spec in specs}
        for name, sections, yours in self.leftover_files(out_dir, produced, record):
            yield StatusEntry(name, "leftover", sections=sections, yours=yours)

    def manifest(self, output_dir: Path | None = None) -> dict:
        """Machine-readable map of config ELEMENT → generated files, for per-item
        incremental regen and QuickUVM Architect's decorations. Grouped by
        `FileSpec.owner`; the `aggregate` group is the whole-config files that must
        be co-regenerated on any structural add/remove/rename. When `output_dir` is
        given (default ./tb), each file carries an on-disk `exists` flag."""
        out_dir = Path(output_dir) if output_dir is not None else Path("tb")
        # Set for F2' relative `-F` paths in referenced-VIP filelists (as `list` does).
        self._output_dir = out_dir
        groups: dict[str, list[str]] = {}
        for spec in self.files_to_generate():
            groups.setdefault(spec.owner, []).append(spec.output)
        elements = [
            {
                "owner": owner,
                "files": [{"file": f, "exists": (out_dir / f).exists()} for f in files],
            }
            for owner, files in groups.items()
        ]
        return {
            "version": __version__,
            "layout": self.config.layout,
            "kind": self.config.kind,
            "output_dir": str(out_dir),
            "elements": elements,
        }

    def generate_all(
        self,
        output_dir: Path,
        dry_run: bool = False,
        only: str | Iterable[str] | None = None,
        allow_drop: bool = False,
        backup: bool = True,
    ) -> list[tuple[str, str]]:
        """Render and write every file.  Returns list of (status, path).

        `only` scopes generation to one or more output filenames (a str or an
        iterable of str); everything else is skipped. Propagates
        :class:`~quick_uvm.merger.MergeError` from any file whose merge would be
        unsafe (caller decides how to surface it).

        All or nothing, as far as a refusal goes: every file is rendered, merged
        and checked BEFORE the first one is written, so a generation that is
        refused — for any file — leaves the folder and its record exactly as they
        were. (It used to write file by file, and stop at the one it refused: the
        files before it were already replaced.)

        A status of its own, ``kept``: the DUT's file when it is not the generated
        stub (#136, `is_users_design`). It is not rendered, merged or written, and
        the record keeps what was last generated in the stub that was there.
        """
        results: list[tuple[str, str]] = []
        self._output_dir = Path(output_dir)
        only_set = {only} if isinstance(only, str) else (set(only) if only else None)
        # Before anything is read or written: a stale local copy of a referenced VIP
        # agent stops the generation, and must leave the folder — and its record —
        # exactly as they were.
        self._check_no_stale_vip_copy(Path(output_dir))
        # What was generated in each marked section last time: it is what lets an
        # untouched generated body follow the configuration (merger.merge).
        _check_record_is_read(output_dir)
        before = read_sections_record(Path(output_dir))
        record: dict[str, dict[str, str]] = dict(before or {})
        self.section_notes = []
        self.untracked_sections = []
        self.leftovers = []
        specs = self.files_to_generate()
        # Never one file for two definitions (#129, #138) — asked before the first
        # write, so a refused run leaves the folder as it was.
        clash = self.definition_clash(specs)
        if clash is not None:
            raise GenerationError(clash)
        produced = {spec.output for spec in specs}
        # ---- plan: read, merge, check. Nothing is written in this loop, and
        # every refusal about a file is raised from it.
        planned: list[tuple[FileSpec, str, str | None]] = []
        try:
            for spec in specs:
                if only_set is not None and spec.output not in only_set:
                    continue
                path = output_dir / spec.output
                if spec.template == "dut.sv.j2" and is_users_design(path):
                    planned.append((spec, "", None))
                    continue
                content = self.render(spec)
                try:
                    merged = self._plan(
                        path,
                        content,
                        allow_drop=allow_drop,
                        generated_before=(
                            None if before is None else before.get(spec.output, {})
                        ),
                        declared=self._declared_in(spec),
                    )
                except UnicodeDecodeError as exc:
                    raise GenerationError(not_utf8(path, exc)) from exc
                except OSError as exc:
                    said = f"{not_read(path, exc)}. Nothing was written."
                    raise GenerationError(said) from exc
                planned.append((spec, content, merged))
        except BaseException:
            # the notes are of merges that were planned and never made
            self.section_notes = []
            self.untracked_sections = []
            raise
        # ---- commit
        try:
            for spec, content, text in planned:
                path = output_dir / spec.output
                if text is None:
                    # the user's design. The record is left as it is: what was
                    # last generated in the stub is still what tells an untouched
                    # body from an edited one, should that stub come back
                    results.append(("kept", str(path)))
                    continue
                if dry_run:
                    status = "dry-run"
                else:
                    status, _ = self._commit(path, text, backup)
                record[spec.output] = section_fingerprints(content)
                results.append((status, str(path)))
        finally:
            # Also when a write fails half way (a full disk, a locked file): the
            # record must describe the files that WERE written. A file this
            # configuration no longer generates stays in it for as long as it is in
            # the folder: what QuickUVM wrote there is what tells the user's code in
            # it from ours (`leftover_files`), now and if the file comes back.
            if not dry_run and (results or before is not None):
                record = {
                    n: s
                    for n, s in record.items()
                    if n in produced or (Path(output_dir) / n).is_file()
                }
                _write_sections_record(Path(output_dir), record)
        if only_set is None:
            self.leftovers = self.leftover_files(Path(output_dir), produced, before)
        return results
