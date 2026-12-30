"""
Configuration files — read, and extended by one test.

What stands between the bytes of a YAML file and the data the models validate: its
encoding, a key written twice, a syntax error said with its line. The other way
round, the one edit QuickUVM makes to a file the user wrote (`add-test`).
"""

from __future__ import annotations

import codecs
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

import yaml


class ConfigFileError(ValueError):
    """A configuration file that cannot be read as one mapping of keys."""


@dataclass
class ConfigFile:
    """A YAML file as it was read: its data, its text, and how to write it back."""

    path: Path
    data: Any
    text: str  # without a byte-order mark, line ends as they are in the file
    encoding: str
    bom: bytes = b""
    notes: list[str] = field(default_factory=list)  # worth telling the user

    @cached_property
    def root(self) -> yaml.Node | None:
        """The composed document: where each key stands."""
        return yaml.compose(self.text, Loader=yaml.SafeLoader)

    def encode(self, text: str) -> bytes:
        """`text` in the encoding, and with the byte-order mark, of the file."""
        return self.bom + text.encode(self.encoding)


# ---------------------------------------------------------------------------
# Encoding
# ---------------------------------------------------------------------------

_BOMS = (
    (codecs.BOM_UTF8, "utf-8"),
    (codecs.BOM_UTF16_LE, "utf-16-le"),  # what PowerShell 5 writes with `>`
    (codecs.BOM_UTF16_BE, "utf-16-be"),
)


# What stands after a word in the code page: closing quotes, a no-break space, dashes,
# an ellipsis, a raised sign.
_AFTER_A_WORD = "…‘’“”–—™›\u00a0ª«®°²³·¹º»".encode("cp1252")


def _is_damaged_utf8(raw: bytes) -> bool:
    """Whether bytes that are not all UTF-8 are a UTF-8 file with a damaged character,
    rather than a file in the Windows code page.

    A UTF-8 character is, in the code page, an accented letter and signs: `é` is `Ã©`.
    Nobody writes that, so one is enough. Except where the signs may stand after a word:
    `« vérifié\u00a0»`, `«È»` and `2 ×\u00a08` hold, by accident, a character of an
    alphabet that is not the one of the text, and that says nothing. Is it a character
    of Europe (`Š`, `à`), its neighbours tell: before a letter, or after a small one, it
    is UTF-8. Alone (`à`), it weighs as much as one damaged byte. A character of another
    alphabet needs the majority: two capitals of Czech or Polish side by side, in the
    code page 1250, are one by accident (`ČÍŽEK`, `ŁÓŻKO`).
    """
    text = raw.decode("utf-8", "surrogateescape")
    damaged = possible = exotic = other = 0
    for found in re.finditer(r"[^\x00-\x7f]", text):
        char, at = found[0], found.start()
        if "\udc80" <= char <= "\udcff":  # a byte that is no UTF-8
            damaged += 1
            continue
        common = char <= "\u00ff" or "\u0370" <= char <= "\u03ff"  # à, «, µ, λ
        european = common or char <= "\u017f" or char in "ȘșȚț"
        if char.encode()[1:].strip(_AFTER_A_WORD):
            if european or char > "\u07ff":
                return True
            exotic += 1
        if not european:
            other += 1
            continue
        before, after = text[max(at - 1, 0) : at], text[at + 1 : at + 2]
        if re.fullmatch("[a-z]", before):
            return True
        # the bytes of Âş, Ăş and Îş in Romanian's own code page, 1250: `Îşi`, `CĂŞTIG`
        if char in "ªºΪκ" or (char in "êú" and not re.fullmatch("[a-z]", after)):
            continue
        if re.fullmatch("[A-Za-z]", after):
            return True
        possible += common
    return possible >= damaged or (exotic > 0 and other > damaged)


def _word_at(raw: bytes, at: int, encoding: str) -> str:
    """The word that holds the byte `at`, as `encoding` reads it. A byte that is no
    character there is written as its number, `\\xe9`."""
    before = re.search(rb"[^ \t\r\n]*\Z", raw[:at])
    after = re.match(rb"[^ \t\r\n]*", raw[at:])
    assert before and after  # an empty match at the least
    return (before[0] + after[0]).decode(encoding, "backslashreplace")


