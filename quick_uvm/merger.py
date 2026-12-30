"""
Merger — preserves user-written code inside pragma sections during regeneration.

Pragma format (UVMF-inspired):
    // pragma quickuvm custom <section_name> begin
    ... user code ...
    // pragma quickuvm custom <section_name> end

The marker comment may use ``//`` (SystemVerilog/C) or ``#`` (filelists, Makefiles,
shell), matching UVMF which supports both.

A marker is a comment line of its own. Its SPACING is free — a trailing blank or
tab, no blank after ``//``, two blanks or a tab between the words are the marker
still, as a hand or a formatter leaves them — and its words are not.

Safety contract (fail-closed, modelled on UVMF's ``regen.py``):
  * Markers are validated before any merge: unbalanced, mismatched, nested or
    duplicate sections raise :class:`MergeError` *before* anything is written.
  * So does a line that reads like a marker and is not one (``Pragma``, one word
    mistyped, text before or after it on the line, a marker quoted in a
    comment). Such a line used to be plain text to the validation while the
    section it was meant to fence went unseen — its body rewritten as if nobody
    had written it, exit 0 — or was cut short at the quoted marker. What this
    does NOT see: two words mistyped or run together (``pragma_quickuvm``), a
    marker in another kind of comment (``/* */``, ``//!``, ``--``).
  * If the existing file holds hand-written code in a section that the freshly
    rendered template no longer emits, that code is *orphaned*.  By default this
    raises :class:`MergeError` ("potential loss of hand edits").  The caller must
    pass ``allow_drop=True`` to proceed past it.

Generated bodies (what tells "untouched" from "edited"):
  Some sections ship a generated DEFAULT body — the DUT instance in ``tb_top.sv``,
  the predictor stub — and that body follows the configuration. Comparing the
  body on disk with the freshly rendered default is not enough: a default
  generated for an OLDER configuration differs from the new one exactly as a
  hand edit does, so it used to be carried over verbatim (an agent added later
  was never connected to the DUT, exit 0). :func:`merge` therefore takes the
  fingerprints of what was generated in each section the last time
  (``generated_before``, kept by the generator in ``quickuvm_sections.json``):
  a body that still carries its fingerprint was never edited, and the new
  default flows through. Without a record nothing changes — the body is kept.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

# Per-section capture (preserves the body bytes exactly for round-tripping).
#   Group 1: the begin marker line (including its trailing newline)
#   Group 2: section name
#   Group 3: body between begin/end
#   Group 4: the end marker
#
# The two patterns below are ONE spelling of a marker (`_WORDS`), read two ways.
# They were written apart, and disagreed: the validation took a begin marker with
# a trailing blank for a marker, the capture did not, so the file was "well
# formed" and its section was not there — the body went with the next generation.
_LEAD = r"(?://|#)"
_WORDS = r"[ \t]*pragma[ \t]+quickuvm[ \t]+custom[ \t]+"
_SECTION_RE = re.compile(
    rf"({_LEAD}{_WORDS}(\S+)[ \t]+begin[ \t]*\r?\n)"
    r"(.*?)"
    rf"({_LEAD}{_WORDS}\2[ \t]+end(?!\S)[ \t]*)",
    re.DOTALL,
)

# Single-marker matcher used for line-by-line structural validation. The lines
# are split on "\n" alone and may end in blanks and tabs only, as the capture
# reads them: `str.splitlines()` and a closing `\s*` took a form feed, a no-break
# space or U+2028 after `begin` for the end of a marker line, which the capture
# did not — "well formed", and the section not there.
_MARKER_RE = re.compile(rf"^\s*{_LEAD}{_WORDS}(\S+)[ \t]+(begin|end)[ \t]*\r?$")

# A line that is not a marker and reads like one, three ways:
#   - a comment line that opens with the marker's first two words, in any case
#     and with any spacing (`// Pragma quickuvm …`, `//pragma quickuvm custm …`);
#   - the whole shape of a marker anywhere in a line, in any case and spacing —
#     everything the capture could take for one, and more: text before it, a
#     marker quoted in a comment or in a string, `///`;
#   - a comment line of a marker's five words where ONE of the first three is
#     mistyped (`// pragam quickuvm custom x begin`).
# A line that merely mentions the words — `$display("# pragma quickuvm …")`,
# `// see the docs on pragma quickuvm sections` — is none of these.
_NEAR_OPENS_RE = re.compile(r"^\s*(?://|#)\s*pragma\s+quickuvm", re.IGNORECASE)
_NEAR_SHAPE_RE = re.compile(
    r"(?://|#)\s*pragma\s+quickuvm\s+custom\s+\S+\s+(?:begin|end)(?!\S)",
    re.IGNORECASE,
)
_NEAR_TYPO_RE = re.compile(
    r"^\s*(?://|#)\s*(\S+)\s+(\S+)\s+(\S+)\s+\S+\s+(?:begin|end)\s*$",
    re.IGNORECASE,
)


def _reads_like_a_marker(line: str) -> bool:
    """Is *line*, which is not a marker, one written wrong?"""
    if _NEAR_OPENS_RE.search(line) or _NEAR_SHAPE_RE.search(line):
        return True
    m = _NEAR_TYPO_RE.match(line)
    if not m:
        return False
    words = ("pragma", "quickuvm", "custom")
    return sum(got.lower() == word for got, word in zip(m.groups(), words)) >= 2


def has_marker_lines(content: str) -> bool:
    """Does *content* hold a marker, or a line that reads like one?

    What makes a file one of QuickUVM's rather than the user's own (the DUT's
    file, `generator.is_users_design`): the same lines `validate_markers` judges.
    """
    return any(
        _MARKER_RE.match(line) or _reads_like_a_marker(line)
        for line in content.split("\n")
    )


class MergeError(Exception):
    """Raised when a merge would be unsafe (malformed markers or orphaned code)."""


@dataclass
class MergeResult:
    """Outcome of merging saved user sections into freshly rendered content."""

    text: str
    preserved: list[str] = field(default_factory=list)  # user code carried over
    created: list[str] = field(default_factory=list)  # new sections (no saved code)
    orphaned: list[str] = field(default_factory=list)  # saved code with no new home
    # With a record of what was generated last time (``generated_before``):
    #   refreshed — a generated body, never edited, replaced by the new default
    #   stale     — an EDITED body kept, while the generated default has changed
    #   dropped   — a generated body, never edited, whose section no longer exists
    refreshed: list[str] = field(default_factory=list)
    stale: list[str] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Structural validation
# ---------------------------------------------------------------------------


def validate_markers(content: str) -> list[str]:
    """Return a list of human-readable errors describing malformed pragma markers.

    Detects: a ``begin`` with no matching ``end`` (e.g. a deleted end marker), a
    stray ``end``, a name mismatch between begin/end, nested sections, a
    section name used more than once in the same file, and a line that reads
    like a marker and is not one.  An empty list means the markers are
    well-formed.
    """
    errors: list[str] = []
    open_name: str | None = None
    open_line = 0
    seen: set[str] = set()

    for lineno, line in enumerate(content.split("\n"), start=1):
        m = _MARKER_RE.match(line)
        if not m:
            if _reads_like_a_marker(line):
                shown = line.strip()
                if len(shown) > 80:
                    shown = shown[:77] + "..."
                errors.append(
                    f"line {lineno}: reads like a marker and is not one "
                    f"({shown!r}) — a marker is a comment line of its own, "
                    f"'// pragma quickuvm custom <name> begin' or '... end', "
                    f"with nothing else on the line"
                )
            continue
        name, kind = m.group(1), m.group(2)
        if kind == "begin":
            if open_name is not None:
                errors.append(
                    f"line {lineno}: section '{name}' opened inside still-open "
                    f"section '{open_name}' (nested pragmas are not allowed)"
                )
            else:
                open_name, open_line = name, lineno
        else:  # end
            if open_name is None:
                errors.append(
                    f"line {lineno}: 'end' for section '{name}' has no matching 'begin'"
                )
            elif name != open_name:
                errors.append(
                    f"line {lineno}: 'end {name}' does not match open section "
                    f"'{open_name}' (opened line {open_line})"
                )
                open_name = None
            else:
                if name in seen:
                    errors.append(
                        f"line {lineno}: section '{name}' appears more than once "
                        f"in this file (names must be unique per file)"
                    )
                seen.add(name)
                open_name = None

    if open_name is not None:
        errors.append(
            f"section '{open_name}' (opened line {open_line}) has no matching 'end' "
            f"marker — its contents cannot be safely preserved"
        )
    return errors


# ---------------------------------------------------------------------------
# Extraction / injection
# ---------------------------------------------------------------------------


def _all_sections(content: str) -> dict[str, str]:
    """Return {section_name: body} for every pragma block, including empty ones."""
    return {m.group(2): m.group(3) for m in _SECTION_RE.finditer(content)}


def fingerprint(body: str) -> str:
    """Stable fingerprint of a section body; ``""`` for an empty one.

    Computed on the text as Python reads it (``\n`` line ends), so the same body
    has the same fingerprint on every platform.
    """
    if not body.strip():
        return ""
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def section_fingerprints(generated_content: str) -> dict[str, str]:
    """Return {section_name: fingerprint} of the DEFAULT bodies in a fresh render."""
    return {n: fingerprint(b) for n, b in _all_sections(generated_content).items()}


def _untouched(name: str, body: str, generated_before: Mapping[str, str]) -> bool:
    """Is *body* exactly what the generator wrote into section *name* last time?"""
    before = generated_before.get(name)
    return bool(before) and fingerprint(body) == before


def _default_changed(
    name: str, default: str, generated_before: Mapping[str, str] | None
) -> bool:
    """Is *default* another body than the one generated for *name* last time?"""
    if generated_before is None:
        return False
    return generated_before.get(name, "") != fingerprint(default)


def extract_user_sections(content: str) -> dict[str, str]:
    """Return {section_name: body} for pragma blocks whose body is non-empty.

    Empty / whitespace-only sections are ignored (they carry no user code).
    """
    return {n: b for n, b in _all_sections(content).items() if b.strip()}


def inject_user_sections(content: str, sections: dict[str, str]) -> str:
    """Replace pragma region bodies in *content* with saved user *sections*."""
    if not sections:
        return content

    def _replacer(m: re.Match) -> str:
        name = m.group(2)
        if name in sections:
            return m.group(1) + sections[name] + m.group(4)
        return m.group(0)

    return _SECTION_RE.sub(_replacer, content)


# ---------------------------------------------------------------------------
# Merge
# ---------------------------------------------------------------------------


def merge(
    existing_path: Path,
    generated_content: str,
    *,
    allow_drop: bool = False,
    generated_before: Mapping[str, str] | None = None,
) -> MergeResult:
    """Merge saved user sections from *existing_path* into *generated_content*.

    If *existing_path* does not exist, the generated content is returned as-is.

    *generated_before* maps section name -> :func:`fingerprint` of the body the
    generator wrote there on the previous run. A body that still matches it was
    never edited: the new default replaces it (``refreshed``), or it goes with a
    section that no longer exists (``dropped``) instead of being reported as
    orphaned user code. A body that does NOT match is the user's and is kept as
    before — reported ``stale`` when the generated default has changed since. The
    record leaves out the sections that were generated empty.
    Without a record (``None``) the behaviour is the historical one: any body that
    differs from the new default is kept.

    Raises :class:`MergeError` if the existing file has malformed markers, or if
    it holds hand-written code in a section the new template no longer emits and
    ``allow_drop`` is False.
    """
    if not existing_path.exists():
        return MergeResult(
            text=generated_content,
            created=list(_all_sections(generated_content).keys()),
        )

    existing = existing_path.read_text(encoding="utf-8")

    errors = validate_markers(existing)
    if errors:
        raise MergeError(
            f"Malformed pragma markers in {existing_path}:\n  " + "\n  ".join(errors)
        )

    existing_sections = _all_sections(existing)
    new_sections = _all_sections(generated_content)

    known = generated_before or {}
    inject: dict[str, str] = {}
    preserved: list[str] = []
    orphaned: list[str] = []
    refreshed: list[str] = []
    stale: list[str] = []
    dropped: list[str] = []

    for name, body in existing_sections.items():
        if not body.strip():
            continue  # nothing to preserve
        untouched = _untouched(name, body, known)
        if name in new_sections:
            # Only carry over genuine user edits, not an unchanged default body.
            if body == new_sections[name]:
                continue
            if untouched:
                # The default generated last time, never edited: the configuration
                # (or the generator) changed what belongs here, so the new default
                # flows through.
                refreshed.append(name)
                continue
            inject[name] = body
            preserved.append(name)
            if _default_changed(name, new_sections[name], generated_before):
                stale.append(name)
        elif untouched:
            dropped.append(name)  # generated, never edited: nothing of the user's
        else:
            orphaned.append(name)

    created = [n for n in new_sections if n not in existing_sections]

    if orphaned and not allow_drop:
        raise MergeError(
            f"Potential loss of hand edits in {existing_path}:\n  "
            + "\n  ".join(
                f'section "{n}" has no home in the regenerated file' for n in orphaned
            )
            + "\n  Rename/restore the section, or pass allow_drop=True "
            "(CLI: --allow-drop) to proceed: the section is then dropped, and "
            "the file as it is now kept as a `.bak` unless backups are off."
        )

    text = inject_user_sections(generated_content, inject)
    return MergeResult(
        text=text,
        preserved=preserved,
        created=created,
        orphaned=orphaned,
        refreshed=refreshed,
        stale=stale,
        dropped=dropped,
    )


def list_modified_sections(existing_path: Path) -> list[str]:
    """Return names of user sections that contain non-default (user-written) code."""
    if not existing_path.exists():
        return []
    content = existing_path.read_text(encoding="utf-8")
    return list(extract_user_sections(content).keys())


# ---------------------------------------------------------------------------
# Status analysis
# ---------------------------------------------------------------------------


def lf_only(name: str) -> bool:
    """Is this generated file read by a shell or by make alone? They take a carriage
    return for a character of the last word of the line, so a bench generated on Windows
    and copied to the machine with the simulator started it without one option."""
    return name == "Makefile" or name.endswith(".sh")


def has_wrong_line_ends(path: Path) -> bool:
    """A file for a shell or make that has CRLF: a regeneration writes it with LF."""
    return lf_only(path.name) and b"\r\n" in path.read_bytes()


@dataclass
class FileStatus:
    """How an on-disk file relates to what the generator would now produce."""

    marker_errors: list[str] = field(default_factory=list)  # malformed pragmas
    user_modified: list[str] = field(default_factory=list)  # edited fenced sections
    orphaned: list[str] = field(default_factory=list)  # user code with no new home
    structure_changed: bool = False  # non-fenced content differs from a fresh render
    # With the record of what was generated last time:
    refreshable: list[str] = field(default_factory=list)  # generated body, new default
    stale: list[str] = field(default_factory=list)  # edited, and the default changed
    emptied: list[str] = field(default_factory=list)  # empty here, a body is generated
    wrong_line_ends: bool = False  # CRLF in a file for a shell or make

    @property
    def clean(self) -> bool:
        return not (
            self.marker_errors
            or self.user_modified
            or self.orphaned
            or self.structure_changed
            or self.refreshable
            or self.emptied
            or self.wrong_line_ends
        )


def _skeleton(content: str) -> str:
    """Return *content* with every fence body blanked, to compare non-user regions.

    The markers stay as they are written: one that is spaced another way than the
    template's is a difference a regeneration writes over, and `status` says so."""
    return _SECTION_RE.sub(lambda m: m.group(1) + m.group(4), content)


