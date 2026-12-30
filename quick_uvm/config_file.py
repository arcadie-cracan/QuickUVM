"""
Configuration files — read, and extended by one test.

What stands between the bytes of a YAML file and the data the models validate: its
encoding, a key written twice, a syntax error said with its line. The other way
round, the one edit QuickUVM makes to a file the user wrote (`add-test`).
"""

from __future__ import annotations

import codecs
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


def _decode(raw: bytes, path: Path) -> tuple[str, str, bytes, list[str]]:
    """(text, encoding, byte-order mark, notes) of a configuration file.

    A YAML file is UTF-8, whatever the machine: read with the locale's encoding, as it
    was, the same file gave another author's name on Windows, or none at all. One that
    is not UTF-8 was saved by an editor in the Windows code page. It is read as that,
    since on Windows it always was, and said, since the code page is a guess.
    """
    for bom, encoding in _BOMS:
        if raw.startswith(bom):
            body = raw[len(bom) :]
            try:
                return body.decode(encoding), encoding, bom, []
            except UnicodeDecodeError as exc:
                raise ConfigFileError(
                    f"{path.name} starts as {encoding.upper()} and is not: "
                    f"{exc.reason} at byte {exc.start + len(bom)}. Save it as UTF-8."
                ) from exc
    try:
        return raw.decode("utf-8"), "utf-8", b"", []
    except UnicodeDecodeError as exc:
        bad = exc.start
    line = raw.count(b"\n", 0, bad) + 1
    try:
        text = raw.decode("cp1252")
    except UnicodeDecodeError:
        raise ConfigFileError(
            f"{path.name} is not a UTF-8 file (line {line} has a byte that is no "
            f"UTF-8 character). Save it as UTF-8 in your editor."
        ) from None
    word = text[max(text.rfind(c, 0, bad) for c in " \t\n") + 1 :].split()[0]
    note = (
        f"{path.name} is not a UTF-8 file: it is read as Windows-1252, which gives "
        f"`{word}` on line {line}. Save it as UTF-8 in your editor, so that every "
        f"tool reads the same."
    )
    return text, "cp1252", b"", [note]


# ---------------------------------------------------------------------------
# YAML
# ---------------------------------------------------------------------------


class _Loader(yaml.SafeLoader):
    """`yaml.SafeLoader`, less one YAML 1.1 surprise: `7:0` is text, not 420 (the
    number in base 60), so that `width: 7:0` is refused as what was written."""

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
        return (
            f"line {line}: not valid YAML, it has the character "
            f"U+{ord(exc.character):04X}, which no text has. Delete it."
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