def _decode(raw: bytes, path: Path) -> tuple[str, str, bytes, list[str]]:
    """(text, encoding, byte-order mark, notes) of a configuration file.

    A YAML file is UTF-8, whatever the machine: read with the locale's encoding, as it
    was, the same file gave another author's name on Windows, or none at all. One that
    is not UTF-8 was saved by an editor in the Windows code page. It is read as that,
    since on Windows it always was, and said, since the code page is a guess. Not a
    UTF-8 file with a damaged character: read in the code page every other accented
    letter of it would come out wrong.
    """
    for bom, encoding in _BOMS:
        if raw.startswith(bom):
            body = raw[len(bom) :]
            try:
                return body.decode(encoding), encoding, bom, []
            except UnicodeDecodeError as exc:
                if encoding == "utf-8":
                    raise _damaged(raw, exc.start + len(bom), path) from exc
                raise ConfigFileError(
                    f"{path.name} starts as {encoding.upper()} and is not: "
                    f"{exc.reason} at byte {exc.start + len(bom)}. Save it as UTF-8."
                ) from exc
    try:
        return raw.decode("utf-8"), "utf-8", b"", []
    except UnicodeDecodeError as exc:
        bad = exc.start
    if _is_damaged_utf8(raw):
        raise _damaged(raw, bad, path)
    line = raw.count(b"\n", 0, bad) + 1
    try:
        text = raw.decode("cp1252")
    except UnicodeDecodeError:
        raise ConfigFileError(
            f"{path.name} is not a UTF-8 file (line {line} has a byte that is no "
            f"UTF-8 character). Save it as UTF-8 in your editor."
        ) from None
    word = _word_at(raw, bad, "cp1252")
    # a no-break space alone would be shown as nothing between two quotes
    given = f"`{word}`" if word.strip() else f"a blank (U+{ord(word[0]):04X})"
    note = (
        f"{path.name} is not a UTF-8 file: it is read as Windows-1252, which gives "
        f"{given} on line {line}. Save it as UTF-8 in your editor, so that every "
        f"tool reads the same."
    )
    return text, "cp1252", b"", [note]


def _damaged(raw: bytes, bad: int, path: Path) -> ConfigFileError:
    """What to say of a UTF-8 file with a byte that is no UTF-8 character."""
    line = raw.count(b"\n", 0, bad) + 1
    word = _word_at(raw, bad, "utf-8").removeprefix("\ufeff")
    return ConfigFileError(
        f"line {line}: `{word}` has the byte \\x{raw[bad]:02x}, which is no UTF-8 "
        f"character, and {path.name} is a UTF-8 file. Type that character again and "
        f"save the file as UTF-8."
    )


# ---------------------------------------------------------------------------
# YAML
# ---------------------------------------------------------------------------


_KINDS = {"timestamp": "a date", "int": "a whole number", "float": "a number"}


class _Loader(yaml.SafeLoader):
    """`yaml.SafeLoader`, less one YAML 1.1 surprise: `7:0` is text, not 420 (the
    number in base 60), so that `width: 7:0` is refused as what was written. And what
    cannot be read as the date or number it looks like (`2020-13-45`) says its line."""

    def construct_object(self, node: yaml.Node, deep: bool = False) -> Any:
        try:
            return super().construct_object(node, deep=deep)
        except (ValueError, OverflowError) as exc:
            word = node.value if isinstance(node, yaml.ScalarNode) else "a value"
            kind = node.tag.rpartition(":")[2]
            raise yaml.constructor.ConstructorError(
                None,
                None,
                f"`{word}` is read as {_KINDS.get(kind, kind)} and is none ({exc}). "
                f"If it is a text, write it in quotes",
                node.start_mark,
            ) from exc

    def _number(self, node: yaml.ScalarNode, plain: Any) -> Any:
        return node.value if ":" in node.value else plain(self, node)

    def construct_yaml_int(self, node: yaml.ScalarNode) -> Any:
        return self._number(node, yaml.SafeLoader.construct_yaml_int)

    def construct_yaml_float(self, node: yaml.ScalarNode) -> Any:
        return self._number(node, yaml.SafeLoader.construct_yaml_float)


_Loader.add_constructor("tag:yaml.org,2002:int", _Loader.construct_yaml_int)
_Loader.add_constructor("tag:yaml.org,2002:float", _Loader.construct_yaml_float)