def analyze(
    existing_path: Path,
    generated_content: str,
    generated_before: Mapping[str, str] | None = None,
) -> FileStatus | None:
    """Classify an existing file against freshly rendered *generated_content*.

    With *generated_before* (see :func:`merge`) a body the generator wrote and
    nobody edited is not counted as a user edit: it is ``refreshable`` when the
    default has changed, and not ``orphaned`` when its section is gone.

    Returns None if the file does not exist yet.  Distinguishes genuine user
    edits (``user_modified``) from code that would be lost (``orphaned``), and
    flags when the generated (non-fenced) regions differ from a fresh render
    (``structure_changed`` — i.e. an out-of-band hand edit or a template change
    that a regen would overwrite).
    """
    if not existing_path.exists():
        return None

    existing = existing_path.read_text(encoding="utf-8")
    marker_errors = validate_markers(existing)
    if marker_errors:
        # Cannot trust section extraction on a malformed file.
        return FileStatus(marker_errors=marker_errors)

    existing_sections = _all_sections(existing)
    new_sections = _all_sections(generated_content)

    known = generated_before or {}
    differing = [
        n
        for n, b in existing_sections.items()
        if b.strip() and n in new_sections and b != new_sections[n]
    ]
    refreshable = [n for n in differing if _untouched(n, existing_sections[n], known)]
    user_modified = [n for n in differing if n not in refreshable]
    stale = [
        n
        for n in user_modified
        if _default_changed(n, new_sections[n], generated_before)
    ]
    orphaned = [
        n
        for n, b in existing_sections.items()
        if b.strip() and n not in new_sections and not _untouched(n, b, known)
    ]
    emptied = [
        n
        for n, b in existing_sections.items()
        if not b.strip() and new_sections.get(n, "").strip()
    ]
    structure_changed = _skeleton(existing) != _skeleton(generated_content)

    return FileStatus(
        user_modified=user_modified,
        orphaned=orphaned,
        structure_changed=structure_changed,
        refreshable=refreshable,
        stale=stale,
        emptied=emptied,
        wrong_line_ends=has_wrong_line_ends(existing_path),
    )
