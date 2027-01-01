"""
Configuration errors — what the validation refused, in the words of the file.

pydantic answers `agents.0.ports.inputs.0.widht / Extra inputs are not permitted`, a
type tag and a link to its own manual. The reader wrote a YAML file: here is the line,
the entry's NAME, what is wrong with it and what to write instead. The sentences of
QuickUVM's own validators are left as they are; only the place is put before them.
"""

from __future__ import annotations

import datetime
import difflib
import re
import types
import typing
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

import yaml
from pydantic import BaseModel, ValidationError

from .config_file import ConfigFile

# What one entry of a list is called, by the key of the list.
_ONE = {
    "agents": "agent",
    "body": "step",
    "bins": "bin",
    "clock": "clock",
    "connections": "connection",
    "coverage": "coverage of",
    "coverpoints": "coverpoint",
    "crosses": "cross",
    "env": "environment knob",
    "fields": "field",
    "ignore_bins": "ignored bin",
    "illegal_bins": "illegal bin",
    "inouts": "inout",
    "inputs": "input",
    "instances": "instance",
    "knobs": "knob",
    "outputs": "output",
    "parameters": "parameter",
    "probes": "probe",
    "reset": "reset",
    "runs": "run",
    "scoreboards": "scoreboard",
    "sequences": "sequence",
    "struct": "member",
    "subenvs": "subenv",
    "test": "test knob",
    "tests": "test",
    "virtual_sequences": "virtual sequence",
}

# Where the loader stores a key under another name than the one it is written with.
_WRITTEN: dict[tuple, tuple] = {
    ("clocks",): ("clock",),
    ("resets",): ("reset",),
    ("dut", "reset_active_low"): ("reset", "active_low"),
    ("dut", "external_reset"): ("reset", "external"),
    ("analysis", "coverage_models"): ("analysis", "coverage"),
}

# The one list of the schema whose length is given: a coverage bin's `range:`.
_PAIR = "a list of two whole numbers, the lowest and the highest (`[0, 3]`)"

# How pydantic names one of the ways an entry may be written, in a location:
# `list[str]`, `function-after[_check(), CrossSpec]`. No key looks like that.
_TAG = re.compile(r"[\[(]\w")

# Keys written in the file that are no field of the model that reads the rest.
_ALSO_KEYS = {"ProjectConfig": ("reset",), "AgentConfig": ("from_vip",)}


@dataclass
class _Place:
    """Where an error's location is in the file."""

    line: int | None = None
    owners: list[tuple[str, str]] = field(default_factory=list)  # (words, name)
    key: str = ""  # the last key named, as it is written
    under: str = ""  # the key that holds it, where that is no entry of a list
    node: yaml.Node | None = None  # its value; None when the file has none
    missing: bool = False  # the location's last key is not in the file


# ---------------------------------------------------------------------------
# From an error's location to the file
# ---------------------------------------------------------------------------


def _pairs(node: yaml.Node | None) -> Iterator[tuple[yaml.Node, yaml.Node]]:
    """The keys of a mapping with their values, the merged ones (`<<`) last."""
    if not isinstance(node, yaml.MappingNode):
        return
    merged: list[yaml.Node] = []
    for key, value in node.value:
        if key.tag == "tag:yaml.org,2002:merge":
            merged += value.value if isinstance(value, yaml.SequenceNode) else [value]
        else:
            yield key, value
    for other in merged:
        yield from _pairs(other)


def _get(node: yaml.Node | None, name: str) -> tuple[yaml.Node, yaml.Node] | None:
    return next(((k, v) for k, v in _pairs(node) if k.value == name), None)


def _entry_name(node: yaml.Node) -> str:
    for key in ("name", "agent", "field"):
        found = _get(node, key)
        if found and isinstance(found[1], yaml.ScalarNode) and found[1].value:
            return str(found[1].value)
    return ""


def _place(root: yaml.Node | None, loc: Sequence[int | str]) -> _Place:
    """Follow a pydantic location through the composed file. An element that is no
    key there (the tag of a union's member) is passed over."""
    steps = list(loc)
    for stored, written in _WRITTEN.items():
        if tuple(steps[: len(stored)]) == stored:
            steps[: len(stored)] = written
            break
    place = _Place(line=None if root is None else root.start_mark.line + 1)
    if root is None:
        place.missing = bool(steps)
        place.key = str(steps[-1]) if steps else ""
        return place
    node: yaml.Node = root
    list_key = ""
    rich = loc[:2] == ("analysis", "coverage_models")
    for step in steps:
        if isinstance(step, int):
            if not isinstance(node, yaml.SequenceNode):
                continue
            items = node.value
            if rich and list_key == "coverage":
                items = [n for n in items if isinstance(n, yaml.MappingNode)]
            if step >= len(items):
                continue
            node = items[step]
            name = _entry_name(node)
            if name and list_key in _ONE:
                place.owners.append((f"{_ONE[list_key]} '{name}'", name))
            else:
                where = f"entry {step + 1} of `{list_key}:`"
                place.owners.append((where, ""))
            place.line, place.key, place.missing = node.start_mark.line + 1, "", False
            place.under = ""
            continue
        found = _get(node, step)
        if found is None and _TAG.search(step):
            continue
        if not place.missing:
            place.under = place.key
        if found is None:
            place.missing, place.key = True, step
            continue
        key, node = found
        list_key = step
        place.line, place.key, place.missing = key.start_mark.line + 1, step, False
    place.node = node
    return place