def _mappings(node: yaml.Node, seen: set[int]) -> Iterator[yaml.MappingNode]:
    """Every mapping of a composed document, once (an alias is the node it names)."""
    todo = [node]
    while todo:
        n = todo.pop()
        if id(n) in seen:
            continue
        seen.add(id(n))
        if isinstance(n, yaml.MappingNode):
            yield n
            todo.extend(v for _, v in n.value)
        elif isinstance(n, yaml.SequenceNode):
            todo.extend(n.value)


def _refuse_repeated_keys(loader: _Loader, root: yaml.Node) -> None:
    """A key written twice in one block is refused: YAML forbids it, and PyYAML keeps
    the last one, so the first `agents:` of a file with two was not generated, exit 0.

    Asked of the composed document, before a merge key (`<<`) is folded in: a key that
    overrides a merged one is written once.
    """
    repeated: list[tuple[int, str]] = []
    for mapping in _mappings(root, set()):
        first: dict[Any, int] = {}
        for key, value in mapping.value:
            if not isinstance(key, yaml.ScalarNode):
                continue
            if key.tag == "tag:yaml.org,2002:merge":
                continue
            line = key.start_mark.line + 1
            name = loader.construct_object(key)
            if isinstance(name, (list, dict, set)):  # `!!set x`: refused as data
                continue
            if name not in first:
                first[name] = line
                continue
            advice = (
                "write one of them only"
                if isinstance(value, yaml.ScalarNode)
                else f"put what both hold under one `{key.value}:`"
            )
            repeated.append(
                (
                    line,
                    f"line {line}: `{key.value}:` is written a second time in the same "
                    f"block (the first is on line {first[name]}), and only one of them "
                    f"can count — {advice}.",
                )
            )
    if repeated:
        raise ConfigFileError(min(repeated)[1])


_CONTROLS = {0x08: "a backspace", 0x0C: "a form feed", 0x1B: "an escape"}


def _syntax_error(exc: yaml.YAMLError, source: str) -> str:
    """A YAML syntax error as one sentence with its line, then the line itself."""
    if isinstance(exc, yaml.MarkedYAMLError) and exc.problem_mark is not None:
        mark = exc.problem_mark
        text = f"line {mark.line + 1}, column {mark.column + 1}: not valid YAML"
        if exc.problem:
            text += f", {exc.problem}"
        if exc.problem and "'\\t'" in exc.problem:
            text += " (a tab: YAML is indented with spaces only)"
        if exc.context:
            text += f" ({exc.context}"
            if exc.context_mark is not None and exc.context_mark.line != mark.line:
                text += f" that starts on line {exc.context_mark.line + 1}"
            text += ")"
        snippet = mark.get_snippet()
        return f"{text}\n{snippet}" if snippet else text
    if isinstance(exc, yaml.reader.ReaderError):
        line = source.count("\n", 0, exc.position) + 1
        # an int for a text, whatever the class says of itself
        given: Any = exc.character
        code = given if isinstance(given, int) else ord(given)
        if code == 0:
            return (
                f"line {line}: not valid YAML, it has the character U+0000. Delete it, "
                f"or, where the file has many of them (it was saved as UTF-16 or "
                f"UTF-32), save it as UTF-8 in your editor."
            )
        name = _CONTROLS.get(code, "a character that is not printed")
        return (
            f"line {line}: not valid YAML, it has U+{code:04X}, {name}, which YAML "
            f"does not allow. Delete it."
        )
    return f"not valid YAML: {exc}"


def read_config_file(path: str | Path) -> ConfigFile:
    """Read one YAML file: a configuration, a composed block's, a VIP's manifest.

    Raises FileNotFoundError as `open` does, and :class:`ConfigFileError` for a file
    whose text cannot be read, is not YAML, or says one thing twice.
    """
    path = Path(path)
    text, encoding, bom, notes = _decode(path.read_bytes(), path)
    try:
        loader = _Loader(text)
        try:
            root = loader.get_single_node()
            data = None
            if root is not None:
                _refuse_repeated_keys(loader, root)
                data = loader.construct_document(root)
        finally:
            loader.dispose()
    except yaml.YAMLError as exc:
        raise ConfigFileError(_syntax_error(exc, text)) from exc
    except RecursionError:
        raise ConfigFileError(
            f"{path.name} has lists or blocks one inside the other, too many levels "
            f"deep to be read: look for a `[` or a `{{` that is never closed."
        ) from None
    return ConfigFile(path, data, text, encoding, bom, notes)


# ---------------------------------------------------------------------------
# One more test
# ---------------------------------------------------------------------------


def _last_line(node: yaml.Node) -> int:
    """The last line that holds text of `node`. A block's own end mark is where the
    next token starts, past the comments and the blank lines that follow it."""
    if isinstance(node, (yaml.MappingNode, yaml.SequenceNode)):
        if not node.flow_style and node.value:
            last = node.value[-1]
            if isinstance(last, tuple):
                return max(_last_line(last[0]), _last_line(last[1]))
            return _last_line(last)
    end = node.end_mark
    # a literal or folded scalar ends at the start of the line after it
    return (
        end.line - 1
        if end.column == 0 and end.line > node.start_mark.line
        else end.line
    )


def _entry_lines(entry: dict, indent: int, flow: bool) -> list[str]:
    """`entry` as an item of a block sequence whose dashes stand at column `indent`."""
    pad = " " * indent
    if flow:
        return [f"{pad}- {_flow(entry)}"]
    text = yaml.safe_dump(entry, sort_keys=False, allow_unicode=True)
    return [
        f"{pad}{'  ' if i else '- '}{line}" for i, line in enumerate(text.splitlines())
    ]


def _flow(entry: dict) -> str:
    return yaml.safe_dump(
        entry,
        default_flow_style=True,
        sort_keys=False,
        allow_unicode=True,
        width=1000,
    ).strip()


def _insert_test(cfg: ConfigFile, entries: list[dict]) -> str | None:
    """The file's text with `entries` added at the end of `tests:`, everything else as
    it is — or None where the place for them is not plain to see."""
    root = cfg.root
    if not isinstance(root, yaml.MappingNode) or root.flow_style or not root.value:
        return None
    nl = "\r\n" if "\r\n" in cfg.text else "\n"
    lines = cfg.text.splitlines(keepends=True)
    node = next((v for k, v in root.value if k.value == "tests"), None)
    if node is None:
        text = cfg.text
        if text and not text.endswith(("\n", "\r")):
            text += nl
        pad = root.start_mark.column
        added = [" " * pad + "tests:"]
        for entry in entries:
            added += _entry_lines(entry, pad + 2, flow=False)
        return text + "".join(line + nl for line in added)
    if not isinstance(node, yaml.SequenceNode):
        return None
    if node.flow_style:
        at = node.end_mark.index - 1
        if cfg.text[at : at + 1] != "]":
            return None
        head = cfg.text[:at].rstrip()
        comma = "" if head.endswith(("[", ",")) else ", "
        space = " " if head.endswith(",") else ""
        added_text = ", ".join(_flow(e) for e in entries)
        return head + comma + space + added_text + cfg.text[len(head) :]
    last = node.value[-1]
    at = _last_line(last) + 1
    if at > len(lines):
        return None
    if not lines[at - 1].endswith(("\n", "\r")):
        lines[at - 1] += nl
    flow = isinstance(last, yaml.MappingNode) and bool(last.flow_style)
    added = []
    for entry in entries:
        added += _entry_lines(entry, node.start_mark.column, flow)
    lines[at:at] = [line + nl for line in added]
    return "".join(lines)


def with_tests(cfg: ConfigFile, entries: list[dict]) -> tuple[bytes, bool]:
    """(new content of the file, comments kept?) with `entries` appended to `tests:`.

    The entries are written INTO the text, and the result is read again: it must hold
    the old data plus the new tests, and nothing else changed. Where it does not (a
    file written in braces, tests shared through an anchor) the data is written out
    anew, without the comments, and the caller must say so and keep a copy.
    """
    wanted = {**cfg.data, "tests": [*(cfg.data.get("tests") or []), *entries]}
    text = _insert_test(cfg, entries)
    if text is not None:
        try:
            if yaml.load(text, Loader=_Loader) == wanted:
                return cfg.encode(text), True
        except yaml.YAMLError:
            pass
    dumped = yaml.safe_dump(wanted, sort_keys=False, allow_unicode=True)
    if "\r\n" in cfg.text:
        dumped = dumped.replace("\n", "\r\n")
    return cfg.encode(dumped), False