# ---------------------------------------------------------------------------
# From an error's location to the schema: which keys are known there
# ---------------------------------------------------------------------------


def _models_in(annotation: Any) -> Iterator[type[BaseModel]]:
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        yield annotation
    elif isinstance(annotation, types.UnionType) or typing.get_origin(annotation):
        for arg in typing.get_args(annotation):
            yield from _models_in(arg)


def _known_keys(model: type[BaseModel], loc: Sequence[int | str]) -> list[str]:
    """The keys that may be written where `loc` (an unknown key's) points."""
    models = [model]
    for step in loc[:-1]:
        inner = [
            m
            for one in models
            for name, info in one.model_fields.items()
            if step in (name, info.alias)
            for m in _models_in(info.annotation)
        ]
        models = inner or models
    keys: list[str] = []
    for one in models:
        for name, info in one.model_fields.items():
            if not info.exclude:  # what the loader sets is no key of the file
                keys.append(info.alias or name)
        keys += _ALSO_KEYS.get(one.__name__, ())
    return list(dict.fromkeys(keys))


# ---------------------------------------------------------------------------
# One error, in words
# ---------------------------------------------------------------------------


def _written(node: yaml.Node | None, given: object) -> str:
    """The value as it stands in the file, for a sentence about it."""
    if node is None or isinstance(node, yaml.ScalarNode):
        if isinstance(node, yaml.ScalarNode) and node.value:
            return f"`{node.value}`"
        return "nothing" if given is None or given == "" else f"`{given}`"
    if isinstance(node, yaml.SequenceNode):
        flat = [n.value for n in node.value if isinstance(n, yaml.ScalarNode)]
        if len(flat) == len(node.value) and len(flat) < 4:
            return f"the list `[{', '.join(flat)}]`"
        return "a list"
    return "a block of keys"


def _unquoted(node: yaml.Node | None, given: object) -> str:
    """The advice for a text YAML read as something else."""
    if isinstance(node, yaml.ScalarNode) and not node.value:
        return "it is empty"
    word = node.value if isinstance(node, yaml.ScalarNode) else str(given)
    if isinstance(given, bool):
        return (
            f"YAML reads {word} without quotes as {str(given).lower()} (as it does on, "
            f'off, yes and no) — write "{word}", in quotes'
        )
    if given is None:
        return (
            f'YAML reads {word} without quotes as nothing — write "{word}", in quotes'
        )
    what = "a date" if isinstance(given, datetime.date) else "a number"
    return f'YAML reads {word} without quotes as {what} — write "{word}", in quotes'


def _unknown(name: str, under: str, known: list[str]) -> str:
    near = difflib.get_close_matches(name, known, n=2, cutoff=0.6)
    if near:
        hint = "Did you mean " + " or ".join(f"`{n}`" for n in near) + "?"
    else:
        hint = f"The keys known there: {', '.join(known)}."
    return f"unknown key `{name}`{under}. {hint}"


def _message(err: Any, place: _Place, model: type[BaseModel]) -> str:
    kind: str = err["type"]
    given = err.get("input")
    key = f"`{place.key}:`" if place.key else "it"
    node = None if place.missing else place.node
    if kind in ("value_error", "assertion_error"):
        return str(err["msg"]).removeprefix("Value error, ")
    under = f" under `{place.under}:`" if place.under else ""
    if kind == "extra_forbidden":
        return _unknown(str(err["loc"][-1]), under, _known_keys(model, err["loc"]))
    if kind in ("too_long", "tuple_type") or (
        kind == "missing" and isinstance(err["loc"][-1], int)
    ):
        return f"{key} must be {_PAIR}, not {_written(node, given)}."
    if kind == "missing":
        return f"`{err['loc'][-1]}:` is missing{under}."
    if err["loc"] and err["loc"][-1] == "[key]" and kind == "literal_error":
        # a mapping whose keys are given: `ports: {inout: [...]}`
        names = re.findall(r"'([^']*)'", str(err["ctx"]["expected"]))
        return _unknown(str(given), under, names)
    if kind == "invalid_key" or (err["loc"] and err["loc"][-1] == "[key]"):
        # a key YAML does not read as text: `enum: {OFF: 0}`
        where = f" under `{place.key}:`" if place.key else ""
        for k, _ in _pairs(place.node):
            if k.tag != "tag:yaml.org,2002:str" and _same(k, given):
                place.line = k.start_mark.line + 1
                return f"a name{where} must be text: {_unquoted(k, given)}."
        return f"a name{where} must be text, not `{given}`."
    if given is None:
        if not err["loc"]:
            return (
                "the file is empty: it needs at least `project:`, `dut:` and `agents:`."
            )
        if not place.key:
            return "this entry is empty (a dash with nothing after it)."
        if place.key == "name" and _written(node, given).lower() == "`null`":
            return f"{key} must be text: {_unquoted(node, given)}."
        return f"{key} has no value. Give it one, or leave the key out."
    if kind == "string_type":
        if isinstance(given, (bool, int, float, datetime.date)):
            return f"{key} must be text: {_unquoted(node, given)}."
        return f"{key} must be text, not {_written(node, given)}."
    if kind.startswith("int_"):
        text = f"{key} must be a whole number, not {_written(node, given)}."
        if place.key == "width" and ":" in _written(node, given):
            text += " A width is a number of bits: `[7:0]` is `width: 8`."
        return text
    if kind.startswith("bool_"):
        return f"{key} must be true or false, not {_written(node, given)}."
    if kind == "literal_error":
        expected = str(err["ctx"]["expected"])
        word = node.value if isinstance(node, yaml.ScalarNode) else str(given)
        if not isinstance(given, str) and f"'{word}'" in expected:
            # `uvm_version: 1.2`: the right value, read as a number
            return f"{key} must be text: {_unquoted(node, given)}."
        text = f"{key} must be {expected}, not {_written(node, given)}."
        near = difflib.get_close_matches(
            str(given), re.findall(r"'([^']*)'", expected), n=1
        )
        if near and not isinstance(given, str):
            return f'{text} Did you mean "{near[0]}", in quotes?'
        return text + (f" Did you mean '{near[0]}'?" if near else "")
    if kind in ("model_type", "dict_type", "model_attributes_type"):
        what = key if place.key or place.owners else "the file"
        return (
            f"{what} must be a block of `key: value` lines, not "
            f"{_written(node, given)}."
        )
    if kind == "list_type":
        return (
            f"{key} must be a list, each entry after a dash (`- `), not "
            f"{_written(node, given)}."
        )
    said = str(err["msg"]).removeprefix("Input should be ")
    if said != err["msg"]:
        return f"{key} must be {said}, not {_written(node, given)}."
    return f"{key}: {said}."


def _same(node: yaml.Node, value: object) -> bool:
    """Does this key node read as `value`? Only the kinds a text key is mistaken for."""
    if not isinstance(node, yaml.ScalarNode):
        return False
    try:
        read = yaml.safe_load(node.value)
    except yaml.YAMLError:
        return False
    return type(read) is type(value) and read == value


def _location(err: Any) -> Sequence[int | str]:
    """Where to look for an error. Of a bad key pydantic says the mapping, the key and
    (for some mappings) `[key]`: a key that is no text (`NULL:`, `1.5:`) is found in
    the mapping by what it reads as, not by the text pydantic makes of it."""
    loc: tuple[int | str, ...] = err["loc"]
    if err["type"] == "invalid_key":
        return loc[:-1]
    if not loc or loc[-1] != "[key]":
        return loc
    return loc[:-1] if err["type"] == "literal_error" else loc[:-2]


def _is_aside(err: Any, place: _Place, root: yaml.Node | None) -> bool:
    """Is this error the echo of another one?

    Of a list of clocks the first is validated twice (`clock` and `clocks[0]`). Where
    an entry may be written in two ways (a cross: a list of names, or a block) pydantic
    says what is wrong with it as each: the way it was not meant is left out."""
    loc = err["loc"]
    if loc and loc[0] == "clock":
        found = _get(root, "clock")
        return found is not None and isinstance(found[1], yaml.SequenceNode)
    if not loc or not isinstance(loc[-1], str) or not _TAG.search(loc[-1]):
        return False
    if err["type"] == "list_type":
        return isinstance(place.node, yaml.MappingNode)
    return bool(err["type"] == "model_type")


def explain(
    exc: ValidationError,
    source: ConfigFile | None,
    model: type[BaseModel],
) -> str:
    """The text of a validation error: a line for each thing refused, the first one
    first (the tools that show one line show that one).

    `source` is the file as it was read, or None when the data has no file whose
    lines would help (an agent rebuilt from a VIP's manifest)."""
    root = None if source is None else source.root
    said: list[str] = []
    for err in exc.errors(include_url=False):
        loc = err["loc"]
        place = _place(root, _location(err))
        if _is_aside(err, place, root):
            continue
        if source is None:  # no names to read: the location is all there is
            keys = [str(x) for x in loc if x != "[key]"]
            place.key = keys[-1] if keys else ""
        text = _message(err, place, model)
        # an owner the sentence already names is not said twice
        owners = [w for w, name in place.owners if not name or f"'{name}'" not in text]
        # the line of a rule about the whole file would be the file's first: no help
        lead = [f"line {place.line}"] if loc and place.line is not None else []
        if (
            place.missing
            and err["type"] == "missing"
            and not (place.owners or place.under)
        ):
            lead = []
        where = ", ".join(lead + owners)
        line = f"{where}: {text}" if where else text
        if line not in said:
            said.append(line)
    return "\n  ".join(said)
