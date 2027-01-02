"""Pydantic v2 data models for QuickUVM configuration."""

from __future__ import annotations

import os
import re
import textwrap
from collections.abc import Collection
from pathlib import Path
from typing import Any, ClassVar, Literal, NamedTuple

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    TypeAdapter,
    ValidationError,
    field_serializer,
    field_validator,
    model_serializer,
    model_validator,
)

from .config_errors import explain
from .config_file import ConfigFileError, read_config_file
from .merger import has_marker_lines

# A pragmatic subset of SystemVerilog reserved words a user might accidentally use
# as a coverage bin name. Not exhaustive (IEEE 1800 has ~250); the identifier-format
# check below catches the rest of the common mistakes (spaces, hyphens, leading digit).
_SV_KEYWORDS_BASE = frozenset(
    {
        "begin",
        "end",
        "bit",
        "logic",
        "reg",
        "wire",
        "byte",
        "int",
        "integer",
        "shortint",
        "longint",
        "real",
        "shortreal",
        "time",
        "string",
        "enum",
        "struct",
        "union",
        "signed",
        "unsigned",
        "void",
        "type",
        "typedef",
        "if",
        "else",
        "case",
        "casex",
        "casez",
        "for",
        "while",
        "do",
        "repeat",
        "foreach",
        "return",
        "break",
        "continue",
        "default",
        "with",
        "inside",
        "bins",
        "illegal_bins",
        "ignore_bins",
        "wildcard",
        "cross",
        "coverpoint",
        "covergroup",
        "option",
        "iff",
        "class",
        "module",
        "function",
        "task",
        # the gate and switch primitives (IEEE 1800 §28): `buf` as a DUT name made
        # a stub `module buf` that no simulator parses (Xcelium `*E,EXPMDN`)
        "and",
        "nand",
        "or",
        "nor",
        "xor",
        "xnor",
        "not",
        "buf",
        "bufif0",
        "bufif1",
        "notif0",
        "notif1",
        "nmos",
        "pmos",
        "cmos",
        "rnmos",
        "rpmos",
        "rcmos",
        "tran",
        "tranif0",
        "tranif1",
        "rtran",
        "rtranif0",
        "rtranif1",
        "pullup",
        "pulldown",
    }
)
# ... and every other reserved word of IEEE 1800-2017 (Annex B). The subset above
# let `input`, `output`, `sequence` or `new` through as a port, test or item name,
# and the generated text could not compile.
#
# The whole list is for a name that is WRITTEN AS IT IS (a port, a class, a module,
# a handle). A name that only ever STARTS a generated name — an instance (`io8` is
# `io8_agnt`, `io8_cfg`), a subenv namespace, the `dut.name` of a subsystem top or
# of a selftest (`<dut>_env`), an `unverified_ports` entry (never written at all)
# — keeps the subset it was always checked against (`_SV_KEYWORDS_BASE`): the rest
# of the list would refuse configurations whose output compiles (two instances
# `small` and `large` are `small_agnt` and `large_agnt`).
_SV_KEYWORDS = _SV_KEYWORDS_BASE | frozenset(
    """
    accept_on alias always always_comb always_ff always_latch and assert assign
    assume automatic before begin bind bins binsof bit break buf bufif0 bufif1
    byte case casex casez cell chandle checker class clocking cmos config const
    constraint context continue cover covergroup coverpoint cross deassign default
    defparam design disable dist do edge else end endcase endchecker endclass
    endclocking endconfig endfunction endgenerate endgroup endinterface endmodule
    endpackage endprimitive endprogram endproperty endspecify endsequence endtable
    endtask enum event eventually expect export extends extern final first_match
    for force foreach forever fork forkjoin function generate genvar global highz0
    highz1 if iff ifnone ignore_bins illegal_bins implements implies import incdir
    include initial inout input inside instance int integer interconnect interface
    intersect join join_any join_none large let liblist library local localparam
    logic longint macromodule matches medium modport module nand negedge nettype
    new nexttime nmos nor noshowcancelled not notif0 notif1 null or output package
    packed parameter pmos posedge primitive priority program property protected
    pull0 pull1 pulldown pullup pulsestyle_ondetect pulsestyle_onevent pure rand
    randc randcase randsequence rcmos real realtime ref reg reject_on release
    repeat restrict return rnmos rpmos rtran rtranif0 rtranif1 s_always
    s_eventually s_nexttime s_until s_until_with scalared sequence shortint
    shortreal showcancelled signed small soft solve specify specparam static
    string strong strong0 strong1 struct super supply0 supply1 sync_accept_on
    sync_reject_on table tagged task this throughout time timeprecision timeunit
    tran tranif0 tranif1 tri tri0 tri1 triand trior trireg type typedef union
    unique unique0 unsigned until until_with untyped use uwire var vectored
    virtual void wait wait_order wand weak weak0 weak1 while wildcard wire with
    within wor xnor xor
    """.split()
)
_SV_IDENT_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*\Z")

# The types an agent parameter may have (`parameters[].type`). The parameter is
# declared in the HEADER of the agent's interface (`interface a_if #(parameter
# <type> W = 8)`), outside the agent's package, so a bare typedef imported into
# that package is not visible there. Accepted: what SystemVerilog can declare a
# parameter with there and give an integer default — a built-in integral or real
# type, an implicit one (`signed [7:0]`, `[7:0]`, nothing at all), or a type named
# with its scope (`pkg::width_t`, `$unit::width_t`), each with packed ranges. What
# a range holds is not read.
_PT_DIMS = r"(?:\s*\[[^\[\];\"\n]+\])*"
_PT_NAME = r"[a-zA-Z_][a-zA-Z0-9_$]*(?:\s*#\([^();]*\))?"
_PARAM_TYPE_RE = re.compile(
    r"(?:"
    r"(?:byte|shortint|int|longint|integer|time)(?:\s+(?:signed|unsigned))?"
    r"|shortreal|real|realtime"
    rf"|(?:bit|logic|reg)(?:\s+(?:signed|unsigned))?{_PT_DIMS}"
    rf"|(?:signed|unsigned)?{_PT_DIMS}"
    rf"|(?P<scoped>(?:\$unit|{_PT_NAME})(?:\s*::\s*{_PT_NAME})+){_PT_DIMS}"
    r")"
)


def _param_type_ok(type_: str) -> bool:
    """Can `type_` declare an agent parameter in the interface's header?"""
    m = _PARAM_TYPE_RE.fullmatch(type_.strip())
    if m is None:
        return False
    # a scope or a type cannot be named by a reserved word (`int::x`); what a
    # class's `#(...)` holds is not read
    scoped = re.sub(r"#\([^();]*\)", "", m.group("scoped") or "")
    names = [n.strip() for n in scoped.split("::")] if scoped else []
    return not any(n in _SV_KEYWORDS for n in names)


class _BuiltinType(NamedTuple):
    """What the text of a built-in integral type says: its bits, and what it holds."""

    bits: int
    low: int
    high: int
    ranged: bool  # written with a range, `logic [7:0]`, or a name alone (`byte`)


_TYPE_BITS = {
    "byte": 8,
    "shortint": 16,
    "int": 32,
    "integer": 32,
    "longint": 64,
    "time": 64,
}
_BUILTIN_RE = re.compile(
    r"(?P<base>[a-z]+)?\s*(?P<sign>\b(?:signed|unsigned)\b)?\s*"
    r"(?P<dims>(?:\[\s*\d+\s*:\s*\d+\s*\]\s*)*)"
)


def _builtin_type(text: str) -> _BuiltinType | None:
    """The size of `byte`, `int unsigned`, `logic signed [7:0]`, `[3:0]` — None for
    what the YAML cannot size: a type of a package, a range that is not two numbers,
    `real`, and a parameter without a type or a range, which takes its value's."""
    m = _BUILTIN_RE.fullmatch(text.strip())
    if m is None:
        return None
    base, sign, dims = m["base"], m["sign"], m["dims"]
    if base in ("signed", "unsigned"):
        base, sign = None, base
    bits = _TYPE_BITS.get(base or "", 1)
    if base in _TYPE_BITS:
        if dims:
            return None  # not legal; not this rule's to say
        signed = sign == "signed" or (sign is None and base != "time")
    elif base in ("bit", "logic", "reg") or (base is None and dims):
        signed = sign == "signed"
        for left, right in re.findall(r"(\d+)\s*:\s*(\d+)", dims):
            bits *= abs(int(left) - int(right)) + 1
    else:
        return None
    low, high = (-(1 << (bits - 1)), (1 << (bits - 1)) - 1) if signed else (0, 0)
    return _BuiltinType(bits, low, high if signed else (1 << bits) - 1, bool(dims))


def _check_fits_type(type_: str, value: int, what: str) -> None:
    """A parameter's value must be one its type holds: `parameter bit W = 9` is 1."""
    t = _builtin_type(type_)
    if t is None or t.low <= value <= t.high:
        return
    got = value % (1 << t.bits)
    got -= (1 << t.bits) if got > t.high else 0
    raise ValueError(
        f"{what} is {value}, and its type `{type_.strip()}` holds {t.low}..{t.high}: "
        f"the generated bench would have {got}. Give the parameter a type that holds "
        f"the value (`int` for a width), or correct the value."
    )


def _check_sv_identifier(
    name: str, what: str, *, keywords: frozenset[str] = _SV_KEYWORDS
) -> None:
    """Raise unless `name` is a legal, non-reserved SystemVerilog identifier.

    `keywords` is the whole list for a name that is written as it is, and
    `_SV_KEYWORDS_BASE` for one that only starts a generated name (see there)."""
    if not _SV_IDENT_RE.match(name):
        raise ValueError(
            f"{what} '{name}' is not a legal SystemVerilog identifier "
            f"(letters/digits/underscore, not starting with a digit)."
        )
    if name in keywords:
        raise ValueError(
            f"{what} '{name}' is a SystemVerilog reserved word — choose another name."
        )


def _check_not_uvm(name: str, what: str, cls: str) -> None:
    """`uvm` as the start of the generated class names gives UVM's own."""
    if name == "uvm":
        raise ValueError(
            f"{what} 'uvm': the generated classes are named after it, and "
            f"`{cls}` is UVM's own class — the generated one would be `class "
            f"{cls} extends {cls}`. Choose another name."
        )


def _check_sv_prefix(name: str, what: str) -> None:
    """Raise unless `name` can START a SystemVerilog identifier and file name.

    For a name the generator only ever uses as a prefix (an agent's `a` gives
    `a_driver`, `a_agnt`, `a_seq`, ...), so a reserved word is fine (`int_driver`
    is legal), but a hyphen or a leading digit is not.
    """
    if not _SV_IDENT_RE.match(name):
        raise ValueError(
            f"{what} '{name}' is not a legal SystemVerilog identifier "
            f"(letters/digits/underscore, not starting with a digit) — the "
            f"generated class and file names start with it."
        )


class _SchemaModel(BaseModel):
    """Shared base for every YAML-facing config class: unknown keys are REJECTED.

    Fail-closed at the KEY layer, matching the value-layer validators. Without
    this, a typo'd or stale key (a pre-rename `trans_style:`, a misspelled
    `analyses:`) validates silently and the config it carried simply vanishes
    from the generated bench — the schema-lies anti-pattern, one level up.
    (Subclass model_config MERGES with this, so a class may add its own keys —
    e.g. populate_by_name — without losing the forbid.)
    """

    model_config = ConfigDict(extra="forbid")


class StructMember(_SchemaModel):
    """One field of a packed struct (S1).

    A plain integral member (`width`), a packed array (`packed_dims`), a NESTED
    packed struct (`struct`, recursive), or an `enum` (a generated `<path>_e`
    typedef using `width` as the encoding width). Composite/enum members are
    emitted as NAMED typedefs (see `_collect_struct_typedefs`).
    """

    name: str
    width: int = 1
    packed_dims: list[int] | None = None
    struct: list[StructMember] | None = None
    enum: dict[str, int] | None = None

    @model_validator(mode="after")
    def _check(self) -> StructMember:
        _check_sv_identifier(self.name, "struct member name")
        specs = [
            k
            for k, v in (
                ("packed_dims", self.packed_dims),
                ("struct", self.struct),
                ("enum", self.enum),
            )
            if v
        ]
        if len(specs) > 1:
            raise ValueError(
                f"struct member '{self.name}': set at most one of "
                f"packed_dims/struct/enum (got {specs})."
            )
        if self.packed_dims is not None and (
            not self.packed_dims or any(d < 1 for d in self.packed_dims)
        ):
            raise ValueError(
                f"struct member '{self.name}': packed_dims must be a non-empty list "
                f"of dimensions >= 1 (got {self.packed_dims})."
            )
        if self.struct is not None:
            if not self.struct:
                raise ValueError(
                    f"struct member '{self.name}': struct must declare at least one "
                    f"member."
                )
            seen: set[str] = set()
            for m in self.struct:
                if m.name in seen:
                    raise ValueError(
                        f"struct member '{self.name}': duplicate nested member "
                        f"'{m.name}'."
                    )
                seen.add(m.name)
        if self.enum is not None:
            if not self.enum:
                raise ValueError(
                    f"struct member '{self.name}': enum must have at least one value."
                )
            hi = (1 << self.width) - 1
            seen_v: dict[int, str] = {}
            for label, val in self.enum.items():
                _check_sv_identifier(label, f"struct member '{self.name}' enum label")
                if not (0 <= val <= hi):
                    raise ValueError(
                        f"struct member '{self.name}': enum value {label}={val} does "
                        f"not fit in {self.width} bit(s) (legal range 0..{hi})."
                    )
                if val in seen_v:
                    raise ValueError(
                        f"struct member '{self.name}': enum values must be unique — "
                        f"'{label}' and '{seen_v[val]}' both = {val}."
                    )
                seen_v[val] = label
        # packed_dims/struct DERIVE the width; enum and plain members USE `width`.
        if (self.packed_dims or self.struct) and self.width != 1:
            raise ValueError(
                f"struct member '{self.name}': do not set 'width' alongside "
                f"packed_dims/struct (the width is derived)."
            )
        if self.width < 1:
            raise ValueError(f"struct member '{self.name}': width must be >= 1.")
        return self

    @property
    def bit_width(self) -> int:
        """Total bits this member occupies (composite → derived, recursive)."""
        if self.packed_dims:
            w = 1
            for d in self.packed_dims:
                w *= d
            return w
        if self.struct:
            return sum(m.bit_width for m in self.struct)
        return self.width

    @property
    def sv_decl(self) -> str:
        """The member declaration body, e.g. `bit [7:0] addr` (no trailing ;).

        Composite members render inline and recursively: a packed array as
        `bit [d-1:0]..[..] name`, a nested struct as `struct packed { .. } name`.
        """
        if self.struct:
            inner = " ".join(f"{m.sv_decl};" for m in self.struct)
            return f"struct packed {{ {inner} }} {self.name}"
        if self.packed_dims:
            dims = "".join(f"[{d - 1}:0]" for d in self.packed_dims)
            return f"bit {dims} {self.name}"
        span = f"[{self.width - 1}:0] " if self.width > 1 else ""
        return f"bit {span}{self.name}"


def _collect_struct_typedefs(members: list[StructMember], prefix: str) -> list[dict]:
    """Depth-first NAMED typedefs for a (possibly nested) packed struct.

    Returns typedef dicts in dependency order (a member's typedef precedes the
    struct that references it); the last entry is the ``<prefix>_t`` struct.
    Each dict is tagged ``kind``: ``"struct"`` (``{kind, name, decls}``) or
    ``"enum"`` (``{kind, name, width, labels}``). A nested-struct member yields a
    ``<prefix>_<member>_t`` typedef and an enum member a ``<prefix>_<member>_e``
    one, both referenced by name; plain/array members use their inline
    ``sv_decl``. Named (not anonymous) so verible stays clean.
    """
    out: list[dict] = []
    decls: list[str] = []
    for m in members:
        if m.struct:
            out += _collect_struct_typedefs(m.struct, f"{prefix}_{m.name}")
            decls.append(f"{prefix}_{m.name}_t {m.name}")
        elif m.enum:
            nm = f"{prefix}_{m.name}_e"
            out.append({"kind": "enum", "name": nm, "width": m.width, "labels": m.enum})
            decls.append(f"{nm} {m.name}")
        else:
            decls.append(m.sv_decl)
    out.append({"kind": "struct", "name": f"{prefix}_t", "decls": decls})
    return out


def _four_state(typedefs: list[dict]) -> list[dict]:
    """`typedefs` with 4-state members, for a struct that is SAMPLED: in a `bit` an X of
    the design is a 0, so a check against 0 passes and a covergroup counts it."""
    return [
        td
        if td["kind"] == "enum"
        else {**td, "decls": [re.sub(r"^bit ", "logic ", d) for d in td["decls"]]}
        for td in typedefs
    ]


def _legal_enum(labels: dict[str, int]) -> str:
    """The label a field of this enum starts at: the one that is 0, as a plain field
    starts at 0, else the first one written."""
    return next((n for n, v in labels.items() if v == 0), next(iter(labels)))


def _legal_struct(members: list[StructMember], path: str) -> tuple[int, list[str]]:
    """The value a packed struct starts at, every member 0 except an enum without a 0,
    and what its enums then hold (`.op = NOP`). The first member has the top bits."""
    value = 0
    holds: list[str] = []
    for m in members:
        here, part = f"{path}.{m.name}", 0
        if m.enum:
            label = _legal_enum(m.enum)
            part = m.enum[label]
            holds.append(f"{here} = {label}")
        elif m.struct:
            part, inside = _legal_struct(m.struct, here)
            holds += inside
        value = value << m.bit_width | part
    return value, holds


def _is_type_name(text: str) -> bool:
    """Whether a static cast can be written with it: `op_t`, `pkg::op_t`, `int`,
    `cls#(.W($clog2(4)))::t`."""
    while (less := re.sub(r"\([^()]*\)", "@", text)) != text:
        text = less
    name = r"[A-Za-z_]\w*"
    return re.fullmatch(rf"{name}((\s*#\s*@)?::{name})*", text) is not None


# The variables of the monitor's sample_dut() and of its class: there `t'(x)` is a cast
# to the VARIABLE `t`, not to an imported type of that name.
_MONITOR_NAMES = frozenset("t tr vif cfg ap request_ap m_req_seen".split())


class PortConfig(_SchemaModel):
    name: str
    width: int = 1
    # C3 — parameterized width: this scalar port's width is the named agent parameter
    # (e.g. width_param: W -> `logic [W-1:0]`). Scalar only (no enum/struct/packed).
    width_param: str | None = None
    randomize: bool = True  # inputs, and an inout's `<n>_o` / `<n>_oe`
    # S1 — rand_mode: when false the field is still declared `rand` (so it CAN be
    # randomized) but its rand_mode is disabled by default in the transaction's
    # new() — it holds its value through randomize() until a sequence/test re-enables
    # it via `tr.<field>.rand_mode(1)`. Only on a rand input or inout (a
    # per-field constraint on it is rejected). NOTE: while disabled the field is a
    # fixed state value, so a transaction-level `constraints:` entry referencing it
    # solves against that held value. (No equivalent on the var-length `fields:` yet.)
    rand_mode: bool = True
    # OPEN-DRAIN, on `inouts` only (I2C SDA/SCL, SMBus, any wired-AND bus): a
    # driver may only pull the line LOW or RELEASE it — it can never drive high. So
    # driving a 1 IS releasing.
    # The generated interface emits
    #     assign <n> = (<n>_oe && !<n>_o) ? 1'b0 : 1'bz;
    # per bit under `width_param`; a fixed `width` must be 1 (one port per line). A
    # plain tri-state bus (open_drain: false) drives both levels.
    open_drain: bool = False
    # A line with no driver floats, which silently poisons every sample. A pullup is
    # what makes it read as 1 when everyone has released it. On an `inouts` port, or
    # on an `outputs` port the DUT may release (an interrupt line, say).
    pullup: bool = False
    # S1 — typed fields + constraints (all opt-in; a plain field is byte-identical).
    # BLACK BOX by default: declare named values and QuickUVM generates the
    # testbench's OWN enum (<name>_e) for this field, which self-constrains to its
    # legal values. The TB encodes the spec independently of the DUT's types.
    enum: dict[str, int] | None = None  # {NAME: value} -> typedef enum { NAME=value }
    # WHITE BOX escape hatch (powerful when needed): reference an EXTERNAL SV type
    # (e.g. a DUT/spec package type). The package must be compiled (present in the
    # filelist); a fully-qualified `pkg::type` works as-is, or add the package to
    # project.imports to also use its names unqualified in tb_pkg. Write its `width:`
    # too — the width of a type that is only named here cannot be read from it; a
    # built-in type (`byte`, `logic signed [7:0]`) says its own.
    type: str | None = None
    # Packed composite fields (still interface wires, fixed-width). A multi-dim
    # packed array `bit [d0-1:0]..[dn-1:0]` (packed_dims = [d0,..,dn]) or a packed
    # struct typedef (`struct`). The interface carries the raw bits; the
    # transaction declares the typed field. Mutually exclusive with enum/type.
    packed_dims: list[int] | None = None
    struct: list[StructMember] | None = None
    # SystemVerilog constraint expression for this field, emitted in a transaction
    # constraint block (e.g. "a != 0", "amt inside {[0:31]}", "a < b"). On an inout
    # port: over `<n>_o` (what we drive) and `<n>_oe` (whether we do).
    constraint: str | None = None

    @model_validator(mode="after")
    def _check_name_width(self) -> PortConfig:
        # A port is a signal of the interface and a field of the item, by its own
        # name: `logic [7:0] 9dout;` or `logic input;` never compiles.
        _check_sv_identifier(self.name, "port name")
        # `width: 0` and `width: -3` used to generate a 1-bit port without a word.
        if self.width < 1:
            raise ValueError(
                f"port '{self.name}': width must be >= 1 (got {self.width})."
            )
        return self

    @model_validator(mode="after")
    def _check_field_type(self) -> PortConfig:
        set_specs = [
            k
            for k, v in (
                ("enum", self.enum),
                ("type", self.type),
                ("packed_dims", self.packed_dims),
                ("struct", self.struct),
            )
            if v
        ]
        if len(set_specs) > 1:
            raise ValueError(
                f"port '{self.name}': set at most one type specifier "
                f"(got {set_specs}) — enum/type/packed_dims/struct are exclusive."
            )
        if self.packed_dims is not None and (
            not self.packed_dims or any(d < 1 for d in self.packed_dims)
        ):
            raise ValueError(
                f"port '{self.name}': packed_dims must be a non-empty list of "
                f"dimensions >= 1 (got {self.packed_dims})."
            )
        if self.struct is not None:
            if not self.struct:
                raise ValueError(
                    f"port '{self.name}': struct must declare at least one member."
                )
            seen: set[str] = set()
            for m in self.struct:
                if m.name in seen:
                    raise ValueError(
                        f"port '{self.name}': duplicate struct member '{m.name}'."
                    )
                seen.add(m.name)
        if (self.packed_dims or self.struct) and self.width != 1:
            raise ValueError(
                f"port '{self.name}': do not set 'width' alongside packed_dims/struct "
                f"— the total bit width is derived from the composite (got width="
                f"{self.width})."
            )
        # C3 — a parameterized-width port is a plain scalar (the width is symbolic).
        if self.width_param is not None:
            _check_sv_identifier(self.width_param, f"port '{self.name}' width_param")
            if self.enum or self.type or self.packed_dims or self.struct:
                raise ValueError(
                    f"port '{self.name}': width_param is only for a scalar port "
                    f"(not enum/type/packed_dims/struct)."
                )
            if self.width != 1:
                raise ValueError(
                    f"port '{self.name}': set width_param OR width, not both."
                )
        self._take_type_width()
        return self

    def _take_type_width(self) -> None:
        """A built-in `type:` says how wide the port is: that is its `width`, unless one
        is written. (`width` was 1 without a word: `type: byte` gave the item a byte and
        the interface one wire.) A type of a package cannot be sized from here, and
        needs its `width:`.

        A written width must be the type's. One difference is let through: a type that
        is a name alone and wider than the port (`int` for 8 wires), which holds every
        value of the lines."""
        size = _builtin_type(self.type) if self.type else None
        if size is None or self.width_param:
            return
        if "width" not in self.model_fields_set:
            self.width = size.bits
        elif self.width > size.bits or (self.width != size.bits and size.ranged):
            raise ValueError(
                f"port '{self.name}': `type: {self.type}` is {size.bits} bit(s) and "
                f"`width:` says {self.width} — the interface would have {self.width} "
                f"wire(s) for a field of {size.bits} bit(s). Remove `width:` (the "
                f"type's is taken), or correct one of the two."
            )

    @model_validator(mode="after")
    def _check_enum_values(self) -> PortConfig:
        """Fail closed on enum mistakes that would emit illegal SystemVerilog.

        The typedef renders each value as `<width>'d<value>`, so values must be
        non-negative, fit in `width` bits, and be unique — otherwise SV truncates
        or rejects the enum (a duplicate-value or `'d-1` compile error).
        """
        if self.enum is None:
            return self
        if not self.enum:
            raise ValueError(
                f"port '{self.name}': enum must declare at least one value."
            )
        hi = (1 << self.width) - 1
        seen: dict[int, str] = {}
        for label, val in self.enum.items():
            _check_sv_identifier(label, f"port '{self.name}' enum label")
            if not (0 <= val <= hi):
                raise ValueError(
                    f"port '{self.name}': enum value {label}={val} does not fit in "
                    f"{self.width} bit(s) (legal range 0..{hi})."
                )
            if val in seen:
                raise ValueError(
                    f"port '{self.name}': enum values must be unique — '{label}' and "
                    f"'{seen[val]}' both = {val}."
                )
            seen[val] = label
        return self

    @property
    def is_typed(self) -> bool:
        """True if the field declares a non-scalar SV type (enum/struct/array/ext)."""
        return bool(self.enum or self.type or self.packed_dims or self.struct)

    @property
    def bit_width(self) -> int:
        """Total bits the field occupies on the wire (packed/struct → derived)."""
        if self.packed_dims:
            w = 1
            for d in self.packed_dims:
                w *= d
            return w
        if self.struct:
            return sum(m.bit_width for m in self.struct)
        return self.width

    @property
    def sv_span(self) -> str:
        """Declaration span, e.g. ``[7:0] `` (with a trailing space) or ``[W-1:0] ``
        for a parameterized width (C3); empty for a 1-bit scalar. Used for the raw
        interface signal and the scalar transaction field."""
        if self.width_param:
            return f"[{self.width_param}-1:0] "
        w = self.bit_width
        return f"[{w - 1}:0] " if w > 1 else ""

    @property
    def lanes(self) -> int | str:
        """How many wires the port is, as SystemVerilog writes it: `bit_width`, or the
        parameter's name — a parameterized port has no number here, and `bit_width`
        answers 1 for it."""
        return self.width_param or self.bit_width

    def sv_value(self, value: int) -> str:
        """`value` as a literal of the port's width: ``8'd5``, ``W'(64'd5)``."""
        if self.width_param:
            return f"{self.width_param}'({max(64, value.bit_length())}'d{value})"
        return f"{self.bit_width}'d{value}"

    @property
    def sv_type(self) -> str:
        """The SystemVerilog type for this field's declaration."""
        if self.enum:
            return f"{self.name}_e"
        if self.type:
            return self.type
        if self.struct:
            return f"{self.name}_t"
        if self.packed_dims:
            return "bit " + "".join(f"[{d - 1}:0]" for d in self.packed_dims)
        return f"bit [{self.width - 1}:0]" if self.width > 1 else "bit"

    def sampled(
        self, field: str, raw: str, hidden: Collection[str] = _MONITOR_NAMES
    ) -> str:
        """The statement that copies the interface's bits `raw` into the item's `field`.

        Every bit is kept, also of a value the `enum` does not name: the driver parks
        its lines at all ones before the first item, a passive agent sees what another
        master drives, a DUT may leave its states. A failed `$cast` would leave the
        field as `new()` made it (X), and the model would predict from that. A static
        cast assigns the bits whatever they are; `name()` of such a value is empty.
        A `type:` that is no type name (`logic signed [7:0]`, whose `$cast` cannot
        fail), or a bare name that is something else where this is written, keeps the
        `$cast`: a variable there (`hidden`), or a member every component has (an
        imported type `status`: `status'(x)` casts to the function's value).
        """
        bare = (self.type or "").strip()
        if self.enum or (
            self.type
            and _is_type_name(bare)
            and bare not in hidden
            and bare not in _UVM_COMPONENT_MEMBERS
        ):
            return f"{field} = {self.sv_type}'({raw});"
        if self.type:
            return f"void'($cast({field}, {raw}));"
        return f"{field} = {raw};"

    @property
    def struct_typedefs(self) -> list[dict]:
        """Named packed-struct typedefs to emit (innermost first) for a struct port.

        Each NESTED struct becomes its own `<port>_<path>_t` typedef — verible
        requires named structs — and a member references the nested typedef by
        name. Returns dicts `{name, decls}`; empty for a non-struct port.
        """
        if not self.struct:
            return []
        return _collect_struct_typedefs(self.struct, self.name)

    @property
    def sampled_typedefs(self) -> list[dict]:
        """`struct_typedefs` for an OUTPUT, which is sampled: 4-state members."""
        return _four_state(self.struct_typedefs)

    @property
    def sampled_type(self) -> str:
        """`sv_type` for an OUTPUT: 4-state, as a plain-width output is (`logic`). The
        model compares with `===`, which is there to see an X; a `bit` has none."""
        if self.packed_dims:
            return "logic " + "".join(f"[{d - 1}:0]" for d in self.packed_dims)
        return self.sv_type

    @property
    def legal_start(self) -> tuple[str, list[str]] | None:
        """The bits `new()` gives an input that is not randomized and is an enum, or a
        struct with an enum inside, and what they mean. Such a type is 4-state, so
        without this it starts at X, which the driver puts on the DUT's pin; a plain
        input starts at 0.

        A number, neither the label nor a cast by the typedef's name: in the item's
        class another field (`op_e` beside the enum `op`), or a method that the class
        inherits (`copy`), hides either. A packed struct takes a number as it is, an
        enum through `$cast`."""
        if self.randomize and self.rand_mode:
            return None
        if self.enum:
            label = _legal_enum(self.enum)
            return f"{self.width}'d{self.enum[label]}", [f" = {label}"]
        bits, holds = _legal_struct(self.struct or [], "")
        return (f"{self.bit_width}'h{bits:x}", holds) if holds else None

    @property
    def dpi_sv_type(self) -> str:
        """SV scalar type for this field as a DPI-C argument (by width, K0)."""
        w = self.bit_width
        return (
            "byte"
            if w <= 8
            else "shortint"
            if w <= 16
            else "int"
            if w <= 32
            else "longint"
        )

    @property
    def dpi_c_type(self) -> str:
        """C scalar type matching dpi_sv_type (K0)."""
        w = self.bit_width
        return (
            "char"
            if w <= 8
            else "short"
            if w <= 16
            else "int"
            if w <= 32
            else "long long"
        )


class FieldConfig(_SchemaModel):
    """A transaction-only field (S1): variable-length data that is NOT an
    interface wire — a dynamic array or queue serialized by user pragma code in
    the driver/monitor. QuickUVM owns its declaration, randomization, field
    automation and constraints; the bus (de)serialization stays user code
    ("skeleton, not magic"). Opt-in: an agent with no `fields` is byte-identical.
    """

    name: str
    element_width: int = 8  # width of each element, e.g. 8 -> bit [7:0] x[]
    kind: Literal["dynamic", "queue"] = "dynamic"  # x[]  vs  x[$]
    randomize: bool = True
    # Sane default size bound so an unconstrained `rand` array can't randomize to a
    # runaway size; widen/narrow via these. Set bound_size:false to suppress the
    # auto-bound entirely and own sizing through `constraints:` (avoids a silent
    # contradiction between the implicit bound and a user size relation).
    min_size: int = 0
    max_size: int = 64
    bound_size: bool = True

    @field_validator("name")
    @classmethod
    def _check_name(cls, v: str) -> str:
        _check_sv_identifier(v, "field name")
        return v

    @model_validator(mode="after")
    def _check_bounds(self) -> FieldConfig:
        if self.element_width < 1:
            raise ValueError(f"field '{self.name}': element_width must be >= 1.")
        if self.min_size < 0:
            raise ValueError(f"field '{self.name}': min_size must be >= 0.")
        floor = max(1, self.min_size)
        if self.max_size < floor:
            raise ValueError(
                f"field '{self.name}': max_size ({self.max_size}) must be >= "
                f"{floor} (max of 1 and min_size)."
            )
        if (self.min_size, self.max_size) != (0, 64) and not (
            self.bound_size and self.randomize
        ):
            size = f"{self.name}.size()"
            bound = (
                f"{size} <= {self.max_size}"
                if self.min_size == 0
                else f"{size} >= {self.min_size}"
                if self.max_size == 64
                else f"{size} inside {{[{self.min_size}:{self.max_size}]}}"
            )
            why = "bound_size: false" if self.randomize else "randomize: false"
            raise ValueError(
                f"field '{self.name}': min_size/max_size are the automatic size "
                f"bound, and `{why}` turns it off — they would do nothing. "
                + (
                    f"Drop `bound_size: false`, or write the bound in the agent's "
                    f"`constraints:` (`{bound}`)."
                    if self.randomize
                    else "Drop them: whoever fills the field sets its size."
                )
            )
        return self

    @property
    def sv_element_type(self) -> str:
        """SV element type for the array/queue declaration."""
        return f"bit [{self.element_width - 1}:0]" if self.element_width > 1 else "bit"

    @property
    def sv_decl_suffix(self) -> str:
        """`[$]` for a queue, `[]` for a dynamic array."""
        return "[$]" if self.kind == "queue" else "[]"


# "inouts" = an `inout` wire both the DUT and the TB drive (I2C SDA/SCL, any
# tri-state bus). It is a third category because neither TB-driven nor DUT-driven
# can express a net that must be RELEASED.
PortMap = dict[Literal["inputs", "outputs", "inouts"], list[PortConfig]]


def _default_ports() -> PortMap:
    return {"inputs": [], "outputs": []}


class SequenceConfig(_SchemaModel):
    """One generated sequence in an agent's library (S2).

    Opt-in: an agent with no `sequences` keeps only the legacy `<agent>_sequence`
    (byte-identical). `random` and `incrementing` generate working bodies;
    `directed`/`reset`/`error` generate a skeleton with a pragma body for the user.
    """

    name: str
    kind: Literal["random", "incrementing", "directed", "reset", "error", "nested"] = (
        "random"
    )
    count: int = 100
    field: str | None = None  # the input field to step — required by 'incrementing'
    # 'nested' (sequence-of-sequences): sibling library sequences started in order
    # on this sequence's sequencer. Each step must be a declared, non-nested
    # sequence of the same agent (validated in AgentConfig).
    steps: list[str] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def _check_name(cls, v: str) -> str:
        # name becomes `class <name>` and file <name>.svh — must be a legal identifier
        _check_sv_identifier(v, "sequence name")
        return v

    @model_validator(mode="after")
    def _check_kind(self) -> SequenceConfig:
        if self.kind == "incrementing" and not self.field:
            raise ValueError(
                f"sequence '{self.name}': kind 'incrementing' requires a 'field' to "
                f"step."
            )
        if self.field and self.kind != "incrementing":
            raise ValueError(
                f"sequence '{self.name}': 'field' only applies to kind "
                f"'incrementing' (got '{self.kind}')."
            )
        if self.kind == "nested" and not self.steps:
            raise ValueError(
                f"sequence '{self.name}': kind 'nested' requires a non-empty 'steps' "
                f"list of sibling sequences to run."
            )
        if self.kind != "nested" and self.steps:
            raise ValueError(
                f"sequence '{self.name}': 'steps' only applies to kind 'nested' "
                f"(got '{self.kind}')."
            )
        if self.count < 1:
            raise ValueError(f"sequence '{self.name}': count must be >= 1.")
        if self.kind == "nested" and self.count != 100:
            raise ValueError(
                f"sequence '{self.name}': a nested sequence runs its steps once and "
                f"has no item count — `count: {self.count}` would do nothing. Set "
                f"count on its steps, or repeat them in `steps`."
            )
        return self


class TestSeqSel(_SchemaModel):
    """A test's selection of a single agent-library sequence to run (S2).

    `count` (optional) overrides the selected sequence's item count for this test
    — the generated sequence exposes `count` as a settable member.
    """

    agent: str
    name: str
    count: int | None = None

    @model_validator(mode="after")
    def _check(self) -> TestSeqSel:
        if self.count is not None and self.count < 1:
            raise ValueError(
                f"test sequence selector '{self.name}': count must be >= 1 (got "
                f"{self.count})."
            )
        return self


class VseqStep(_SchemaModel):
    """One sub-sequence start inside a virtual sequence (C2)."""

    agent: str
    sequence: str  # a library sequence of `agent`, or its default <agent>_sequence


class VseqConfig(_SchemaModel):
    """A virtual sequence: coordinates per-agent sub-sequences via the vsqr (C2).

    `mode: sequential` starts the steps in order; `parallel` starts them in a
    fork…join. Each step targets an active agent's sequencer through the
    `env_vsqr` handles. Opt-in: declaring any `virtual_sequences` generates env_vsqr +
    env_vseq_base; absent ⇒ no virtual-sequence layer (byte-identical).
    """

    name: str
    mode: Literal["sequential", "parallel"] = "sequential"
    body: list[VseqStep] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def _check_name(cls, v: str) -> str:
        _check_sv_identifier(v, "vsequence name")
        return v

    @model_validator(mode="after")
    def _check_body(self) -> VseqConfig:
        if not self.body:
            raise ValueError(
                f"vsequence '{self.name}': declare at least one step in 'body'."
            )
        return self


class ParamConfig(_SchemaModel):
    """C3 — a SystemVerilog parameter on an agent VIP (e.g. a data width).

    Makes the agent's interface AND all its UVM classes parameterized `#(...)`, so
    the same VIP can be reused at different widths. Port widths reference it via
    `width_param`. Opt-in: an agent with no `parameters` is byte-identical.
    """

    name: str
    type: str = "int"
    default: int

    @model_validator(mode="after")
    def _check(self) -> ParamConfig:
        _check_sv_identifier(self.name, "parameter name")
        if not _param_type_ok(self.type):
            raise ValueError(
                f"parameter '{self.name}': type '{self.type}' is not a type the "
                f"agent's interface can declare it with. Use a built-in type "
                f"(int, integer, longint, shortint, byte, time, bit, logic, reg — "
                f"with `signed` / `unsigned`, and for bit / logic / reg a range "
                f"such as `logic [15:0]` —, real, shortreal, realtime), or name a "
                f"type with its scope (`pkg::width_t`, `$unit::width_t`): the "
                f"parameter is declared in the interface's header, where a type "
                f"imported into the agent's package is not visible."
            )
        _check_fits_type(
            self.type, self.default, f"parameter '{self.name}': the default"
        )
        return self


class InstanceConfig(_SchemaModel):
    """C3 — one concrete instantiation of a parameterized agent VIP.

    Lets the SAME parameterized VIP be instantiated more than once in one bench
    at different parameter values (e.g. an 8-bit and a 16-bit datapath), each
    with its own interface, DUT, agent and scoreboard. `values` overrides the
    agent's parameter defaults for this instance. Opt-in: an agent with no
    `instances` keeps the legacy single-instantiation wiring (byte-identical).
    """

    name: str  # handle / scoreboard base for this instantiation (e.g. io8)
    values: dict[str, int] = Field(default_factory=dict)  # parameter name -> value

    @model_validator(mode="after")
    def _check(self) -> InstanceConfig:
        # only ever a prefix (`io8_agnt`, `io8_cfg`, `io8_if_inst`, `<dut>_io8_…`)
        _check_sv_identifier(self.name, "instance name", keywords=_SV_KEYWORDS_BASE)
        return self


# What a generated configuration class has before its first field: `uvm_object` (1.1d,
# 1.2 and 1800.2), `uvm_object_utils`, and what the language gives every class.
_UVM_OBJECT_MEMBERS = frozenset(
    """
    __m_uvm_field_automation __m_uvm_status_container clone compare constraint_mode
    convert2string copy create do_compare do_copy do_execute_op do_pack do_print
    do_record do_unpack get_full_name get_inst_count get_inst_id get_name
    get_object_type get_randstate get_type get_type_name get_uvm_seeding
    m_get_report_object m_inst_count m_inst_id m_leaf_name m_pack m_unpack_post
    m_unpack_pre m_unsupported_set_local pack pack_bytes pack_ints pack_longints
    post_randomize pre_randomize print rand_mode randomize record reseed set_int_local
    set_local set_name set_object_local set_randstate set_string_local set_uvm_seeding
    sprint srandom type_id type_name unpack unpack_bytes unpack_ints unpack_longints
    use_uvm_seeding
    """.split()
)
# The values of UVM's own enumerations that do not begin with `UVM_`: of 1.1d, and the
# last five of every version.
_UVM_ENUM_VALUES = frozenset(
    """
    BODY CREATED ENDED FINISHED POST_BODY POST_START PRE_BODY PRE_START SEQ_ARB_FIFO
    SEQ_ARB_RANDOM SEQ_ARB_STRICT_FIFO SEQ_ARB_STRICT_RANDOM SEQ_ARB_USER
    SEQ_ARB_WEIGHTED STOPPED BEGIN_REQ BEGIN_RESP END_REQ END_RESP UNINITIALIZED_PHASE
    """.split()
)
_INT_LOW, _INT_HIGH = -(1 << 31), (1 << 31) - 1
# An integer as every `int` key of the schema is read: YAML's own, `yes` / `no` as 1 / 0
# and a text of digits.
_AS_INT: TypeAdapter[int] = TypeAdapter(int)
# ... and as the generated reader reads it on the command line (`<dut>_plusargs.svh`).
_PLUSARG_NUMBER = re.compile(r"-?(?:0x[0-9a-fA-F]+|[0-9]+)")


class KnobConfig(_SchemaModel):
    """One declared field of a configuration class (`knobs:`).

    `agents[].knobs` are fields of `<agent>_cfg`, `knobs: {env: [...]}` of
    `<dut>_env_cfg` and `knobs: {test: [...]}` of `<dut>_test_cfg`. A test gives a value
    with `knobs: {<address>: <value>}`, a run with `+knob.<address>=<value>`
    (`ProjectConfig.knob_views` has the addresses). Exactly one of `width` (1 to 64
    bits, unsigned), `type: int` (32 bits, signed) and `enum`.
    """

    name: str
    width: int | None = None
    type: Literal["int"] | None = None
    enum: dict[str, int] | None = None
    # a number, or the name of a value of `enum`
    default: Any
    # the comment next to the field
    description: str | None = None

    @model_validator(mode="after")
    def _check_knob(self) -> KnobConfig:
        _check_sv_identifier(self.name, "knob name")
        given = [k for k in ("width", "type", "enum") if getattr(self, k) is not None]
        if len(given) != 1:
            raise ValueError(
                f"give one of width, type: int, enum"
                f"{' (got ' + ' and '.join(given) + ')' if given else ''}."
            )
        if self.width is not None and not 1 <= self.width <= 64:
            raise ValueError(f"width must be 1 to 64 (got {self.width}).")
        if self.enum is not None:
            self._check_enum(self.enum)
        try:
            self.default = self.read(self.default)
        except ValueError as e:
            raise ValueError(
                f"it needs a default that fits it: {self.default} {e}."
            ) from None
        if has_marker_lines("\n".join(self.sv_lines)):
            raise ValueError(
                "`description:` is written as a comment in the class, and this one "
                "reads there like a line that fences your own code (`pragma quickuvm "
                "custom ...`). Write it with other words."
            )
        return self

    @staticmethod
    def _check_enum(enum: dict[str, int]) -> None:
        if not enum:
            raise ValueError("`enum:` must have at least one value.")
        seen: dict[int, str] = {}
        for label, value in enum.items():
            _check_sv_identifier(label, "enum value")
            if not 0 <= value <= _INT_HIGH:
                raise ValueError(
                    f"enum value {label}={value} does not fit (0 to {_INT_HIGH})."
                )
            if value in seen:
                raise ValueError(
                    f"enum values must be unique: '{label}' and '{seen[value]}' are "
                    f"both {value}."
                )
            seen[value] = label

    @property
    def limits(self) -> tuple[int, int]:
        """The lowest and the highest number the field holds."""
        if self.width is None:
            return _INT_LOW, _INT_HIGH
        return 0, (1 << self.width) - 1

    @property
    def wanted(self) -> str:
        """What a value must be, in words: the end of "... must be"."""
        if self.enum:
            return _either(list(self.enum))
        return "a number from {} to {}".format(*self.limits)

    def read(self, value: object) -> int | str:
        """A value written in the YAML, as the field holds it. The ValueError says only
        "must be ...": what was written, and where, is the caller's to say."""
        if self.enum:
            if isinstance(value, str) and value in self.enum:
                return value
            hint = ""
            if isinstance(value, bool):
                hint = (
                    " (YAML reads on, off, yes and no without quotes as true / false: "
                    "write such a name in quotes)"
                )
            raise ValueError(f"must be {self.wanted}{hint}")
        number: int | None
        if isinstance(value, str) and _PLUSARG_NUMBER.fullmatch(value):
            number = int(value, 16 if "0x" in value else 10)
        else:
            try:
                number = _AS_INT.validate_python(value)
            except ValidationError:
                number = None
        low, high = self.limits
        if number is None or not low <= number <= high:
            raise ValueError(f"must be {self.wanted}")
        return number

    def plusarg(self, value: object) -> str:
        """The same for a value of `regress.runs[].plusargs`: what goes on the command
        line for it. As it is written (`0x1F`) where the generated reader takes that,
        else the number it stands for (`yes` is 1, as in a test)."""
        held = self.read(value)
        if (
            isinstance(value, str)
            and _PLUSARG_NUMBER.fullmatch(value)
            and not (self.width and value[0] == "-")
        ):
            return value
        return str(held)

    def sv_value(self, value: int | str, scope: str = "") -> str:
        """`value` as SystemVerilog writes it; `scope` is the class an enumeration's
        names are in, with its `::`, where the code stands outside that class."""
        if self.enum:
            return f"{scope}{value}"
        if self.width:
            return f"{self.width}'d{value}"
        # `-2147483648` is the number 2147483648, which no `int` holds, with a minus
        return "32'sh80000000" if value == _INT_LOW else str(value)

    @property
    def sv_lines(self) -> list[str]:
        """The field's declaration in its class, a line each, not indented."""
        kind = "int"
        lines: list[str] = []
        if self.width:
            kind = f"bit [{self.width - 1}:0]" if self.width > 1 else "bit"
        elif self.enum:
            kind = f"{self.name}_e"
            values = [f"{label} = {value}" for label, value in self.enum.items()]
            one = f"typedef enum {{{', '.join(values)}}} {kind};"
            if len(one) <= 98:
                lines.append(one)
            else:
                lines += ["typedef enum {", *(f"  {v}," for v in values[:-1])]
                lines += [f"  {values[-1]}", f"}} {kind};"]
        field = f"{kind} {self.name} = {self.sv_value(self.default)};"
        said = " ".join((self.description or "").split())
        if said and len(field) + len(said) <= 93:
            field += f"  // {said}"
        elif said:
            lines = [*(f"// {w}" for w in textwrap.wrap(said, 92)), *lines]
        return [*lines, field]


def _either(names: list[str]) -> str:
    """`a`, `a or b`, `a, b or c`."""
    if len(names) < 2:
        return "".join(names)
    return f"{', '.join(names[:-1])} or {names[-1]}"


def _check_knob_names(
    knobs: list[KnobConfig], who: str, cls: str, has: Collection[str]
) -> None:
    """The fields of ONE generated class: each name of theirs (the field, the values of
    its `enum:` and the typedef `<field>_e`) is declared there once. `has` is what the
    class declares or names besides what every `uvm_object` has."""
    names = [k.name for k in knobs]
    typedefs = {f"{k.name}_e": k.name for k in knobs if k.enum}
    labels: dict[str, str] = {}

    def check(name: str, what: str) -> None:
        if name in _UVM_OBJECT_MEMBERS or name in has:
            raise ValueError(f"{who}: {what} '{name}': class {cls} has it already.")
        if name.lower().startswith("uvm_"):
            raise ValueError(
                f"{who}: {what} '{name}': names that begin with `uvm_` are UVM's."
            )
        if name in typedefs:
            raise ValueError(
                f"{who}: {what} '{name}': class {cls} has it already, as the type of "
                f"knob '{typedefs[name]}'."
            )

    for k in knobs:
        if names.count(k.name) > 1:
            raise ValueError(f"{who}: two knobs are named '{k.name}'.")
        check(k.name, "a knob cannot be named")
        for label in k.enum or {}:
            check(label, f"knob '{k.name}' cannot have a value named")
            if label in _UVM_ENUM_VALUES:
                raise ValueError(
                    f"{who}: knob '{k.name}' cannot have a value named '{label}': UVM "
                    f"has a value of that name, so a driver that says `cfg.{k.name} == "
                    f"{label}`, without `{cls}::`, would compare with UVM's number. "
                    f"Rename the value."
                )
            if label in names:
                both = (
                    "the name of the knob itself"
                    if label == k.name
                    else f"also the name of knob '{label}'"
                )
                raise ValueError(
                    f"{who}: '{label}' is a value of '{k.name}' and {both}; both are "
                    f"in class {cls}."
                )
            if label in labels:
                raise ValueError(
                    f"{who}: '{label}' is a value of '{labels[label]}' and of "
                    f"'{k.name}'; both are in class {cls}."
                )
            labels[label] = k.name


def _example_of(written: object, default: str) -> str:
    """The first `name: value` of a block written where a list belongs, as the message
    that refuses it repeats it."""
    if isinstance(written, dict):
        for name, value in written.items():
            if isinstance(value, int | str) and not isinstance(value, bool):
                return f"{name}: {value}"
    return default


def _flow(value: object) -> str:
    """`value` on one line of YAML."""
    return yaml.safe_dump(
        value, default_flow_style=True, sort_keys=False, width=10**6
    ).strip()


def _refuse_values_as_knobs(knobs: object, container: str) -> None:
    """Where a list of fields belongs: values (`knobs: {idle_cycles: 3}` in an agent),
    or a field without its dash."""
    if not isinstance(knobs, dict) or not knobs:
        return
    key = container if container in ("env", "test") else "knobs"
    first, inner = next(iter(knobs.items()))
    field: dict | None = None
    if isinstance(knobs.get("name"), str) or "default" in knobs:
        field = knobs
    elif isinstance(inner, dict):  # `idle_cycles: {width: 8, default: 0}`
        field = {"name": first, **inner}
    if field is not None:
        raise ValueError(
            f"`{key}:` is a list of fields, each after a dash: write "
            f"`- {_flow(field)}`."
        )
    name, _, value = _example_of(knobs, "idle_cycles: 3").partition(": ")
    raise ValueError(
        f"here `{key}:` declares fields, in a list: "
        f"`- {{ name: {name}, width: 8, default: {value} }}`. A value for one test "
        f"goes in that test's `knobs:`, as `{container}.{name}: {value}`."
    )


class BenchKnobs(_SchemaModel):
    """The top-level `knobs:`: the fields of the environment (`env.<knob>`), and those
    every test has (`test.<knob>`)."""

    env: list[KnobConfig] = Field(default_factory=list)
    test: list[KnobConfig] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _check_shape(cls, data: object) -> object:
        if isinstance(data, list) and not data:
            return {}
        if isinstance(data, list) or (
            isinstance(data, dict) and set(data) - {"env", "test"}
        ):
            raise ValueError(
                "the top-level `knobs:` holds two lists, `env:` (the environment's "
                "fields) and `test:` (the tests'). An agent's fields go in the agent."
            )
        if isinstance(data, dict):
            for key in ("env", "test"):
                _refuse_values_as_knobs(data.get(key), key)
            data = {k: [] if v == {} else v for k, v in data.items()}
        return data


class AgentConfig(_SchemaModel):
    name: str
    interface: str
    sequence_item: str
    seq_item_style: Literal["manual", "field_macros"] = "manual"
    active: bool = True
    ports: PortMap = Field(default_factory=_default_ports)
    sequences: list[SequenceConfig] = Field(default_factory=list)  # S2 library
    # S1 — rich stimulus (opt-in, byte-identical when empty):
    fields: list[FieldConfig] = Field(default_factory=list)  # transaction-only data
    constraints: list[str] = Field(default_factory=list)  # transaction-level raw SV
    # A2 — monitor publish qualifier: when set, the monitor writes a transaction to
    # its analysis port only when this port (a valid/handshake signal) is non-zero.
    # Needed for valid-qualified streams (e.g. a two-stream req/rsp scoreboard) so
    # idle/pipeline-fill cycles don't enter the scoreboard. None → emit every cycle.
    emit_when: str | None = None
    # C3 — SystemVerilog parameters (opt-in, byte-identical when empty). Make the
    # interface + all UVM classes of this agent `#(...)`-parameterized.
    parameters: list[ParamConfig] = Field(default_factory=list)
    # C3 — instantiate this parameterized VIP more than once at different values
    # (opt-in, byte-identical when empty). Requires `parameters`.
    instances: list[InstanceConfig] = Field(default_factory=list)
    # I-9 — replicate this agent COUNT times into ONE DUT with vectored ports (N alert
    # lines, N interrupt channels): the alert_handler topology (one agent def, ~63x).
    # I-9 — N IDENTICAL replicas of this agent into ONE vectored DUT (replica i binds
    # bit i of each port). NOT the same axis as C3 `instances`: the two are different
    # cells of a topology x variation matrix —
    #   replicas  = identical copies      x ONE shared vectored DUT
    #   instances = parameterized variants x per-instance DUTs
    # (parameterized x shared is impossible — one vectored port cannot carry per-bit
    # widths — so their mutual exclusion is a theorem, not a pending unification.)
    # Opt-in; 1 (default) is the single-agent wiring, byte-identical.
    replicas: int = 1
    # Declared fields of `<agent>_cfg`, each with an address a test and the command line
    # give it a value by (opt-in, byte-identical when empty). See KnobConfig.
    knobs: list[KnobConfig] = Field(default_factory=list)
    # Runtime: the agent's ORIGINAL name, captured before any H1 namespace prefix is
    # applied (like ProjectConfig.original_dut_name). So a cross-level endpoint into a
    # reused subtree can name the agent as originally declared (`g`, not `left_g`) and
    # the resolver maps it to the prefixed handle. "" = never prefixed.
    original_name: str = Field(default="", exclude=True, repr=False)
    # F2' — consume-by-reference. A referenced agent is wired into the env (its
    # <name>_pkg is imported and its classes instantiated) but its SOURCE is NOT
    # regenerated — it comes from an external, separately-generated VIP. The loader
    # (from_yaml) sets these when an `agents:` entry is a `from_vip` reference;
    # a normally-declared agent has is_reference=False (byte-identical). `ref_filelist`
    # is the path to the VIP's <name>_pkg.f, chained with Cadence `-F` (relative to the
    # file), captured absolute at load and rewritten relative to the output dir on emit.
    is_reference: bool = Field(default=False, exclude=True, repr=False)
    ref_filelist: str = Field(default="", exclude=True, repr=False)
    # The reset PORT the referenced VIP's interface takes: the port's name, "" when
    # it takes none, None when that is not known (an older manifest and no readable
    # interface next to it). From the manifest's `reset:`, else from the header of
    # the VIP's generated interface. The consumer instantiates the interface, so the
    # two must agree — see `_check_vip_resets`.
    ref_reset: str | None = Field(default=None, exclude=True, repr=False)
    # #145 — whether that reset is active low: the manifest's `reset_active_low`
    # (written since 1.8.0), None when it does not say. A subsystem top connects a
    # VIP's reset to a net of its own and must know the level the VIP waits for.
    ref_reset_active_low: bool | None = Field(default=None, exclude=True, repr=False)
    # The delay after the clock edge in the VIP's `<agent>_if` (`output #<n>`), and the
    # unit it was written in: the manifest's `drive_skew` and `timescale_unit`. None
    # when the manifest does not say (an older one), and then nothing is judged.
    ref_drive_skew: tuple[float, str] | None = Field(
        default=None, exclude=True, repr=False
    )
    # #145 — a BOUNDARY agent of a subsystem top names the composed block whose
    # clock and reset it runs on (`subenvs[].name`): its interface is instantiated
    # on that block's nets, and its driver and monitor wait for that block's reset.
    # None ⇒ the top's shared clock, and the top's own boundary reset when a
    # clocked block has one (`ProjectConfig.boundary_reset`).
    block: str | None = None
    # M1 — multi-clock/reset: name the clock domain / external reset this agent runs on.
    # None ⇒ the sole/first clock, and the reset bound to that clock (byte-identical for
    # a single-clock/single-reset bench).
    clock: str | None = None
    reset: str | None = None
    # M1 — multi AGENT-DRIVEN reset: name which of THIS agent's own input ports it
    # drives as reset (the driver parks it, sequences constrain it inactive, the monitor
    # samples it). None ⇒ fall back to the port named `dut.reset` if the agent has it
    # (single-reset bench is byte-identical). `reset_port_active_low` overrides the
    # `dut.reset_active_low` for this agent (None ⇒ global), for mixed-polarity multi-
    # agent resets. Distinct from `reset` (which names an EXTERNAL reset domain).
    reset_port: str | None = None
    reset_port_active_low: bool | None = None
    # K1 — emit an interface protocol checker (opt-in, byte-identical when False):
    # a sample SVA property on this agent's interface (an output is never X/Z once
    # reset deasserts) plus a `sva_properties` pragma region for your own protocol
    # assertions. Lives IN the interface (no bind), so it samples on the interface's
    # own clk/reset domain and is correct across multi-clock / C3 / H1 for free.
    assertions: bool = False

    # --- Reactive / responder (device) agent -------------------------------------
    # `responder`: the DUT initiates and this agent RESPONDS (an SPI device, a memory
    # slave, an I2C target). The port-direction model is UNCHANGED — the agent still
    # drives the DUT's inputs (which are now the RESPONSE) and samples the DUT's outputs
    # (which are now the REQUEST). Only the driver's timing and the sequence change.
    # Opt-in: `initiator` (default) is byte-identical.
    mode: Literal["initiator", "responder"] = "initiator"
    # Responder only: which SAMPLED port (a DUT output) means "a request arrived". The
    # monitor publishes the request on this qualifier.
    request_valid: str | None = None
    # Responder only, OPTIONAL: the READY half of a valid/ready handshake. When set, the
    # monitor captures on the HANDSHAKE (`request_valid && request_ready`, level, one
    # publish PER CYCLE both are high) instead of edge-detecting `request_valid`. A real
    # AXI-style channel needs this: `valid` is HELD until `ready`, and back-to-back
    # transfers under a held `valid` are DISTINCT requests an edge-detect misses (all
    # but the first). See docs/t6_axi_outstanding_assessment.md. Names a port the
    # monitor samples (the slave's own ready, or the master's response-ready). Opt-in;
    # absent = edge-detect, byte-identical.
    request_ready: str | None = None
    # Responder only, OPTIONAL — and its PRESENCE selects the driver shape:
    #
    #   absent  -> the BLOCKING responder (OpenTitan dv_reactive_agent / Verilab). The
    #              driver parks on get_next_item when it has no item. Correct when the
    #              slave's outputs are only meaningful during a transfer.
    #   present -> the CONTINUOUS responder (OpenHW OBI, CESNET OFM). The DUT samples
    #              our outputs (gnt/ready/valid) EVERY cycle, so parking leaves them
    #              stale or X. The driver becomes non-blocking (`try_next_item`) and
    #              drives these values on a miss, advancing a cycle either way.
    #
    # Declaring `idle:` IS the statement "this bus has a per-cycle obligation", and it
    # carries exactly what that shape needs. A separate `driver_style:` flag would be
    # redundant — and redundant knobs are how a schema starts lying.
    # Keys are DRIVEN ports (the agent's `inputs`).
    # See docs/reactive_agent_investigation.md.
    idle: dict[str, int] = Field(default_factory=dict)

    # HYBRID (initiator + responder). A responder that ALSO accepts proactive TB
    # stimulus on its sequencer — an alert-sender answers the DUT's pings AND
    # spontaneously raises alerts. Opt-in; only for `respond: on_request` (the shape
    # with a request FIFO + a blocking responder sequence). When true the agent STAYS a
    # responder — the env still forks its responder sequence — but it also joins the
    # stimulus agents, so the test starts a proactive sequence on the same sequencer and
    # UVM arbitrates the two (the responder sequence blocks on requests; the proactive
    # one drives when it has an item). Byte-identical when false.
    #
    # The subtlety this closes: the driver's DEAD_RESPONDER counts DRIVES, which the
    # proactive stimulus inflates — so a dead responder would be MASKED (it "drove
    # something", just never a response). A proactive responder therefore gets an
    # un-maskable request-drain liveness on its sequencer instead (proactive stimulus
    # never touches the request FIFO, so an unanswered request always shows).
    proactive: bool = False

    # F1 — THE RESPONSE-TIMING CONTRACT. Responder-only; opt-in; default = today's
    # shape.
    #
    # on_request (default): the DUT HOLDS its request until it is answered. The response
    #       lands the cycle AFTER the request is sampled — STRUCTURALLY, because it
    #       round-trips monitor -> analysis fifo -> responder sequence -> sequencer ->
    # driver -> cb1. That round-trip costs at least one cycle and no pragma can run
    # inside it. `memslave` is correct under this contract only because its FSM sits
    #       in REQ forever, waiting.
    # combinational: ZERO SLACK. The DUT samples our response on the very next edge, so
    # there is no time for a sequencer round-trip. The response is therefore a pure
    #       FUNCTION, evaluated in the driver on the RAW request signals — no clocking
    #       block (cb1's output skew lands after the edge the DUT samples on), no
    #       sequencer, no request fifo. It MAY depend on the current request.
    #
    # A serial device (SPI, full-duplex) needs a THIRD contract — prefetch, where the
    # item
    # is in the driver's hands before the transfer starts, because MISO bit k cannot
    # depend
    # on MOSI bit k. That needs a clock the TB does not generate, so it lands with the
    # sampled clock, where a bench can actually prove it.
    respond: Literal["on_request", "prefetch", "combinational", "pipelined"] = (
        "on_request"
    )

    # PIPELINED responder only. Names the SAMPLED request field (an `outputs` port, e.g.
    # AXI's `arid`) that identifies a transaction. Requests are bucketed into per-ID
    # queues: same-ID answered in arrival order (the AXI ordering rule), cross-ID free
    # to reorder. Without it there is no notion of "which outstanding request is this",
    # so a pipelined responder cannot answer out of order — hence it is required for,
    # and only for, `respond: pipelined`.
    reorder_by: str | None = None

    # PIPELINED responder only. The CROSS-ID arbitration when more than one id has a
    # request waiting (same-ID is always arrival order). `priority` = lowest ready id
    # first (deterministic, the default — can starve a high id under sustained load);
    # `round_robin` = the next ready id after the one served last, wrapping (fair, no
    # starvation); `random` = any ready id (matches PULP's axi_rand_slave). Same-ID FIFO
    # order and the no-strand guarantee hold under every policy.
    reorder_policy: Literal["priority", "round_robin", "random"] = "priority"

    @property
    def is_responder(self) -> bool:
        return self.mode == "responder"

    @property
    def has_responder_seq(self) -> bool:
        """Whether a forever responder SEQUENCE feeds the driver.

        `on_request` and `prefetch` both need one — the driver takes its items from a
        sequencer. They differ in WHEN: on_request's sequence blocks on the observed
        request; prefetch's runs ahead of it, so the driver always has an item in hand.
        A zero-slack responder has no sequencer at all: its driver IS the responder.
        """
        return self.is_responder and not self.is_zero_slack

    @property
    def is_prefetch(self) -> bool:
        """The item must be in the driver's hands BEFORE the transfer starts."""
        return self.is_responder and self.respond == "prefetch"

    @property
    def is_zero_slack(self) -> bool:
        """The DUT gives us ONE cycle. No sequencer round-trip is fast enough."""
        return self.is_responder and self.respond == "combinational"

    @property
    def is_pipelined(self) -> bool:
        """MULTI-OUTSTANDING, out-of-order responder (AXI-style).

        The `on_request` sequence answers ONE response per incoming request (get ->
        respond -> get), so a burst that arrives faster than it is answered is stranded:
        after draining the backlog into a buffer it blocks on a NEW request that never
        comes. A pipelined responder decouples accept from drive — one thread buffers
        every request into per-ID queues, a second drains those queues without waiting
        on the bus — so N requests can be outstanding and answered out of order by
        `reorder_by`. See docs/t6_axi_outstanding_assessment.md.
        """
        return self.is_responder and self.respond == "pipelined"

    @property
    def has_request_fifo(self) -> bool:
        """Whether the response path runs through the monitor -> fifo -> sequence chain.

        A zero-slack responder cannot: that chain costs a cycle it does not have. Its
        driver reads the raw request signals itself. The pipelined shape needs it too —
        its accept thread drains exactly this fifo into per-ID queues.
        """
        return self.is_responder and self.respond in ("on_request", "pipelined")

    @property
    def request_ready_driven(self) -> bool:
        """True when `request_ready` names a port the agent itself DRIVES (a slave's own
        ready). The default input-sampling reads it a cycle BEFORE the DUT-output
        `request_valid`, so the monitor re-samples it raw with the outputs to co-observe
        the handshake at one edge (the fix inouts already get). A sampled ready (a DUT
        output) is already co-observed, so no re-sample is needed."""
        if self.request_ready is None:
            return False
        return any(p.name == self.request_ready for p in self.input_ports)

    @property
    def is_continuous(self) -> bool:
        """The CONTINUOUS responder shape — non-blocking driver + drive-idle-on-miss."""
        return (
            self.is_responder
            and bool(self.idle)
            and self.respond in ("on_request", "pipelined")
        )

    @property
    def is_proactive(self) -> bool:
        """HYBRID responder: answers the DUT AND accepts proactive TB stimulus on its
        sequencer. Only for on_request — its request FIFO's drain is the un-maskable
        liveness (DEAD_RESPONDER's drive count is inflated by proactive stimulus)."""
        return self.is_responder and self.proactive

    @property
    def responder_seq_name(self) -> str:
        """The forever responder sequence (`<agent>_responder_seq`)."""
        return f"{self.name}_responder_seq"

    @property
    def default_seq_name(self) -> str:
        """Class name / file stem of the generated default per-agent sequence
        (`<agent>_seq`). Centralized here so the duplicate-name collision check, the
        vseq step valid-set, the auto-vseq wiring, the generator FileSpec, and the
        sequence + test templates all derive it from one place."""
        return f"{self.name}_seq"

    @property
    def no_p_sequencer(self) -> bool:
        """True when `uvm_declare_p_sequencer` cannot be in the agent's sequences.

        `uvm_sequence_item` has `m_sequencer`, `get_sequencer()` and `set_sequencer()`,
        and the macro declares `p_sequencer` and `m_set_p_sequencer()`: of an agent
        whose sequencer class has such a name, the class is not what the name means
        there. And the member `p_sequencer` hides an item, a parameter or a library
        sequence of that name.
        """
        return (
            self.name in {"m", "p", "get", "set", "m_set_p"}
            or self.sequence_item == "p_sequencer"
            or any(p.name == "p_sequencer" for p in self.parameters)
            or any(s.name == "p_sequencer" for s in self.sequences)
        )

    @property
    def param_decl(self) -> str:
        """The `#(...)` formal parameter declaration, e.g. ` #(parameter int W = 8)`;
        empty when the agent has no parameters (byte-identical)."""
        if not self.parameters:
            return ""
        inner = ", ".join(
            f"parameter {p.type} {p.name} = {p.default}" for p in self.parameters
        )
        return f" #({inner})"

    @property
    def param_args(self) -> str:
        """The `#(W)` formal reference (parameter names) used inside the parameterized
        classes when they name each other's types; empty when unparameterized."""
        if not self.parameters:
            return ""
        return "#(" + ", ".join(p.name for p in self.parameters) + ")"

    @property
    def param_args_values(self) -> str:
        """The `#(8)` concrete reference (default values) used by the env/top to
        instantiate the VIP; empty when unparameterized."""
        if not self.parameters:
            return ""
        return "#(" + ", ".join(str(p.default) for p in self.parameters) + ")"

    def instance_param_args_values(self, inst: InstanceConfig) -> str:
        """The `#(16)` concrete reference for one instance, overriding the
        parameter defaults with the instance's `values`; empty when the agent
        has no parameters."""
        if not self.parameters:
            return ""
        vals = [str(inst.values.get(p.name, p.default)) for p in self.parameters]
        return "#(" + ", ".join(vals) + ")"

    @property
    def input_ports(self) -> list[PortConfig]:
        return self.ports.get("inputs", [])

    @property
    def output_ports(self) -> list[PortConfig]:
        return self.ports.get("outputs", [])

    @property
    def inout_ports(self) -> list[PortConfig]:
        """BIDIRECTIONAL (`inout`) ports — a shared wire both the DUT and the TB drive.

        Neither `inputs` (TB-driven) nor `outputs` (DUT-driven) can express this: the
        net is a `wire`, resolved from both sides, and the TB must be able to RELEASE
        it. Each inout port yields three transaction fields: `<n>_o` (what we drive),
        `<n>_oe` (whether we drive at all) and `<n>` (the RESOLVED value sampled back).
        """
        return self.ports.get("inouts", [])

    def real_widths(self, port: PortConfig) -> list[int]:
        """The width of `port` (one of this agent's) in the generated bench: a list,
        because each of the agent's `instances` may set the parameter. Right only once
        a subsystem's `params` are in — `ProjectConfig._check_parameter_widths`."""
        if not port.width_param:
            return [port.bit_width]
        default = next(p.default for p in self.parameters if p.name == port.width_param)
        if not self.instances:
            return [default]
        return [i.values.get(port.width_param, default) for i in self.instances]

    @property
    def has_inouts(self) -> bool:
        return bool(self.inout_ports)

    @property
    def driven_fields(self) -> dict[str, PortConfig]:
        """Every transaction field this agent DRIVES at the DUT, by name.

        The `inputs`, plus the two fields each `inouts` port synthesises: `<n>_o` (the
        value) and `<n>_oe` (whether we drive it at all). A SERIAL DEVICE drives ONLY
        inouts — an SPI device owns nothing but the shared `sd` lines — so a responder
        whose driven set ignored them would have "nothing to drive as a response" and be
        rejected outright. `<n>_oe` is per-LANE (it has the port's width), because the
        host may own sd[0] while the device owns sd[1] at the same instant.
        """
        out: dict[str, PortConfig] = {p.name: p for p in self.input_ports}
        for p in self.inout_ports:
            out[f"{p.name}_o"] = p.model_copy(update={"name": f"{p.name}_o"})
            out[f"{p.name}_oe"] = p.model_copy(update={"name": f"{p.name}_oe"})
        return out

    @property
    def coverable_fields(self) -> dict[str, PortConfig]:
        """Every transaction field a coverpoint/scoreboard may name.

        That is the declared ports PLUS the fields an `inouts` port synthesises:
        `<n>_o` (what we drive) and `<n>_oe` (whether we drive). `<n>_oe` is usually
        the most interesting thing on a shared bus (who is holding the line?), so
        refusing to cover it would make the feature half-useless.
        """
        out: dict[str, PortConfig] = {p.name: p for _, p in self.all_ports}
        out.update(self.driven_fields)
        return out

    @property
    def all_ports(self) -> list[tuple[Literal["input", "output", "inout"], PortConfig]]:
        """Every DUT port this agent touches, tagged with its DIRECTION AT THE DUT.

        `inout` ports come last and are emitted as `inout wire` on the DUT — a shared
        net, not a driven one.
        """
        result: list[tuple[Literal["input", "output", "inout"], PortConfig]] = []
        for p in self.output_ports:
            result.append(("output", p))
        for p in self.input_ports:
            result.append(("input", p))
        for p in self.inout_ports:
            result.append(("inout", p))
        return result

    @model_validator(mode="before")
    @classmethod
    def _reject_stale_and_runtime_keys(cls, data: object) -> object:
        """Fail-closed at the KEY layer, with teaching errors for the known renames.

        Without the rename hints, `extra="forbid"` would reject the pre-rename keys
        with a bare "extra inputs are not permitted" — correct but unhelpful to
        anyone pasting an old config. And the runtime-only fields (set by the
        loader AFTER validation) must never be accepted from user YAML: plain-yaml
        `is_reference: true` would fabricate a reference to a VIP that does not
        exist. (The from_vip loader sets these post-validation, so rejecting
        them here cannot break the F2' path.)
        """
        if isinstance(data, dict):
            renames = {
                "transaction": "sequence_item",
                "trans_style": "seq_item_style",
                "count": "replicas",
            }
            for old, new in renames.items():
                if old in data:
                    raise ValueError(
                        f"agent key '{old}:' was renamed to '{new}:' — update the "
                        f"config (the old key would otherwise be silently ignored)."
                    )
            if "from_vip" in data:
                raise ValueError(
                    "`from_vip` reference entries are resolved by "
                    "ProjectConfig.from_yaml (it reads the VIP manifest relative "
                    "to the config file); a bare model_validate cannot resolve "
                    "them."
                )
            runtime = {
                "original_name",
                "is_reference",
                "ref_filelist",
                "ref_reset",
                "ref_reset_active_low",
                "ref_drive_skew",
            }
            for k in runtime & set(data):
                raise ValueError(
                    f"agent key '{k}:' is internal (set by the loader for H1/F2' "
                    f"machinery) and is not valid user configuration. To consume a "
                    f"VIP agent by reference, use a {{name, from_vip}} entry in "
                    f"`agents:`."
                )
            _refuse_values_as_knobs(data.get("knobs"), str(data.get("name", "agent")))
            if data.get("knobs") == {}:
                data = {**data, "knobs": []}
        return data

    @field_validator("name", "interface", "sequence_item")
    @classmethod
    def no_spaces(cls, v: str) -> str:
        if " " in v:
            raise ValueError(f"Name '{v}' must not contain spaces.")
        return v

    @model_validator(mode="after")
    def _check_names(self) -> AgentConfig:
        """The agent's names are SystemVerilog names: up to 1.8.0 only spaces were
        refused, and `my-agent` generated `class my-agent_driver`."""
        # the agent's name only ever starts a name (`<agent>_driver`, ...)
        _check_sv_prefix(self.name, "agent name")
        _check_not_uvm(self.name, "agent name", "uvm_agent")
        # the interface and the item are declared by these very names
        _check_sv_identifier(self.interface, f"agent '{self.name}': interface name")
        _check_sv_identifier(
            self.sequence_item, f"agent '{self.name}': sequence_item name"
        )
        if self.sequence_item == "env_cfg":
            raise ValueError(
                f"agent '{self.name}': sequence_item name 'env_cfg' is a member of the "
                f"generated scoreboard and predictor, which use the item — choose "
                f"another name."
            )
        return self

    @model_validator(mode="after")
    def _check_knob_fields(self) -> AgentConfig:
        self.check_knob_names(f"agent '{self.name}'")
        return self

    def check_knob_names(self, who: str) -> None:
        """The fields of `<agent>_cfg`, under the name the agent has now: asked again
        where a prefix has changed it."""
        cls = f"{self.name}_cfg"
        has = {"is_active", "vif", cls, self.interface}
        has |= {p.name for p in self.parameters}
        _check_knob_names(self.knobs, who, cls, has)

    @model_validator(mode="after")
    def _check_port_names(self) -> AgentConfig:
        """A port name is declared once in the interface and once in the item.

        Twice in ONE list here; a name in both `inputs` and `outputs` is the
        older rule below (`validate_ports`), whose advice is another one — two
        names, not one entry."""
        for kind, ports in (
            ("inputs", self.input_ports),
            ("outputs", self.output_ports),
            ("inouts", self.inout_ports),
        ):
            names = [p.name for p in ports]
            for n in names:
                if names.count(n) > 1:
                    raise ValueError(
                        f"agent '{self.name}': port '{n}' is declared twice in "
                        f"`{kind}` — the interface and the sequence item would "
                        f"declare it twice. Keep one entry."
                    )
        # Every agent interface takes its clock as the port `clk` (`interface
        # a_if (input clk, ...)`), whatever the clock domain is called, and names
        # its clocking block `cb1`: a signal of either name is a second
        # declaration of it.
        for p in self.input_ports + self.output_ports + self.inout_ports:
            if p.name == "clk":
                raise ValueError(
                    f"agent '{self.name}': a port named 'clk' — the agent's "
                    f"interface already takes its clock as the port `clk`, so the "
                    f"interface would declare it twice. The testbench top connects "
                    f"the clock to every agent; remove the port."
                )
            if p.name == "cb1":
                raise ValueError(
                    f"agent '{self.name}': a port named 'cb1' — the agent's "
                    f"interface names its clocking block `cb1`, so the interface "
                    f"would declare the name twice. The generated bench cannot "
                    f"carry a signal of that name."
                )
        return self

    @model_validator(mode="after")
    def _check_inouts(self) -> AgentConfig:
        """Fail-closed rules for bidirectional (`inout`) ports."""
        for kind, ports in (("input", self.input_ports), ("output", self.output_ports)):
            for p in ports:
                if p.open_drain:
                    raise ValueError(
                        f"agent '{self.name}': {kind} port '{p.name}' sets "
                        f"`open_drain`, which says how the BENCH drives a shared line "
                        f"— it has no effect on an {kind}. "
                        + (
                            "The DUT alone drives this one: for a line it pulls low "
                            "or releases, set `pullup: true` and drop `open_drain`."
                            if kind == "output"
                            else "If the DUT also drives the line, declare it under "
                            "`inouts`; if the bench alone does, drop the key."
                        )
                    )
        for p in self.input_ports:
            if p.pullup:
                raise ValueError(
                    f"agent '{self.name}': input port '{p.name}' sets `pullup`, but "
                    f"an input of the DUT is driven at all times — it is never "
                    f"released. "
                    f"If the DUT also drives the line, declare it under `inouts`; "
                    f"otherwise drop the key."
                )
        uni = {p.name for p in self.input_ports} | {p.name for p in self.output_ports}
        for p in self.inout_ports:
            typed = "enum" if p.enum else "type" if p.type else "struct"
            if p.enum or p.type or p.struct:
                raise ValueError(
                    f"agent '{self.name}': inout port '{p.name}' sets `{typed}`, "
                    f"which is not supported on a shared line: the item carries what "
                    f"we drive, whether we drive it and the resolved line, and the "
                    f"line can read z or x. Declare it with `width: {p.bit_width}`."
                )
            if p.name in uni:
                raise ValueError(
                    f"agent '{self.name}': inout port '{p.name}' also appears in "
                    f"inputs/outputs. A net is driven from one side or both — pick one."
                )
            if p.open_drain and p.bit_width != 1:
                raise ValueError(
                    f"agent '{self.name}': open_drain port '{p.name}' must be 1 bit "
                    f"(got {p.bit_width}): declare one port per line."
                )
            if p.open_drain and not p.pullup:
                raise ValueError(
                    f"agent '{self.name}': open-drain port '{p.name}' needs "
                    f"`pullup: true`. An open-drain line is never driven high; with "
                    f"no pullup it floats to X the moment everyone releases, and every "
                    f"sample downstream is poisoned. Not a style preference."
                )
        # The transaction adds `<n>_o` / `<n>_oe` per inout port; they must not
        # collide with a declared port of the same name.
        for p in self.inout_ports:
            for suffix in ("_o", "_oe"):
                gen = f"{p.name}{suffix}"
                if gen in uni or any(b.name == gen for b in self.inout_ports):
                    raise ValueError(
                        f"agent '{self.name}': inout port '{p.name}' generates the "
                        f"transaction field '{gen}', which collides with a declared "
                        f"port. Rename one."
                    )
        return self

    @model_validator(mode="after")
    def _check_responder(self) -> AgentConfig:
        """Fail-closed rules for the reactive/responder agent.

        NB the port-direction model is UNCHANGED: a responder still DRIVES the DUT's
        `inputs` (its response) and SAMPLES the DUT's `outputs` (the DUT's request). So
        `request_valid` names a SAMPLED port and `idle` keys name DRIVEN ports.
        """
        driven = self.driven_fields
        sampled = {p.name: p for p in self.output_ports}

        if not self.is_responder:
            if self.request_valid is not None:
                raise ValueError(
                    f"agent '{self.name}': `request_valid` is only valid with "
                    f"`mode: responder` (an initiator has no DUT request to wait for)."
                )
            if self.idle:
                raise ValueError(
                    f"agent '{self.name}': `idle` is only valid with `mode: responder` "
                    f"(it selects the continuous, non-blocking responder driver)."
                )
            if self.reorder_by is not None:
                raise ValueError(
                    f"agent '{self.name}': `reorder_by` is only valid with "
                    f"`mode: responder` + `respond: pipelined`."
                )
            if self.reorder_policy != "priority":
                raise ValueError(
                    f"agent '{self.name}': `reorder_policy` is only valid with "
                    f"`mode: responder` + `respond: pipelined`."
                )
            if self.proactive:
                raise ValueError(
                    f"agent '{self.name}': `proactive` is only valid with "
                    f"`mode: responder` (it makes a responder ALSO accept TB stimulus)."
                )
            if self.request_ready is not None:
                raise ValueError(
                    f"agent '{self.name}': `request_ready` is only valid with "
                    f"`mode: responder` (the ready half of the request handshake)."
                )
            # The last responder-only knob: its six siblings above are rejected on
            # an initiator, but a non-default `respond:` was accepted silently and
            # ignored (the audit's one escaped sweep member).
            if self.respond != "on_request":
                raise ValueError(
                    f"agent '{self.name}': `respond: {self.respond}` is only valid "
                    f"with `mode: responder` (it selects the responder driver "
                    f"shape; an initiator has no response to time)."
                )
            return self

        if not self.active:
            raise ValueError(
                f"agent '{self.name}': `mode: responder` requires `active: true`. A "
                f"responder DRIVES its response — reactive and passive are orthogonal "
                f"(a reactive slave is an ACTIVE component)."
            )
        if not driven:
            raise ValueError(
                f"agent '{self.name}': `mode: responder` needs an `inputs` or `inouts` "
                f"port — there is nothing to drive as a response."
            )
        if self.instances:
            raise ValueError(
                f"agent '{self.name}': `mode: responder` is not yet supported with C3 "
                f"`instances` — each instance would need its own responder, and the "
                f"generated test starts per-instance stimulus on every instance's "
                f"sequencer (which a responder's forever sequence owns)."
            )
        if self.proactive and self.respond != "on_request":
            raise ValueError(
                f"agent '{self.name}': `proactive` requires `respond: on_request` — a "
                f"hybrid's un-maskable liveness is the request-FIFO drain, which only "
                f"on_request has (prefetch/combinational have no request FIFO; "
                f"pipelined already carries its own STRANDED_REQUESTS check)."
            )
        if self.proactive and self.idle:
            raise ValueError(
                f"agent '{self.name}': `proactive` is incompatible with `idle` — a "
                f"continuous (non-blocking) responder drives every cycle, leaving no "
                f"room for a proactive sequence to interleave. A hybrid uses the "
                f"BLOCKING on_request driver (its responder sequence parks on the "
                f"request FIFO, so a proactive sequence gets the sequencer when idle)."
            )
        if self.name in {"m", "get", "set", "m_set_p"}:
            raise ValueError(
                f"agent '{self.name}': `mode: responder` needs another name for the "
                f"agent. Its sequence waits for requests on its sequencer, and inside "
                f"a sequence '{self.name}_sequencer' is a member of UVM's."
            )
        if self.request_valid is None:
            raise ValueError(
                f"agent '{self.name}': `mode: responder` requires `request_valid`: the "
                f"sampled port that means 'the DUT issued a request'."
            )
        rv = sampled.get(self.request_valid)
        if rv is None:
            raise ValueError(
                f"agent '{self.name}': request_valid='{self.request_valid}' must name "
                f"one of this agent's SAMPLED ports (its `outputs` — the DUT drives "
                f"the request). Sampled ports: {sorted(sampled)}."
            )
        if rv.bit_width != 1:
            raise ValueError(
                f"agent '{self.name}': request_valid='{self.request_valid}' must be "
                f"1 bit (it is a qualifier), got {rv.bit_width}."
            )
        # request_ready (optional): the READY half of the handshake. The monitor samples
        # every port, so it may name a DRIVEN port (the slave's arready) or a SAMPLED
        # one (the master's response-ready); either way the item carries it.
        if self.request_ready is not None:
            # It only affects the request-PUBLISH, which exists only for shapes with a
            # monitor -> fifo -> sequence chain. prefetch/combinational read the request
            # in the driver, so request_ready would be validated but silently ignored.
            if not self.has_request_fifo:
                raise ValueError(
                    f"agent '{self.name}': `request_ready` needs `respond: on_request` "
                    f"or `pipelined` (the shapes whose monitor publishes the request); "
                    f"prefetch/combinational read the request in the driver and would "
                    f"ignore it."
                )
            if self.request_ready == self.request_valid:
                raise ValueError(
                    f"agent '{self.name}': `request_ready` must differ from "
                    f"`request_valid` ('{self.request_valid}') — a handshake is valid "
                    f"AND ready, two distinct lines."
                )
            rr = sampled.get(self.request_ready) or driven.get(self.request_ready)
            if rr is None:
                raise ValueError(
                    f"agent '{self.name}': request_ready='{self.request_ready}' must "
                    f"name a port the monitor samples for the handshake. "
                    f"Ports: {sorted(set(sampled) | set(driven))}."
                )
            if rr.bit_width != 1:
                raise ValueError(
                    f"agent '{self.name}': request_ready='{self.request_ready}' must "
                    f"be 1 bit (a handshake qualifier), got {rr.bit_width}."
                )
        # idle composes with on_request and pipelined (the CONTINUOUS shape: the driver
        # lowers a response the cycle after it is taken) and with combinational
        # (zero-slack parking values) — but prefetch has NO per-cycle drive path, so
        # idle+prefetch validated and then generated a bench whose SILENT_RESPONDER
        # check can never be satisfied (it always fails; the request_ready validator
        # walled exactly this shape for the same reason).
        if self.idle and self.respond == "prefetch":
            raise ValueError(
                f"agent '{self.name}': `idle` is incompatible with `respond: "
                f"prefetch` — prefetch pre-computes responses on request arrival "
                f"and has no per-cycle drive loop to hold idle values, so the "
                f"generated per-cycle liveness could never be satisfied."
            )
        for name, val in self.idle.items():
            p = driven.get(name)
            if p is None:
                raise ValueError(
                    f"agent '{self.name}': idle port '{name}' must be one of this "
                    f"agent's DRIVEN ports (its `inputs` — what it drives at the DUT). "
                    f"Driven ports: {sorted(driven)}."
                )
            # (a parameterized width has no number here: `_check_parameter_widths`)
            if val < 0 or not (p.width_param or val < (1 << p.bit_width)):
                raise ValueError(
                    f"agent '{self.name}': idle value {val} for port '{name}' does not "
                    f"fit its {p.lanes}-bit width."
                )

        # PIPELINED — reorder_by names the sampled ID field the per-queue buckets use.
        if self.is_pipelined:
            if self.reorder_by is None:
                raise ValueError(
                    f"agent '{self.name}': `respond: pipelined` requires `reorder_by`: "
                    f"the sampled request field (an `outputs` port, e.g. AXI's `arid`) "
                    f"that identifies which outstanding transaction a response answers "
                    f"— without it there is no per-ID ordering, no way to reorder."
                )
            rb = sampled.get(self.reorder_by)
            if rb is None:
                raise ValueError(
                    f"agent '{self.name}': reorder_by='{self.reorder_by}' must name a "
                    f"SAMPLED port (`outputs`, DUT-driven). Sampled ports: "
                    f"{sorted(sampled)}."
                )
            if self.reorder_by == self.request_valid:
                raise ValueError(
                    f"agent '{self.name}': reorder_by cannot be the request_valid "
                    f"qualifier '{self.request_valid}' — it must be the ID field that "
                    f"distinguishes outstanding requests, not the valid strobe."
                )
            # The generated pick keys buckets with `id_q[int'(<id>)]` and (round_robin)
            # seeds the cursor at -1. A field >= 32 bits could cast to a negative int
            # and alias that sentinel / a real id, so cap the width — a transaction-id
            # space that large is not a real design anyway.
            if rb.bit_width > 31:
                raise ValueError(
                    f"agent '{self.name}': reorder_by='{self.reorder_by}' is "
                    f"{rb.bit_width} bits — too wide for the per-ID pick (keep it "
                    f"<= 31; an id space that large is not a real transaction id)."
                )
        elif self.reorder_by is not None:
            raise ValueError(
                f"agent '{self.name}': `reorder_by` is only valid with "
                f"`respond: pipelined` (got respond='{self.respond}')."
            )
        if not self.is_pipelined and self.reorder_policy != "priority":
            raise ValueError(
                f"agent '{self.name}': `reorder_policy` is only valid with "
                f"`respond: pipelined` (got respond='{self.respond}')."
            )
        return self

    @model_validator(mode="after")
    def _check_constraints(self) -> AgentConfig:
        """A per-field constraint only makes sense on a randomizable field.

        Outputs are sampled from the DUT (non-rand), and a randomize=False input
        is non-rand too — a constraint there would either be dead or make every
        randomize() call fail at runtime, so reject it at config time.
        """
        for p in self.output_ports:
            if p.constraint:
                raise ValueError(
                    f"agent '{self.name}': output port '{p.name}' has a constraint, "
                    f"but outputs are sampled (non-rand). Constraints belong on rand "
                    f"inputs."
                )
            if not p.rand_mode:
                raise ValueError(
                    f"agent '{self.name}': output '{p.name}' sets rand_mode=false, but "
                    f"outputs are sampled (non-rand) — rand_mode only applies to rand "
                    f"input ports."
                )
        for kind, p in [("input", q) for q in self.input_ports] + [
            ("inout", q) for q in self.inout_ports
        ]:
            if p.constraint and not p.randomize:
                raise ValueError(
                    f"agent '{self.name}': {kind} port '{p.name}' has a constraint but "
                    f"randomize=false (non-rand). Set randomize=true or drop it."
                )
            if not p.rand_mode and not p.randomize:
                raise ValueError(
                    f"agent '{self.name}': {kind} port '{p.name}' sets rand_mode=false "
                    f"with randomize=false — a non-rand field has no rand_mode. Set "
                    f"randomize=true (rand, but disabled by default) or drop rand_mode."
                )
            if p.constraint and not p.rand_mode:
                raise ValueError(
                    f"agent '{self.name}': {kind} port '{p.name}' has both a "
                    f"constraint and rand_mode=false — the field is held at its "
                    f"default, so the constraint is checked against that fixed "
                    f"value and may make "
                    f"randomize() fail. Drop the constraint or set rand_mode=true."
                )
        for p in self.inout_ports:
            # the resolved line is sampled, never random: in a constraint it is a
            # state value, x until the first sample
            code = re.sub(
                r"/\*.*?\*/|//[^\n]*"  # comments
                r"|'[sS]?[bodhBODH]\s*[0-9a-fA-FxXzZ?_]+"  # 1'd0 names no `d0`
                r"|\$bits\s*\([^)]*\)",  # a width, not a sample
                " ",
                p.constraint or "",
                flags=re.S,
            )
            if re.search(rf"(?:\bthis\s*\.\s*|(?<![.\w$])){p.name}(?![\w$])", code):
                raise ValueError(
                    f"agent '{self.name}': the constraint of inout port '{p.name}' "
                    f"names `{p.name}`, the line as it is sampled, which is not "
                    f"random. Constrain what the bench drives: `{p.name}_o` (the "
                    f"value) and `{p.name}_oe` (whether it is driven)."
                )
        # A field name must be unique across inputs+outputs: the transaction
        # declares one member per field, and the DPI-C bridge (K0) emits one
        # formal per field — a name in both lists double-declares either way.
        overlap = {p.name for p in self.input_ports} & {
            p.name for p in self.output_ports
        }
        if overlap:
            raise ValueError(
                f"agent '{self.name}': field name(s) {sorted(overlap)} appear in both "
                f"inputs and outputs. Each field maps to one transaction member; use "
                f"distinct names (e.g. an '_in'/'_out' suffix)."
            )
        # S1 — transaction-only fields share the transaction namespace with ports;
        # names must be unique across ports+fields. Constraints must be non-empty.
        port_names = {p.name for p in self.input_ports} | {
            p.name for p in self.output_ports
        }
        for p in self.inout_ports:  # three members each
            port_names |= {p.name, f"{p.name}_o", f"{p.name}_oe"}
        fseen: set[str] = set()
        for f in self.fields:
            if f.name in port_names:
                raise ValueError(
                    f"agent '{self.name}': field '{f.name}' collides with a port of "
                    f"the same name — transaction-only fields and interface ports "
                    f"share the transaction namespace. Use a distinct name."
                )
            if f.name in fseen:
                raise ValueError(f"agent '{self.name}': duplicate field '{f.name}'.")
            fseen.add(f.name)
        for c in self.constraints:
            if not c.strip():
                raise ValueError(
                    f"agent '{self.name}': empty transaction constraint expression."
                )
        # A2 — the emit qualifier must name a 1-bit port the monitor samples: the
        # gate is `if (tr.<emit_when>)`, so a multi-bit field would be a surprising
        # reduction-OR rather than a clean valid/handshake test.
        if self.emit_when is not None:
            ew = next(
                (
                    p
                    for p in self.input_ports + self.output_ports
                    if p.name == self.emit_when
                ),
                None,
            )
            if ew is None:
                raise ValueError(
                    f"agent '{self.name}': emit_when='{self.emit_when}' is not a port "
                    f"of this agent (it must name a sampled valid/handshake signal)."
                )
            if ew.bit_width != 1:
                raise ValueError(
                    f"agent '{self.name}': emit_when='{self.emit_when}' is "
                    f"{ew.bit_width} bits — it must be a 1-bit valid/handshake signal "
                    f"(the monitor gates on `if (tr.{self.emit_when})`)."
                )
        seen: set[str] = set()
        ports_by_name = {p.name: p for p in self.input_ports}
        for s in self.sequences:
            if s.name in seen:
                raise ValueError(
                    f"agent '{self.name}': duplicate sequence name '{s.name}'."
                )
            seen.add(s.name)
            if s.name == self.default_seq_name:
                raise ValueError(
                    f"agent '{self.name}': sequence '{s.name}' collides with the "
                    f"generated default sequence — choose another name."
                )
            if s.kind == "incrementing":
                fld = ports_by_name.get(s.field or "")
                if fld is None or not fld.randomize:
                    raise ValueError(
                        f"agent '{self.name}': sequence '{s.name}' steps field "
                        f"'{s.field}', which is not a randomizable input port."
                    )
                if not fld.rand_mode:
                    raise ValueError(
                        f"agent '{self.name}': sequence '{s.name}' steps field "
                        f"'{s.field}', which has `rand_mode: false`: randomize() keeps "
                        f"the field at 0, so the second item, which must be 1, fails. "
                        f"Remove `rand_mode: false`, or step another field."
                    )
                if fld.is_typed:
                    raise ValueError(
                        f"agent '{self.name}': sequence '{s.name}' steps field "
                        f"'{s.field}', which is enum/typed/composite — 'incrementing' "
                        f"needs a plain integral field."
                    )
                if fld.constraint:
                    raise ValueError(
                        f"agent '{self.name}': sequence '{s.name}' steps field "
                        f"'{s.field}', which also has a per-field constraint — "
                        f"stepping and constraining the same field conflict."
                    )
        # 'nested' steps must reference declared, non-nested sibling sequences
        # (no self-reference / nesting-of-nested → no cycles).
        kind_by_name = {s.name: s.kind for s in self.sequences}
        for s in self.sequences:
            if s.kind != "nested":
                continue
            for step in s.steps:
                if step == s.name:
                    raise ValueError(
                        f"agent '{self.name}': nested sequence '{s.name}' lists "
                        f"itself as a step."
                    )
                if step not in kind_by_name:
                    raise ValueError(
                        f"agent '{self.name}': nested sequence '{s.name}' step "
                        f"'{step}' is not a declared sequence of this agent."
                    )
                if kind_by_name[step] == "nested":
                    raise ValueError(
                        f"agent '{self.name}': nested sequence '{s.name}' step "
                        f"'{step}' is itself nested — only non-nested sequences may "
                        f"be composed (avoids cycles)."
                    )
        # C3 — parameters: unique names; a port width_param must name a declared one.
        pnames = [p.name for p in self.parameters]
        if len(pnames) != len(set(pnames)):
            raise ValueError(f"agent '{self.name}': duplicate parameter name.")
        if "count" in pnames and self.sequences:
            # every library sequence has `int unsigned count` (S2): a parameter
            # of that name is a second declaration of it in the same class
            raise ValueError(
                f"agent '{self.name}': a parameter named 'count' — every sequence "
                f"of its library has a member of that name. Rename the parameter."
            )
        for p in self.input_ports + self.output_ports + self.inout_ports:
            if p.width_param is not None and p.width_param not in pnames:
                raise ValueError(
                    f"agent '{self.name}': port '{p.name}' width_param "
                    f"'{p.width_param}' is not a declared parameter of this agent "
                    f"(parameters: {pnames})."
                )
        # C3 — instances: each is a concrete instantiation of THIS parameterized VIP.
        if self.instances:
            if not self.parameters:
                raise ValueError(
                    f"agent '{self.name}': `instances` requires `parameters` — each "
                    f"instance overrides the agent's parameter values."
                )
            iseen: set[str] = set()
            for inst in self.instances:
                if inst.name in iseen:
                    raise ValueError(
                        f"agent '{self.name}': duplicate instance name '{inst.name}'."
                    )
                iseen.add(inst.name)
                for k in inst.values:
                    if k not in pnames:
                        raise ValueError(
                            f"agent '{self.name}': instance '{inst.name}' sets unknown "
                            f"parameter '{k}' (parameters: {pnames})."
                        )
                    _check_fits_type(
                        next(p.type for p in self.parameters if p.name == k),
                        inst.values[k],
                        f"agent '{self.name}': instance '{inst.name}': parameter '{k}'",
                    )
        # I-9 — count: N identical replicas sharing one vectored DUT.
        if self.replicas < 1:
            raise ValueError(f"agent '{self.name}': `replicas` must be >= 1.")
        if self.replicas > 1:
            if self.instances or self.parameters:
                raise ValueError(
                    f"agent '{self.name}': `replicas` (identical copies into one "
                    f"vectored DUT) is mutually exclusive with C3 `instances`/"
                    f"`parameters` (parameterized variants, each its own DUT) — a "
                    f"vectored port cannot carry per-bit widths."
                )
            if self.is_responder and not self.proactive:
                raise ValueError(
                    f"agent '{self.name}': `replicas` is not yet supported with a PURE "
                    f"`mode: responder` — a proactive HYBRID (`proactive: true`) IS "
                    f"supported (N hybrid alert-senders into one DUT: the "
                    f"alert_handler topology), but a pure responder's shared-DUT "
                    f"wiring is unvalidated."
                )
        return self


class InstanceView:
    """A computed per-instantiation view for the env/top/scoreboard templates.

    There is one per `InstanceConfig` of a parameterized agent. It shares the
    agent's VIP class names (interface, sequence_item, cfg, agent) but carries
    instance-scoped handle/interface/DUT/vif/scoreboard names and this
    instance's concrete `#(..)` args, so N instances coexist without collision.
    Not user config — built by `ProjectConfig.instance_views`.
    """

    def __init__(
        self,
        agent: AgentConfig,
        name: str,
        pav: str,
        shared: bool = False,
        index: int = 0,
    ):
        self.agent = agent
        self.name = name  # instance base name, e.g. io8
        self.pav = pav  # concrete args for this instance, e.g. #(16)
        # I-9 — a `count` replica: all replicas share ONE vectored DUT (this instance
        # binds to bit `index` of each port). C3 `instances` leave these default.
        self.shared = shared
        self.index = index

    @property
    def handle(self) -> str:
        return f"{self.name}_agnt"

    @property
    def cfg_field(self) -> str:
        return f"{self.name}_cfg"

    @property
    def if_inst(self) -> str:
        return f"{self.name}_if_inst"

    @property
    def dut_inst(self) -> str:
        return f"{self.name}_dut"

    @property
    def vif_key(self) -> str:
        return f"{self.name}_vif"

    @property
    def sb_handle(self) -> str:
        return f"{self.name}_sb"


class DutConfig(_SchemaModel):
    name: str
    clock: str = "clk"
    reset: str = "rst_n"
    # Internal canonical storage — the USER spelling is the top-level `reset:`
    # mapping ({active_low, external}); dict input carrying these keys is
    # rejected with a move hint (instances are internal construction), and
    # ProjectConfig dumps re-emit the user spelling (excluded here).
    reset_active_low: bool = Field(default=True, exclude=True)

    @field_validator("name")
    @classmethod
    def _check_name(cls, v: str) -> str:
        # dut.name is the DUT module name AND the prefix for the bench-level class
        # names (<dut>_env, <dut>_scoreboard, <dut>_vseq, ...), so it must be a
        # legal SV identifier. Where it IS a module name — a bench that
        # instantiates its DUT — `ProjectConfig._check_dut_module_name` asks the
        # whole reserved-word list of it; a subsystem top and a selftest only ever
        # use it as a prefix.
        _check_sv_identifier(v, "dut name", keywords=_SV_KEYWORDS_BASE)
        return v

    # Opt-in: the reset is driven EXTERNALLY (by a top-level reset generator),
    # not by the agent. When true, QuickUVM declares the reset as an interface
    # port, generates a `reset_generator` in top, and reset-gates the driver +
    # monitor (they hold off until reset deasserts). Leave false when the reset
    # is an agent input port (agent-driven) or handled in user pragma code.
    # Flipping true->false later removes the reset_generator pragma region, so
    # regeneration is fail-closed (re-run with --allow-drop to discard it).
    external_reset: bool = Field(default=False, exclude=True)
    # Opt-in: the DUT is purely COMBINATIONAL (no clock/reset of its own). The
    # generated clock is kept as a testbench cadence (one vector/cycle), but it
    # is NOT connected to the DUT; the DUT stub is always_comb; and the monitor
    # samples inputs AND outputs together (0-cycle latency) race-free through a
    # dedicated monitor clocking block. The cadence period (clock.period) must
    # exceed the DUT's combinational settling time.
    combinational: bool = False
    # DUT ports deliberately OUT OF verification scope (a port-coverage waiver:
    # scan/test/debug pins the bench leaves unconnected on purpose). The generator
    # cannot know the RTL's full portlist, so the names are not checked against it —
    # but a waived port that an agent also connects is a contradiction and is
    # rejected. Rendered as a comment above dut_inst so the intent survives into
    # the bench; RTL-aware tooling (QuickUVM Architect) reads it to silence
    # port-not-covered diagnostics.
    unverified_ports: list[str] = Field(default_factory=list)

    @field_validator("unverified_ports")
    @classmethod
    def _check_unverified_ports(cls, v: list[str]) -> list[str]:
        for p in v:
            # never written into the bench (a waiver of a port that is left alone)
            _check_sv_identifier(
                p, "unverified_ports entry", keywords=_SV_KEYWORDS_BASE
            )
        dupes = sorted({p for p in v if v.count(p) > 1})
        if dupes:
            raise ValueError(f"unverified_ports has duplicate entries: {dupes}.")
        return v


# M1 mixed-unit — SI time-unit magnitudes relative to fs, for resolving a single
# `-timescale` (the finest/smallest unit across the clocks) and scaling each clock's
# period into it (Xcelium takes one -timescale for the whole elaboration).
_UNIT_MAG = {
    "fs": 1,
    "ps": 1_000,
    "ns": 1_000_000,
    "us": 1_000_000_000,
    "ms": 1_000_000_000_000,
    "s": 1_000_000_000_000_000,
}


class ClockConfig(_SchemaModel):
    # M1 — multi-clock: `name` is the clock NET name in tb_top (and the DUT's clock
    # port). Default "clk" so a single-clock bench is byte-identical. A MAPPING's name
    # is the clock NET of tb_top, and the DUT's port is `dut.clock` (see
    # `dut_clock_ports`).
    # `clock:` in the YAML accepts one ClockConfig (today) or a LIST of them (a
    # domain each).
    name: str = "clk"
    period: int = 10
    unit: str = "ns"
    drive_offset_pct: int = 20  # percent of period to delay drive after posedge

    # F2 — WHO DRIVES THIS CLOCK.
    #
    #   tb  (default): the TB generates it. A `clkgen` in tb_top drives the net.
    #   dut: the DUT OUTPUTS it and the TB only ever SAMPLES it — an SPI `sck`, an I2C
    #        `scl`. NO clkgen is emitted: one would fight the DUT's output driver and
    #        Xcelium rejects it (*E,MULDRN). `period` is then never used to make an
    # edge;
    #        it is only a hint for timeouts.
    #
    # This is not a cosmetic distinction. Get it wrong in the `dut` direction and the
    # bench
    # is keyed to a TB-invented PHANTOM CLOCK unrelated to the DUT's real one — it
    # runs, it
    # passes, and it measures nothing. `_check_clocks_are_connected` in the
    # generator
    # makes that unreachable rather than merely documented.
    source: Literal["tb", "dut"] = "tb"

    @property
    def observed(self) -> bool:
        """The DUT drives this clock; the TB samples it and must never drive it."""
        return self.source == "dut"

    @field_validator("name")
    @classmethod
    def _check_name(cls, v: str) -> str:
        _check_sv_identifier(v, "clock name")
        return v

    @model_validator(mode="after")
    def _check_numeric_sanity(self) -> ClockConfig:
        """Numeric holes that produce a hung or mis-timed bench, not an error.
        `period <= 0` generates `forever #0 clk = ~clk` — a zero-delay infinite
        loop that hangs at t=0, and a hung bench can never report an error. An
        unknown `unit` KeyErrors deep in the multi-clock math (or silently
        passes through to the templates single-clock). An out-of-range
        `drive_offset_pct` drives outside the clock period."""
        if self.period < 1:
            raise ValueError(
                f"clock '{self.name}': period must be >= 1 (got {self.period}) — "
                f"period 0 generates a zero-delay infinite loop that hangs at t=0."
            )
        if self.unit not in _UNIT_MAG:
            raise ValueError(
                f"clock '{self.name}': unknown unit '{self.unit}' "
                f"(one of {sorted(_UNIT_MAG)})."
            )
        if not 0 <= self.drive_offset_pct < 100:
            raise ValueError(
                f"clock '{self.name}': drive_offset_pct must be in 0..99 (got "
                f"{self.drive_offset_pct}) — it is a percentage of the period."
            )
        return self


class DrivenReset(NamedTuple):
    """M1 — an agent-driven reset (the agent's sequences drive it): the reset PORT name
    + its active-low polarity. Returned by `ProjectConfig.agent_driven_reset`."""

    name: str
    active_low: bool


class ResetConfig(_SchemaModel):
    """M1 — one externally-generated reset domain. `clock` names the ClockConfig whose
    posedge the deassert synchronizes to (sync reset); None ⇒ asynchronous (deassert
    after a fixed delay). A single-reset bench is synthesized from `dut.reset` /
    `reset_active_low` / `external_reset` when `resets` is empty (byte-identical)."""

    name: str
    active_low: bool = True
    clock: str | None = None  # bound clock domain (sync deassert); None ⇒ async

    @field_validator("name")
    @classmethod
    def _check_name(cls, v: str) -> str:
        _check_sv_identifier(v, "reset name")
        return v


class TestConfig(_SchemaModel):
    name: str
    # 0 is a legitimate idiom — "the default sequence contributes nothing; the
    # test's pragma code drives" (examples/spi_host runs a hand-written prog
    # sequence from run_phase_additional). Negative would silently generate a
    # zero-iteration repeat: a test that runs nothing and passes.
    num_items: int = 100
    # S2 — run a selected agent-library sequence instead of the default
    # <primary>_sequence. None ⇒ today's behavior (byte-identical).
    sequence: TestSeqSel | None = None
    # C2 — run a virtual sequence on the env's vsqr (coordinates >=2 agents).
    vseq: str | None = None
    # R1 — how many seeds `make regress` runs this test at. None ⇒ regress.seeds.
    # Only read when a `regress:` block is present; renders nothing otherwise.
    seeds: int | None = None
    # `<address>: <value>` of declared fields (`ProjectConfig.knob_views`), set in this
    # test's `build_phase` above its `config_additional` section. An enumeration's value
    # by name. Checked against the declarations by `ProjectConfig._check_knobs`.
    knobs: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _check_knobs_shape(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        knobs = data.get("knobs")
        if isinstance(knobs, list):
            if not knobs:
                return {**data, "knobs": {}}
            raise ValueError(
                "here `knobs:` gives values, as lines `<address>: <value>`, for "
                "example `jb.idle_cycles: 3`. Fields are declared on the agent, or in "
                "the top-level `knobs:`."
            )
        for name, value in knobs.items() if isinstance(knobs, dict) else ():
            if isinstance(value, dict | list):
                inner = _example_of(value, "<knob>: <value>")
                raise ValueError(
                    f"write the whole address as the key: `{name}.{inner}`."
                )
        return data

    @field_validator("name")
    @classmethod
    def no_spaces(cls, v: str) -> str:
        if " " in v:
            raise ValueError(f"Test name '{v}' must not contain spaces.")
        # the test's class is declared by this very name (`class my-test` used to
        # be generated)
        _check_sv_identifier(v, "test name")
        return v

    @model_validator(mode="after")
    def _check_stimulus(self) -> TestConfig:
        if self.sequence is not None and self.vseq is not None:
            raise ValueError(
                f"test '{self.name}': set either 'sequence' (single-agent) or 'vseq' "
                f"(virtual sequence), not both."
            )
        if self.seeds is not None and self.seeds < 1:
            raise ValueError(
                f"test '{self.name}': seeds must be >= 1 (got {self.seeds})."
            )
        if self.num_items < 0:
            raise ValueError(
                f"test '{self.name}': num_items must be >= 0 (got "
                f"{self.num_items}); 0 is the pragma-driven idiom (the default "
                f"sequence contributes nothing), negative is a test that runs "
                f"nothing and passes."
            )
        return self


class WindowSpec(_SchemaModel):
    """A WINDOWED scoreboard (opt-in). A health-test / statistics block accumulates N
    raw samples and emits ONE verdict per window (an N:1 statistic), keyed off a DUT
    boundary strobe. The generated predictor carries the sample counter, the boundary
    keying, the copy-through cadence, and — crucially — the DUAL window-length liveness:
    a boundary at the wrong sample count AND a window that never closes both fail, so
    the strobe the verdict keys off is not a guard trusting itself. The user fills only
    the domain accumulate + verdict in the window_accumulate / window_verdict seams.

    Single-stream only (predict feeds both the predictor and the comparator's actual, so
    the boundary override folds the N:1 statistic into the 1:1 cadence); a two-stream
    scoreboard is strictly 1:1 and would desync N samples against 1 verdict. See
    examples/es_adaptp and docs/es_adaptp_assessment.md.
    """

    # A source-agent OUTPUT port: the DUT strobe that closes a window (predict()
    # overrides the verdict on the cycle this field is set).
    boundary: str
    # Samples per window — the length the liveness holds each window to.
    length: int

    @model_validator(mode="after")
    def _check(self) -> WindowSpec:
        _check_sv_identifier(self.boundary, "window boundary signal")
        if self.length < 1:
            raise ValueError("scoreboard window length must be >= 1 sample.")
        return self


class ReferenceModelConfig(_SchemaModel):
    """Configures the scoreboard's reference model / predictor (K0).

    `language: sv` (default) keeps the `predict()` body in
    `<dut>_reference_model.svh`. `language: c` also generates a DPI-C **bridge**: an
    SV marshaling layer + a `<dut>_reference_model.c` stub whose signature is derived
    from the primary agent's fields.

    WHAT `language: c` IS FOR -- and what it is not.
    The bridge models a golden model as a **pure scalar function**: scalars in, scalar
    pointers out, <=64 bits each, one call per transaction. That fits a small
    combinational model (see `examples/sat_adder/`).

    It does NOT fit a real golden model, because real golden models are LIBRARIES:
    OpenTitan `cryptoc` takes open-array byte streams and returns an 8-word digest;
    Spike is a `chandle` you STEP; Caliptra's predictor shells out to Python. None of
    those is a pure scalar function -- and none of them needs the bridge.

    The seam already has the escape hatch: keep `language: sv`, declare the library's
    own `import "DPI-C"` (via `project.imports` or the tb_pkg `imports` pragma), and
    call it from the `prediction_logic` pragma. The predictor is a CLASS, so it can
    hold state across transactions -- accumulate a stream, trigger on a control event,
    serve a result back later. `examples/hmac/` does exactly that.

    See docs/reference_model_seam.md.
    """

    language: Literal["sv", "c"] = "sv"


class ScoreboardSpec(_SchemaModel):
    name: str = "sbd"
    source: str  # input/stimulus stream agent → predictor
    # A2 — two-stream topology: when set, this is the OUTPUT/response stream agent
    # whose monitored transactions are the scoreboard's "actual" (predict(source) is
    # compared against monitor). Omitted → single-stream (source feeds both the
    # predictor and the comparator, today's behavior). monitor != source.
    monitor: str | None = None
    # K0 — THIS scoreboard's reference model / predictor config (see
    # ReferenceModelConfig). Lives here because the language governs exactly one
    # predict() body — never the bench (multi-scoreboard / instance / windowed /
    # two-stream sets are SV-only, fenced below). Default = the SV seam.
    reference_model: ReferenceModelConfig = Field(default_factory=ReferenceModelConfig)
    # A2 — comparison strategy. 'in_order' (default): a FIFO pair matches expected
    # and actual in arrival order. 'out_of_order': a queue-per-key pool matches each
    # actual to the pending expected with the same `match_key` (a reordering DUT).
    match: Literal["in_order", "out_of_order"] = "in_order"
    match_key: str | None = None  # monitor-item field to key on; required iff OOO
    # A2 — latency window: max request→response latency in CLOCK CYCLES. When set,
    # the comparator flags (SB_LATENCY) a response that matches its request but
    # arrived later than this, and at the end of the test one that never arrived
    # although its window had closed. An expected still inside its window then is
    # only the SB_LEFTOVER warning (the test may have ended early). Two-stream only.
    # Works with both match modes: the OoO pool stamps each pooled
    # expected; the in-order pair holds expected in a stamped local queue.
    max_latency: int | None = None
    # Windowed scoreboard (opt-in, single-stream only). None => the plain predictor
    # (byte-identical when unused).
    window: WindowSpec | None = None

    @model_validator(mode="after")
    def _check_match(self) -> ScoreboardSpec:
        # The name appears in generated class names (<dut>_<name>_predictor, ...) when
        # there are >=2 scoreboards, so it must be a legal SV identifier.
        _check_sv_identifier(self.name, "scoreboard name")
        if self.window is not None and self.monitor is not None:
            raise ValueError(
                f"scoreboard '{self.name}': window requires a SINGLE-stream scoreboard "
                f"(omit 'monitor'). A two-stream scoreboard is strictly 1:1 and cannot "
                f"fold N samples into one per-window verdict."
            )
        if self.match == "out_of_order":
            if self.monitor is None:
                raise ValueError(
                    f"scoreboard '{self.name}': match='out_of_order' requires a "
                    f"two-stream scoreboard (set 'monitor')."
                )
            if not self.match_key:
                raise ValueError(
                    f"scoreboard '{self.name}': match='out_of_order' requires "
                    f"'match_key' (the response field that tags each transaction)."
                )
        elif self.match_key is not None:
            raise ValueError(
                f"scoreboard '{self.name}': match_key is only used with "
                f"match='out_of_order'."
            )
        if self.max_latency is not None and self.max_latency < 1:
            raise ValueError(
                f"scoreboard '{self.name}': max_latency must be >= 1 cycle."
            )
        if self.max_latency is not None and self.monitor is None:
            raise ValueError(
                f"scoreboard '{self.name}': max_latency needs a two-stream "
                f"scoreboard (set 'monitor'). With one stream the expected and the "
                f"actual value come from the same transaction, so there is no "
                f"latency to measure and the check could never fail."
            )
        return self


def _sv_int(value: int) -> str:
    """`value` as a SystemVerilog literal. An unsized decimal is a SIGNED number of
    32 bits: from 2**31 it is negative or too large for one, so it is sized."""
    return str(value) if value < 1 << 31 else f"{value.bit_length()}'d{value}"


class CoverageBin(_SchemaModel):
    """One named bin of a coverpoint — exactly one of value/range/values."""

    name: str
    value: int | None = None
    range: tuple[int, int] | None = None  # inclusive [lo, hi]
    values: list[int] | None = None

    @model_validator(mode="after")
    def _check_one(self) -> CoverageBin:
        _check_sv_identifier(self.name, "coverage bin name")
        n_set = sum(x is not None for x in (self.value, self.range, self.values))
        if n_set != 1:
            raise ValueError(
                f"coverage bin '{self.name}': set exactly one of 'value', 'range', "
                f"or 'values'."
            )
        if self.range is not None and self.range[0] > self.range[1]:
            raise ValueError(
                f"coverage bin '{self.name}': range low {self.range[0]} > high "
                f"{self.range[1]}."
            )
        if self.values is not None and not self.values:
            raise ValueError(f"coverage bin '{self.name}': 'values' must be non-empty.")
        return self

    def all_values(self) -> list[int]:
        """Every concrete value the bin references (for width range-checking)."""
        if self.value is not None:
            return [self.value]
        if self.range is not None:
            return [self.range[0], self.range[1]]
        return list(self.values or [])

    @property
    def sv_bin(self) -> str:
        """The SystemVerilog bin set-expression (the `{...}` content)."""
        if self.value is not None:
            return f"{{{_sv_int(self.value)}}}"
        if self.range is not None:
            return f"{{[{_sv_int(self.range[0])}:{_sv_int(self.range[1])}]}}"
        return "{" + ", ".join(_sv_int(v) for v in (self.values or [])) + "}"


class TransitionBin(_SchemaModel):
    """A transition (temporal) bin — `bins <name> = (<seq>);` where `<seq>` is a
    SystemVerilog transition like `IDLE => BUSY` or `0 => 1 => 2`. The sequence is
    a light-validated raw expression (enum labels or integer values); QuickUVM only
    checks it names a legal bin and contains a `=>`.
    """

    name: str
    seq: str

    @model_validator(mode="after")
    def _check(self) -> TransitionBin:
        _check_sv_identifier(self.name, "transition bin name")
        states = [s.strip() for s in self.seq.split("=>")]
        if len(states) < 2 or any(not s for s in states):
            raise ValueError(
                f"transition bin '{self.name}': seq must be a transition "
                f"'a => b [=> c ...]' with non-empty states (got '{self.seq}')."
            )
        return self

    @property
    def sv_seq(self) -> str:
        """The sequence as it is written, a state over 31 bits sized (`_sv_int`): the
        plain decimals only, never the digits of a literal that has a base."""
        return re.sub(
            r"'\s*[sS]?[bodhBODH]\s*[\w?]+|\b\d[\d_]*\b(?!\s*')",
            lambda m: (
                m.group()
                if m.group()[0] == "'" or int(m.group().replace("_", "")) < 1 << 31
                else _sv_int(int(m.group().replace("_", "")))
            ),
            self.seq,
        )

    def int_endpoints(self) -> list[int]:
        """Integer-literal states in the sequence (for width/enum range-checking).

        Skipped entirely when the seq uses advanced transition syntax (`[* n]`,
        `[-> n]`, `[= n]`, ranges) — those brackets carry repetition counts, not
        values, so naive extraction would false-positive.
        """
        if "[" in self.seq:
            return []
        return [int(tok) for tok in re.findall(r"\b\d+\b", self.seq)]


class Coverpoint(_SchemaModel):
    field: str  # must name a port on the covered agent
    bins: list[CoverageBin] = Field(default_factory=list)
    # V1 closure — illegal_bins flag a hit as an error; ignore_bins exclude values
    # from the coverage denominator; transitions are temporal (a => b) bins. All
    # opt-in and orthogonal to `bins`; coexist with enum/wide auto-bins (only an
    # explicit `bins` declaration suppresses automatic bin creation).
    illegal_bins: list[CoverageBin] = Field(default_factory=list)
    ignore_bins: list[CoverageBin] = Field(default_factory=list)
    transitions: list[TransitionBin] = Field(default_factory=list)
    at_least: int | None = None  # per-coverpoint override of cg option.at_least
    # Cap the number of AUTO bins (`option.auto_bin_max`). Only for an auto-binned
    # coverpoint (no explicit `bins`/`transitions`) — and setting it lets a wide
    # plain field be auto-binned into N buckets instead of requiring explicit bins.
    auto_bin_max: int | None = None

    @property
    def all_bins(self) -> list[CoverageBin]:
        """Every value-form bin (normal + illegal + ignore), for width-checking."""
        return [*self.bins, *self.illegal_bins, *self.ignore_bins]

    @model_validator(mode="after")
    def _check_cp(self) -> Coverpoint:
        if self.at_least is not None and self.at_least < 1:
            raise ValueError(
                f"coverpoint '{self.field}': at_least must be >= 1 (got "
                f"{self.at_least})."
            )
        if self.auto_bin_max is not None:
            if self.auto_bin_max < 1:
                raise ValueError(
                    f"coverpoint '{self.field}': auto_bin_max must be >= 1 (got "
                    f"{self.auto_bin_max})."
                )
            if self.bins or self.transitions:
                raise ValueError(
                    f"coverpoint '{self.field}': auto_bin_max applies only to an "
                    f"auto-binned coverpoint — explicit bins/transitions suppress "
                    f"automatic bins, so it would have no effect."
                )
        # Bin names share one namespace across all four lists.
        seen: set[str] = set()
        names = (
            [b.name for b in self.bins]
            + [b.name for b in self.illegal_bins]
            + [b.name for b in self.ignore_bins]
            + [t.name for t in self.transitions]
        )
        for nm in names:
            if nm in seen:
                raise ValueError(
                    f"coverpoint '{self.field}': duplicate bin name '{nm}'."
                )
            seen.add(nm)
        return self


class CrossBin(_SchemaModel):
    """A `binsof`-based selection bin inside a cross (V1 closure).

    `select` is a raw SystemVerilog cross-bin select expression — e.g.
    `binsof(op_cp) intersect {ADD}` or `binsof(a_cp.zero) && binsof(op_cp)` —
    referencing coverpoints by their generated `<field>_cp` names. It is emitted
    verbatim on one line, so keep it short (≈80 chars) to stay within the 100-col
    verible line limit the CI enforces; split a complex selection across two bins.
    """

    name: str
    kind: Literal["bins", "ignore_bins", "illegal_bins"] = "bins"
    select: str

    @model_validator(mode="after")
    def _check(self) -> CrossBin:
        _check_sv_identifier(self.name, "cross bin name")
        if not self.select.strip():
            raise ValueError(f"cross bin '{self.name}': select expression is empty.")
        return self


class CrossSpec(_SchemaModel):
    """A cross of >=2 coverpoints with optional `binsof` bin selection (V1).

    The plain `crosses: [[a, b]]` list form is still accepted (no selection); use
    the object form `{fields: [a, b], bins: [...]}` to refine the cross. `name`
    overrides the auto-derived `<f1>_x_<f2>` cross name (needed if two crosses
    span the same fields).
    """

    fields: list[str]
    bins: list[CrossBin] = Field(default_factory=list)
    name: str | None = None

    @model_validator(mode="after")
    def _check(self) -> CrossSpec:
        if self.name is not None:
            _check_sv_identifier(self.name, "cross name")
        return self

    @property
    def cross_name(self) -> str:
        """The covergroup cross label — explicit `name` or `<f1>_x_<f2>`."""
        return self.name or "_x_".join(self.fields)


class CoverageModel(_SchemaModel):
    """Opt-in functional coverage model for one agent (V1).

    Generates a real covergroup (config-driven coverpoints + bins + crosses) in
    <agent>_cover, replacing the generic auto-bin stub. Sampled on the monitor's
    analysis write (no new plumbing). Black box: bins encode the spec's
    interesting values independently of the DUT's internals.
    """

    agent: str
    coverpoints: list[Coverpoint] = Field(default_factory=list)
    # A cross is either a plain list of coverpoint fields (no selection) or a
    # CrossSpec with optional binsof bins/ignore/illegal selection.
    crosses: list[list[str] | CrossSpec] = Field(default_factory=list)
    goal: int | None = None  # covergroup option.goal (closure target, percent 1..100)

    @property
    def crosses_normalized(self) -> list[CrossSpec]:
        """Every cross as a CrossSpec (a plain field-list → CrossSpec, no bins)."""
        return [
            c if isinstance(c, CrossSpec) else CrossSpec(fields=c) for c in self.crosses
        ]

    @model_validator(mode="after")
    def _check_shape(self) -> CoverageModel:
        if self.goal is not None and not (1 <= self.goal <= 100):
            raise ValueError(
                f"coverage_model for agent '{self.agent}': goal must be a percent in "
                f"1..100 (got {self.goal})."
            )
        if not self.coverpoints:
            raise ValueError(
                f"coverage_model for agent '{self.agent}': declare at least one "
                f"coverpoint."
            )
        cp_fields: set[str] = set()
        for cp in self.coverpoints:
            if cp.field in cp_fields:
                raise ValueError(
                    f"coverage_model for agent '{self.agent}': duplicate coverpoint "
                    f"for field '{cp.field}' (each field gets one coverpoint)."
                )
            cp_fields.add(cp.field)
        seen_cross: set[str] = set()
        for cr in self.crosses_normalized:
            if cr.cross_name in seen_cross:
                raise ValueError(
                    f"coverage_model for agent '{self.agent}': duplicate cross name "
                    f"'{cr.cross_name}' — two crosses over the same fields need a "
                    f"distinct `name`."
                )
            seen_cross.add(cr.cross_name)
            if len(cr.fields) < 2:
                raise ValueError(
                    f"coverage_model for agent '{self.agent}': a cross needs >= 2 "
                    f"fields, got {cr.fields}."
                )
            for f in cr.fields:
                if f not in cp_fields:
                    raise ValueError(
                        f"coverage_model for agent '{self.agent}': cross references "
                        f"'{f}', which is not a declared coverpoint."
                    )
            seen_cb: set[str] = set()
            for b in cr.bins:
                if b.name in seen_cb:
                    raise ValueError(
                        f"coverage_model for agent '{self.agent}': cross "
                        f"'{cr.cross_name}' has a duplicate bin name '{b.name}'."
                    )
                seen_cb.add(b.name)
        return self


class AnalysisConfig(_SchemaModel):
    """Opt-in declarative analysis connectivity (C1, MVP per-agent routing).

    When omitted, the environment keeps the legacy single-stream wiring
    (one scoreboard + one coverage collector on the primary agent).

    A `coverage` entry is a bare agent NAME (a skeleton collector, the degenerate
    spelling) or a RICH entry `{agent, coverpoints, crosses, goal}` declaring the
    routing AND the covergroup content in one place (V1; formerly the top-level
    `coverage_models:` key — the fold makes an orphaned model impossible by
    construction: a rich entry IS its own routing).
    """

    coverage: list[str] = Field(default_factory=list)  # agent names that get a cover
    scoreboards: list[ScoreboardSpec] = Field(default_factory=list)
    # Internal: rich-entry content hoisted by the before-validator below; never
    # valid user input directly.
    coverage_models: list[CoverageModel] = Field(
        default_factory=list, exclude=True, repr=False
    )
    # Internal: was `coverage:` WRITTEN, as opposed to merely defaulting to []? The two
    # are indistinguishable after validation, but they mean different things here:
    # omitting the key loses the collector the implicit wiring would have given (see
    # `uncovered_agents`), while `coverage: []` says "measure nothing" on purpose. The
    # warning fires for the first and stays quiet for the second, so it has an escape
    # hatch instead of being permanent noise.
    coverage_declared: bool = Field(default=False, exclude=True, repr=False)

    @model_validator(mode="before")
    @classmethod
    def _hoist_rich_coverage(cls, data: object) -> object:
        if isinstance(data, dict):
            if data.get("coverage_declared"):
                raise ValueError(
                    "analysis.coverage_declared is internal — it records whether "
                    "`coverage:` was written at all; do not set it."
                )
            # recorded BEFORE validation fills the default, which is the only moment
            # "absent" and "[]" are still distinguishable
            data = {**data, "coverage_declared": "coverage" in data}
            if data.get("coverage_models"):
                raise ValueError(
                    "analysis.coverage_models is internal — declare rich entries "
                    "directly in analysis.coverage: "
                    "[{agent: <n>, coverpoints: [...]}]."
                )
            cov = data.get("coverage")
            if isinstance(cov, list) and any(
                isinstance(e, (dict, CoverageModel)) for e in cov
            ):
                names: list = []
                models: list = []
                for e in cov:
                    if isinstance(e, CoverageModel):
                        models.append(e)
                        names.append(e.agent)
                    elif isinstance(e, dict):
                        models.append(e)
                        names.append(e.get("agent", "<missing agent>"))
                    else:
                        names.append(e)
                data = {**data, "coverage": names, "coverage_models": models}
        return data

    @model_validator(mode="after")
    def _check_coverage_unique(self) -> AnalysisConfig:
        # one collector per agent: `coverage: [a, a]` declared and created
        # `a_cov_h` twice in the env
        for n in self.coverage:
            if self.coverage.count(n) > 1:
                raise ValueError(
                    f"analysis.coverage names agent '{n}' twice — an agent has one "
                    f"coverage collector. Keep one entry (a rich entry's coverpoints "
                    f"go in that one entry)."
                )
        return self


class RegisterModelConfig(_SchemaModel):
    """Opt-in front-door register-model (RAL) integration (C4a).

    The uvm_reg_block itself is generated externally (e.g. by reggen/SystemRDL)
    and named here; QuickUVM generates the adapter skeleton, the env/test wiring
    (set_sequencer + optional explicit-prediction predictor) and an optional
    register test. The reg2bus/bus2reg protocol mapping is user code (pragmas).
    """

    package: str  # external uvm_reg package to import
    block: str  # uvm_reg_block subclass name
    map: str = "default_map"  # register map name within the block
    bus_agent: str  # agent whose sequencer drives front-door access
    adapter: str = "reg_adapter"  # generated uvm_reg_adapter class name
    use_predictor: bool = True  # explicit prediction via the bus agent's ap
    reg_test: bool = True  # generate a hw_reset/bit_bash register test
    # C5 — generate a separate runnable CSR test per kind, each running the matching
    # UVM built-in register/memory sequence on the RAL (data-path scoreboard off).
    # Each becomes a `<dut>_csr_<kind>_test`, run via +UVM_TESTNAME.
    csr_tests: list[Literal["hw_reset", "bit_bash", "rw", "mem_walk", "shared"]] = (
        Field(default_factory=list)
    )
    # V2 — register ACCESS coverage from the RAL. Opt-in; byte-identical when False.
    # Generates a coverage collector: a uvm_reg_cbs on every field, so each PREDICTED
    # access reports its exact register + read/write kind (no address decode). It tracks
    # per-register read/write from the RAL's OWN register list at run time (so it works
    # with any external RAL, built with UVM_CVR covergroups or not) plus a per-register
    # covergroup, and at end of test reports "N/M read, N/M written" — access-aware (a
    # read-only register is not expected to be written, so 100% is reachable and a
    # `never written` line is a real hole). Scope: it counts PREDICTED accesses. With
    # `use_predictor` (the default) that is every item the bus agent's monitor publishes
    # at a register's address: raw bus sequences too, and — without `emit_when:` on the
    # agent, when the monitor publishes on every clock — idle cycles, which an adapter
    # maps to reads (`reg_coverage_counts_idle`). Without the predictor it is the
    # register model's own reads and writes. It is access coverage, not field-VALUE
    # (UVM_CVR_FIELD_VALS).
    coverage: bool = False
    backdoor_root: str | None = None  # absolute HDL path to the regfile instance;
    # set to enable backdoor (model.add_hdl_path)
    reg_test_door: Literal["frontdoor", "backdoor"] = "frontdoor"
    frontdoor: str | None = None  # custom uvm_reg_frontdoor class to generate +
    # install on all registers (protocol body = pragma)

    # Handle names the env/base-test declare for the register model. A user-supplied
    # class name (adapter/block/frontdoor) equal to one of these would have its local
    # handle shadow the type, so `<name>::type_id::create` fails to bind (the original
    # reg_adapter/reg_adapter collision). Reject the whole class up front.
    _RESERVED_HANDLES: ClassVar[frozenset[str]] = frozenset(
        {"reg_model", "bus_adapter", "reg_predictor", "reg_fd"}
    )

    @model_validator(mode="after")
    def _check_backdoor(self) -> RegisterModelConfig:
        if self.reg_test_door == "backdoor" and not self.backdoor_root:
            raise ValueError(
                "register_model.reg_test_door='backdoor' requires backdoor_root "
                "(the HDL path to the regfile, e.g. 'top.dut_inst.regs_inst')."
            )
        if len(self.csr_tests) != len(set(self.csr_tests)):
            raise ValueError(
                f"register_model.csr_tests has duplicate kinds: {self.csr_tests}."
            )
        for fld in ("block", "adapter", "frontdoor"):
            val = getattr(self, fld)
            if val in self._RESERVED_HANDLES:
                raise ValueError(
                    f"register_model.{fld}='{val}' collides with a generated env "
                    f"handle of the same name (the handle would shadow the class). "
                    f"Rename it; reserved: {sorted(self._RESERVED_HANDLES)}."
                )
        return self

    @property
    def csr_test_specs(self) -> list[dict]:
        """Per-kind CSR test specs: {kind, seq} mapping each selected kind to its
        UVM built-in register/memory sequence."""
        seqs = {
            "hw_reset": "uvm_reg_hw_reset_seq",
            "bit_bash": "uvm_reg_bit_bash_seq",
            "rw": "uvm_reg_access_seq",
            "mem_walk": "uvm_mem_walk_seq",
            "shared": "uvm_reg_shared_access_seq",
        }
        return [{"kind": k, "seq": seqs[k]} for k in self.csr_tests]


class ProjectMeta(_SchemaModel):
    name: str
    author: str = ""
    year: int = 2026
    uvm_version: Literal["1.1d", "1.2"] = "1.2"  # selects version-specific UVM APIs
    # F2' — VIP identity. Stamped into a generated VIP's manifest (.qvip) so a
    # consuming bench records which VERSION of the VIP it wired in by reference.
    # Pure metadata; changes nothing for a bench that never generates/consumes a VIP.
    version: str = "0.1.0"
    # Packages to import into tb_pkg (e.g. for PortConfig.type external references).
    # Prefer the black-box default (generated enums); use this only when the TB
    # genuinely must share a spec/DUT package.
    imports: list[str] = Field(default_factory=list)

    @field_validator("name", "author")
    @classmethod
    def _one_line(cls, v: str) -> str:
        """Both are written after `//` in every file's header: a line break would
        put the rest of the text outside the comment."""
        return " ".join(v.split()) if v.splitlines() != [v] else v

    @field_validator("imports")
    @classmethod
    def _check_imports(cls, v: list[str]) -> list[str]:
        # each entry is rendered `import <entry>::*;`
        for pkg in v:
            if isinstance(pkg, str) and pkg.endswith("::*"):
                raise ValueError(
                    f"project.imports entry '{pkg}': write the package name only "
                    f"('{pkg[:-3]}') — it is imported as `import {pkg[:-3]}::*;`."
                )
            _check_sv_identifier(pkg, "project.imports entry (a package name)")
        return v


class SubenvConfig(_SchemaModel):
    """H1 — one child block environment composed into a subsystem (top) bench.

    `config` is the path to the child block's own QuickUVM config (resolved
    relative to the top config file). The child's reusable env layer (its
    packaged `<block>_env_pkg` + agent VIPs) is generated alongside the top, and
    the top env instantiates it. Opt-in: a bench with no `subenvs` is unchanged.
    """

    name: str  # instance name of the block in the top env (e.g. adder)
    config: str  # path to the child block config, relative to the top config
    # H1 param propagation — override the child block's agent parameter defaults
    # for this instance (e.g. {W: 16}). The value is baked into the block's env
    # (its VIP/scoreboard/DUT are generated at that width). Empty → block defaults.
    # NB: the block DUT is instantiated with POSITIONAL args in the agent's
    # parameter order (as in C3), so a multi-parameter block's agent `parameters:`
    # order must match the DUT module's parameter order.
    params: dict[str, int] = Field(default_factory=dict)
    # H1 reuse — per-instance class namespacing. Simple by default, powerful when
    # needed: None (default) auto-namespaces this instance (prefix = subenv name)
    # ONLY when the same `config` path is composed >=2 times (so the reused block's
    # classes don't collide); a config used once stays unprefixed (byte-identical).
    # `true` forces namespacing by the subenv name; a string forces a custom prefix;
    # `false` disables it (a genuine collision then fails closed).
    namespace: bool | str | None = None

    def resolve_prefix(self, is_shared: bool) -> str:
        """The class-name prefix for this instance ("" = no namespacing)."""
        ns = self.namespace
        if ns is False:
            return ""
        if ns is True:
            return self.name
        if isinstance(ns, str):
            return ns
        return self.name if is_shared else ""  # None → auto

    @model_validator(mode="after")
    def _check(self) -> SubenvConfig:
        _check_sv_identifier(self.name, "subenv name")
        if isinstance(self.namespace, str):
            # only ever a prefix of the block's own names
            _check_sv_identifier(
                self.namespace, "subenv namespace prefix", keywords=_SV_KEYWORDS_BASE
            )
        return self


class SubenvConnection(_SchemaModel):
    """H1 — a wire between two composed blocks: the source block's output port
    drives the destination block's input port (a pipeline). Each endpoint is a
    dotted path `<block>.<port>`, or `<sub>...<block>.<port>` to reach a LEAF block
    inside a nested subsystem (cross-level). The path is relative to the level that
    declares the connection; the last segment is the interface port. The
    destination block's agent must be passive (the connection, not the agent,
    drives it)."""

    model_config = ConfigDict(populate_by_name=True)
    src: str = Field(alias="from")  # <block>.<port>, or <sub>...<block>.<port>
    dst: str = Field(alias="to")  # <block>.<port>, or <sub>...<block>.<port>


class SubenvScoreboard(_SchemaModel):
    # NB internal since the analysis unification: populated by the router in
    # validate_agents from `analysis.scoreboards` entries on a composition — the
    # user-facing key `subenv_scoreboards:` is rejected with a move hint.
    """H1 — a cross-block scoreboard: predict the monitor block's output from the
    source block's transaction and compare (reusing the A2 two-stream, in-order
    comparator). Each of `source`/`monitor` is a dotted path `<block>.<agent>`, or
    `<sub>...<block>.<agent>` to reach a LEAF block inside a nested subsystem
    (cross-level); the path is relative to the declaring level, last segment the
    agent."""

    name: str
    source: str  # <block>.<agent> — the stimulus/source stream
    monitor: str  # <block>.<agent> — the response/actual stream

    @model_validator(mode="after")
    def _check(self) -> SubenvScoreboard:
        _check_sv_identifier(self.name, "cross-block scoreboard name")
        if self.source == self.monitor:
            raise ValueError(
                f"cross-block scoreboard '{self.name}': source and monitor must "
                f"differ (a cross-block scoreboard spans two blocks)."
            )
        return self


class SubenvView:
    """A composed child block env, for the top composition templates. Not user
    config — built by `ProjectConfig.subenv_views` from the loaded child config."""

    def __init__(self, name: str, cfg: ProjectConfig, prefix: str = ""):
        self.name = name  # block instance name in the top (e.g. adder)
        self.cfg = (
            cfg  # the child's ProjectConfig (names already prefixed if namespaced)
        )
        self.prefix = prefix  # applied namespace prefix ("" = not namespaced)

    @property
    def namespaced(self) -> bool:
        return bool(self.prefix)

    @property
    def block(self) -> str:
        return self.cfg.dut.name  # child class prefix (e.g. adder / lo_chan)

    @property
    def dut_module(self) -> str:
        """The DUT module name to instantiate (real RTL). For a namespaced block
        this is the ORIGINAL block name (the reused RTL module is unprefixed),
        captured before any prefix was applied — robust to stacked prefixes."""
        return self.cfg.original_dut_name or self.cfg.dut.name

    @property
    def env_class(self) -> str:
        return f"{self.cfg.dut.name}_env"

    @property
    def env_cfg_class(self) -> str:
        return f"{self.cfg.dut.name}_env_cfg"

    @property
    def env_pkg(self) -> str:
        return f"{self.cfg.dut.name}_env_pkg"

    @property
    def is_subsystem(self) -> bool:
        """H1 nested — this child is itself a subsystem (composes its own blocks)."""
        return bool(self.cfg.subenvs)

    @property
    def vsqr_type(self) -> str:
        return f"{self.cfg.dut.name}_virtual_sequencer"

    @property
    def vseq_type(self) -> str:
        return f"{self.cfg.dut.name}_vseq"

    @property
    def inst(self) -> str:
        # The child env handle / component name in the top env. Kept as the plain
        # subenv name so it never collides with the child env CLASS (<block>_env)
        # when the subenv is named after its block (the natural choice).
        return self.name

    @property
    def cfg_field(self) -> str:
        return f"{self.name}_cfg"  # child env_cfg handle in the top env_cfg

    @property
    def agents(self) -> list[AgentConfig]:
        return self.cfg.agents

    @property
    def dut_param_args(self) -> str:
        """The block DUT's concrete `#(W)` args (H1 param propagation). A
        parameterized block is single-agent, so it is the (sole) agent's values,
        emitted POSITIONALLY in the agent's parameter order — the DUT module's
        parameter order must match (as in C3). Empty for a non-parameterized block."""
        return self.cfg.agents[0].param_args_values if self.cfg.agents else ""

    @property
    def dut_conns(self) -> list[tuple[str, str]]:
        """(interface-instance, port) pairs for wiring this block's DUT in the
        top tb_top — flattened across the block's agents."""
        out: list[tuple[str, str]] = []
        for a in self.cfg.agents:
            inst = f"{self.name}_{a.interface}_inst"
            for _, p in a.all_ports:
                out.append((inst, p.name))
        return out


class LeafView:
    """H1 nested — a flattened leaf block (a subenv with no subenvs of its own),
    carrying the path of subenv names from the top. Used by tb_top to instantiate
    every leaf's interfaces + DUT with tree-unique, path-prefixed names. At depth 1
    (a flat subsystem) `pathname == subenv name`, so names are byte-identical."""

    def __init__(self, sv: SubenvView, path: list[str]):
        self.sv = sv
        self.path = path

    @property
    def pathname(self) -> str:
        return "_".join(self.path)

    @property
    def agents(self) -> list[AgentConfig]:
        return self.sv.agents

    @property
    def dut_module(self) -> str:
        return self.sv.dut_module

    @property
    def dut_param_args(self) -> str:
        return self.sv.dut_param_args

    @property
    def dut_conns(self) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for a in self.sv.cfg.agents:
            inst = f"{self.pathname}_{a.interface}_inst"
            for _, p in a.all_ports:
                out.append((inst, p.name))
        return out

    # ---- M1 clocked-subenv — per-leaf clock/reset domain (empty for a combinational
    # leaf, which keeps the shared cadence `clk`). Nets are pathname-prefixed so two
    # clocked leaves that both default `clk`/`rst_n` never collide in the flat tb_top.

    @property
    def clocked(self) -> bool:
        return not self.sv.cfg.dut.combinational

    @property
    def clock_net(self) -> str:
        """This clocked leaf's tb_top clock NET (e.g. `acc_clk`)."""
        return f"{self.pathname}_{self.sv.cfg.effective_clocks[0].name}"

    @property
    def clock_port(self) -> str:
        """The leaf DUT's clock PORT name (unprefixed — a module port): the one its
        own tb_top connects, a `clock:` list of one included."""
        return self.sv.cfg.dut_clock_ports[0][0]

    @property
    def clock_period_ts(self) -> int:
        return self.sv.cfg.clock_period_ts(self.sv.cfg.effective_clocks[0])

    @property
    def reset(self) -> ResetConfig | None:
        er = self.sv.cfg.effective_resets
        return er[0] if er else None

    @property
    def reset_net(self) -> str:
        r = self.reset
        return f"{self.pathname}_{r.name}" if r else ""

    @property
    def reset_port(self) -> str:
        """The leaf DUT's / interface's reset PORT name (unprefixed) — the domain's
        own name under a `reset:` list, where `dut.reset` may be left empty."""
        r = self.reset
        return r.name if r else self.sv.cfg.dut.reset

    # ---- K2 — the block's whitebox probes, tapped from THIS leaf's DUT. The interface
    # and the config-DB key are named after the block, prefix included, so no two
    # leaves have one in common; the instance, after the path.

    @property
    def probes(self) -> list[ProbeConfig]:
        return self.sv.cfg.probes

    @property
    def probe_if(self) -> str:
        """The block's probe INTERFACE, which its probe monitor has a handle to."""
        return f"{self.sv.block}_probe_if"

    @property
    def probe_inst(self) -> str:
        """The instance in tb_top. (Not `<path>_probe_if`: a block composed under its
        own name would have an instance named like the interface.)"""
        return f"{self.pathname}_probes"

    @property
    def probe_ports(self) -> list[tuple[str, str]]:
        """(port, net) of the probe interface: the leaf's clock and reset, or only the
        cadence the top shares (net "") for a combinational leaf, which has no reset
        (`_check_combinational_block`)."""
        cfg = self.sv.cfg
        if not self.clocked:
            return [(cfg.probe_clock, "")]
        r = cfg.probe_reset
        return [(cfg.probe_clock, self.clock_net)] + (
            [(r.name, self.reset_net)] if r else []
        )

    @property
    def probe_scope(self) -> str:
        """The components the interface is handed to: those of the leaf's own
        environment, where its probe monitor is."""
        return f"uvm_test_top.e.{'.'.join(self.path)}.*"

    @property
    def sized_probes(self) -> list[tuple[ProbeConfig, int]]:
        """The probes whose width tb_top compares with their signals', each with its
        own: those of a block that `params:` can change."""
        if not self.dut_param_args:
            return []
        return [(p, bits) for p in self.probes if (bits := p.known_bits)]


# whose the handles are that every generated environment declares (`_composed_handles`)
_ENV_ITSELF = "the environment itself"
# One generated class (module, package): (its name, what it DECLARES, the CLASSES it
# names as `<class>::`), each name with whose it is.
_Scope = tuple[str, list[tuple[str, str]], list[tuple[str, str]]]


# In every sequence of an agent: what UVM's own classes declare, and (not in a nested
# one, which has no item) the item.
_UVM_SEQ_NAMES = "req rsp m_sequencer"
_SEQ_NAMES = f"tr {_UVM_SEQ_NAMES}"


# What every sequence class has from UVM (`uvm_sequence` and its bases, the names of 1.2
# and those of IEEE 1800.2) and from the language. Each was tried as the name of a
# sequence that a test and a virtual sequence start: of those the library in use has,
# VCS compiles none, Questa and Xcelium not all.
_UVM_SEQ_VARIABLES = frozenset(
    """
    accept_time begin_event begin_time children_array do_not_randomize end_event
    end_time events initiator is_rel_default issued1 issued2 m_sequencer
    param_sequencer req response_queue response_queue_depth
    response_queue_error_report_disabled response_queue_error_report_enabled rsp
    seq_kind starting_phase stream_handle tr_recorder type_name use_uvm_seeding
    wait_rel_default
    """.split()
)
_UVM_SEQ_METHODS = frozenset(
    """
    accept_tr begin_child_tr begin_tr body clear_response_queue clone compare
    constraint_mode convert2string copy create create_and_start_sequence_by_name
    create_item disable_recording do_accept_tr do_begin_tr do_compare do_copy
    do_end_tr do_execute_op do_kill do_pack do_print do_record do_sequence_kind
    do_unpack enable_recording end_tr finish_item get_accept_time get_active_policy
    get_automatic_phase_objection get_base_response get_begin_time get_current_item
    get_depth get_end_time get_event_pool get_full_name get_initiator get_inst_count
    get_inst_id get_name get_object_type get_parent_sequence get_priority
    get_randstate get_response get_response_queue_depth
    get_response_queue_error_report_disabled get_response_queue_error_report_enabled
    get_root_sequence get_root_sequence_name get_seq_kind get_sequence
    get_sequence_by_name get_sequence_id get_sequence_path get_sequence_state
    get_sequencer get_starting_phase get_tr_handle get_transaction_id get_type
    get_type_name get_use_response_handler get_use_sequence_info get_uvm_seeding
    grab has_lock is_active is_blocked is_item is_recording_enabled is_relevant kill
    lock mid_do num_sequences pack pack_bytes pack_ints pack_longints
    pop_active_policy post_body post_do post_randomize post_start pre_body pre_do
    pre_randomize pre_start print print_sequence_info push_active_policy
    put_base_response put_response rand_mode randomize record reseed
    response_handler send_request set_automatic_phase_objection set_depth
    set_id_info set_initiator set_int_local set_item_context set_local set_name
    set_object_local set_parent_sequence set_priority set_randstate
    set_response_queue_depth set_response_queue_error_report_disabled
    set_response_queue_error_report_enabled set_sequence_id set_sequencer
    set_starting_phase set_string_local set_transaction_id set_use_sequence_info
    set_uvm_seeding sprint srandom start start_item ungrab unlock unpack
    unpack_bytes unpack_ints unpack_longints use_response_handler
    uvm_get_report_object uvm_process_report_message uvm_report uvm_report_enabled
    uvm_report_error uvm_report_fatal uvm_report_info uvm_report_warning
    wait_for_grant wait_for_item_done wait_for_relevant wait_for_sequence_state
    """.split()
)
# ... and what every component has, a test and a monitor among them.
_UVM_COMPONENT_MEMBERS = frozenset(
    """
    accept_tr all_dropped apply_config_settings begin_child_tr begin_tr build
    build_phase check check_config_usage check_phase clone compare configure_phase
    connect connect_phase constraint_mode convert2string copy create
    create_component create_object define_domain die do_accept_tr do_begin_tr
    do_compare do_copy do_end_tr do_execute_op do_flush do_pack do_print do_record
    do_resolve_bindings do_unpack dropped dump_report_state enable_stop_interrupt
    end_of_elaboration end_of_elaboration_phase end_tr event_pool extract
    extract_phase final_phase flush free_tr_stream get_active_policy get_child
    get_children get_config_int get_config_object get_config_string get_depth
    get_domain get_first_child get_full_name get_inst_count get_inst_id get_name
    get_next_child get_num_children get_object_type get_parent get_randstate
    get_recording_enabled get_report_action get_report_file_handle
    get_report_handler get_report_max_verbosity_level get_report_server
    get_report_verbosity_level get_tr_database get_tr_stream get_type get_type_name
    get_uvm_seeding has_child kill lookup main_phase massage_scope pack pack_bytes
    pack_ints pack_longints phase_ended phase_ready_to_end phase_started
    pop_active_policy post_configure_phase post_main_phase post_randomize
    post_reset_phase post_shutdown_phase pre_abort pre_configure_phase
    pre_main_phase pre_randomize pre_reset_phase pre_shutdown_phase print
    print_config print_config_matches print_config_settings print_config_with_audit
    print_enabled print_override_info push_active_policy raised rand_mode randomize
    record record_error_tr record_event_tr recording_detail report report_error_hook
    report_fatal_hook report_header report_hook report_info_hook report_phase
    report_summarize report_warning_hook reseed reset_phase reset_report_handler
    resolve_bindings resume run run_phase set_config_int set_config_object
    set_config_string set_domain set_inst_override set_inst_override_by_type
    set_int_local set_local set_name set_object_local set_phase_imp set_randstate
    set_recording_enabled set_recording_enabled_hier set_report_default_file
    set_report_default_file_hier set_report_handler set_report_id_action
    set_report_id_action_hier set_report_id_file set_report_id_file_hier
    set_report_id_verbosity set_report_id_verbosity_hier set_report_max_quit_count
    set_report_severity_action set_report_severity_action_hier
    set_report_severity_file set_report_severity_file_hier
    set_report_severity_id_action set_report_severity_id_action_hier
    set_report_severity_id_file set_report_severity_id_file_hier
    set_report_severity_id_override set_report_severity_id_verbosity
    set_report_severity_id_verbosity_hier set_report_severity_override
    set_report_verbosity_level set_report_verbosity_level_hier set_string_local
    set_tr_database set_type_override set_type_override_by_type set_uvm_config
    set_uvm_seeding shutdown_phase sprint srandom start_of_simulation
    start_of_simulation_phase status stop stop_phase suspend tr_database type_name
    unpack unpack_bytes unpack_ints unpack_longints use_automatic_config
    use_uvm_seeding uvm_get_report_object uvm_process_report_message uvm_report
    uvm_report_enabled uvm_report_error uvm_report_fatal uvm_report_info
    uvm_report_warning
    """.split()
)
# The members of an item that UVM's sequencer, driver and factory use ON the item, or
# its macros inside the class: a port of that name hides them there.
_UVM_ITEM_CALLS = """
    get_end_time get_event_pool get_full_name get_initiator get_inst_count get_inst_id
    get_parent_sequence get_root_sequence get_root_sequence_name get_sequence_id
    get_sequence_path get_sequencer get_tr_handle get_transaction_id
    get_use_sequence_info set_item_context set_name set_parent_sequence set_sequence_id
    set_sequencer set_transaction_id set_use_sequence_info uvm_get_report_object
    uvm_process_report_message uvm_report uvm_report_enabled uvm_report_error
    uvm_report_fatal uvm_report_info uvm_report_warning
"""


# `<agent>_<one of these>`: the classes each agent has whatever its configuration says.
_AGENT_CLASSES = "agent driver monitor sequencer cfg cov".split()


def _check_sequence_member(name: str, what: str, own: dict[str, str]) -> None:
    """A class cannot be named like a member it has: inside the class the name is the
    member's, and `uvm_object_utils(<class>)` says it there. `own` is what the
    generated class declares itself, each name with its kind."""
    kind, whose = "", "that every sequence has from UVM's `uvm_sequence`"
    if name in _UVM_SEQ_VARIABLES:
        kind = "variable"
    elif name in _UVM_SEQ_METHODS:
        kind = "method"
    elif name in own:
        kind, whose = own[name], "of the generated sequence itself"
    if kind:
        raise ValueError(
            f"{what} '{name}': `{name}` is a {kind} {whose}, so inside the class "
            f"`{name}` that name is the {kind} and not the class "
            f"(`uvm_object_utils({name})` does not compile in every simulator). Rename "
            f"the sequence."
        )


def _check_imported_factory(uses: list[tuple[str, str]], where: str) -> None:
    """Xcelium's UVM library has a `factory` in its package; a class of that name from
    another package is ambiguous where both are imported (`*E,NOPBIND`)."""
    for name, who in uses:
        if name == "factory":
            raise ValueError(
                f"{who}: {where} starts it from another package, where Xcelium's UVM "
                f"library has a `factory` too and the name is ambiguous. Rename the "
                f"sequence."
            )


def _check_test_member(name: str, base: str) -> None:
    """The same for a test; `base` is what the generated base test declares."""
    whose = ""
    if name in _UVM_COMPONENT_MEMBERS | {"type_id"}:
        whose = "that every test has from UVM's `uvm_component`"
    elif name in base.split():
        whose = "of the generated base test"
    if whose:
        raise ValueError(
            f"test '{name}': `{name}` is a member {whose}, so inside the class "
            f"`{name}` that name is the member and not the class "
            f"(`uvm_component_utils({name})` compiles in Xcelium, and not in VCS). "
            f"Rename the test."
        )


def _check_class_name(name: str, what: str, component: str, sequence: str = "") -> None:
    """A class the user names, that the generated `component` and `sequence` create by
    `<name>::type_id::create(...)`: under a member of that name it is not the class."""
    members = _UVM_COMPONENT_MEMBERS | {"type_id"}
    where = component if name in members else ""
    if not where and name in _UVM_SEQ_METHODS | _UVM_SEQ_VARIABLES:
        where = sequence
    if where:
        raise ValueError(
            f"{what} '{name}': {where} has a member `{name}` from UVM, so where it "
            f"creates one of these (`{name}::type_id::create(...)`) that name is the "
            f"member and not the class. Rename it."
        )


def _item_declarations(agent: AgentConfig) -> list[tuple[str, str]]:
    """What the item's file declares in its package beside the class, with its owner:
    the typedefs of the `enum:` and `struct:` ports, and the names of the values."""
    out: list[tuple[str, str]] = []
    for kind, p in agent.all_ports:
        if kind == "inout":
            continue
        of = f"port '{p.name}' of agent '{agent.name}'"
        enums = [(f"{p.name}_e", p.enum)] if p.enum else []
        for td in p.struct_typedefs:
            if td["kind"] == "enum":
                enums.append((td["name"], td["labels"]))
            else:
                out.append((td["name"], f"the typedef '{td['name']}' of {of}"))
        for name, labels in enums:
            out.append((name, f"the typedef '{name}' of {of}"))
            out += [(n, f"the `enum:` value '{n}' of {of}") for n in labels]
    return out


def _check_item_types(agent: AgentConfig) -> None:
    """In the item's class a field hides a type of its name from there on: with a port
    `op_e` above it, `op_e op;` declares nothing. After it, the name is only used by
    the field macros. The class lists the outputs, the inputs, then the inouts."""
    who, above = f"agent '{agent.name}'", dict[str, str]()
    for ports in agent.output_ports, agent.input_ports:
        for p in ports:
            kind = p.sv_type if p.is_typed else ""
            if kind in above:
                raise ValueError(
                    f"{who}: port '{above[kind]}' has the name of the type of port "
                    f"'{p.name}', and the generated item declares it first (the "
                    f"outputs, then the inputs, each in your order): there `{kind}` is "
                    f"the port, not the type. Rename the port."
                )
            above[p.name] = p.name
    if agent.seq_item_style != "field_macros":
        return
    for p in agent.inout_ports:
        above |= dict.fromkeys((p.name, f"{p.name}_o", f"{p.name}_oe"), p.name)
    for p in [*agent.output_ports, *agent.input_ports]:
        if p.enum and p.sv_type in above:
            raise ValueError(
                f"{who}: port '{above[p.sv_type]}' has the name of the type of the "
                f"`enum:` port '{p.name}', which `seq_item_style: field_macros` "
                f"writes below it in the item. Rename the port."
            )


def _reset_as_output(port: str, agent: str, remove: str, top: str) -> str:
    """The refusal of a `dut.reset` that the file writes and an agent lists as a port
    the DUT drives."""
    return (
        f"the DUT's reset is driven by nobody: '{port}' is dut.reset, an input of the "
        f"DUT, and agent '{agent}' lists it under `outputs`, the ports the DUT drives. "
        f"{remove} {top}, or move it to the agent's `inputs`"
    )


_NOT_THE_RESET = (
    "If the DUT does drive a port of that name, name its reset in `dut.reset`, or "
    "write `dut.reset: ''` if it has none."
)


def _undriven_line(port: str, agent: str, remove: str, top: str) -> str:
    """The refusal of a DUT reset that is an `inouts` line nobody holds."""
    return (
        f"the DUT's reset is driven by nobody: '{port}' is dut.reset and an `inouts` "
        f"port of agent '{agent}', which is passive and never drives the line, and the "
        f"line has no pullup. {remove} {top}, or write `pullup: true` on the port if "
        f"the board has one, or make the agent active. If the DUT drives the line "
        f"itself, it is not the DUT's reset input: write `dut.reset: ''`."
    )


def _refuse_meeting_names(scopes: list[_Scope]) -> None:
    """Refuse a name two owners declare in one scope, and a class that a member of its
    name hides there."""
    for where, handles, classes in scopes:
        seen: dict[str, str] = {}
        for name, who in handles:
            if name in seen:
                pair = {who, seen[name]}
                if _ENV_ITSELF in pair:
                    (other,) = pair - {_ENV_ITSELF} or {who}
                    raise ValueError(
                        f"{other} would declare '{name}' in the generated {where}, "
                        f"which uses that name itself. Rename it."
                    )
                raise ValueError(
                    f"{who} and {seen[name]} would both declare '{name}' in the "
                    f"generated {where}. Rename one of them."
                )
            seen[name] = who
        for name, who in classes:
            if name in seen:
                own = who in (seen[name], _ENV_ITSELF)
                raise ValueError(
                    f"{seen[name]} would declare '{name}' in the generated "
                    f"{where}, which hides the class '{name}' of "
                    f"{'its own' if seen[name] == who else who} there. Rename "
                    f"{'it' if own else 'one of them'}."
                )


def _refuse_hidden_classes(scopes: list[_Scope]) -> None:
    """... and, for a bench's own classes, a class the USER named (or that follows from
    a name of the user's) under a member the template writes: the user's is the one to
    rename. Then the general rule."""
    for where, handles, classes in scopes:
        fixed = {n for n, who in handles if who == _ENV_ITSELF}
        for name, who in classes:
            if name in fixed and who != _ENV_ITSELF:
                raise ValueError(
                    f"{who} gives a class the name '{name}', which the generated "
                    f"{where} uses for a variable of its own: the class cannot be "
                    f"named there. Rename it."
                )
    _refuse_meeting_names(scopes)


def _apply_namespace_prefix(cfg: ProjectConfig, prefix: str) -> None:
    """H1 nested reuse — recursively prefix a composed subtree's class names by
    `prefix` (stacking on any inner prefix), so the SAME subsystem config reused
    twice yields collision-free class sets. `original_dut_name` / `original_name` are
    captured once (idempotent) so `SubenvView.dut_module` recovers the true RTL module
    name and a cross-level endpoint can name a reused leaf agent as originally declared,
    regardless of how many prefixes stack.

    Everything INSIDE the block that refers to one of those names is prefixed with it:
    the steps of a nested sequence and of a virtual sequence, a scoreboard's `source` /
    `monitor`, the coverage list. They kept the declared names once: the env connected
    `ag_agnt`, which it had declared as `u0_ag_agnt` (exit 0, not elaborating), or the
    generator stopped with a KeyError. What refers to the block from OUTSIDE — a
    connection, a cross-block scoreboard — still says the declared name
    (`_leaf_agent`).

    An agent taken from a VIP (`from_vip`) keeps its names: its classes are the VIP's
    own source, one set wherever it is used."""
    if not cfg.original_dut_name:
        cfg.original_dut_name = cfg.dut.name
    cfg.dut.name = f"{prefix}_{cfg.dut.name}"
    of_vip = {a.name for a in cfg.referenced_agents}

    def new(name: str, agent: str = "") -> str:
        """`name` with the prefix — unless it, or the agent it is of, is a VIP's."""
        return name if (agent or name) in of_vip else f"{prefix}_{name}"

    def whole(name: str) -> str:
        """The same for a name that is written as it is, not only the start of one:
        the declared one was asked, and `match` under `first` is a reserved word."""
        what = f"block '{cfg.original_dut_name}': '{name}' with the prefix '{prefix}':"
        _check_sv_identifier(f"{prefix}_{name}", what)
        return f"{prefix}_{name}"

    for a in cfg.generated_agents:
        if not a.original_name:
            a.original_name = a.name
        a.name = f"{prefix}_{a.name}"
        a.interface = whole(a.interface)
        a.sequence_item = whole(a.sequence_item)
        for seq in a.sequences:
            seq.name = whole(seq.name)
            seq.steps = [f"{prefix}_{step}" for step in seq.steps]
    for vseq in cfg.virtual_sequences:
        vseq.name = whole(vseq.name)
        for vstep in vseq.body:
            # a default sequence too: `<agent>_seq` follows the agent's name
            vstep.sequence = new(vstep.sequence, vstep.agent)
            vstep.agent = new(vstep.agent)
    # not generated for a block, but read: they say which of its agents are driven
    for test in cfg.tests:
        if test.vseq is not None:
            test.vseq = f"{prefix}_{test.vseq}"
        if test.sequence is not None:
            test.sequence.name = new(test.sequence.name, test.sequence.agent)
            test.sequence.agent = new(test.sequence.agent)
    if cfg.analysis is not None:
        cfg.analysis.coverage = [new(n) for n in cfg.analysis.coverage]
        for cm in cfg.analysis.coverage_models:
            cm.agent = new(cm.agent)
        for sb in cfg.analysis.scoreboards:
            sb.source = new(sb.source)
            if sb.monitor is not None:
                sb.monitor = new(sb.monitor)
    for name, gc in cfg.subenv_configs.items():
        _apply_namespace_prefix(gc, prefix)
        old = cfg.subenv_namespaces.get(name, "")
        cfg.subenv_namespaces[name] = f"{prefix}_{old}" if old else prefix


def _all_descendant_agents(cfg: ProjectConfig) -> list[AgentConfig]:
    """Every agent in the composed subtree (all depths)."""
    out = list(cfg.agents)
    for gc in cfg.subenv_configs.values():
        out.extend(_all_descendant_agents(gc))
    return out


# One `typedef enum` of the generated bench, for `_check_enum_value_names`: who
# declares it (words for a message), the typedef's name, its value names, and the
# agent it belongs to — "" for a probe's.
_EnumTypedef = tuple[str, str, dict[str, int], str]


def _bake_param(cfg: ProjectConfig, name: str, value: int) -> None:
    """H1 nested param propagation — set parameter `name`'s default to `value` on
    every descendant agent that declares it (broadcast down the subtree)."""
    for a in cfg.agents:
        for p in a.parameters:
            if p.name == name:
                p.default = value
    for gc in cfg.subenv_configs.values():
        _bake_param(gc, name, value)


def _leaf_agent(cfg: ProjectConfig, token: str) -> AgentConfig | None:
    """The leaf agent a cross-level endpoint's trailing token names, or None. Under H1
    reuse an agent's name is prefixed (`g` → `left_g`); the endpoint uses the ORIGINAL
    name, so match on `original_name` (falling back to `name` when not reused). The
    returned agent's `.name` is the (possibly prefixed) handle the templates emit."""
    return next((a for a in cfg.agents if (a.original_name or a.name) == token), None)


class ProbeConfig(_SchemaModel):
    """K2 — a whitebox PROBE: passively OBSERVE (never drive) one INTERNAL DUT signal
    via a hierarchical reference (XMR), republished on a generated probe interface for
    coverage / checkers / debug.

    `path` is a plain hierarchical string RELATIVE to the DUT instance (e.g.
    `u_core.u_fifo.fill_level`); the generator prepends the DUT instance path, so an
    external tool that knows each net's full path can emit probes directly. The observed
    FIELD reuses the PortConfig type machinery (width / enum / type / packed_dims /
    struct), so an observed enum FSM gets SYMBOLIC coverage; `real` observes a real
    signal (SVA-checkable, but NOT covergroup-legal — SV forbids a real coverpoint).

    Observe-only by construction: the generated code READS the signal (a continuous
    `assign` into an interface INPUT) — it never `force`/`deposit`s. Driving internals
    stays out of scope (it would make the TB, not the DUT, the source of truth)."""

    name: str
    path: str
    width: int = 1
    enum: dict[str, int] | None = None
    type: str | None = None
    packed_dims: list[int] | None = None
    struct: list[StructMember] | None = None
    real: bool = False
    # M1 — the clock domain this probe is sampled on (None ⇒ the sole/first clock).
    clock: str | None = None
    coverage: bool = False

    @model_validator(mode="after")
    def _check_probe(self) -> ProbeConfig:
        _check_sv_identifier(self.name, f"probe '{self.name}'")
        if self.width < 1:
            raise ValueError(
                f"probe '{self.name}': width must be >= 1 (got {self.width})."
            )
        if not self.path.strip():
            raise ValueError(
                f"probe '{self.name}': `path` must be a non-empty hierarchical "
                f"reference relative to the DUT instance (e.g. u_core.u_fifo.level)."
            )
        if self.real:
            if (
                self.enum
                or self.type
                or self.packed_dims
                or self.struct
                or self.width != 1
            ):
                raise ValueError(
                    f"probe '{self.name}': `real` is exclusive with "
                    f"width/enum/type/packed_dims/struct."
                )
            if self.coverage:
                raise ValueError(
                    f"probe '{self.name}': a `real` probe cannot set `coverage` — SV "
                    f"forbids a covergroup coverpoint on a real. Assert on it in the "
                    f"probe_sva pragma, or quantize it to an integral field."
                )
        else:
            # Reuse PortConfig's type validation (mutual-exclusion + enum values) —
            # constructing it runs those validators, so type mistakes fail closed here.
            _ = self._as_port
        return self

    @property
    def _as_port(self) -> PortConfig:
        said = {k: getattr(self, k) for k in ("name", "enum", "type", "packed_dims")}
        # the interface declares a probe of a `type:` with it, whatever `width` says
        if not self.type:
            said["width"] = self.width
        return PortConfig.model_validate({**said, "struct": self.struct})

    @property
    def is_typed(self) -> bool:
        return (not self.real) and self._as_port.is_typed

    @property
    def type_is_bare(self) -> bool:
        """An external `type` named without its package: one of `project.imports` has
        it, and the probe interface is outside every package that imports those."""
        words = (self.type or "").split()
        return (
            bool(words)
            and "::" not in (self.type or "")
            and words[0].split("[")[0] not in _SV_KEYWORDS_BASE
        )

    @property
    def if_type(self) -> str:
        """The probe INTERFACE field type. The interface carries RAW bits (like an agent
        interface), so integral probes are `logic [W-1:0]` and the monitor $casts to the
        typed field for symbolic coverage. `real` and an external `type` are declared
        directly (both are assign-compatible with the tapped RTL net)."""
        if self.real:
            return "real"
        if self.type:
            return self.type
        w = self._as_port.bit_width
        return f"logic [{w - 1}:0]" if w > 1 else "logic"

    @property
    def known_bits(self) -> int | None:
        """The bits of `if_type`, where they can be read from here: not of a `real` (it
        has none to lose), nor of a `type:` that only its package can size."""
        if self.real:
            return None
        if self.type:
            size = _builtin_type(self.type)
            return size.bits if size else None
        return self._as_port.bit_width

    @property
    def sv_type(self) -> str:
        """The MONITOR typed field (for a symbolic coverpoint / $cast target): the
        enum/struct typedef, the external type, a packed-array logic, or `logic`."""
        if self.real:
            return "real"
        if self.enum:
            return f"{self.name}_e"
        if self.type:
            return self.type
        if self.struct:
            return f"{self.name}_t"
        if self.packed_dims:
            return "logic " + "".join(f"[{d - 1}:0]" for d in self.packed_dims)
        return f"logic [{self.width - 1}:0]" if self.width > 1 else "logic"

    @property
    def needs_cast(self) -> bool:
        """The raw interface bits need a `$cast` into the typed monitor field (enum /
        struct / packed). A plain-width or external-type field is sampled directly."""
        return bool(self.enum or self.struct or self.packed_dims)

    @property
    def struct_typedefs(self) -> list[dict]:
        """The port's typedefs with 4-state members: a probe is sampled."""
        return [] if self.real else self._as_port.sampled_typedefs

    @property
    def coverpoints(self) -> list[tuple[str, str]]:
        """The monitor's coverpoints, (name, expression). A struct has one per leaf
        member: a coverpoint of the whole is legal, and its automatic bins are ranges
        of the concatenated bits, which say nothing about any member."""

        def leaves(members: list[StructMember], path: list[str]) -> list[list[str]]:
            out: list[list[str]] = []
            for m in members:
                here = [*path, m.name]
                out += leaves(m.struct, here) if m.struct else [here]
            return out

        paths = leaves(self.struct, [self.name]) if self.struct else [[self.name]]
        return [(f"cp_{'_'.join(p)}", f"s_{'.'.join(p)}") for p in paths]


def _default_sim_tools() -> list[Literal["xcelium", "vcs", "questa"]]:
    """The proven Cadence wrapper is the default when `sim: {}` names no tools."""
    return ["xcelium"]


class SimConfig(_SchemaModel):
    """Multi-vendor simulation filelists (opt-in).

    Emits one **portable core** ``compile.f`` — the generated TB sources + the
    real DUT RTL + include dirs, with NO tool switches — which is both the
    coding-assistance filelist (a language server understands exactly this
    subset) and the shared input to every vendor wrapper. Then a **thin wrapper**
    per requested vendor that ``-f``s the core and adds only that vendor's
    UVM / timescale / access switches:

    - ``xcelium`` → ``xrun.f``   (Cadence: ``-uvm -access +rwc``)
    - ``vcs``     → ``vcs.f``    (Synopsys: ``-ntb_opts uvm``, note ``-timescale=``)
    - ``questa``  → ``run_questa.do`` (Siemens: needs ``vlib work`` first)

    Absent ⇒ nothing emitted (byte-identical). See
    docs/filelist_generation_analysis.md for the full vendor analysis.
    """

    tools: list[Literal["xcelium", "vcs", "questa"]] = Field(
        default_factory=_default_sim_tools
    )
    # The user's REAL DUT RTL filelist. Referenced from the portable core with a
    # plain `-f`, so the PATHS INSIDE IT must be relative to the generated output
    # directory (where sims run) or absolute — the same convention as
    # `regress.filelist`. (A file-relative `-F` was tried but is unreliable across
    # vendors — qrun resolves it inconsistently.) When omitted, the core compiles
    # the generated DUT *stub* instead: a self-contained smoke compile that
    # elaborates but exercises nothing, the same trade-off as `run.f`.
    rtl_filelist: str | None = None
    # Also emit a Bender.yml package manifest (the composable-package / long-tail
    # path). Best-effort: `bender` is not in the validated toolchain, so it ships
    # unproven, unlike the wrappers which are each run green on the real simulator.
    bender: bool = False

    @model_validator(mode="after")
    def _check_sim(self) -> SimConfig:
        if not self.tools:
            raise ValueError(
                "sim.tools must name at least one vendor "
                "(xcelium / vcs / questa), or omit the `sim:` block entirely."
            )
        dupes = sorted({t for t in self.tools if self.tools.count(t) > 1})
        if dupes:
            raise ValueError(f"sim.tools has duplicate entries: {dupes}.")
        if self.rtl_filelist is not None and not self.rtl_filelist.strip():
            raise ValueError(
                "sim.rtl_filelist must be a non-empty path (or omit it to compile "
                "the generated DUT stub)."
            )
        return self


class KnobView:
    """One declared field as THIS bench has it. Not user config: built by
    `ProjectConfig.knob_views`."""

    def __init__(
        self,
        container: str,
        kind: Literal["env", "agent", "test"],
        knob: KnobConfig,
        places: list[tuple[str, str]],
        block: ProjectConfig | None = None,
        from_vip: bool = False,
    ):
        self.knob = knob
        self.container = container
        # what the container is: `left.src` may be a block of `left` or an agent of it
        self.kind = kind
        # the composed block whose file has the container; None for the bench's own
        self.block = block
        # its class is compiled from the VIP's folder, and may be newer than this bench
        self.from_vip = from_vip
        # what a test and the command line call it: each file's own names
        self.address = f"{container}.{knob.name}"
        # (the object that has it, below the top's `env_cfg`, "" for `env_cfg` itself;
        # its class): one, or one for each copy of an agent
        self.places = places
        # the class of the field (of its first copy), and the name of an object made of
        # it only to read its defaults from. `knob_views` numbers the objects: named
        # after its class, the one of `jb_cfg` was called like the class of `new_jb`
        self.maker = (places[0][1], "")

    @property
    def paths(self) -> list[str]:
        """The field, below `env_cfg`: `left_cfg.left_jb_cfg.mode`."""
        return [f"{at}.{self.knob.name}".lstrip(".") for at, _ in self.places]

    def sv_values(self, value: int | str) -> list[str]:
        """`value` as each place takes it: the values of an `enum:` are names of the
        class, and a parameterized class is another one with other parameters."""
        return [self.knob.sv_value(value, f"{cls}::") for _, cls in self.places]

    @property
    def format(self) -> str:
        """The field's conversion in `$sformatf`."""
        return "%s" if self.knob.enum else "%0d"

    @property
    def shown(self) -> list[str]:
        """... and what it converts, below `env_cfg`."""
        return [f"{p}{self._name}" for p in self.paths]

    @property
    def _name(self) -> str:
        return ".name()" if self.knob.enum else ""

    @property
    def unset(self) -> str:
        """The field in that object."""
        return f"{self.maker[1]}.{self.knob.name}{self._name}"


class RegressRun(_SchemaModel):
    """One more run of a test, with plusargs of its own (`regress.runs`).

    The same compiled bench, another value: no test class per variation. The run has a
    name because two runs of one test with one seed need two folders and two coverage
    databases.
    """

    # names the run's folder, its coverage and two variables of the Makefile
    name: str
    # what +UVM_TESTNAME gets: a test of `tests:`, or a generated register test
    test: str
    # `KEY: value` is `+KEY=value`; a key with no value is a bare `+KEY`. A key
    # `knob.<address>` gives a declared field its value for this run
    plusargs: dict[str, Any]
    # None => regress.seeds
    seeds: int | None = None

    @model_validator(mode="after")
    def _check_run(self) -> RegressRun:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", self.name):
            raise ValueError(
                f"regress.runs: '{self.name}' cannot name a run — use letters, digits "
                f"and underscores (it is the name of a folder and of a variable of the "
                f"Makefile)."
            )
        where = f"regress.runs '{self.name}'"
        if self.seeds is not None and self.seeds < 1:
            raise ValueError(f"{where}: seeds must be >= 1 (got {self.seeds}).")
        if not self.plusargs:
            raise ValueError(
                f"{where}: `plusargs` is empty, so the run would repeat its test "
                f"'{self.test}'. Give it a value, or raise the test's `seeds`."
            )
        for key, value in self.plusargs.items():
            if key.startswith("knob."):
                continue  # a declared field's: `ProjectConfig._check_knobs`
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                knob, address = "", re.sub(r"^knobs?\.", "", key, flags=re.I)
                if re.fullmatch(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*)+", address, re.ASCII):
                    knob = (
                        f" For a field declared in `knobs:`, write 'knob.{address}': "
                        f"the key is the plusarg's name."
                    )
                raise ValueError(
                    f"{where}: '{key}' cannot name a plusarg — write the name alone, "
                    f"without `+` or `=`.{knob}"
                )
            if key == "UVM_TESTNAME":
                raise ValueError(f"{where}: name the test with `test:`.")
            if isinstance(value, bool) or not isinstance(value, int | str | None):
                raise ValueError(
                    f"{where}: the value of '{key}' must be an integer or a text (got "
                    f"{value!r}). For a flag write 1 or 0, or no value for a bare "
                    f"+{key}; quote anything else."
                )
            # the value crosses make AND the shell, unquoted
            if isinstance(value, str) and not re.fullmatch(
                r"[A-Za-z0-9_.,:/@%+=-]+", value
            ):
                raise ValueError(
                    f"{where}: the value of '{key}' ({value!r}) may hold letters, "
                    f"digits and _ . , : / @ % + = - only: it is written in the "
                    f"Makefile and read by the shell. Give another one to make, in "
                    f"quotes: make run PLUSARGS='+{key}=\"a value\"'."
                )
        return self

    @property
    def plusarg_text(self) -> str:
        """The run's plusargs as they stand on the simulator's command line."""
        return " ".join(
            f"+{k}" if v is None else f"+{k}={v}" for k, v in self.plusargs.items()
        )


class RegressConfig(_SchemaModel):
    """R1 — regression + coverage-closure infrastructure (opt-in).

    Emits a ``Makefile`` next to the generated sources: elaborate once, then run
    the (test x seed) matrix, verdict each run, and merge + report coverage.
    Absent ⇒ nothing emitted (byte-identical).
    """

    # Xcelium only, deliberately. It is the simulator every QuickUVM example is
    # validated on, and the coverage merge/report recipe (imc) is tool-specific.
    # Another tool is a new branch that must be validated end-to-end, not guessed.
    simulator: Literal["xcelium"] = "xcelium"
    # The bench's REAL-RTL filelist, relative to the generated output dir. The
    # generated `run.f` compiles the DUT *stub*, so a regression that drove it
    # would verify nothing — it must point at the bench's own filelist (the
    # hand-written `sim/xrun.f` every example ships).
    filelist: str = "../sim/xrun.f"
    # Default number of seeds per test. A test may override it (TestConfig.seeds).
    seeds: int = 1
    # Emit the coverage collect/merge/report wiring (xrun -coverage + imc).
    coverage: bool = True
    # More runs of the same tests, each with plusargs of its own. They ADD to the
    # testlist: every test still runs without them.
    runs: list[RegressRun] = Field(default_factory=list)

    # NB no `goal:` (fail-the-regression-below-N%) yet. It needs a defensible single
    # number to gate on, and imc's text summary is a per-instance table of several
    # metrics — "the first percentage in the report" is not a coverage target. The
    # covergroup-level closure target already exists as V1's `coverage_models[].goal`
    # (option.goal). A real regression-level gate is a follow-up.

    @model_validator(mode="after")
    def _check_regress(self) -> RegressConfig:
        if self.seeds < 1:
            raise ValueError(f"regress.seeds must be >= 1 (got {self.seeds}).")
        if not self.filelist.strip():
            raise ValueError("regress.filelist must be a non-empty path.")
        return self

    @property
    def runs_with_seeds(self) -> list[dict]:
        """The runs as ``{name, seeds}``, like ``ProjectConfig.regress_jobs``."""
        return [{"name": r.name, "seeds": r.seeds or self.seeds} for r in self.runs]


class VipRef(NamedTuple):
    """What a `from_vip` entry's manifest says beyond the agent's configuration: the
    `ref_*` fields of the agent (see `AgentConfig`)."""

    filelist: str
    reset: str | None
    reset_active_low: bool | None
    drive_skew: tuple[float, str] | None
    # the ports with a built-in `type:` of several bits and no `width:`, which an older
    # version wrote: their interface has one wire each
    one_wire: list[str]


def _resolve_vip_refs(raw: dict, cfg_dir: Path) -> dict[str, VipRef]:
    """F2' — resolve `agents:` REFERENCE entries (`{name, from_vip}`) in place.

    An agent may be DECLARED (the ordinary full entry) or REFERENCED from an
    external, separately-generated VIP: `{name: io, from_vip: <path to .qvip>}`.
    This reads each manifest (relative to the consuming config file), REPLACES
    the reference entry with the reconstructed agent config, and returns
    {agent name: `VipRef`, with the absolute path to the VIP's package filelist} so
    from_yaml can mark the agents is_reference=True AFTER validation (the generator
    then skips their source and chains the filelist with Cadence `-F`). The runtime
    fields are set post-validation — never via the input dict — so user YAML supplying
    them is rejected fail-closed. Mutates `raw` in place.
    """
    resolved: dict[str, VipRef] = {}
    agents = raw.get("agents")
    if not isinstance(agents, list):
        return resolved
    for i, ref in enumerate(agents):
        if not isinstance(ref, dict) or "from_vip" not in ref:
            continue
        name = ref.get("name")
        man_rel = ref.get("from_vip")
        if not name or not man_rel:
            raise ValueError(
                "a VIP reference entry requires both `name` and `from_vip` "
                "(the path to the VIP's .qvip manifest)."
            )
        if not isinstance(name, str) or not isinstance(man_rel, str):
            raise ValueError(
                f"a VIP reference entry needs a text for `name` (it has `{name}`) and "
                f"for `from_vip` (it has `{man_rel}`)."
            )
        extra = sorted(map(str, set(ref) - {"name", "from_vip", "block"}))
        if extra:
            raise ValueError(
                f"agent '{name}': a `from_vip` reference entry carries only "
                f"`name` + `from_vip` (and, at a subsystem top, `block`) — the "
                f"agent's config comes from the manifest (found: {extra})."
            )
        man_path = (cfg_dir / man_rel).resolve()
        if not man_path.is_file():
            raise ValueError(
                f"agent '{name}': VIP manifest not found: {man_path}. "
                f"Generate the VIP first (kind: vip)."
            )
        try:
            manifest = read_config_file(man_path).data
        except ConfigFileError as e:
            raise ValueError(
                f"agent '{name}': the VIP manifest {man_path} cannot be read. "
                f"Generate the VIP again.\n{e}"
            ) from e
        magents = manifest.get("agents") if isinstance(manifest, dict) else None
        if not isinstance(magents, dict):
            raise ValueError(
                f"agent '{name}': the VIP manifest {man_path} has no block `agents:` "
                f"(a corrupt or hand-edited .qvip). Generate the VIP again."
            )
        if name not in magents:
            raise ValueError(
                f"agent '{name}': no agent '{name}' in manifest {man_path} "
                f"(has: {sorted(map(str, magents))})."
            )
        entry = magents[name]
        if not isinstance(entry, dict) or not isinstance(entry.get("config"), dict):
            raise ValueError(
                f"agent '{name}': its entry in the VIP manifest {man_path} has no "
                f"block `config:` (a corrupt or hand-edited .qvip). Generate the VIP "
                f"again."
            )
        if not isinstance(entry.get("filelist"), str):
            raise ValueError(
                f"agent '{name}': manifest {man_path} entry has no `filelist` "
                f"(a corrupt or hand-edited .qvip)."
            )
        agent_dict = dict(entry["config"])
        # The consuming bench refers to the agent by the ENTRY name, so that is
        # authoritative — a hand-edited manifest whose key != config.name still
        # wires the agent under the name the consumer (and env) uses.
        agent_dict["name"] = name
        # #145 — where the CONSUMER runs the agent is the consumer's to say
        # (the VIP's own `clock:` / `reset:` named ITS domains, which matter only
        # where its files were generated; this bench does not generate them)
        if "block" in ref:
            agent_dict["block"] = ref["block"]
            agent_dict.pop("clock", None)
            agent_dict.pop("reset", None)
        try:
            AgentConfig.model_validate(agent_dict)
        except ValidationError as e:
            raise ValueError(
                f"agent '{name}': the VIP manifest {man_path} describes an agent this "
                f"version does not accept (it was generated by another one). Correct "
                f"the VIP's own configuration and generate the VIP again.\n"
                f"{explain(e, None, AgentConfig)}"
            ) from e
        low = entry.get("reset_active_low")
        skew, unit = entry.get("drive_skew"), entry.get("timescale_unit")
        delay = None
        if isinstance(skew, (int, float)) and not isinstance(skew, bool):
            delay = (skew, str(unit)) if str(unit) in _UNIT_MAG else None
        resolved[name] = VipRef(
            str((man_path.parent / entry["filelist"]).resolve()),
            _vip_interface_reset(man_path.parent, entry),
            low if isinstance(low, bool) else None,
            delay,
            _one_wire_ports(agent_dict),
        )
        agents[i] = agent_dict
    return resolved


def _one_wire_ports(config: dict) -> list[str]:
    """The ports of a manifest's agent that are one wire for a `type:` of several bits,
    without a word of it. A manifest says the `width:` of every port with a `type:`; one
    of an older version (up to 1.12.0) left a width of 1 out, whether it was written in
    the VIP's configuration or not, and the interface it generated has one wire."""
    return [
        p["name"]
        for ports in (config.get("ports") or {}).values()
        for p in ports or []
        if p.get("type") and "width" not in p
        if (size := _builtin_type(p["type"])) and size.bits != 1
    ]


def _vip_interface_reset(vip_dir: Path, entry: dict) -> str | None:
    """The reset port a referenced VIP agent's interface takes: its name, "" for
    none, None when that is not known.

    The manifest's `reset:` says it when it names a port (written since 1.4.0). A
    manifest says nothing when the interface takes NO reset — and an older one says
    nothing either way — so its absence is read from the interface the VIP
    generated next to the manifest: `interface <name>[ #(...)] (input clk[, input
    <reset>]);`. Neither readable: None, and nothing is judged.
    """
    reset = entry.get("reset")
    if isinstance(reset, str) and reset:
        return reset
    iface = entry.get("interface")
    if not isinstance(iface, str) or not iface:
        return None
    try:
        text = (vip_dir / f"{iface}.sv").read_text(encoding="utf-8")
    except OSError:
        return None
    ports = _interface_header_ports(text, iface)
    if ports is None or not ports or ports[0] != "clk":
        return None
    return ports[1] if len(ports) > 1 else ""


def _interface_header_ports(text: str, iface: str) -> list[str] | None:
    """The port names in the header of `interface <iface>` in `text` (comments
    stripped, a `#(...)` parameter list skipped with its nested parentheses), or
    None when there is no such header."""
    code = re.sub(r"/\*.*?\*/", " ", re.sub(r"//[^\n]*", "", text), flags=re.S)
    m = re.search(rf"\binterface\s+{re.escape(iface)}\b", code)
    if not m:
        return None
    i = m.end()

    def skip_ws(j: int) -> int:
        while j < len(code) and code[j].isspace():
            j += 1
        return j

    def balanced(j: int) -> int:
        """the index after the `)` that closes the `(` at j, or -1"""
        depth = 0
        for k in range(j, len(code)):
            if code[k] == "(":
                depth += 1
            elif code[k] == ")":
                depth -= 1
                if depth == 0:
                    return k + 1
        return -1

    i = skip_ws(i)
    if code.startswith("#", i):
        i = skip_ws(i + 1)
        if not code.startswith("(", i):
            return None
        i = balanced(i)
        if i < 0:
            return None
        i = skip_ws(i)
    if not code.startswith("(", i):
        return None
    end = balanced(i)
    if end < 0:
        return None
    names = []
    for part in code[i + 1 : end - 1].split(","):
        word = re.search(r"(\w+)\s*(?:\[[^\]]*\]\s*)*$", part.strip())
        if word:
            names.append(word.group(1))
    return names


class ProjectConfig(_SchemaModel):
    project: ProjectMeta
    # F2' — required for an ordinary bench; SYNTHESIZED (name = project name, no RTL
    # emitted) by a before-validator when `vip`/`selftest` is set and no dut given, so
    # the ~40 downstream `self.dut.*` reads never see None. See _synthesize_vip_dut.
    dut: DutConfig
    # M1 — `clock:` accepts a single ClockConfig (today, byte-identical) OR a list of
    # them. A list is split by a before-validator into `clock` (the primary/first, kept
    # for every legacy single-clock read + the -timescale/scoreboard unit) and `clocks`
    # (the full domain list). Read `effective_clocks` in templates.
    clock: ClockConfig = Field(default_factory=ClockConfig)
    clocks: list[ClockConfig] = Field(default_factory=list, exclude=True, repr=False)
    # M1 — externally-generated reset domains (opt-in). Empty ⇒ `effective_resets`
    # synthesizes today's single reset from `dut` (byte-identical).
    resets: list[ResetConfig] = Field(default_factory=list, exclude=True)
    agents: list[AgentConfig] = Field(default_factory=list)
    # F2' — consume agent VIPs BY REFERENCE. Each entry names an agent and a VIP
    # manifest (.qvip); the loader (from_yaml) reads the manifest, reconstructs the
    # agent, marks it is_reference=True, and appends it to `agents` — so it is wired
    # into the env (imported + instantiated) but its source is NOT regenerated. Opt-in,
    # empty ⇒ byte-identical. Requires `layout: packaged`.
    tests: list[TestConfig] = Field(default_factory=lambda: [TestConfig(name="test1")])
    analysis: AnalysisConfig | None = None
    register_model: RegisterModelConfig | None = None
    # K2 — whitebox probes: OBSERVE-only internal DUT signals (opt-in, byte-identical
    # when empty). See ProbeConfig.
    probes: list[ProbeConfig] = Field(default_factory=list)
    # R1 — regression + coverage-closure runner (opt-in, byte-identical when None).
    # See RegressConfig.
    regress: RegressConfig | None = None
    # Multi-vendor simulation filelists + the coding-assistance core (opt-in).
    sim: SimConfig | None = None
    virtual_sequences: list[VseqConfig] = Field(default_factory=list)  # C2
    # Sane default for multi-agent subsystems: with >=2 active agents and no explicit
    # virtual_sequences, auto-scaffold a vsqr + a default vseq that fires each agent's
    # base sequence (the "add a vsqr as a habit" convention). Set false to opt out.
    auto_virtual_sequences: bool = True
    auto_vseq_mode: Literal["parallel", "sequential"] = "parallel"
    # Declared configuration fields of the environment and of the tests (opt-in,
    # byte-identical when empty); an agent's are its own. See KnobConfig.
    knobs: BenchKnobs = Field(default_factory=BenchKnobs)
    # F2 — VIP packaging. 'flat' (default): one <dut>_tb_pkg with everything
    # (byte-identical). 'packaged': a standalone <agent>_pkg per agent, a
    # <dut>_env_pkg, and a <dut>_test_pkg, with per-package .f filelists — for
    # separate compilation and cross-project reuse of the agent VIP.
    layout: Literal["flat", "packaged"] = "flat"
    # F2' — GENERATION KIND (mutually exclusive by construction). `bench` (default) is
    # today's path (byte-identical). `vip` emits ONLY the reusable agent VIP(s) — the
    # per-agent packages + filelists + a .qvip manifest — with no DUT, env, test or top.
    # `selftest` emits a DUT-less bench that exercises the VIP against itself (two
    # cross-connected agents). `vip`/`selftest` require `layout: packaged`.
    kind: Literal["bench", "vip", "selftest"] = "bench"
    # Name of the generated top module + file: `module <top_name>;` in <top_name>.sv,
    # and the elaboration `-top`. Default "tb_top" (byte-identical); set to e.g. "tb"
    # for the OpenTitan/uvmdvgen convention. NB: a hand-authored sim wrapper that
    # references tb_top.sv / `-top tb_top` must be updated to match when this changes.
    top_name: str = "tb_top"
    # H1 — sub-environments. When set, this is a subsystem (top) bench that
    # composes >=2 child block envs (each referenced by config path) instead of
    # defining its own agents. Opt-in: empty → an ordinary bench (byte-identical).
    subenvs: list[SubenvConfig] = Field(default_factory=list)
    # H1 cross-block — top-level wires between composed blocks (source block output
    # -> destination block input) and cross-block scoreboards (predict the monitor
    # block's output from the source block's stream). Only valid with `subenvs`.
    connections: list[SubenvConnection] = Field(default_factory=list)
    subenv_scoreboards: list[SubenvScoreboard] = Field(
        default_factory=list, exclude=True, repr=False
    )
    # Runtime: the loaded child ProjectConfigs, keyed by subenv name. Populated by
    # the loader (which resolves `subenv.config` relative to the top file); not
    # part of the serialized config.
    subenv_configs: dict[str, ProjectConfig] = Field(
        default_factory=dict, exclude=True, repr=False
    )
    # Runtime: the applied class-name prefix per subenv ("" = not namespaced),
    # populated by the loader. Read by SubenvView (namespaced / dut_module).
    subenv_namespaces: dict[str, str] = Field(
        default_factory=dict, exclude=True, repr=False
    )
    # Runtime: the block's ORIGINAL dut.name (the real RTL module), captured before
    # any namespace prefix is applied — so a reused block's DUT is instantiated at
    # its true unprefixed module name however many prefixes stack. "" = never
    # prefixed (dut_module falls through to dut.name).
    original_dut_name: str = Field(default="", exclude=True, repr=False)
    # Runtime: True when `reset.external` was not written and QuickUVM inferred that
    # the top drives the reset (see `_infer_reset_driver`). Provenance for
    # `resolved()` — it never changes rendering (`dut.external_reset` does).
    reset_driver_inferred: bool = Field(default=False, exclude=True, repr=False)
    # Runtime: what reading the files had to say (`config_file.ConfigFile.notes`),
    # this one's and the composed blocks', for the command line to print.
    load_notes: list[str] = Field(default_factory=list, exclude=True, repr=False)
    # Runtime: the file this configuration was read from (None: built in Python).
    _source_path: Path | None = PrivateAttr(default=None)

    @property
    def source_path(self) -> Path | None:
        return self._source_path

    @model_validator(mode="before")
    @classmethod
    def _synthesize_vip_dut(cls, data: object) -> object:
        """F2' — a VIP / self-test has no DUT. Rather than make `dut` Optional (which
        would NPE ~40 downstream `self.dut.*` reads), synthesize a nameplate DutConfig
        (name = project name) when `kind` is vip/selftest and no dut is given. No DUT
        module is emitted (the vip/selftest generator path skips the stub). An ordinary
        bench is untouched (byte-identical)."""
        if isinstance(data, dict) and data.get("kind") in ("vip", "selftest"):
            if not data.get("dut"):
                proj = data.get("project") or {}
                name = proj.get("name") if isinstance(proj, dict) else None
                data["dut"] = {"name": name or "vip", "combinational": True}
        return data

    @model_validator(mode="before")
    @classmethod
    def _split_clock_list(cls, data: object) -> object:
        """M1 — accept `clock:` as either a single mapping (today) or a LIST of them.
        A list is split into `clocks` (the full domain list) + `clock` (the primary /
        first, for every legacy single-clock read). A scalar leaves `clocks` empty, so a
        single-clock bench is byte-identical.

        Also rejects the runtime-only fields in user input BEFORE the split writes
        `clocks` internally: user-supplied `clocks:` would act as a broken alias of
        the `clock:` list (leaving cfg.clock at its default), and the subenv/H1
        fields are populated by from_yaml after validation."""
        if isinstance(data, dict):
            runtime = {
                "clocks": "declare multiple clocks as a LIST under `clock:`",
                "subenv_configs": "child configs are loaded from `subenvs:` entries",
                "subenv_namespaces": "namespaces are derived from `subenvs:` reuse",
                "original_dut_name": "set internally by H1 namespacing",
                "load_notes": "set internally by the loader",
                "reset_driver_inferred": (
                    "set internally — write `reset: {external: true}` to make the "
                    "top drive the reset"
                ),
                "resets": (
                    "declare reset config under the top-level `reset:` key — a "
                    "MAPPING for the single reset ({active_low, external}) or a "
                    "LIST of domains (was `resets:`), mirroring `clock:`"
                ),
                "subenv_scoreboards": (
                    "cross-block scoreboards moved under `analysis.scoreboards` "
                    "(same {name, source, monitor} shape; endpoints may be dotted "
                    "leaf paths or a bare boundary-agent name)"
                ),
                "agent_refs": (
                    "moved INTO `agents:` as reference entries — "
                    "{name: <agent>, from_vip: <path to .qvip>} (an agent is "
                    "declared OR referenced, in one list)"
                ),
                "coverage_models": (
                    "moved INTO analysis.coverage — a rich entry {agent, "
                    "coverpoints, crosses, goal} declares the routing and the "
                    "covergroup content in one place"
                ),
                "reference_model": (
                    "moved ONTO the scoreboard it configures: `analysis: "
                    "{scoreboards: [{name: sbd, source: <agent>, reference_model: "
                    "{language: c}}]}` — the language governs one predict() body, "
                    "never the bench"
                ),
            }
            for k, hint in runtime.items():
                if k in data:
                    raise ValueError(
                        f"top-level key '{k}:' is internal (set by the loader) and "
                        f"is not valid user configuration — {hint}."
                    )
            if isinstance(data.get("clock"), list):
                clocks = data["clock"]
                data = {
                    **data,
                    "clocks": clocks,
                    "clock": (clocks[0] if clocks else {}),
                }
            # Reset symmetry — reset config mirrors clock: a top-level `reset:`
            # MAPPING ({active_low, external}) for the single reset, or a LIST of
            # domains (the old `resets:`). `dut.reset` stays the PORT name only
            # (symmetric with `dut.clock`); the old dut-embedded config knobs are
            # rejected with the move hint. Internal construction (a DutConfig
            # INSTANCE) is exempt — the dut fields remain the canonical storage.
            dut: Any = data.get("dut")
            if isinstance(dut, dict):
                for old, new in (
                    ("reset_active_low", "active_low"),
                    ("external_reset", "external"),
                ):
                    if old in dut:
                        raise ValueError(
                            f"dut key '{old}:' moved to the top-level `reset:` "
                            f"block — `reset: {{{new}: ...}}` (dut.reset is just "
                            f"the port name, like dut.clock)."
                        )
            r: Any = data.get("reset")
            if "reset" in data and not isinstance(r, (list, dict)):
                port = r if isinstance(r, str) and r else "rst_n"
                raise ValueError(
                    f"`reset:` at the top level says HOW the reset works, as a block "
                    f"(`reset: {{active_low: true}}`) or a list of domains — got "
                    f"{'nothing' if r is None else repr(r)}. The reset PORT is named "
                    f"on the DUT: `dut: {{reset: {port}}}`, or `dut: {{reset: ''}}` "
                    f"for a DUT that has none."
                )
            if isinstance(data.get("clock"), str):
                raise ValueError(
                    f"`clock:` at the top level says HOW the clock runs, as a block "
                    f"(`clock: {{period: 10, unit: ns}}`) or a list of domains — got "
                    f"{data['clock']!r}. The clock PORT is named on the DUT: "
                    f"`dut: {{clock: {data['clock'] or 'clk'}}}`."
                )
            if isinstance(r, list):
                data = {**data, "resets": r}
                data.pop("reset")
            elif isinstance(r, dict):
                allowed = {"active_low", "external"}
                bad = set(r) - allowed
                if bad:
                    raise ValueError(
                        f"`reset:` (single-reset mapping) accepts "
                        f"{sorted(allowed)} — got {sorted(bad)}. For multiple "
                        f"reset domains use a LIST of {{name, active_low, "
                        f"clock}} entries; the port name is dut.reset."
                    )
                if not isinstance(dut, dict):
                    raise ValueError(
                        "`reset:` requires `dut:` as a mapping (the reset config "
                        "is stored on the dut internally)."
                    )
                dut = dict(dut)
                if "active_low" in r:
                    dut["reset_active_low"] = r["active_low"]
                if "external" in r:
                    dut["external_reset"] = r["external"]
                data = {**data, "dut": dut}
                data.pop("reset")
        return data

    @model_serializer(mode="wrap")
    def _ser_reset_union(self, handler: Any) -> dict:
        """Dump the reset union back in its USER spelling (`reset:` mapping or
        list) so model_dump -> model_validate round-trips the new grammar; the
        internal storage fields (dut.reset_active_low / dut.external_reset /
        resets) are excluded from dumps."""
        out = handler(self)
        if self.resets:
            out["reset"] = [r.model_dump() for r in self.resets]
        else:
            r: dict = {}
            if self.dut.reset_active_low is not True:
                r["active_low"] = self.dut.reset_active_low
            if self.dut.external_reset:
                r["external"] = self.dut.external_reset
            if r:
                out["reset"] = r
        return out

    @field_serializer("clock")
    def _ser_clock(self, clock: ClockConfig, _info: object) -> object:
        """Round-trip the union: dump `clock` as the full list when multi-clock (so a
        dumped config reloads with every domain — `clocks` is derived + excluded), else
        the single mapping (a single-clock dump is byte-identical)."""
        if self.clocks:
            return [c.model_dump() for c in self.clocks]
        return clock.model_dump()

    # ---- M1 multi-clock / multi-reset — resolvers (single-domain → byte-identical) --

    @model_validator(mode="after")
    def _infer_reset_driver(self) -> ProjectConfig:
        """A reset NOBODY drives is driven by the top — unless the config says no.

        A single-reset bench wires `dut.reset` one of two ways: the top generates it
        (`reset: {external: true}`) or an agent drives it (the port is one of that
        agent's ports). `external` defaults to false and `dut.reset` to `rst_n`, so a
        config that says NOTHING about the reset used to land on neither: tb_top
        connected the DUT to `<first agent>_if_inst.<reset>`, a signal that interface
        does not have. It validated, `generate` exited 0, and the bench failed at
        ELABORATION (Xcelium *E,CUVUNF).

        With no agent declaring the port there is exactly one way left to drive it,
        so an UNSET `external` resolves to the top-driven reset (`resolved()` reports
        it as `inferred`). An EXPLICIT `external: false` is a statement that an agent
        drives the reset; with no agent declaring the port that statement is false,
        and `undriven_reset` refuses it rather than second-guess it.

        Runs FIRST among the after-validators: every later rule reads
        `dut.external_reset` / `effective_resets`. Applies to every `kind` — a `vip`
        and the bench (or `selftest`) built around it must agree on whether the
        interfaces take the reset, and the same rule on both sides is what makes
        them agree by default.

        Never inferred: a combinational DUT (no reset is wired at all), a reset
        domain LIST (the top already drives every domain), a subsystem top (its
        leaves carry their own reset), and next to a `reset_port` (an agent-driven
        reset under another port name — `external: true` is refused there).
        """
        if not self._reset_has_no_driver or self.subenvs:
            return self
        if "external_reset" in self.dut.model_fields_set:
            return self
        if any(a.reset_port for a in self.agents):
            return self
        self.dut.external_reset = True
        self.reset_driver_inferred = True
        return self

    @model_validator(mode="after")
    def _validate_count_parameter(self) -> ProjectConfig:
        self._check_count_parameter()
        return self

    @model_validator(mode="after")
    def _check_dut_module_name(self) -> ProjectConfig:
        """A bench that instantiates its DUT writes `dut.name` as it is (`module
        <dut>` in the stub, `<dut> dut_inst (...)` in the top), so there the whole
        reserved-word list applies. A subsystem top and a selftest have no DUT
        module of that name (`<dut>_env`, `<dut>_test_pkg` only) and keep the
        list `DutConfig` checks."""
        if self.kind == "bench" and not self.subenvs:
            _check_sv_identifier(self.dut.name, "dut name")
        # every kind with an environment names it `<dut>_env`
        if self.kind != "vip":
            _check_not_uvm(self.dut.name, "dut name", "uvm_env")
        return self

    def _check_count_parameter(self) -> None:
        """#132 — the default sequence of a bench whose tests send different
        counts has a member `count`: an agent parameter of that name is a second
        declaration of it in the same class (`class a_seq #(parameter int count)`
        with `int unsigned count`), which does not compile. A library sequence
        has the member always (`AgentConfig` refuses that pair on its own).
        Called again by `from_yaml` once the `from_vip` references are marked
        (they open the gate, and the validators run before they are known)."""
        if not self.per_test_items:
            return
        for a in self.agents:
            if not a.is_reference and any(p.name == "count" for p in a.parameters):
                raise ValueError(
                    f"agent '{a.name}': a parameter named 'count' — the default "
                    f"sequence '{a.default_seq_name}' has a member of that name "
                    f"when the tests send different numbers of items. Rename the "
                    f"parameter."
                )

    @model_validator(mode="after")
    def _check_sim_bender_layout(self) -> ProjectConfig:
        """`sim.bender` writes a Bender.yml from the flat layout's single source list;
        the packaged layout's multi-package graph is a follow-up. A subsystem is
        packaged by construction. Refused HERE: the generator's own check raised a
        bare ValueError from `generate`, `list` and `manifest` — a traceback, where
        a subsystem's `sim:` block had been accepted (and ignored) before #143."""
        if self.sim is not None and self.sim.bender:
            if self.layout != "flat" or self.subenvs:
                raise ValueError(
                    "sim.bender currently supports only `layout: flat` — the "
                    "packaged layout's multi-package source graph is a follow-up"
                    + (
                        " (a subsystem is packaged by construction)."
                        if self.subenvs
                        else "."
                    )
                )
        return self

    @model_validator(mode="after")
    def _check_observed_clocks(self) -> ProjectConfig:
        """Fail-closed rules for a clock the DUT drives (`source: dut`).

        Getting this wrong produces a bench that RUNS, PASSES, and MEASURES NOTHING, so
        every one of these is an error rather than a warning.
        """
        clocks = self.effective_clocks
        observed = [c for c in clocks if c.observed]
        if not observed:
            return self

        driven = [c for c in clocks if not c.observed]
        if not driven:
            raise ValueError(
                "clock: every clock is `source: dut`, so the TB generates no clock at "
                "all. A test's run length is measured in TB clock edges; with none, a "
                "DUT that never toggles its clock would HANG rather than fail, and a "
                "hung bench cannot report an error. Declare at least one TB-driven "
                "clock."
            )

        for c in observed:
            if c.name == self.dut.clock:
                raise ValueError(
                    f"clock '{c.name}': `source: dut` names the DUT's own CLOCK INPUT "
                    f"(dut.clock). A DUT cannot both consume this clock and generate "
                    f"it. "
                    f"An observed clock is a DUT OUTPUT (an SPI sck, an I2C scl)."
                )
            for r in self.effective_resets:
                if r.clock == c.name:
                    raise ValueError(
                        f"reset '{r.name}' is synced to '{c.name}', which is `source: "
                        f"dut`. The TB cannot deassert a reset synchronously to a "
                        f"clock "
                        f"the DUT only starts driving once it is out of reset — that "
                        f"is "
                        f"a deadlock. Sync the reset to a TB-driven clock."
                    )
        return self

    @property
    def primary_clock_observed(self) -> bool:
        """Is the clock a responder-only test would count edges on DUT-driven?

        If so the test must not count its edges at all: an observed clock is usually
        GATED (an SPI sck ticks only inside a frame), and a DUT that never drives it
        would HANG the test rather than fail it.
        """
        ag = self.primary_agent
        if ag is None:
            return False
        name = ag.clock or (
            self.effective_clocks[0].name if self.effective_clocks else ""
        )
        return any(c.name == name and c.observed for c in self.effective_clocks)

    @property
    def primary_clock_period_ts(self) -> int:
        """The primary agent's clock period, in timescale units."""
        ag = self.primary_agent
        clocks = self.effective_clocks
        if ag is None or not clocks:
            return 10
        name = ag.clock or clocks[0].name
        c = next((c for c in clocks if c.name == name), clocks[0])
        return self.clock_period_ts(c)

    @property
    def observed_clocks(self) -> list[ClockConfig]:
        return [c for c in self.effective_clocks if c.observed]

    @property
    def effective_clocks(self) -> list[ClockConfig]:
        """Every clock domain: the `clocks` list, or `[self.clock]` for a single-clock
        bench (whose sole clock is named `clk` unless `clock.name` says otherwise)."""
        return self.clocks if self.clocks else [self.clock]

    @property
    def multi_domain(self) -> bool:
        """A `clock:` or `reset:` LIST: tb_top has a net per domain, and connects each
        to a port of the DUT."""
        return bool(self.clocks) or bool(self.resets)

    @property
    def dut_clock_ports(self) -> list[tuple[str, ClockConfig]]:
        """The DUT's clock ports, each with the clock that is connected to it — the
        one answer for tb_top, the DUT stub and the rules about port names.

        A clock of a LIST is a port of its own name. A single clock's port is
        `dut.clock`; next to a LIST of resets, where the port used to follow the
        clock's name whatever `dut.clock` said, it does so only while `dut.clock` is the
        default, `clk`. (Not "while it is unwritten": a dump of this model writes every
        key, and must load as the same bench.) A combinational DUT has none — unless it
        DRIVES one of the clocks: then it is a clock path (a mux, a gate), and has the
        clocks it is made from too."""
        if self.dut.combinational and not self.observed_clocks:
            return []
        if self.clocks:
            return [(c.name, c) for c in self.clocks]
        follows = bool(self.resets) and self.dut.clock == "clk"
        return [(self.clock.name if follows else self.dut.clock, self.clock)]

    @property
    def timescale_unit(self) -> str:
        """M1 mixed-unit — the single `-timescale` unit: the FINEST (smallest) unit
        across all clocks. With one unit it is that unit (byte-identical; no lookup)."""
        units = {c.unit for c in self.effective_clocks}
        if len(units) == 1:
            return next(iter(units))
        return min(units, key=lambda u: _UNIT_MAG[u])

    def clock_period_ts(self, clock: ClockConfig) -> int:
        """`clock`'s period expressed in the `timescale_unit` (so `#delay` cadence /
        drive skew are correct under one -timescale). When the clock's unit IS the
        timescale unit (every single-unit bench) this returns the period unchanged."""
        ts = self.timescale_unit
        if clock.unit == ts:
            return clock.period
        return clock.period * (_UNIT_MAG[clock.unit] // _UNIT_MAG[ts])

    @property
    def generated_clocks(self) -> list[tuple[str, ClockConfig, int]]:
        """Every clock the generated top makes with a `clkgen`: (whose it is, for a
        message; the clock; its period in the unit of the bench's -timescale).

        A VIP generates no top, and a clock the DUT drives has no `clkgen`. A
        subsystem top makes its clocked blocks' clocks, and the shared one only for
        the boundary agents and the combinational blocks that sit on it — whose own
        `clock:` is not used there."""
        if self.is_vip:
            return []
        if not self.subenvs:
            return [
                ("", c, self.clock_period_ts(c))
                for c in self.effective_clocks
                if not c.observed
            ]
        out = [
            (
                f"block '{'.'.join(lv.path)}': ",
                lv.sv.cfg.effective_clocks[0],
                lv.clock_period_ts,
            )
            for lv in self.leaf_views
            if lv.clocked
        ]
        if self.has_shared_clock:
            out.append(("", self.clock, self.clock_period_ts(self.clock)))
        return out

    @property
    def odd_clock_period(self) -> bool:
        """Does any generated clock have an odd period? Its two halves then differ by
        one time unit, and `clkgen` writes them apart. Even periods alone keep the
        one-line generator."""
        return any(p % 2 for _, _, p in self.generated_clocks)

    @property
    def subsystem_timescale_unit(self) -> str:
        """M1 clocked-subenv — the `-timescale` unit for a SUBSYSTEM tb_top: the single
        (validated) time unit shared by its clocked leaves, so a non-`ns` clocked
        subsystem needn't have the combinational top redundantly declare a clock. No
        clocked leaves → the top's own `timescale_unit` (byte-identical)."""
        units = {
            lv.sv.cfg.effective_clocks[0].unit for lv in self.leaf_views if lv.clocked
        }
        return next(iter(units)) if len(units) == 1 else self.timescale_unit

    @property
    def effective_resets(self) -> list[ResetConfig]:
        """Every externally-generated reset domain: the `resets` list, or a single
        reset synthesized from `dut` when a single external reset is configured. Empty
        when the reset is agent-driven / the DUT is combinational (no top generator)."""
        if self.resets:
            return self.resets
        # (validate_dut already rejects external_reset without a reset name, so the
        # `and self.dut.reset` guard here is belt-and-suspenders.)
        if self.dut.external_reset and self.dut.reset:
            return [
                ResetConfig(
                    name=self.dut.reset,
                    active_low=self.dut.reset_active_low,
                    clock=self.effective_clocks[0].name,
                )
            ]
        return []

    @property
    def _reset_has_no_driver(self) -> bool:
        """`dut.reset` names a port that neither the top nor an agent drives — the
        shape `_infer_reset_driver` resolves and `undriven_reset` refuses."""
        d = self.dut
        if not d.reset or d.external_reset or d.combinational or self.resets:
            return False
        return not any(p.name == d.reset for a in self.agents for _, p in a.all_ports)

    def _check_dut_clock(self, listed: set[str]) -> None:
        """`dut.clock` names a port that tb_top connects: a legal name and, under a
        `clock:` list, one of the listed ones — each of those is a port of its own name,
        and another name was a port nobody connected. (The default is let through: a
        dump of the model writes it. A VIP and a selftest connect no DUT.)"""
        port = self.dut.clock
        if self.dut.combinational or self.is_vip or self.is_selftest:
            return
        if not self.clocks:
            _check_sv_identifier(port, "dut.clock (the DUT's clock port)")
        elif port and port != "clk" and port not in listed:
            driven = sorted(c.name for c in self.clocks if not c.observed)
            one = len(self.clocks) == 1
            raise ValueError(
                f"dut.clock '{port}' is not one of the declared `clock:` domains "
                f"{sorted(listed)} — under a list every clock is connected to the DUT "
                f"port of its own name, and '{port}' would be left unconnected. "
                + (
                    f"For one clock on the port '{port}', write a mapping instead of a "
                    f"list: `clock: {{name: {self.clocks[0].name}}}`."
                    if one
                    else f"Remove dut.clock, write one of {driven}, or give a listed "
                    f"clock the port's name."
                )
            )

    @property
    def undriven_reset(self) -> str | None:
        """Why the DUT's reset port is driven by NOBODY — or None when it is fine.

        What is left of the shape after `_infer_reset_driver`: the config SAID the
        top does not drive the reset (`external: false`, written), or an agent
        drives it through `reset_port` under another name — and no agent declares
        the port `dut.reset` names. tb_top would connect the DUT to
        `<first agent>_if_inst.<reset>`, a signal that interface does not have.

        Only a bench with a DUT of its own can dangle: a `vip` has no top, a
        `selftest` no DUT, and a subsystem top instantiates its leaves' DUTs (each
        checked through its own config).
        """
        if not self._reset_has_no_driver:
            return None
        if self.kind != "bench" or not self.agents or self.subenvs:
            return None
        d = self.dut
        via_port = next((a for a in self.agents if a.reset_port), None)
        if via_port is not None:
            return (
                f"dut.reset '{d.reset}' is driven by nobody: agent "
                f"'{via_port.name}' drives the reset through reset_port "
                f"'{via_port.reset_port}', but dut.reset names a different port that "
                f"no agent declares — tb_top would connect it to a signal that does "
                f"not exist. Set `dut.reset: {via_port.reset_port}` (or `dut.reset: "
                f"''` if '{via_port.reset_port}' is the only reset)."
            )
        return (
            f"dut.reset '{d.reset}' is driven by nobody: `reset: {{external: "
            f"false}}` says an agent drives it, but no agent declares it as a port "
            f"— tb_top would connect the DUT to a signal that does not exist (it "
            f"does not elaborate). Choose who drives it: drop `external: false` "
            f"(the testbench top generates the reset), add '{d.reset}' to an "
            f"agent's ports.inputs (that agent's sequences drive it), or `dut.reset: "
            f"''` if the DUT has no reset port."
        )

    @property
    def has_probes(self) -> bool:
        return bool(self.probes)

    @property
    def probe_clock(self) -> str:
        """The clock net the probe interface samples on. MVP = one probe clocking
        domain: every probe's `clock` (if set) must agree; unset ⇒ the sole/first clock
        (validated in validate_probes)."""
        named = {p.clock for p in self.probes if p.clock}
        if named:
            return next(iter(named))
        return self.effective_clocks[0].name

    @property
    def probe_reset(self) -> ResetConfig | None:
        """The reset bound to the probe clock (for `disable iff` in probe SVA), or None
        (combinational / agent-driven reset)."""
        return next(
            (r for r in self.effective_resets if r.clock == self.probe_clock),
            self.effective_resets[0] if self.effective_resets else None,
        )

    # ---- #145 — the clock and reset of a subsystem top's BOUNDARY agents --------

    BOUNDARY_RESET: ClassVar[str] = "rst_n"

    def _boundary_leaf(self, agent: AgentConfig) -> LeafView | None:
        """The clocked leaf a boundary agent names with `block`, once the blocks are
        loaded; None otherwise (no `block`, or before `from_yaml` loads them)."""
        if not (self.subenvs and agent.block):
            return None
        lv = next((v for v in self.leaf_views if v.path == [agent.block]), None)
        return lv if lv is not None and lv.clocked else None

    @property
    def boundary_reset(self) -> ResetConfig | None:
        """#145 — the reset a subsystem top generates for its boundary agents that
        name no `block`: held until every clocked block is out of its own reset,
        then released on the next edge of `clk`. Only where there is something to
        wait for — a clocked block with a reset — or a VIP agent whose interface
        takes a reset; None otherwise (byte-identical)."""
        # an agent that takes it: a local one (generated with this reset), or a
        # VIP agent whose interface has a reset port — a reset-less VIP's
        # interface is instantiated on `clk` alone, and would leave it unused
        takers = [
            a for a in self.free_boundary_agents if not a.is_reference or a.ref_reset
        ]
        if not takers:
            return None
        if not (
            self.boundary_reset_waits
            or any(a.is_reference and a.ref_reset for a in takers)
        ):
            return None
        return ResetConfig(name=self.BOUNDARY_RESET, active_low=True)

    @property
    def has_shared_clock(self) -> bool:
        """Does a subsystem top generate its own clock? For the boundary agents on
        it and for the combinational blocks; with neither, `clock:` is not used."""
        return bool(self.free_boundary_agents) or any(
            not lv.clocked for lv in self.leaf_views
        )

    @property
    def free_boundary_agents(self) -> list[AgentConfig]:
        """#145 — a subsystem top's boundary agents that name no `block`: they run
        on the shared clock (and on the boundary reset). Empty on any other bench."""
        return [a for a in self.agents if not a.block] if self.subenvs else []

    def agent_clock_period_ts(self, agent: AgentConfig) -> int:
        """`agent`'s clock period in the unit of the bench's -timescale. A
        subsystem top's is its clocked blocks' unit (`subsystem_timescale_unit`),
        which a block agent's clock — its block's — is in already (#145)."""
        clock = self.agent_clock(agent)
        if not self.subenvs:
            return self.clock_period_ts(clock)
        ts = self.subsystem_timescale_unit
        if clock.unit == ts:
            return clock.period
        return clock.period * (_UNIT_MAG[clock.unit] // _UNIT_MAG[ts])

    @property
    def boundary_reset_waits(self) -> list[tuple[str, int]]:
        """#145 — (net, inactive level) of every clocked block's reset, which the
        boundary reset waits for."""
        return [
            (lv.reset_net, 1 if r.active_low else 0)
            for lv in self.leaf_views
            if lv.clocked and (r := lv.reset) is not None
        ]

    def boundary_nets(self, agent: AgentConfig) -> tuple[str, str, ResetConfig | None]:
        """#145 — (clock net, reset net, reset) a boundary agent's interface is
        instantiated on: its block's, or the top's clock + boundary reset."""
        lv = self._boundary_leaf(agent)
        if lv is not None:
            return lv.clock_net, lv.reset_net, lv.reset
        br = self.boundary_reset
        return self.clock.name, (br.name if br else ""), br

    def agent_clock(self, agent: AgentConfig) -> ClockConfig:
        """The clock domain an agent runs on — its named `clock`, or the sole/first."""
        lv = self._boundary_leaf(agent)
        if lv is not None:
            return lv.sv.cfg.effective_clocks[0]
        if agent.clock:
            return next(
                (c for c in self.effective_clocks if c.name == agent.clock),
                self.effective_clocks[0],
            )
        return self.effective_clocks[0]

    def agent_reset(self, agent: AgentConfig) -> ResetConfig | None:
        """The external reset an agent gates on — its named `reset`, else the reset
        bound to its clock domain, else the first; None when no external reset.
        A subsystem top's boundary agent: its block's reset, or the top's boundary
        reset (#145)."""
        if self.subenvs:
            return self.boundary_nets(agent)[2]
        resets = self.effective_resets
        if not resets:
            return None
        if agent.reset:
            return next((r for r in resets if r.name == agent.reset), resets[0])
        ac = self.agent_clock(agent).name
        return next((r for r in resets if r.clock == ac), resets[0])

    def agent_driven_reset(self, agent: AgentConfig) -> DrivenReset | None:
        """M1 — this agent's AGENT-DRIVEN reset (name + polarity) that its own sequences
        drive, or None. Only for the agent-driven path (no top reset generator): None
        when the reset is EXTERNAL (`dut.external_reset`) or the DUT has no reset.
        `reset_port` names the agent's own reset input port; when unset it falls back to
        the port named `dut.reset` if the agent has one (byte-identical). Polarity is
        `reset_port_active_low`, else the global `dut.reset_active_low`."""
        if self.dut.external_reset or not self.dut.reset:
            return None
        name = agent.reset_port or self.dut.reset
        if not any(p.name == name for p in agent.input_ports):
            return None
        active_low = (
            agent.reset_port_active_low
            if agent.reset_port_active_low is not None
            else self.dut.reset_active_low
        )
        return DrivenReset(name=name, active_low=active_low)

    @property
    def subenv_views(self) -> list[SubenvView]:
        """H1 — the composed child block envs (in `subenvs` order), once their
        configs are loaded; empty for an ordinary bench."""
        return [
            SubenvView(
                s.name,
                self.subenv_configs[s.name],
                self.subenv_namespaces.get(s.name, ""),
            )
            for s in self.subenvs
            if s.name in self.subenv_configs
        ]

    # ---- declared configuration fields (`knobs:`) --

    @property
    def knob_views(self) -> list[KnobView]:
        """Every declared field of this bench, with its address. One rule:
        `<container>.<knob>`, the container being the environment (`env`), an agent
        (`jb`), a composed block's environment (`left`), an agent of it (`left.jb`,
        `left.src.sa`) or the running test (`test`). The names are those of each file,
        as in `connections`, also where a block is used twice and its classes are
        renamed. A block's `test` fields are not here: its tests do not run in this
        bench, and no class of it has them."""
        out: list[KnobView] = []

        def walk(cfg: ProjectConfig, block: str, at: str) -> None:
            def add(
                who: str,
                kind: Literal["env", "agent", "test"],
                knobs: list[KnobConfig],
                places: list[tuple[str, str]],
                from_vip: bool = False,
            ) -> None:
                whose = cfg if block else None
                out.extend(
                    KnobView(who, kind, k, places, whose, from_vip) for k in knobs
                )

            own = (at.rstrip("."), f"{cfg.dut.name}_env_cfg")
            add(block.rstrip(".") or "env", "env", cfg.knobs.env, [own])
            for a in cfg.agents:
                field, cls = f"{at}{a.name}_cfg", f"{a.name}_cfg"
                places = [(field + "_h" * bool(cfg.subenvs), cls + a.param_args_values)]
                if a.replicas > 1 or a.instances:
                    places = [
                        (f"{at}{v.cfg_field}", cls + v.pav)
                        for v in cfg.instance_views
                        if v.agent is a
                    ]
                who = f"{block}{a.original_name or a.name}"
                add(who, "agent", a.knobs, places, a.is_reference)
            for sv in cfg.subenv_views:
                walk(sv.cfg, f"{block}{sv.name}.", f"{at}{sv.cfg_field}.")
            if not block:
                own = ("test_cfg", f"{cfg.dut.name}_test_cfg")
                add("test", "test", cfg.knobs.test, [own])

        walk(self, "", "")
        made: dict[str, str] = {}
        for view in out:
            cls = view.maker[0]
            view.maker = (cls, made.setdefault(cls, f"unset_{len(made)}"))
        return out

    def knob_settings(self, test: TestConfig) -> list[str]:
        """The assignments of `test`'s `knobs:`, a line each, not indented."""
        views = {v.address: v for v in self.knob_views}
        lines: list[str] = []
        for address, value in test.knobs.items():
            view = views[address]
            for path, text in zip(view.paths, view.sv_values(view.knob.read(value))):
                one = f"env_cfg.{path} = {text};"
                two = [f"env_cfg.{path} =", f"    {text};"]
                lines += [one] if len(one) <= 96 else two
                if view.from_vip and not view.knob.enum:
                    call = (
                        f'{self.dut.name}_plusargs::holds("{address}", env_cfg.{path},'
                    )
                    one = f"{call} {text});"
                    two = [call, f"    {text});"]
                    lines += [one] if len(one) <= 96 else two
        return lines

    @model_validator(mode="after")
    def _check_bench_knobs(self) -> ProjectConfig:
        """`_check_knobs` of a file that composes no block: nothing is left to load."""
        if not self.subenvs:
            self._check_knobs()
        return self

    def _check_knobs(self) -> None:
        """What the declared fields and their values need to know of the whole bench:
        the names their classes have already, the two words that start an address, and
        the address and the value of each `tests[].knobs` and `regress.runs` entry.
        Asked of each file by itself, before its parent gives it a prefix."""
        if self.is_vip and (self.knobs.env or self.knobs.test):
            raise ValueError(
                "top-level `knobs:`: a VIP has no environment and no tests: declare "
                "the field on its agent."
            )
        self._check_bench_knob_names("")
        views = {v.address: v.knob for v in self.knob_views}
        if views:
            starts = {
                "env": "the environment's own fields (env.<knob>)",
                "test": "the tests' own fields (test.<knob>)",
            }
            named = [("agent", a.name) for a in self.agents]
            named += [("block", s.name) for s in self.subenvs]
            for what, name in named:
                if name in starts:
                    raise ValueError(
                        f"{what} '{name}': '{name}' starts the addresses of "
                        f"{starts[name]}. Rename the {what}."
                    )
        for t in self.tests:
            for address, value in t.knobs.items():
                who = f"test '{t.name}'"
                knob = self._knob_at(address, views, who, "")
                try:
                    knob.read(value)
                except ValueError as e:
                    got = f"{address} = {value}"
                    if value is None:
                        got = f"{address} has no value: it"
                    raise ValueError(f"{who}: {got} {e}.") from None
        for run in self.regress.runs if self.regress else []:
            for key, value in run.plusargs.items():
                who = f"regress.runs '{run.name}'"
                if key == "knob" and views:  # `+knob=3`: the reader stops the run
                    raise ValueError(
                        f"{who}: 'knob' has no address: write 'knob.<address>'. The "
                        f"fields are: {', '.join(f'knob.{v}' for v in sorted(views))}."
                    )
                if not key.startswith("knob."):
                    continue
                knob = self._knob_at(key.removeprefix("knob."), views, who, "knob.")
                try:
                    if value is None:
                        raise ValueError(f"has no value: it must be {knob.wanted}")
                    text = knob.plusarg(value)
                    if text != str(value):  # `yes`: the run is given the number
                        run.plusargs[key] = text
                except ValueError as e:
                    got = key if value is None else f"{key} = {value}"
                    raise ValueError(f"{who}: {got} {e}.") from None

    def _check_bench_knob_names(self, whose: str) -> None:
        """The fields of the environment and of the tests against the names their class
        has. (An agent asks its own: `AgentConfig.check_knob_names`.)"""
        dut, rm = self.dut.name, self.register_model
        has = {c for _, c in self._env_cfg_handles()} | {f"{dut}_env_cfg"}
        has |= {n for n, _ in self._env_cfg_handles()}
        if rm is not None:
            has |= {"reg_model", rm.block}
        who = f"{whose}`knobs:`, "
        _check_knob_names(self.knobs.env, f"{who}env", f"{dut}_env_cfg", has)
        cls = f"{dut}_test_cfg"
        _check_knob_names(self.knobs.test, f"{who}test", cls, {cls})

    def _check_knob_values_and_ports(self) -> None:
        """A value of a field's `enum:` that is also a value of a PORT's `enum:`, with
        another number. The field's names are in its class (`jb_cfg::slow`), the port's
        in a package that the code around it is in or imports: `cfg.mode == slow`
        compiled, compared with the port's `slow`, and was false for a `mode` that the
        log calls slow. With one number for both it says what it reads like.

        Asked of the fields of this file, against the ports of every agent its tests
        see. Two VIPs are not this file's to rename: a note."""
        ports: dict[str, list[tuple[AgentConfig, str, int]]] = {}
        for a in _all_descendant_agents(self):
            for kind, p in a.all_ports:
                if kind == "inout":
                    continue
                enums = [p.enum or {}]
                enums += [td.get("labels") or {} for td in p.struct_typedefs]
                for label, number in (i for e in enums for i in e.items()):
                    where = f"port '{p.name}' of agent '{a.original_name or a.name}'"
                    ports.setdefault(label, []).append((a, where, number))
        dut = self.dut.name
        mine: list[tuple[str, str, bool, KnobConfig]] = [
            (f"agent '{a.name}', knob", f"{a.name}_cfg", a.is_reference, k)
            for a in self.agents
            for k in a.knobs
        ]
        mine += [("`knobs:`, env,", f"{dut}_env_cfg", False, k) for k in self.knobs.env]
        mine += [
            ("`knobs:`, test,", f"{dut}_test_cfg", False, k) for k in self.knobs.test
        ]
        for who, cls, from_vip, k in mine:
            for label, number in (k.enum or {}).items():
                for a, where, other in ports.get(label, []):
                    if number == other:
                        continue
                    said = (
                        f"{who} '{k.name}': its value '{label}' is {number}, and "
                        f"'{label}' of {where} is {other}. Code that says "
                        f"`{k.name} == {label}` without `{cls}::` compares with the "
                        f"port's, without a word from the simulator."
                    )
                    if not (from_vip and a.is_reference):
                        raise ValueError(
                            f"{said} Give the two the same number, or one of them "
                            f"another name."
                        )
                    self.load_notes.append(
                        f"{said} Both come from VIPs: write `{cls}::{label}`."
                    )

    def _env_cfg_handles(self) -> list[tuple[str, str]]:
        """(handle, class) for each configuration object `<dut>_env_cfg` holds, by the
        template that writes it."""
        if self.subenvs:
            pairs = [(sv.cfg_field, sv.env_cfg_class) for sv in self.subenv_views]
            pairs += [(f"{a.name}_cfg_h", f"{a.name}_cfg") for a in self.agents]
        elif self.instance_views:
            pairs = [(v.cfg_field, f"{v.agent.name}_cfg") for v in self.instance_views]
        else:
            pairs = [(f"{a.name}_cfg", f"{a.name}_cfg") for a in self.agents]
        if self.knobs.test:
            pairs.append(("test_cfg", f"{self.dut.name}_test_cfg"))
        return pairs

    def _knob_at(
        self, address: str, views: dict[str, KnobConfig], who: str, before: str
    ) -> KnobConfig:
        """The field at `address`, or a refusal that says what to write. `before` is
        what stands before an address there: `knob.` in the key of a run."""
        if address in views:
            return views[address]
        bare = address
        while bare.startswith("knob."):
            bare = bare.removeprefix("knob.")
        if bare in views:
            what = f"write 'knob.{bare}': 'knob.' goes there once."
            if not before:
                what = f"write the address without 'knob.': {bare}."
            raise ValueError(f"{who}: {what}")
        *path, name = address.split(".")
        blocks: list[str] = []

        def walk(cfg: ProjectConfig, above: str) -> None:
            for sv in cfg.subenv_views:
                blocks.append(f"{above}{sv.name}")
                walk(sv.cfg, f"{above}{sv.name}.")

        walk(self, "")
        if path and ".".join(path[:-1]) in blocks:
            block = ".".join(path[:-1])
            if path[-1] == "env":
                raise ValueError(
                    f"{who}: '{before}{address}': write '{before}{block}.{name}': a "
                    f"block's own name stands for its environment."
                )
            if path[-1] == "test":
                raise ValueError(
                    f"{who}: '{before}{address}': the tests of block '{block}' do not "
                    f"run in this bench, so their fields are not here."
                )
        known = "This bench declares none (`knobs:`)."
        if views:
            known = f"The fields are: {', '.join(before + v for v in sorted(views))}."
        raise ValueError(
            f"{who}: '{before}{address}' is no configuration field. {known}"
        )

    # ---- H1 nested — recursive tree walks (flat single-level → byte-identical) --

    @property
    def leaf_views(self) -> list[LeafView]:
        """Every LEAF block (subenv with no subenvs), depth-first, each carrying its
        path of subenv names. For tb_top. At depth 1 the path is (name,), so
        pathname == subenv name (byte-identical to the flat wiring)."""
        out: list[LeafView] = []

        def walk(cfg: ProjectConfig, path: list[str]) -> None:
            for sv in cfg.subenv_views:
                if sv.is_subsystem:
                    walk(sv.cfg, path + [sv.name])
                else:
                    out.append(LeafView(sv, path + [sv.name]))

        walk(self, [])
        return out

    @property
    def config_build_ops(self) -> list[dict]:
        """Pre-order config-tree build ops for the top base_test: create each level's
        env_cfg into its parent field, populate leaf agent cfgs (+ vif by full-path
        key), and set each level's cfg into the config DB at its absolute path. At
        depth 1 this degenerates to the flat per-child loop (byte-identical)."""
        ops: list[dict] = []

        def walk(cfg: ProjectConfig, field: str, dbpath: str, path: list[str]) -> None:
            for sv in cfg.subenv_views:
                f = f"{field}.{sv.cfg_field}"
                p = f"{dbpath}.{sv.name}"
                npath = path + [sv.name]
                agents: list[tuple[AgentConfig, str]] = []
                if not sv.is_subsystem:
                    for a in sv.agents:
                        vkey = "_".join(npath) + f"_{a.interface}_vif"
                        agents.append((a, vkey))
                ops.append(
                    {
                        "name": sv.name,
                        "block": sv.block,
                        "field": f,
                        "create_name": sv.cfg_field,
                        "cfg_class": sv.env_cfg_class,
                        "agents": agents,
                        "db_path": p,
                    }
                )
                if sv.is_subsystem:
                    walk(sv.cfg, f, p, npath)

        walk(self, "env_cfg", "e", [])
        return ops

    @property
    def composition_levels(self) -> list[ProjectConfig]:
        """Every subsystem config (nested clusters + this top), DEEPEST-FIRST — the
        order the top test_pkg must include the composition classes. Flat → [self]."""
        out: list[ProjectConfig] = []

        def walk(cfg: ProjectConfig) -> None:
            for sv in cfg.subenv_views:
                if sv.is_subsystem:
                    walk(sv.cfg)
            out.append(cfg)  # post-order: deeper levels before this one

        walk(self)
        return out

    @property
    def leaf_env_pkgs(self) -> list[str]:
        """All leaf blocks' env packages (flattened). Flat → direct children."""
        return [lv.sv.env_pkg for lv in self.leaf_views]

    @property
    def leaf_agent_pkgs(self) -> list[str]:
        """All leaf blocks' agent VIP packages (flattened)."""
        return [f"{a.name}_pkg" for lv in self.leaf_views for a in lv.agents]

    def _boundary_endpoint(self, ref: str) -> tuple[AgentConfig, str] | None:
        """H2 — `<agent>.<port>` where `<agent>` names one of THIS level's own
        (boundary) agents: the endpoint is the agent's interface at the top, not a
        composed block. Returns (agent, port) or None if the first segment is not a
        boundary agent (block resolution then applies)."""
        parts = ref.split(".")
        if len(parts) == 2:
            ag = next((a for a in self.agents if a.name == parts[0]), None)
            if ag is not None:
                return ag, parts[1]
        return None

    def _resolve_endpoint(
        self, ref: str, what: str
    ) -> tuple[list[str], str, ProjectConfig]:
        """Resolve a dotted connection/scoreboard endpoint RELATIVE TO THIS LEVEL to
        `(block_path, item, leaf_cfg)`: the path of subenv names descended to reach a
        LEAF block, the trailing port/agent name, and that leaf's config. At depth 1
        (`<block>.<item>`) the block_path is `[block]` — byte-identical to the flat
        cross-block case. The path descends by subenv INSTANCE name (preserved under
        reuse), so it addresses a leaf inside a reused (namespaced) subtree too; the
        trailing agent token is the ORIGINAL name (the resolver maps it to the prefixed
        handle — see `_leaf_agent`). Fail-closed on an unknown segment, descending into
        a leaf, or a non-leaf final segment."""
        parts = ref.split(".")
        if len(parts) < 2:
            raise ValueError(
                f"{what} '{ref}' must name a block and a port/agent — "
                f"'<block>.<name>', or '<subsystem>...<block>.<name>' to reach a leaf "
                f"block inside a nested subsystem."
            )
        *blk_path, item = parts
        cfg: ProjectConfig = self
        for i, seg in enumerate(blk_path):
            views = {sv.name: sv for sv in cfg.subenv_views}
            sv = views.get(seg)
            if sv is None:
                loc = f"'{'.'.join(blk_path[:i])}'" if i else "the composed blocks"
                raise ValueError(
                    f"{what} '{ref}' references unknown block '{seg}' in {loc}."
                )
            if i < len(blk_path) - 1:
                if not sv.is_subsystem:
                    rest = ".".join(blk_path[i + 1 :])
                    raise ValueError(
                        f"{what} '{ref}': '{seg}' is a leaf block, not a subsystem — "
                        f"cannot descend into it to reach '{rest}'."
                    )
                cfg = sv.cfg
            else:
                if sv.is_subsystem:
                    raise ValueError(
                        f"{what} '{ref}': block '{seg}' is a subsystem, not a leaf — "
                        f"descend to an inner leaf block, e.g. "
                        f"'{seg}.<inner-block>.{item}'."
                    )
                return blk_path, item, sv.cfg
        raise AssertionError("unreachable")  # pragma: no cover

    def _iface_signal(self, ref: str, prefix: tuple[str, ...] = ()) -> str:
        """Resolve a `<block>...<port>` reference to the flattened tb_top interface
        signal `<path>_<iface>_inst.<port>`, where `<path>` is `prefix` (the declaring
        level's path from the top) joined with the endpoint's own block path. At the
        top with a flat `<block>.<port>` this is `<block>_<iface>_inst.<port>`
        (byte-identical). `prefix` is empty for a top-declared wire."""
        be = self._boundary_endpoint(ref)
        if be is not None:
            # A boundary agent's interface is instantiated un-prefixed at the top
            # (the flat naming), so its signal is `<iface>_inst.<port>`.
            ag, port = be
            return f"{ag.interface}_inst.{port}"
        blk_path, port, cfg = self._resolve_endpoint(ref, "connection")
        full = list(prefix) + blk_path
        for a in cfg.agents:
            if any(p.name == port for _, p in a.all_ports):
                return f"{'_'.join(full)}_{a.interface}_inst.{port}"
        return ref  # unreachable — validated in validate_subenv_composition

    @property
    def resolved_connections(self) -> list[dict[str, str]]:
        """H1 — this level's own cross-block wires as interface signals (dst driven by
        src), resolved relative to this level. For the flattened tb_top assigns use
        `all_resolved_connections`."""
        return [
            {"dst": self._iface_signal(c.dst), "src": self._iface_signal(c.src)}
            for c in self.connections
        ]

    @property
    def all_resolved_connections(self) -> list[dict[str, str]]:
        """H1 nested — EVERY cross-block wire in the whole tree (this level + every
        nested cluster), each resolved to its flattened tb_top signal name (prefixed
        by the declaring level's path from the top). This is what tb_top emits as
        `assign dst = src;`. Flat single-level → identical to resolved_connections."""
        out: list[dict[str, str]] = []

        def walk(cfg: ProjectConfig, prefix: tuple[str, ...]) -> None:
            for c in cfg.connections:
                out.append(
                    {
                        "dst": cfg._iface_signal(c.dst, prefix),
                        "src": cfg._iface_signal(c.src, prefix),
                    }
                )
            for sv in cfg.subenv_views:
                if sv.is_subsystem:
                    walk(sv.cfg, prefix + (sv.name,))

        walk(self, ())
        return out

    def cross_block_sb_endpoints(
        self, sb: SubenvScoreboard
    ) -> tuple[str, AgentConfig, str, AgentConfig]:
        """(source-handle-chain, source-agent, monitor-handle-chain, monitor-agent)
        for a cross-block scoreboard declared at THIS level. The handle chain is the
        dotted path of child-env handles from this level's env down to the leaf
        (e.g. 'stg1.add'); the scoreboard's connect_phase reaches the leaf agent's
        analysis port through it. Flat same-level → a single handle (byte-identical)."""

        def one(ref: str) -> tuple[str, AgentConfig]:
            # H2 — a BARE name (no dot) is a boundary agent of THIS level: its
            # analysis port lives on the level's own env (empty handle chain).
            if "." not in ref:
                ag = next((a for a in self.agents if a.name == ref), None)
                if ag is None:  # pragma: no cover — validated before generation
                    raise AssertionError("unvalidated boundary scoreboard endpoint")
                return "", ag
            path, aname, cfg = self._resolve_endpoint(ref, "cross-block scoreboard")
            agent = _leaf_agent(cfg, aname)
            if agent is None:  # pragma: no cover — validated before generation
                raise AssertionError("unvalidated cross-block scoreboard endpoint")
            return ".".join(path), agent

        shandle, sagent = one(sb.source)
        mhandle, magent = one(sb.monitor)
        return shandle, sagent, mhandle, magent

    def _class_handles(
        self, outermost: bool
    ) -> list[tuple[str, list[tuple[str, str]], list[tuple[str, str]]]]:
        """The names this level's generated classes declare for the blocks, the boundary
        agents and the cross-block scoreboards: per class, (where, what it DECLARES,
        the CLASSES it uses) — each a (name, whose it is). It follows the
        `subenv_top_*` templates; a handle added there is added here."""
        top = self.dut.name
        views, agents = self.subenv_views, self.agents

        def block(sv: SubenvView) -> str:
            return f"block '{sv.name}'"

        def bound(a: AgentConfig) -> str:
            return f"boundary agent '{a.name}'"

        env = [(sv.inst, block(sv)) for sv in views]
        env += [(f"{a.name}_agnt", bound(a)) for a in agents]
        # (`phase`: the argument of the phase methods that build and connect them)
        env += [(n, _ENV_ITSELF) for n in ("vsqr", "env_cfg", "phase")]
        env_types = [(sv.env_class, block(sv)) for sv in views]
        if outermost and self.knob_views:  # it reads the command line for all
            env_types.append((f"{top}_plusargs", _ENV_ITSELF))
        for cls in "env_cfg", "virtual_sequencer":
            env_types.append((f"{top}_{cls}", _ENV_ITSELF))
        for a in agents:
            env_types += [(f"{a.name}_{s}", bound(a)) for s in ("agent", "cfg")]
        for sb in self.subenv_scoreboards:
            who = f"cross-block scoreboard '{sb.name}'"
            env.append((sb.name, who))
            env_types.append((f"{top}_{sb.name}_scoreboard", who))

        cfg = [(sv.cfg_field, block(sv)) for sv in views]
        cfg += [(f"{a.name}_cfg_h", bound(a)) for a in agents]
        cfg_types = [(f"{a.name}_cfg", bound(a)) for a in agents]

        vsqr: list[tuple[str, str]] = []
        vseq: list[tuple[str, str]] = []
        vseq_types: list[tuple[str, str]] = []
        for sv in views:
            if sv.is_subsystem:
                vsqr.append((f"{sv.name}_vsqr", block(sv)))
                vseq.append((f"{sv.name}_seq", block(sv)))
                vseq_types.append((sv.vseq_type, block(sv)))
                continue
            for a in sv.agents:
                if not a.active:
                    continue
                who = f"agent '{a.original_name or a.name}' of {block(sv)}"
                vsqr.append((f"{sv.name}_{a.name}_sqr", who))
                if not a.is_responder:
                    vseq.append((f"{sv.name}_{a.name}_seq", who))
                    vseq_types.append((a.default_seq_name, who))
        for a in agents:
            if a.active:
                vsqr.append((f"{a.name}_sqr", bound(a)))
                vseq.append((f"{a.name}_seq_h", bound(a)))
                vseq_types.append((a.default_seq_name, bound(a)))

        return [
            (f"{top}_env", env, env_types),
            (f"{top}_env_cfg", cfg, cfg_types),
            (f"{top}_virtual_sequencer", vsqr, []),
            (f"{top}_vseq", vseq, vseq_types),
        ]

    def _top_nets(self) -> list[tuple[str, str]]:
        """What tb_top declares for the boundary agents and the leaf blocks. (The top's
        own clock is asked by `_check_clock_net_name`.)"""
        nets = [
            (f"{a.interface}_inst", f"boundary agent '{a.name}'") for a in self.agents
        ]
        for lv in self.leaf_views:
            who = f"block '{'.'.join(lv.path)}'"
            nets.append((f"{lv.pathname}_dut", who))
            nets += [(f"{lv.pathname}_{a.interface}_inst", who) for a in lv.agents]
            if lv.probes:
                nets.append((lv.probe_inst, f"the probes of {who}"))
            if lv.clocked:
                nets += [(lv.clock_net, who), (f"ck_{lv.clock_net}", who)]
                if lv.reset_net:
                    nets.append((lv.reset_net, who))
        return nets

    def _check_composed_handles(self) -> None:
        """Refuse two names of a composition that become ONE name in what is generated.

        An agent `u0_ag` next to block `u0` with an agent `ag` is a second `u0_ag_sqr`;
        a block `vsqr`, or `<agent>_agnt`, a second handle of that name in the
        environment; a block `<module>_env` hides the class it is made of. `generate`
        exited 0 on each, and Xcelium 25.09 elaborated only one of them: a block
        `<agent>_cfg`, whose handle hides a class that is used as a type alone. (An
        agent named like a block is refused earlier: its endpoints are ambiguous too.)

        Asked for the bench that is generated, over its whole tree: a nested cluster
        gets no tb_top of its own, and a prefix may part two names, or join them."""
        # A block's DUT is the real RTL, so no generated file has its name: an
        # interface of that name is a second definition in one elaboration.
        modules = {lv.dut_module: ".".join(lv.path) for lv in self.leaf_views}
        for a in _all_descendant_agents(self):
            if a.interface in modules:
                raise ValueError(
                    f"interface '{a.interface}' of agent '{a.original_name or a.name}' "
                    f"has the name of the DUT module of block "
                    f"'{modules[a.interface]}', and both are elaborated in one bench. "
                    f"Rename the interface."
                )
        for leaf in self.leaf_views:
            if leaf.probes and leaf.probe_if in modules:
                raise ValueError(
                    f"the probe interface of block '{'.'.join(leaf.path)}' is "
                    f"'{leaf.probe_if}', the name of the DUT module of block "
                    f"'{modules[leaf.probe_if]}', and both are elaborated in one "
                    f"bench. Give the probed block another prefix with `namespace:`."
                )
        levels = self.composition_levels
        scopes = [sc for lv in levels for sc in lv._class_handles(lv is self)]
        _refuse_meeting_names([*scopes, (self.top_name, self._top_nets(), [])])
        # a leaf block's own environment, under the names (and prefix) it has here
        blocks = {id(lv.sv.cfg): lv.sv.cfg for lv in self.leaf_views}.values()
        # the fields of a block, in classes that a prefix has renamed (its own file was
        # asked with its own names)
        for cfg in [*levels, *blocks]:
            whose = "" if cfg is self else f"block '{cfg.dut.name}': "
            cfg._check_bench_knob_names(whose)
            for a in cfg.agents:
                a.check_knob_names(f"{whose}agent '{a.name}'")
        own = [sc for cfg in blocks for sc in cfg._bench_scopes(composed=True)]
        base: list[tuple[str, str]] = [(n, _ENV_ITSELF) for n in ("e", "env_cfg")]
        uses = [(f"{a.name}_cfg", f"agent '{a.name}'") for a in self.agents]
        for cfg in blocks:
            uses += [(f"{a.name}_cfg", f"agent '{a.name}'") for a in cfg.agents]
        own.append((f"{self.dut.name}_base_test", base, uses))
        own += [*self._agent_scopes(), *self._vseq_scopes()]
        own += self._test_scopes("e env_cfg")
        for t in self.tests:
            _check_test_member(t.name, "e env_cfg")
        for lv in self.composition_levels:
            own += lv._scoreboard_scopes()
        _refuse_hidden_classes(own)
        self._check_imported_names()

    def _agent_scopes(self) -> list[_Scope]:
        """The classes of each agent that is generated here, and its interface."""
        out: list[_Scope] = []

        def itself(names: str) -> list[tuple[str, str]]:
            return [(n, _ENV_ITSELF) for n in names.split()]

        for a in self.generated_agents:
            who, fifo = f"agent '{a.name}'", a.has_request_fifo
            its = [(a.sequence_item, f"the sequence item of {who}")]
            made_by = f"the class {a.name}_monitor", f"the class {a.default_seq_name}"
            _check_class_name(a.sequence_item, f"{who}: sequence_item", *made_by)
            _check_item_types(a)
            tasks = "write analysis_export predict sample_dut do_item drive_item"
            if a.sequence_item in tasks.split():
                raise ValueError(
                    f"{who}: sequence_item '{a.sequence_item}': a generated class that "
                    f"uses the item has a member of that name, so there it is not the "
                    f"class. Rename it."
                )
            answers = "req rsp p_sequencer"  # the responder sequence's own variables
            if a.is_pipelined:
                answers += " in_req id_q outstanding ready pick"
                if a.reorder_policy == "round_robin":
                    answers += " m_last_id"
            asked = " request_ap" if fifo else ""
            if fifo and not a.request_ready:
                asked += " m_req_seen"
            # `<item>::type_id::create` under a variable of the class or of its task;
            # `req`, `rsp` and `m_sequencer` are UVM's own members of a sequence
            watch = "vif cfg ap tr t" + asked
            count = " count" if self.per_test_items else ""
            out.append((f"{a.name}_monitor", itself(watch), its))
            out.append((a.default_seq_name, itself(_SEQ_NAMES + count), its))
            if a.has_responder_seq:
                local = itself(answers + " m_sequencer")
                out.append((a.responder_seq_name, local, its))
            for q in a.sequences:
                has = {"type_id": "type", "sequencer_t": "type"}
                if q.kind in ("random", "incrementing"):
                    has["do_item"] = "method"
                _check_sequence_member(q.name, f"{who}: sequence", has)
                if q.kind != "nested":
                    out.append((q.name, itself(_SEQ_NAMES + " count"), its))
                    continue
                own = " ".join(f"step_{i}" for i, _ in enumerate(q.steps))
                steps = [(n, f"sequence '{n}' of {who}") for n in q.steps]
                out.append((q.name, itself(f"{_UVM_SEQ_NAMES} {own}"), steps))
            ports = [(n, f"port '{n}' of {who}") for n in a.coverable_fields]
            fields = ports + [(f.name, f"field '{f.name}' of {who}") for f in a.fields]
            if a.parameters:
                decl = [
                    (p.name, f"parameter '{p.name}' of {who}") for p in a.parameters
                ]
                wires = ports + self._interface_ports(a)
                if self.dut.combinational or a.is_zero_slack:
                    wires += itself("mon_cb")
                out.append((a.interface, decl + wires, []))
                out.append((a.sequence_item, decl + fields, []))
                # each class of the agent has the parameters, beside its own members,
                # and names the others with their values: `a_driver#(W)`. (`name`: the
                # argument of the `create()` that `uvm_object_param_utils` writes.)
                own = "vif cfg ap cg tr t phase seq_item_port is_active sqr drv mon cb1"
                own += " type_id name"
                if a.has_responder_seq:
                    own += f" responder {answers}"
                if fifo:
                    own += f"{asked} request_fifo request_export"
                if a.is_pipelined:
                    own += " m_accepted m_answered m_patience m_ending m_owed"
                    own += " m_open m_taken m_named m_due settle settle_one"
                    own += " settle_counted request_taken"
                    own += " unanswered fix_what_is_owed"
                    own += " request_accepted request_answered"
                if a.is_responder:
                    own += " m_responses" + (" m_t0" if a.is_prefetch else "")
                    own += " m_active_drives" if a.idle else ""
                if a.seq_item_style == "manual":
                    own += " rhs comparer"
                nested = [len(q.steps) for q in a.sequences if q.kind == "nested"]
                own += "".join(f" step_{i}" for i in range(max(nested, default=0)))
                classes = [(f"{a.name}_{s}", who) for s in _AGENT_CLASSES]
                classes += [*its, (a.default_seq_name, who)]
                if a.has_responder_seq:
                    classes.append((a.responder_seq_name, who))
                classes += [(s.name, f"sequence '{s.name}'") for s in a.sequences]
                where = f"classes of {who}"
                mine = [(n, w) for n, w in decl if n not in dict(classes)]
                out.append((where, mine + itself(own), []))
                for n, w in decl:
                    if n in dict(classes):
                        out.append((where, [(n, w)], [(n, who)]))
            # the item: its macro and the template declare these beside its fields
            own = "create type_id get_type get_object_type convert2string do_print"
            own += " input2string output2string randomize srandom rand_mode"
            own += " get_randstate set_randstate"
            own += " constraint_mode pre_randomize post_randomize"
            if not a.parameters:  # `uvm_object_param_utils` writes neither
                own += " type_name get_type_name"
            if a.seq_item_style == "manual":
                own += " do_copy do_compare"
            if a.has_responder_seq and not a.is_prefetch:
                own += " copy"  # called on the item: `rsp.copy(req)`
            own += _UVM_ITEM_CALLS
            out.append((a.sequence_item, fields + itself(own), []))
            # `tr.randomize() with {tr.x == ...}`: a field `tr` is found first there
            with_tr = [q.name for q in a.sequences if q.kind == "incrementing"]
            if self.agent_driven_reset(a) is not None:
                with_tr.append(a.default_seq_name)
            if with_tr and "tr" in dict(fields):
                raise ValueError(
                    f"{dict(fields)['tr']}: the generated sequence '{with_tr[0]}' "
                    f"names its item `tr` in `tr.randomize() with {{tr.<port> == "
                    f"...}}`, and finds this field of the item first there. Rename it."
                )
            labels = {s.name: f"sequence '{s.name}'" for s in a.sequences}
            labels |= dict([*its, (a.default_seq_name, who)])
            for s in _AGENT_CLASSES:
                labels[f"{a.name}_{s}"] = f"a class of {who}"
            if a.has_responder_seq:
                labels[a.responder_seq_name] = f"a class of {who}"
            for n, w in _item_declarations(a):
                if n in labels:
                    where = f"package that holds {who}"
                    out.append((where, [(n, labels[n]), (n, w)], []))
        return out

    def _scoreboard_items(self) -> list[tuple[AgentConfig, AgentConfig, bool]]:
        """Per scoreboard of this level: the agent it predicts from, the one it
        compares, and whether they are two streams."""
        pairs: list[tuple[AgentConfig, AgentConfig, bool]] = []
        if self.subenvs:
            for sb in self.subenv_scoreboards:
                _, source, _, monitor = self.cross_block_sb_endpoints(sb)
                pairs.append((source, monitor, True))
        else:
            boards = self.analysis.scoreboards if self.analysis is not None else []
            by_name = {a.name: a for a in self.agents}
            for board in boards:
                source = by_name[board.source]
                seen = by_name[board.monitor] if board.monitor else source
                pairs.append((source, seen, board.monitor is not None))
            if not boards:  # the files are generated all the same, for the first agent
                pairs.append((self.agents[0], self.agents[0], False))
        return pairs

    def _scoreboard_scopes(self) -> list[_Scope]:
        """What a scoreboard asks of an item: the comparator calls `compare()` on the
        item it compares, and a model that starts from a copy calls `copy()`. A port of
        that name hides the function. Asked of a VIP's agent too: whether its item is
        compared is this bench's to say."""
        out: list[_Scope] = []
        for _, item, two_stream in self._scoreboard_items():
            who = f"agent '{item.name}'"
            called = "compare" if two_stream else "compare copy"
            own = [(n, _ENV_ITSELF) for n in called.split()]
            ports = [(n, f"port '{n}' of {who}") for n in item.coverable_fields]
            ports += [(f.name, f"field '{f.name}' of {who}") for f in item.fields]
            out.append((item.sequence_item, ports + own, []))
            local = [(n, _ENV_ITSELF) for n in ("extr", "results_ap", "t")]
            its = (item.sequence_item, f"the sequence item of {who}")
            out.append((f"{self.dut.name}_predictor", local, [its]))
        return out

    def _probe_scopes(self) -> list[_Scope]:
        """The probe monitor's class: its covergroup is named after the block, so what
        `validate_probes` asked of the declared name is asked of a prefixed one here.
        (A value named like the class itself is legal: nothing below its typedef
        names the class.)"""
        covered = [p for p in self.probes if p.coverage]
        if not covered:
            return []
        own = [(f"{self.dut.name}_probe_cg", "the covergroup of the probes")]
        for p in covered:
            enums = [p.enum] if p.enum else []
            enums += [td["labels"] for td in p.struct_typedefs if td["kind"] == "enum"]
            own += [
                (n, f"enum value '{n}' of probe '{p.name}'") for e in enums for n in e
            ]
            own.append((f"s_{p.name}", f"probe '{p.name}'"))
        return [(f"{self.dut.name}_probe_monitor", own, [])]

    def _environment_uses(self) -> dict[str, str]:
        """The classes of an agent's package that the generated environment package
        names (`layout: packaged`), each with whose it is."""
        uses: dict[str, str] = {}
        for a in self.agents:
            who = f"agent '{a.name}'"
            parts = ["agent", "cfg"]
            if a.active and self.effective_virtual_sequences:
                parts.append("sequencer")
            wired = [self.agents[0].name]
            if self.analysis is not None:
                wired = self.analysis.coverage
            if a.name in wired:
                parts.append("cov")
            uses |= {f"{a.name}_{s}": f"a class of {who}" for s in parts}
        items = [a for pair in self._scoreboard_items() for a in pair[:2]]
        if (bus := self.reg_bus_agent) is not None:
            items.append(bus)
        for a in items:
            uses[a.sequence_item] = f"the sequence item of agent '{a.name}'"
        for v in self.effective_virtual_sequences:
            uses |= self._step_uses(v)
        return uses | self._register_block()

    def _step_uses(self, vseq: VseqConfig) -> dict[str, str]:
        return {
            s.sequence: f"sequence '{s.sequence}' of agent '{s.agent}'"
            for s in vseq.body
        }

    def _register_block(self) -> dict[str, str]:
        rm = self.register_model
        return {rm.block: "`register_model.block`"} if rm is not None else {}

    def _test_package_uses(self) -> dict[str, str]:
        """... and what the test package names of the packages it imports: the
        environment's and the agents'."""
        dut, rm = self.dut.name, self.register_model
        uses = {f"{a.name}_cfg": f"a class of agent '{a.name}'" for a in self.agents}
        for n in f"{dut}_env", f"{dut}_env_cfg":
            uses[n] = f"the class '{n}' of the environment"
        if self.knobs.test:
            uses[f"{dut}_test_cfg"] = "the class of the tests' own fields"
        uses |= self._register_block()
        if rm is not None and rm.frontdoor:
            uses[rm.frontdoor] = "`register_model.frontdoor`"
        if self.passive_only or self.responder_only:
            return uses  # their tests start no sequence
        for t in self.tests:
            if t.vseq is None and t.sequence is not None:
                n, ag = t.sequence.name, t.sequence.agent
                uses[n] = f"sequence '{n}' of agent '{ag}'"
            elif (n := t.vseq or self.auto_vseq_name or "") != "":
                uses[n] = f"virtual sequence '{n}'"
            elif (first := self.stimulus_primary) is not None:
                uses[first.default_seq_name] = (
                    f"the default sequence of agent '{first.name}'"
                )
        return uses

    def _composition_uses(self) -> dict[str, str]:
        """The same for the one package of a composition's own classes and tests."""
        uses: dict[str, str] = {}

        def of(a: AgentConfig, *parts: str) -> None:
            who = f"a class of agent '{a.name}'"
            uses.update({f"{a.name}_{s}": who for s in parts})
            if "sequencer" in parts and not a.is_responder:
                uses[a.default_seq_name] = f"the default sequence of agent '{a.name}'"

        for level in self.composition_levels:
            for sv in level.subenv_views:
                if sv.is_subsystem:
                    continue  # its classes are declared in this package
                for n in sv.env_class, sv.env_cfg_class:
                    uses[n] = f"the class '{n}' of block '{sv.name}'"
                for a in sv.agents:
                    of(a, "cfg", *(["sequencer"] if a.active else []))
            for a in level.agents:
                of(a, "cfg", "agent", *(["sequencer"] if a.active else []))
            if level.subenv_scoreboards:
                for source, monitor, _ in level._scoreboard_items():
                    for a in source, monitor:
                        uses[a.sequence_item] = f"the sequence item of agent '{a.name}'"
            for v in level.virtual_sequences:
                uses |= level._step_uses(v)
        for t in self.tests:
            if t.vseq is None and t.sequence is not None:
                n, ag = t.sequence.name, t.sequence.agent
                uses[n] = f"sequence '{n}' of agent '{ag}'"
        return uses

    def _check_imported_names(self) -> None:
        """A name that two packages have, where the code imports both with `::*`.

        `layout: packaged`, and every composition: an agent's package exports, beside
        its classes, the values and the typedefs of its `enum:` and `struct:` ports. The
        environment's package and the tests' import all of them, so a value named like
        ANOTHER agent's class (or the environment's) makes the class ambiguous there —
        when that package names it. A name nobody writes there is no clash."""
        packages: list[tuple[str, dict[str, str], list[AgentConfig]]] = []
        tests = f"{self.dut.name}_test_pkg"
        if self.subenvs:
            leaves = list({id(v.sv.cfg): v.sv.cfg for v in self.leaf_views}.values())
            top = [a for lv in self.composition_levels for a in lv.agents]
            top += [a for cfg in leaves for a in cfg.agents]
            packages.append((tests, self._composition_uses(), top))
        else:
            leaves = [self]
            packages.append((tests, self._test_package_uses(), self.agents))
        for cfg in leaves:
            env = f"{cfg.dut.name}_env_pkg"
            packages.append((env, cfg._environment_uses(), cfg.agents))
        for where, uses, agents in packages:
            for a in agents:
                for n, who in _item_declarations(a):
                    if n in uses:
                        raise ValueError(
                            f"{who} has the name of {uses[n]}: the generated "
                            f"{where} imports the packages of both, and '{n}' is "
                            f"ambiguous there. Rename one of them."
                        )

    def _test_scopes(self, own: str) -> list[_Scope]:
        """A test starts `seq = <sequence>::type_id::create("seq")`; `own` is what the
        base test it extends has. (`phase`: the argument of the test's `run_phase`.)"""
        views = self.instance_views
        base = [(n, _ENV_ITSELF) for n in f"{own} phase".split()]
        out: list[_Scope] = []
        for t in self.tests:
            local = [(f"{iv.name}_seq", f"instance '{iv.name}'") for iv in views]
            seq: list[tuple[str, str]] = []
            if views:
                a = views[0].agent
                seq = [(a.default_seq_name, f"agent '{a.name}'")]
            else:
                local = [("seq", _ENV_ITSELF)]
                if t.vseq is not None:
                    seq = [(t.vseq, f"virtual sequence '{t.vseq}'")]
                elif t.sequence is not None:
                    seq = [(t.sequence.name, f"sequence '{t.sequence.name}'")]
                for n, who in seq:
                    if n in _UVM_COMPONENT_MEMBERS:
                        raise ValueError(
                            f"{who}: test '{t.name}' starts it, and `{n}` is a member "
                            f"that every test has from UVM's `uvm_component`: there "
                            f"that name is the member and not the class "
                            f"(`{n}::type_id::create(...)` does not compile). Rename "
                            f"the sequence."
                        )
                if self.layout == "packaged":
                    _check_imported_factory(seq, f"test '{t.name}'")
            out.append((t.name, [*base, *local], seq))
        return out

    def _interface_ports(self, agent: AgentConfig) -> list[tuple[str, str]]:
        """What the agent's interface takes from the testbench top."""
        reset = self.agent_reset(agent)
        ports = ["clk", *([reset.name] if reset is not None else [])]
        return [(n, _ENV_ITSELF) for n in ports]

    def _vseq_scopes(self, composed: bool = False) -> list[_Scope]:
        """A virtual sequence has a handle `<agent>_seq<N>` per step, above the
        `<sequence>::type_id::create` of each."""
        out: list[_Scope] = []
        for v in self.effective_virtual_sequences:
            has = {"type_id": "type", "sequencer_t": "type"}
            has["p_sequencer"] = "variable"
            _check_sequence_member(v.name, "virtual sequence", has)
            steps = [
                (f"{s.agent}_seq{i}", _ENV_ITSELF) for i, s in enumerate(v.body, 1)
            ]
            uses = [
                (s.sequence, f"sequence '{s.sequence}' of agent '{s.agent}'")
                for s in v.body
            ]
            if composed or self.layout == "packaged":
                _check_imported_factory(uses, f"virtual sequence '{v.name}'")
            # `p_sequencer` and UVM's members of a sequence are in its class too
            uvm = [(n, _ENV_ITSELF) for n in "p_sequencer m_sequencer req rsp".split()]
            out.append((v.name, [*dict(steps).items(), *uvm], uses))
        return out

    def _bench_scopes(self, composed: bool = False) -> list[_Scope]:
        """`_class_handles` of an ORDINARY bench, or of a composed block, whose
        environment is the same: the environment and its configuration (`env.svh.j2`,
        `env_config.svh.j2`), the monitors and the virtual sequences. A handle added
        there is added here."""
        dut, rm, views = self.dut.name, self.register_model, self.instance_views
        agent = {a.name: f"agent '{a.name}'" for a in self.agents}
        # what the class itself declares: its phases, and `uvm_component_utils`
        own = "env_cfg phase build_phase connect_phase type_id type_name get_type"
        own += " get_type_name get_object_type"
        if self.effective_virtual_sequences:
            own += " vsqr"
        if self.unchecked_stimulus_agents or self.uncovered_agents:
            own += " end_of_elaboration_phase"
        env: list[tuple[str, str]] = []
        types = [(f"{a.name}_cfg", agent[a.name]) for a in self.agents]
        cfg: list[tuple[str, str]] = []
        cfg_types: list[tuple[str, str]] = []
        if views:
            for iv in views:
                who = f"instance '{iv.name}'"
                env += [(iv.handle, who), (iv.sb_handle, who)]
                cfg.append((iv.cfg_field, who))
                if len(views) > 1:
                    cfg_types.append((f"{iv.agent.name}_cfg", agent[iv.agent.name]))
            if self.knobs.test:
                cfg.append(("test_cfg", _ENV_ITSELF))
        else:
            env += [(f"{a.name}_agnt", agent[a.name]) for a in self.agents]
            types += [(f"{a.name}_agent", agent[a.name]) for a in self.agents]
            if self.analysis is None:
                own += " sbd cov"
            else:
                boards = self.analysis.scoreboards
                for sb in boards:
                    who = f"scoreboard '{sb.name}'"
                    env.append((sb.name, who))
                    mid = f"_{sb.name}" if len(boards) > 1 else ""
                    types.append((f"{dut}{mid}_scoreboard", who))
                for n in self.analysis.coverage:
                    env.append((f"{n}_cov_h", f"the coverage collector of agent '{n}'"))
                    types.append((f"{n}_cov", agent[n]))
        if rm is not None:
            own += " bus_adapter" + (" reg_predictor" if rm.use_predictor else "")
            if rm.coverage:
                own += " reg_cov_h"
                types.append((f"{dut}_reg_cov", _ENV_ITSELF))
            types.append((rm.adapter, "`register_model.adapter`"))
        if any(p.coverage for p in self.probes):
            own += " probe_mon"
            types.append((f"{dut}_probe_monitor", _ENV_ITSELF))
        env += [(n, _ENV_ITSELF) for n in own.split()]
        types.append((f"{dut}_env_cfg", _ENV_ITSELF))
        if not composed and self.knob_views:  # a block's environment has no reader
            types.append((f"{dut}_plusargs", _ENV_ITSELF))
        if self.effective_virtual_sequences:
            types.append((f"{dut}_virtual_sequencer", _ENV_ITSELF))
        out: list[_Scope] = [
            (f"{dut}_env", env, types),
            (f"{dut}_env_cfg", cfg, cfg_types),
        ]
        out += self._scoreboard_scopes() + self._probe_scopes()
        # (a composed block has a package per agent, whatever its `layout:`)
        return out + self._agent_scopes() + self._vseq_scopes(composed)

    def _check_bench_handles(self) -> None:
        """`_check_composed_handles` for an ordinary bench: a scoreboard `ag_agnt` is a
        second handle of agent `ag`; an agent `env` has a class `env_cfg`, which the
        environment and the base test have a member of; a library sequence `seq` is
        hidden by the local `seq` of the test that starts it. `generate` exited 0.

        Two things are asked: two declarations of one name in one scope, and
        `<class>::` under a variable of that name. An agent's, a sequence's or a
        test's class that is hidden where it is used as a type ALONE is not refused:
        slang refuses that too, Xcelium took it where it was tried
        (`tests/test_no_type_shadowing.py`). The environment's classes are asked about
        without that distinction, as a composition's are."""
        scopes, dut, views = self._bench_scopes(), self.dut.name, self.instance_views
        base = [(n, _ENV_ITSELF) for n in ("e", "env_cfg", "factory", "phase")]
        uses = [(f"{a.name}_cfg", f"agent '{a.name}'") for a in self.agents]
        if (rm := self.register_model) is not None:
            for key in "block", "adapter", "frontdoor":
                if name := getattr(rm, key):
                    # an adapter is a uvm_object, a frontdoor a uvm_sequence
                    itself = "the class itself" if key == "frontdoor" else ""
                    what = f"register_model.{key}"
                    _check_class_name(name, what, "a component", itself)
            if rm.adapter in ("reg2bus", "bus2reg"):
                raise ValueError(
                    f"register_model.adapter '{rm.adapter}': every register adapter "
                    f"has a function of that name, so inside the class that name is "
                    f"not the class. Rename it."
                )
            uses.append((rm.block, "`register_model.block`"))
            if rm.frontdoor:
                uses.append((rm.frontdoor, "`register_model.frontdoor`"))
            # the block's class is in the user's package, which the bench imports
            made_here = dict(self._bench_classes(self.agents))
            if rm.block in made_here:
                raise ValueError(
                    f"register_model.block '{rm.block}': {made_here[rm.block]} is a "
                    f"class of that name too, and the bench uses both. Rename one of "
                    f"them."
                )
            # in one package with it: the items' own types and values of `enum:`
            flat = self.generated_agents if self.layout != "packaged" else []
            beside = dict(d for ag in flat for d in _item_declarations(ag))
            if rm.block in beside:
                raise ValueError(
                    f"{beside[rm.block]} has the name of `register_model.block`: the "
                    f"generated {dut}_tb_pkg declares the one and uses the other. "
                    f"Rename one of them."
                )
        scopes.append((f"{dut}_base_test", base, uses))
        if not (self.responder_only or self.passive_only):
            scopes += self._test_scopes("e env_cfg factory")
        for t in self.tests:
            _check_test_member(t.name, "e env_cfg factory")
        if self.layout != "packaged":  # one package: an `enum:` label of any port
            by_name = dict(self._bench_classes(self.generated_agents))
            for ag in self.generated_agents:
                for n, who in _item_declarations(ag):
                    if n in by_name:
                        both = [(n, by_name[n]), (n, who)]
                        scopes.append((f"{dut}_tb_pkg", both, []))
        nets = [
            (f"{a.interface}_inst", f"the interface of agent '{a.name}'")
            for a in self.agents
            if not views
        ]
        if not self.is_selftest and not views:
            nets.append(("dut_inst", _ENV_ITSELF))
        if self.probes:
            nets.append(("probe_if", _ENV_ITSELF))
        _refuse_hidden_classes([*scopes, (self.top_name, nets, [])])
        if self.layout == "packaged":
            self._check_imported_names()

    def _bench_classes(self, agents: list[AgentConfig]) -> list[tuple[str, str]]:
        """The classes of an ORDINARY bench, each with whose it is: of its tests, its
        sequences, its environment and of `agents`. A class added to a template is added
        here."""
        dut, rm = self.dut.name, self.register_model
        classes = [(t.name, f"test '{t.name}'") for t in self.tests]
        classes += [
            (v.name, f"virtual sequence '{v.name}'")
            for v in self.effective_virtual_sequences
        ]
        for ag in agents:
            classes += [(q.name, f"sequence '{q.name}'") for q in ag.sequences]
            classes.append((ag.sequence_item, f"the sequence item of '{ag.name}'"))
            default = f"the default sequence of agent '{ag.name}'"
            classes.append((ag.default_seq_name, default))
            own = f"a class of agent '{ag.name}'"
            classes += [(f"{ag.name}_{s}", own) for s in _AGENT_CLASSES]
            if ag.has_responder_seq:
                classes.append((ag.responder_seq_name, own))
        boards = self.analysis.scoreboards if self.analysis is not None else []
        sets = [f"{dut}_{iv.name}" for iv in self.instance_views]
        if len(boards) > 1:
            sets = [f"{dut}_{sb.name}" for sb in boards]
        made = [f"{dut}_{s}" for s in ("env", "env_cfg", "base_test")]
        made += [f"{dut}_plusargs"] if self.knob_views else []
        made += [f"{dut}_test_cfg"] if self.knobs.test else []
        if self.effective_virtual_sequences:
            made += [f"{dut}_virtual_sequencer", f"{dut}_base_vseq"]
        for one in sets or [dut]:
            parts = ("predictor", "comparator", "scoreboard")
            made += [f"{one}_{s}" for s in parts]
        if any(p.coverage for p in self.probes):
            made.append(f"{dut}_probe_monitor")
        if rm is not None:
            classes.append((rm.adapter, "`register_model.adapter`"))
            if rm.frontdoor:
                classes.append((rm.frontdoor, "`register_model.frontdoor`"))
            kinds = [spec["kind"] for spec in rm.csr_test_specs]
            made += [f"{dut}_csr_{kind}_test" for kind in kinds]
            made += ["reg_test"] if rm.reg_test else []
            if rm.coverage:
                made += [f"{dut}_reg_{s}" for s in ("cov", "cg", "cb")]
        return classes + [(n, f"the class '{n}' of the environment") for n in made]

    @staticmethod
    def _check_combinational_block(name: str, child: ProjectConfig) -> None:
        """A combinational block sits on the top's clock, and that is all it is given:
        what its own bench makes or connects beside it is refused here, because the
        composition exits 0 without it.

        - A reset (a `reset:` list; the DUT takes none): the interfaces of the block's
          agents and probes have a port for it, which nothing drove, and every
          component behind one waits for it first. A driver never started, so the test
          never ended; with passive agents only, it ended and passed, and no monitor
          had sampled anything.
        - A clock the DUT drives (`source: dut`): the DUT got no clock to make it from,
          and the agents and probes on it were put on the top's."""
        block = child.original_dut_name or child.dut.name
        who = f"subenv '{name}': block '{block}' is combinational and "
        if child.effective_resets:
            resets = ", ".join(f"'{r.name}'" for r in child.effective_resets)
            raise ValueError(
                f"{who}its `reset:` lists {resets}, which a subsystem bench does not "
                f"generate: everything that samples or drives the block would wait for "
                f"it for ever. A combinational DUT has no reset to connect, so remove "
                f"`reset:` from the block's configuration (and each `reset:` of an "
                f"agent that names it)."
            )
        if child.observed_clocks:
            clocks = ", ".join(f"'{c.name}'" for c in child.observed_clocks)
            raise ValueError(
                f"{who}its DUT drives a clock ({clocks}, `source: dut`), which a "
                f"subsystem bench does not carry yet: a combinational block runs on "
                f"the clock of the top alone. Verify it in its own bench."
            )

    def validate_subenv_composition(self) -> None:
        """Cross-child checks run by the loader once child configs are loaded.
        The composed blocks share one output directory + package namespace, so
        their class/file names must not collide, and each must be a composable
        block (no nested subenvs / register model in this slice)."""
        duts: set[str] = {self.dut.name}
        ifaces: set[str] = set()
        items: set[str] = set()
        anames: set[str] = set()
        seqs: set[str] = set()
        # H2 — boundary agents share the flattened namespace: seed the collision
        # sets with the top's own agents so a leaf clash is caught symmetrically.
        for a in self.agents:
            anames.add(a.name)
            ifaces.add(a.interface)
            items.add(a.sequence_item)
            for sq in a.sequences:
                seqs.add(sq.name)
        for s in self.subenvs:
            child = self.subenv_configs.get(s.name)
            if child is None:
                raise ValueError(f"subenv '{s.name}': child config not loaded.")
            # H1 nested — a child that is itself a subsystem is composed recursively
            # (its own validate_subenv_composition already ran via from_yaml).
            # Reusing (namespacing) and parameterizing a nested subsystem ARE now
            # supported (the prefix + param overrides recurse down the subtree in
            # from_yaml); the flattened-uniqueness guard below is the safety net.
            if child.register_model is not None:
                raise ValueError(
                    f"subenv '{s.name}': a child block with a register_model is not "
                    f"supported in a subsystem yet."
                )
            if child.subenvs and child.agents:
                raise ValueError(
                    f"subenv '{s.name}': a NESTED subsystem may not declare "
                    f"boundary agents (this slice) — only the top level may."
                )
            # Every composed block is emitted as an ENV PACKAGE, whatever its own
            # `layout` says -- and that package has no per-instance branch (#125);
            # the subsystem top also wires ONE interface per agent, so the array
            # would not even be connected. Fail closed rather than exit 0.
            if child.instance_views:
                raise ValueError(
                    f"subenv '{s.name}': block '{child.dut.name}' uses agent "
                    f"`replicas`/`instances`, which a composition does not carry yet "
                    f"— a composed block is emitted as an env package (no "
                    f"per-instance scoreboards there) and the subsystem top wires "
                    f"one interface per agent. Verify it in its own flat bench."
                )
            if not child.dut.combinational:
                # Clocked child (a registered, typically external-reset block): the
                # subenv tb_top generates a per-leaf clock + reset with pathname-
                # prefixed nets (M1). For this slice a composed clocked block must be
                # single-clock / at-most-one-reset (nested multi-clock leaves are a
                # later slice); cross-leaf time-unit agreement is checked below.
                if len(child.effective_clocks) != 1:
                    raise ValueError(
                        f"subenv '{s.name}': a composed clocked block must be single-"
                        f"clock (a nested multi-clock leaf is not supported yet)."
                    )
                if len(child.effective_resets) > 1:
                    raise ValueError(
                        f"subenv '{s.name}': a composed clocked block must have at "
                        f"most one reset (multiple leaf resets not supported yet)."
                    )
            elif not child.subenvs:
                self._check_combinational_block(s.name, child)
            if any(a.parameters for a in child.agents) and len(child.agents) > 1:
                raise ValueError(
                    f"subenv '{s.name}': a parameterized child block must be "
                    f"single-agent (the block DUT's #() args are taken from the sole "
                    f"agent's parameters)."
                )
            if child.dut.name in duts:
                hint = ""
                if s.namespace is False:
                    hint = (
                        " (namespacing is disabled on this reused block — remove "
                        "`namespace: false` or give it a distinct prefix)"
                    )
                raise ValueError(
                    f"subenv '{s.name}': block name '{child.dut.name}' (dut.name) "
                    f"collides with another block or the top — each must be "
                    f"unique{hint}."
                )
            duts.add(child.dut.name)
            for a in child.agents:
                if a.is_reference and a.name in anames:
                    raise ValueError(
                        f"subenv '{s.name}': agent '{a.name}' comes from a VIP, and "
                        f"another agent of this composition has that name. A VIP's "
                        f"classes have one name wherever they are used, so two "
                        f"blocks (or one block composed twice) cannot both take it "
                        f"yet."
                    )
                axes = [
                    (anames, a.name, "agent name"),
                    (ifaces, a.interface, "interface"),
                    (items, a.sequence_item, "sequence_item"),
                ]
                axes += [(seqs, sq.name, "sequence") for sq in a.sequences]
                for coll, val, what in axes:
                    if val in coll:
                        raise ValueError(
                            f"subenv '{s.name}': {what} '{val}' collides with another "
                            f"block — composed blocks share a namespace, so agent "
                            f"names/interfaces/transactions/sequences must be unique "
                            f"across them."
                        )
                    coll.add(val)
        # `<name>.<port>` in a connection, and `<name>_cfg` in the generated env_cfg
        blocks = {s.name for s in self.subenvs}
        for a in self.agents:
            if a.name in blocks:
                raise ValueError(
                    f"boundary agent '{a.name}' has the name of block '{a.name}' "
                    f"(`subenvs`): `{a.name}.<port>` could mean either, and in the "
                    f"generated {self.dut.name}_env_cfg the block's handle "
                    f"`{a.name}_cfg` hides the agent's class of that name. Rename the "
                    f"agent or the block."
                )

        # M1 clocked-subenv — every CLOCKED composed block must share one time unit
        # (the flattened tb_top emits a single -timescale). The subsystem's timescale
        # is that shared leaf unit (see subsystem_timescale_unit); mixed units across
        # leaves are a later slice.
        clocked_units = {
            lv.sv.cfg.effective_clocks[0].unit for lv in self.leaf_views if lv.clocked
        }
        if len(clocked_units) > 1:
            raise ValueError(
                "clocked composed blocks must share one time unit (the subsystem "
                f"tb emits one -timescale) — found {sorted(clocked_units)}."
            )
        # The shared `clk` — the boundary agents' and the combinational leaves' —
        # is generated from the TOP's `clock:`, under the clocked leaves' -timescale.
        # With the units apart its period was the top's NUMBER read in the leaves'
        # unit (10 ns became 10 ps; `period: 1` a zero-delay loop), and so was the
        # drive skew in the boundary agents' interfaces. Nothing is scaled across
        # the two, so they must agree. A top that puts nothing on `clk` (no boundary
        # agent, every leaf clocked) is not asked: its `clock:` is not used.
        if clocked_units and self.has_shared_clock:
            (leaf_unit,) = clocked_units
            if self.timescale_unit != leaf_unit:
                users = (
                    "its boundary agents"
                    if self.free_boundary_agents
                    else "the combinational blocks"
                )
                raise ValueError(
                    f"the subsystem top's clock is in `{self.timescale_unit}` and its "
                    f"clocked blocks' in `{leaf_unit}`: the top's "
                    f"`{self.clock.name}` — the clock of {users} — is generated "
                    f"under the blocks' -timescale "
                    f"(1{leaf_unit}), where its period would be read in the wrong "
                    f"unit. Give the top its clock in `{leaf_unit}` (`clock: "
                    f"{{period: <n>, unit: {leaf_unit}}}`; the default is 10 ns)."
                )

        # #145 — a boundary agent's `block` must be a clocked LEAF: its clock and
        # reset are what the agent takes (a nested subsystem has several, a
        # combinational block none).
        for a in self.agents:
            if a.block is None:
                continue
            sv = next((v for v in self.subenv_views if v.name == a.block), None)
            if sv is None:
                continue
            if sv.is_subsystem:
                raise ValueError(
                    f"agent '{a.name}': `block: {a.block}` names a nested subsystem, "
                    f"which has no single clock or reset (naming a block inside it "
                    f"is not supported yet) — name a block of this level."
                )
            if sv.cfg.dut.combinational:
                raise ValueError(
                    f"agent '{a.name}': `block: {a.block}` names a combinational "
                    f"block, which has no clock or reset of its own — remove "
                    f"`block:` (the agent then runs on the top's own clock)."
                )
            if sv.cfg.dut.reset and not sv.cfg.effective_resets:
                raise ValueError(
                    f"agent '{a.name}': `block: {a.block}` names a block whose reset "
                    f"('{sv.cfg.dut.reset}') one of its own agents drives: the top "
                    f"has no net of that reset to give the agent, nor a time it is "
                    f"released at. Give the block a top-driven reset (`reset: "
                    f"{{external: true}}` in its config), or remove `block:`."
                )
        # The reset a boundary agent's interface takes is a PORT of it: one of the
        # agent's own ports by that name would be declared twice.
        for a in self.agents:
            if a.is_reference:
                continue
            r = self.agent_reset(a)
            if r is not None and any(p.name == r.name for _, p in a.all_ports):
                where = (
                    f"the reset of block '{a.block}'"
                    if a.block
                    else "the top's boundary reset"
                )
                raise ValueError(
                    f"boundary agent '{a.name}' has a port named '{r.name}', the "
                    f"name of {where}, which its interface takes as an input — "
                    f"rename the port."
                )

        # H1 nested — the WHOLE flattened tree shares the top package namespace, so
        # every subsystem prefix + every leaf's block/agent/interface/transaction name
        # AND every leaf's flattened pathname (which prefixes its tb_top interface / DUT
        # / clock-net identifiers) must be unique across the tree (the per-level loop
        # only sees direct children). Runs only when there is nesting; flat → no-op.
        if any(sv.is_subsystem for sv in self.subenv_views):
            tree: dict[str, str] = {}

            def _claim(name: str, what: str) -> None:
                if name in tree:
                    raise ValueError(
                        f"nested: {what} '{name}' collides with another name "
                        f"({tree[name]}) elsewhere in the tree — every subsystem/"
                        f"block/agent/interface/transaction name must be unique "
                        f"across the composed hierarchy."
                    )
                tree[name] = what

            _claim(self.dut.name, "top name")
            for level in self.composition_levels:
                if level is not self:
                    _claim(level.dut.name, "subsystem name")
            for lv in self.leaf_views:
                _claim(lv.sv.block, "block name")
                for a in lv.agents:
                    _claim(a.name, "agent name")
                    _claim(a.interface, "interface")
                    _claim(a.sequence_item, "transaction")
            # Two distinct leaves can flatten to the SAME pathname (e.g. leaf `a_b` vs
            # subsystem `a` → leaf `b`), which would emit duplicate tb_top instance /
            # net identifiers — fail closed.
            paths: dict[str, str] = {}
            for lv in self.leaf_views:
                if lv.pathname in paths:
                    raise ValueError(
                        f"nested: two composed leaves flatten to the same path-"
                        f"prefixed name '{lv.pathname}' — rename a subenv so every "
                        f"leaf's flattened path is unique."
                    )
                paths[lv.pathname] = lv.sv.block

        # H1 cross-block — validate connection + scoreboard endpoints. Endpoints are
        # dotted paths resolved relative to THIS level (each level validates its own
        # connections/scoreboards), so a path may descend into a nested subsystem to a
        # leaf block (cross-level); _resolve_endpoint fails closed on a bad path.
        seen_dst: set[str] = set()
        for c in self.connections:
            # H2 — either endpoint may be a BOUNDARY agent (`<agent>.<port>`).
            # NB the direction convention flips at the boundary: a BLOCK drives the
            # wire from its DUT's outputs (the leaf agent's SAMPLED `outputs`),
            # while a boundary AGENT drives the wire from the ports it drives (its
            # `inputs` — the house convention: inputs are what the agent drives).
            sbe = self._boundary_endpoint(c.src)
            dbe = self._boundary_endpoint(c.dst)
            if sbe is not None:
                sag, sport = sbe
                sportc = next((p for p in sag.input_ports if p.name == sport), None)
                if sportc is None:
                    raise ValueError(
                        f"connection 'from' '{c.src}': '{sport}' is not a DRIVEN "
                        f"port of boundary agent '{sag.name}' (its `inputs`)."
                    )
            else:
                spath, sport, scfg = self._resolve_endpoint(c.src, "connection 'from'")
                sblk = spath[-1]
                sportc = next(
                    (p for a in scfg.agents for p in a.output_ports if p.name == sport),
                    None,
                )
                if sportc is None:
                    raise ValueError(
                        f"connection 'from' '{c.src}': '{sport}' is not an output "
                        f"port of block '{sblk}'."
                    )
            if dbe is not None:
                dag, dport = dbe
                dportc = next((p for p in dag.output_ports if p.name == dport), None)
                if dportc is None:
                    raise ValueError(
                        f"connection 'to' '{c.dst}': '{dport}' is not a SAMPLED "
                        f"port of boundary agent '{dag.name}' (its `outputs`)."
                    )
                dpath = [dag.name]
            else:
                dpath, dport, dcfg = self._resolve_endpoint(c.dst, "connection 'to'")
                dblk = dpath[-1]
                dagent = next(
                    (a for a in dcfg.agents for p in a.input_ports if p.name == dport),
                    None,
                )
                if dagent is None:
                    raise ValueError(
                        f"connection 'to' '{c.dst}': '{dport}' is not an input port "
                        f"of block '{dblk}'."
                    )
                if dagent.active:
                    raise ValueError(
                        f"connection 'to' '{c.dst}': block '{dblk}' agent "
                        f"'{dagent.name}' is active and would drive '{dport}', "
                        f"conflicting with the connection — make it passive "
                        f"(active: false)."
                    )
                dportc = next(p for p in dagent.input_ports if p.name == dport)
            # (a parameterized width is compared by `_check_parameter_widths`)
            if (
                not (sportc.width_param or dportc.width_param)
                and sportc.bit_width != dportc.bit_width
            ):
                raise ValueError(
                    f"connection '{c.src}' -> '{c.dst}': width mismatch "
                    f"({sportc.bit_width}-bit output driving a {dportc.bit_width}-bit "
                    f"input) — would silently truncate/pad."
                )
            # key single-driver on the CANONICAL resolved destination path, so two
            # spellings of the same nested input can't both drive it.
            dkey = ".".join(dpath + [dport])
            if dkey in seen_dst:
                raise ValueError(
                    f"connection: multiple connections drive '{c.dst}' (a port can "
                    f"have only one driver)."
                )
            seen_dst.add(dkey)

        # Cross-level: the per-level seen_dst above only sees THIS level's wires, but a
        # nested leaf input can be driven by wires declared at different levels (a
        # cluster's own internal wire and an ancestor's cross-level wire), spelled
        # differently relative to each level. Guard driver-uniqueness on the fully
        # resolved tb_top signal (the physical net), which collapses every spelling of
        # one leaf input to a single string. Runs at the level that sees the whole
        # subtree (the top); empty / flat → no-op.
        resolved_dst: set[str] = set()
        for rc in self.all_resolved_connections:
            if rc["dst"] in resolved_dst:
                raise ValueError(
                    f"connection: multiple connections drive '{rc['dst']}' (a port can "
                    f"have only one driver) — a cross-level wire targets a leaf input "
                    f"that another level's wire already drives."
                )
            resolved_dst.add(rc["dst"])

        sbnames = [sb.name for sb in self.subenv_scoreboards]
        if len(sbnames) != len(set(sbnames)):
            raise ValueError("cross-block scoreboard names must be unique.")
        for sb in self.subenv_scoreboards:
            for role, ref in (("source", sb.source), ("monitor", sb.monitor)):
                # H2 — a bare name is a boundary agent of this level.
                if "." not in ref:
                    if not any(a.name == ref for a in self.agents):
                        raise ValueError(
                            f"cross-block scoreboard '{sb.name}' {role} '{ref}': "
                            f"no boundary agent of that name (declare it under "
                            f"`agents:`, or use '<block>.<agent>' for a leaf)."
                        )
                    continue
                blk_path, agent, cfg = self._resolve_endpoint(
                    ref, f"cross-block scoreboard '{sb.name}' {role}"
                )
                if _leaf_agent(cfg, agent) is None:
                    raise ValueError(
                        f"cross-block scoreboard '{sb.name}' {role} '{ref}': block "
                        f"'{blk_path[-1]}' has no agent '{agent}'."
                    )

    @field_validator("top_name")
    @classmethod
    def _check_top_name(cls, v: str) -> str:
        # It becomes `module <top_name>;` + the `-top` elaboration target, so it must
        # be a legal, non-reserved SystemVerilog identifier.
        _check_sv_identifier(v, "top_name")
        return v

    @model_validator(mode="after")
    def validate_regress(self) -> ProjectConfig:
        if self.regress is None:
            return self
        # H1 deferred: a subsystem's leaf RTL is listed by hand inside the
        # `subenv_dut_sources` pragma, so the generator cannot know the bench's real
        # filelist — and `make regress` must drive real RTL, not the DUT stub.
        if self.subenvs:
            raise ValueError(
                "`regress` is not yet supported on a subsystem bench (`subenvs`): the "
                "leaf RTL sources live in a `subenv_dut_sources` pragma region, so "
                "the generator cannot derive the real-RTL filelist a regression must "
                "drive. Run the leaf blocks' own regressions, or drive it by hand."
            )
        names = [j["name"] for j in self.regress_jobs]
        if not names:
            raise ValueError(
                "`regress` needs at least one runnable test, but the testlist is empty "
                "(no `tests:`, no RAL `reg_test`, no `csr_tests`). A regression that "
                "runs nothing would report success."
            )
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise ValueError(
                f"`regress` testlist has duplicate +UVM_TESTNAME entries: {dupes}. Two "
                f"`tests:` share a name, or a declared test collides with a generated "
                f"RAL/CSR test (the RAL basic test's class is the bare `reg_test`). "
                f"Rename it."
            )
        # a run's folder is `<name>.<seed>`, next to the tests' — and a file system may
        # not tell `Fast` from `fast`
        taken = {n.lower(): f"test '{n}'" for n in names}
        for run in self.regress.runs:
            if run.test not in names:
                raise ValueError(
                    f"regress.runs '{run.name}': there is no test '{run.test}' (the "
                    f"tests are {', '.join(names)})."
                )
            clash = taken.get(run.name.lower())
            if clash:
                raise ValueError(
                    f"regress.runs '{run.name}' has the name of {clash}: their results "
                    f"would share one folder. Rename the run."
                )
            taken[run.name.lower()] = f"run '{run.name}'"
        return self

    @model_validator(mode="after")
    def validate_probes(self) -> ProjectConfig:
        if not self.probes:
            return self
        # A probe's path starts at ONE DUT instance, and a subsystem bench has one per
        # leaf: the block's own configuration says which, and its probes are composed
        # with it.
        if self.subenvs:
            raise ValueError(
                "whitebox `probes` have no place in the configuration of a subsystem "
                "(`subenvs`): a `path` is relative to one DUT instance, and this bench "
                "has one per composed block. Put them in the configuration of the "
                "block the signal is in: a subsystem bench takes the probes of its "
                "blocks along."
            )
        if any(a.instances for a in self.agents):
            raise ValueError(
                "whitebox `probes` are not yet supported with multi-instantiated "
                "agents (`instances`): there is no single DUT instance to resolve "
                "paths against."
            )
        covered = [p.name for p in self.probes if p.coverage]
        if self.is_selftest and covered:
            raise ValueError(
                f"probe '{covered[0]}' has `coverage: true` in a `kind: selftest` "
                f"bench, which has no DUT to look into: its testbench top gives the "
                f"probe monitor no interface, and the run would stop at the start. "
                f"Remove the probe, or probe the bench of the DUT."
            )
        pnames = [p.name for p in self.probes]
        if len(pnames) != len(set(pnames)):
            raise ValueError("probe names must be unique.")
        # No collision with agent port / interface / clock / reset nets — they share the
        # tb_top + config-DB namespace with the probe interface and its signals.
        reserved: dict[str, str] = {}
        for a in self.agents:
            reserved.setdefault(a.interface, f"agent '{a.name}' interface")
            for _kind, port in a.all_ports:
                reserved.setdefault(port.name, f"agent '{a.name}' port")
        for c in self.effective_clocks:
            reserved.setdefault(c.name, "a clock net")
        for r in self.effective_resets:
            reserved.setdefault(r.name, "a reset net")
        if not all(p.real for p in self.probes):  # else there is no clocking block
            reserved.setdefault("mon_cb", "the probe interface's clocking block")
        clock_names = {c.name for c in self.effective_clocks}
        for p in self.probes:
            if p.name in reserved:
                raise ValueError(
                    f"probe '{p.name}' collides with {reserved[p.name]} — probe names "
                    f"share the tb_top / config-DB namespace; rename the probe."
                )
            if p.clock is not None and p.clock not in clock_names:
                raise ValueError(
                    f"probe '{p.name}': clock '{p.clock}' is not a declared clock "
                    f"(have {sorted(clock_names)})."
                )
        set_clocks = {p.clock for p in self.probes if p.clock}
        if len(set_clocks) > 1:
            raise ValueError(
                f"probes span multiple clock domains {sorted(set_clocks)} — the probe "
                f"interface has ONE clocking block for now; put them on a single "
                f"`clock:` (multi-domain probes are a follow-up)."
            )
        # The probe monitor's typedefs and coverpoints are named by paths joined with
        # '_', so two paths can give one name (probe `a` with member `b`, probe `a_b`).
        typedefs: dict[str, str] = {}
        coverpoints: dict[str, str] = {}
        for p in self.probes:
            if not p.coverage:
                continue
            tds = [f"{p.name}_e"] if p.enum else []
            tds += [td["name"] for td in p.struct_typedefs]
            for what, seen, names in (
                ("typedef", typedefs, tds),
                ("coverpoint", coverpoints, [cp for cp, _ in p.coverpoints]),
            ):
                for nm in names:
                    if nm in seen:
                        other = seen[nm]
                        also = f" (also by probe '{other}')" if other != p.name else ""
                        raise ValueError(
                            f"probe '{p.name}': the probe monitor would declare the "
                            f"{what} '{nm}' twice{also} — the name is the probe's and "
                            f"its struct members' names joined with '_'. Rename a "
                            f"probe or a member."
                        )
                    seen[nm] = p.name
        # The same class also declares its fields and methods, and the enums' value
        # names (`_check_enum_value_names` compares those with each other).
        members = {"vif", "build_phase", "run_phase", f"{self.dut.name}_probe_cg"}
        # ... and `uvm_component_utils`
        members |= set("type_id type_name get_type get_type_name".split())
        members.add("get_object_type")
        for p in self.probes:
            if not p.coverage:
                continue
            members.add(f"s_{p.name}")
            if f"s_{p.name}" in typedefs:
                raise ValueError(
                    f"probe '{p.name}': its field 's_{p.name}' in the probe monitor "
                    f"would have the name of a typedef of probe "
                    f"'{typedefs[f's_{p.name}']}'. Rename one of the two probes."
                )
        for p in self.probes:
            if not p.coverage:
                continue
            enums = [p.enum] if p.enum else []
            enums += [td["labels"] for td in p.struct_typedefs if td["kind"] == "enum"]
            for label in (nm for labels in enums for nm in labels):
                if label in members or label in typedefs:
                    raise ValueError(
                        f"probe '{p.name}': the enum value name '{label}' is also "
                        f"the name of another declaration in the probe monitor's "
                        f"class. Rename the value."
                    )
        return self

    @model_validator(mode="after")
    def validate_unverified_ports(self) -> ProjectConfig:
        """A waiver names a port the bench deliberately does NOT touch — so a waived
        port that an agent connects, or the DUT's own clock/reset, is a
        contradiction, not a waiver."""
        if not self.dut.unverified_ports:
            return self
        owner: dict[str, str] = {}
        for a in self.agents:
            for _kind, port in a.all_ports:
                owner.setdefault(port.name, a.name)
        for port_name, _ in self.dut_clock_ports:
            owner.setdefault(port_name, "")
        for r in self.effective_resets:
            owner.setdefault(r.name, "")
        if self.dut.reset:
            owner.setdefault(self.dut.reset, "")
        for p in self.dut.unverified_ports:
            if p not in owner:
                continue
            if owner[p]:
                raise ValueError(
                    f"dut.unverified_ports '{p}' is connected by agent '{owner[p]}' — "
                    f"a port cannot be both verified (an agent drives/monitors it) "
                    f"and declared unverified. Remove it from one side."
                )
            raise ValueError(
                f"dut.unverified_ports '{p}' is the bench clock/reset net — the "
                f"bench itself drives it; only DUT data ports can be waived."
            )
        return self

    @model_validator(mode="after")
    def validate_replicas(self) -> ProjectConfig:
        """I-9 — `replicas` is a focused first slice (a single-agent, single-clock,
        external-reset, initiator array with plain single-stream scoreboards). The
        shared-DUT wiring reuses the C3 per-instance env path, which does NOT wire a
        second agent, coverage, inouts, multi-clock, or a customized scoreboard — so
        REJECT those combinations LOUDLY here rather than silently mis-generate."""
        replica_agents = [a for a in self.agents if a.replicas > 1]
        if not replica_agents:
            return self
        if len(replica_agents) > 1:
            raise ValueError("at most one agent may use `replicas` per bench.")
        ca = replica_agents[0]
        if len(self.agents) != 1:
            raise ValueError(
                f"`replicas` (agent '{ca.name}') must be the SOLE agent for now — "
                f"the shared-vectored-DUT wiring does not yet compose a replica array "
                f"with other agents (alert_handler's N alerts + tl_agent: follow-up)."
            )
        if self.clocks or self.resets:
            raise ValueError(
                f"`replicas` (agent '{ca.name}') is not yet supported with multi-clock/"
                f"reset (`clock:`/`resets:` lists) — the shared-DUT array is 1-domain."
            )
        if not self.dut.external_reset:
            raise ValueError(
                f"`replicas` (agent '{ca.name}') needs `reset: {{external: true}}` — a "
                f"shared vectored DUT binds the top-level reset net."
            )
        if ca.inout_ports:
            raise ValueError(
                f"`replicas` (agent '{ca.name}') does not yet support `inouts` — the "
                f"shared-DUT wiring vectors inputs/outputs only."
            )
        _cov = self.analysis is not None and self.analysis.coverage
        if _cov or self.coverage_models:
            raise ValueError(
                f"`replicas` (agent '{ca.name}') does not yet wire coverage — the "
                f"per-instance env path omits the collectors (declare it on a "
                f"non-count bench for now)."
            )
        vseq_test = next((t for t in self.tests if t.vseq is not None), None)
        if self.virtual_sequences or vseq_test is not None:
            what = (
                "`virtual_sequences`"
                if vseq_test is None
                else f"test '{vseq_test.name}': `vseq: {vseq_test.vseq}`"
            )
            raise ValueError(
                f"{what} is not supported with `replicas` (agent '{ca.name}'): a "
                f"test starts every replica's default sequence, and the virtual "
                f"sequencer has one handle per agent, not one per replica. Remove "
                f"it, or write the stimulus in the test's `run_phase_additional` "
                f"region."
            )
        if self.analysis is not None:
            for s in self.analysis.scoreboards:
                if (
                    s.monitor
                    or s.window
                    or s.match != "in_order"
                    or s.match_key
                    or s.max_latency
                ):
                    raise ValueError(
                        f"`replicas` (agent '{ca.name}'): scoreboard "
                        f"'{s.name}' must be "
                        f"a plain single-stream scoreboard — a windowed/two-stream/"
                        f"out-of-order one is flattened per-instance, dropping its "
                        f"customization."
                    )
        # The packaged env package (env_pkg.sv.j2) knows the single scoreboard and
        # the declared set, not the per-instance one: it would include files that
        # are not generated and leave the generated ones included by nothing (exit
        # 0, #125). `instances` has the same fence. A VIP emits no env package, so
        # it is not concerned. A `subenvs` top is packaged by rule and is left to
        # `validate_agents`, whose boundary-agent message is the specific one; a
        # replicated CHILD is refused in `validate_subenv_composition`.
        if self.layout != "flat" and not self.is_vip and not self.subenvs:
            raise ValueError(
                f"`replicas` (agent '{ca.name}') is supported on the default "
                f"`layout: flat` only — the packaged env package does not yet thread "
                f"the per-instance scoreboards. That rules out `kind: selftest` and a "
                f"bench that consumes the agent by reference (`from_vip`), which are "
                f"packaged."
            )
        return self

    @model_validator(mode="after")
    def validate_agents(self) -> ProjectConfig:
        names = [a.name for a in self.agents]
        if len(names) != len(set(names)):
            raise ValueError("Agent names must be unique.")
        if not self.subenvs and (self.connections or self.subenv_scoreboards):
            raise ValueError(
                "`connections` / `subenv_scoreboards` are only valid on a subsystem "
                "bench (they wire/scoreboard composed `subenvs`)."
            )
        for a in self.agents:
            if a.block is None:
                continue
            if not self.subenvs:
                raise ValueError(
                    f"agent '{a.name}': `block: {a.block}` names a composed block, "
                    f"and this bench composes none — `block` is for a boundary "
                    f"agent of a subsystem top (`subenvs`)."
                )
            if a.clock or a.reset:
                raise ValueError(
                    f"agent '{a.name}': `block` already says which clock and reset "
                    f"the agent runs on (those of block '{a.block}') — remove its "
                    f"`clock:` / `reset:`."
                )
            if a.block not in {s.name for s in self.subenvs}:
                raise ValueError(
                    f"agent '{a.name}': `block: {a.block}` names no composed block "
                    f"(subenvs: {[s.name for s in self.subenvs]})."
                )
        if self.subenvs:
            # H2 — BOUNDARY agents: a subsystem top MAY declare its own agents (the
            # chip-level shape: block envs inside, chip-boundary agents outside).
            # They are wired at the top (interface + connections + top vseq), so
            # the flat-only machinery is fenced off fail-closed for this slice.
            for a in self.agents:
                if a.is_responder:
                    raise ValueError(
                        f"boundary agent '{a.name}': `mode: responder` is not "
                        f"supported at a subsystem top yet (this slice) — put the "
                        f"responder in a leaf block."
                    )
                if a.parameters or a.instances or a.replicas > 1:
                    raise ValueError(
                        f"boundary agent '{a.name}': parameters/instances/replicas "
                        f"are not supported at a subsystem top yet (this slice)."
                    )
            if self.layout != "packaged":
                raise ValueError(
                    "`subenvs` require `layout: packaged` (each child block is a "
                    "reusable env package that the top composes)."
                )
            snames = [s.name for s in self.subenvs]
            if len(snames) != len(set(snames)):
                raise ValueError("subenv names must be unique.")
            if len(self.subenvs) < 2:
                raise ValueError(
                    "a subsystem bench composes >=2 child block envs "
                    "(declare at least two `subenvs`)."
                )
            if self.register_model is not None or self.coverage_models:
                raise ValueError(
                    "a `subenvs` top must not set register_model/coverage_models "
                    "(this slice) — those belong on the child blocks."
                )
            # Cross-block scoreboards live under `analysis.scoreboards` (ONE section
            # for checking, whatever the bench shape): on a composition each entry
            # is routed to the cross-block machinery. Endpoints are dotted leaf
            # paths (`<block>.<agent>`) or a bare boundary-agent name; the entry
            # shape is the flat one DEGENERATED — the extra knobs (match/window/...)
            # are fenced fail-closed until cross-block sets support them.
            if self.analysis is not None:
                if self.analysis.coverage:
                    raise ValueError(
                        "a `subenvs` top does not wire `analysis.coverage` (this "
                        "slice) — coverage belongs on the child blocks."
                    )
                routed: list[SubenvScoreboard] = []
                for sb in self.analysis.scoreboards:
                    if sb.monitor is None:
                        raise ValueError(
                            f"analysis.scoreboards '{sb.name}': a composition "
                            f"scoreboard is two-stream — name a `monitor:` endpoint "
                            f"(the block/agent whose output it checks)."
                        )
                    if (
                        sb.match != "in_order"
                        or sb.match_key
                        or sb.max_latency
                        or sb.window
                        or sb.reference_model.language != "sv"
                    ):
                        raise ValueError(
                            f"analysis.scoreboards '{sb.name}': match/match_key/"
                            f"max_latency/window/reference_model are not supported "
                            f"on a composition scoreboard yet (cross-block sets are "
                            f"in-order two-stream SV this slice)."
                        )
                    routed.append(
                        SubenvScoreboard(
                            name=sb.name, source=sb.source, monitor=sb.monitor
                        )
                    )
                self.subenv_scoreboards = routed
        elif not self.agents:
            raise ValueError("At least one agent must be defined.")
        # F2' — VIP / self-test / by-reference need the packaged layout: a VIP is
        # per-agent packages, and flat folds everything into one tb_pkg (nothing to
        # reuse or reference).
        if self.kind != "bench" and self.layout != "packaged":
            raise ValueError(
                f"`kind: {self.kind}` requires `layout: packaged` (a VIP is per-agent "
                f"packages; flat has no package to reuse)."
            )
        # (VIP `from_vip` reference entries are resolved by from_yaml, which also
        # enforces the packaged layout for them; an unresolved entry reaching bare
        # model_validate is rejected by AgentConfig with a from_yaml hint.)
        if self.is_vip:
            # The fence covers EVERY section the vip path drops (it emits only the
            # agent packages + manifest) — a section listed here would be validated
            # and then silently vanish from the output. coverage_models is NOT
            # fenced: it renders into the agent's <ag>_cov.svh, part of the package.
            dropped = {
                "subenvs": bool(self.subenvs),
                "register_model": self.register_model is not None,
                "connections": bool(self.connections),
                # tests DEFAULTS to [test1] (simple-by-default) — fence only a
                # user-declared test list, i.e. anything but the untouched default.
                "tests": self.tests != [TestConfig(name="test1")],
                # analysis SCOREBOARDS are bench-layer (dropped by the vip path),
                # and a BARE coverage name is pure env routing (likewise dropped).
                # A RICH coverage entry is allowed: its covergroup content renders
                # into the agent package's <ag>_cov.svh, which the vip ships.
                "analysis.scoreboards": bool(
                    self.analysis is not None and self.analysis.scoreboards
                ),
                "analysis.coverage (bare names)": bool(
                    self.analysis is not None
                    and any(
                        all(m.agent != n for m in self.analysis.coverage_models)
                        for n in self.analysis.coverage
                    )
                ),
                "probes": bool(self.probes),
                "virtual_sequences": bool(self.virtual_sequences),
                "regress": self.regress is not None,
                "subenv_scoreboards": bool(self.subenv_scoreboards),
                "sim": self.sim is not None,
                "top_name": self.top_name != "tb_top",
                # (a parameterized VIP with two active agents was told to write it)
                "auto_virtual_sequences": not self.auto_virtual_sequences
                and not any(a.parameters for a in self.agents),
                "dut.unverified_ports": bool(self.dut.unverified_ports),
            }
            offending = sorted(k for k, v in dropped.items() if v)
            if offending:
                raise ValueError(
                    f"`kind: vip` emits only reusable agent packages + a manifest — "
                    f"these sections would be silently dropped from the output: "
                    f"{offending}. Move them to the consuming bench "
                    f"or the selftest (`kind: selftest`)."
                )
        agent_name_set = set(names)
        if self.analysis is not None and not self.subenvs:
            agent_names = set(names)
            for ag in self.analysis.coverage:
                if ag not in agent_names:
                    raise ValueError(
                        f"analysis.coverage references unknown agent '{ag}'."
                    )
            sb_names = [s.name for s in self.analysis.scoreboards]
            if len(sb_names) != len(set(sb_names)):
                raise ValueError("analysis.scoreboards names must be unique.")
            for s in self.analysis.scoreboards:
                if s.source not in agent_names:
                    raise ValueError(
                        f"analysis.scoreboards '{s.name}' references unknown "
                        f"source agent '{s.source}'."
                    )
                if s.monitor is not None and s.monitor not in agent_names:
                    raise ValueError(
                        f"analysis.scoreboards '{s.name}' references unknown "
                        f"monitor agent '{s.monitor}'."
                    )
                if s.monitor is not None and s.monitor == s.source:
                    raise ValueError(
                        f"analysis.scoreboards '{s.name}': monitor must differ from "
                        f"source (a two-stream scoreboard needs distinct in/out "
                        f"streams); omit monitor for a single-stream scoreboard."
                    )
                # match_key must name a field of the monitor (output) item, since
                # both the expected (predicted) and actual responses carry it; the
                # comparator keys on `longint'(<match_key>)`, so it must be a scalar
                # integral tag of at most 64 bits.
                if s.match_key is not None and s.monitor is not None:
                    mon = next(a for a in self.agents if a.name == s.monitor)
                    mk = next(
                        (
                            p
                            for p in mon.input_ports + mon.output_ports
                            if p.name == s.match_key
                        ),
                        None,
                    )
                    if mk is None:
                        raise ValueError(
                            f"analysis.scoreboards '{s.name}': match_key "
                            f"'{s.match_key}' is not a port of the monitor agent "
                            f"'{s.monitor}' (it must tag each response)."
                        )
                    if mk.struct is not None or mk.packed_dims is not None:
                        raise ValueError(
                            f"analysis.scoreboards '{s.name}': match_key "
                            f"'{s.match_key}' must be a scalar integral field, not a "
                            f"struct/packed array (it is cast to longint for keying)."
                        )
                    if mk.bit_width > 64:
                        raise ValueError(
                            f"analysis.scoreboards '{s.name}': match_key "
                            f"'{s.match_key}' is {mk.bit_width} bits; the key is a "
                            f"64-bit longint, so the tag must be <= 64 bits."
                        )
                # Windowed scoreboard: the boundary strobe must be a 1-bit OUTPUT port
                # of the source agent (predict() keys the per-window verdict off
                # `t.<boundary>`), and the reference model is SystemVerilog.
                if s.window is not None:
                    src = next(a for a in self.agents if a.name == s.source)
                    bport = next(
                        (p for p in src.output_ports if p.name == s.window.boundary),
                        None,
                    )
                    if bport is None:
                        raise ValueError(
                            f"analysis.scoreboards '{s.name}': window.boundary "
                            f"'{s.window.boundary}' is not an output port of source "
                            f"agent '{s.source}' (it must be the DUT strobe closing "
                            f"a window)."
                        )
                    if (
                        bport.bit_width != 1
                        or bport.struct is not None
                        or bport.packed_dims is not None
                    ):
                        raise ValueError(
                            f"analysis.scoreboards '{s.name}': window.boundary "
                            f"'{s.window.boundary}' must be a 1-bit scalar strobe."
                        )
                    if s.reference_model.language != "sv":
                        raise ValueError(
                            f"analysis.scoreboards '{s.name}': a windowed scoreboard "
                            f"needs a SystemVerilog reference model (the accumulate/"
                            f"verdict seams are SV); set reference_model.language: sv."
                        )
            # A two-stream scoreboard's predict() is SystemVerilog (DPI-C two-type
            # marshaling is not yet supported). With >=2 scoreboards each gets its
            # own typed predictor/comparator set (<dut>_<sbname>_*).
            for s in self.analysis.scoreboards:
                if s.monitor is not None and s.reference_model.language != "sv":
                    raise ValueError(
                        f"analysis.scoreboards '{s.name}': a two-stream scoreboard "
                        f"requires reference_model.language 'sv' (DPI-C two-type "
                        f"marshaling is not yet supported)."
                    )
            # The DPI bridge exists only on the SINGLE flat set: the multi-scoreboard
            # and instance/replica paths emit per-set SV predict() files and never
            # consult the language — accepting `c` there would be a silent no-op.
            c_sbs = [
                s
                for s in self.analysis.scoreboards
                if s.reference_model.language != "sv"
            ]
            if c_sbs and len(self.analysis.scoreboards) > 1:
                raise ValueError(
                    f"analysis.scoreboards '{c_sbs[0].name}': reference_model."
                    f"language 'c' needs the SOLE scoreboard (multi-scoreboard "
                    f"benches emit one SV predict() per set — the language would "
                    f"be silently ignored)."
                )
            if c_sbs and any(a.instances or a.replicas > 1 for a in self.agents):
                raise ValueError(
                    f"analysis.scoreboards '{c_sbs[0].name}': reference_model."
                    f"language 'c' is not supported with `instances`/`replicas` "
                    f"(those paths emit per-instance SV predict() files — the "
                    f"language would be silently ignored)."
                )
        if self.register_model is not None:
            if self.register_model.bus_agent not in {a.name for a in self.agents}:
                raise ValueError(
                    f"register_model.bus_agent references unknown agent "
                    f"'{self.register_model.bus_agent}'."
                )
            # The RAL front door drives reg.read()/write() items through the bus
            # agent's SEQUENCER — the same door tests[].sequence and vseq steps
            # guard: a responder's sequencer is owned by its forever responder
            # sequence, so RAL items there would clobber the computed responses and
            # the device would answer garbage while the bench reported PASS.
            ral_ag = next(
                a for a in self.agents if a.name == self.register_model.bus_agent
            )
            if ral_ag.replicas > 1:
                raise ValueError(
                    f"register_model.bus_agent '{ral_ag.name}' has `replicas: "
                    f"{ral_ag.replicas}`: the register model has one map, one "
                    f"adapter and one predictor, and a replicated agent has one "
                    f"sequencer per replica. Remove `replicas`, or the register "
                    f"model."
                )
            if not ral_ag.active:
                raise ValueError(
                    f"register_model.bus_agent '{ral_ag.name}' is passive: it has no "
                    f"sequencer, and register reads and writes are sent through it. "
                    f"Set `active: true` on it (for an agent of a VIP, in the VIP's "
                    f"configuration), or name the agent that drives the bus."
                )
            if ral_ag.is_responder and not ral_ag.is_proactive:
                raise ValueError(
                    f"register_model.bus_agent targets RESPONDER agent "
                    f"'{ral_ag.name}'. Its sequencer is owned by its forever "
                    f"responder sequence — RAL front-door items would clobber the "
                    f"computed responses, and the device would answer garbage while "
                    f"the bench reported PASS. Use an initiator (or `proactive: "
                    f"true` hybrid) agent as the register bus master."
                )
        # C3 — multi-instantiation (`instances`) is a focused slice: one parameterized
        # agent, instantiated N times, each with its own interface/DUT/scoreboard.
        # Checked before the parameterized-agent guards so its message wins.
        if any(a.instances for a in self.agents):
            if len(self.agents) != 1:
                raise ValueError(
                    "agent `instances` are supported only in a single-agent bench "
                    "(this slice) — the sole agent's VIP is reused at each instance."
                )
            if self.analysis is not None:
                raise ValueError(
                    "agent `instances` + `analysis` is not supported yet (each "
                    "instance already gets its own generated scoreboard)."
                )
            if self.layout != "flat":
                raise ValueError(
                    "agent `instances` currently require the default `layout: flat` "
                    "(the packaged layout does not yet thread per-instance "
                    "scoreboards)."
                )
        # C3 — a parameterized agent is not yet wired through every path. Fail closed
        # on the combinations that would generate a concrete (non-parameterized) width.
        param_agents = {a.name for a in self.agents if a.parameters}
        if param_agents:
            if self.reference_model.language != "sv":
                raise ValueError(
                    "a parameterized agent requires reference_model.language 'sv' "
                    "(DPI-C marshaling needs concrete field widths)."
                )
            for cm in self.coverage_models:
                if cm.agent in param_agents:
                    raise ValueError(
                        f"coverage_models on the parameterized agent '{cm.agent}' are "
                        f"not supported yet (covergroups need concrete widths)."
                    )
            if self.analysis is not None:
                for ag in self.analysis.coverage:
                    if ag in param_agents:
                        raise ValueError(
                            f"a parameterized agent ('{ag}') in analysis.coverage is "
                            f"not supported yet."
                        )
            if self.effective_virtual_sequences and not self.is_vip:
                raise ValueError(
                    "parameterized agents + virtual sequences are not supported yet "
                    "(the vseq classes are not parameterized) — set "
                    "auto_virtual_sequences: false or avoid vseqs."
                )
            if (
                self.register_model is not None
                and self.register_model.bus_agent in param_agents
            ):
                raise ValueError(
                    f"a parameterized register_model.bus_agent "
                    f"('{self.register_model.bus_agent}') is not supported yet "
                    f"(the RAL adapter/predictor need a concrete transaction type)."
                )
        if not (self.dut.reset or self.resets or self.dut.reset_active_low):
            raise ValueError(
                "`reset: {active_low: false}` is the polarity of a reset this DUT "
                "does not have (`dut.reset` is empty). Name the port in `dut.reset`, "
                "or remove the key."
            )
        if self.dut.external_reset:
            if not self.dut.reset:
                raise ValueError(
                    "`reset: {external: true}` requires dut.reset to name "
                    "the reset port."
                )
            if self.dut.reset == self.dut.clock:
                raise ValueError(
                    f"dut.external_reset: dut.reset '{self.dut.reset}' must differ "
                    f"from dut.clock (would create a duplicate interface port)."
                )
            port_names = {p.name for a in self.agents for _, p in a.all_ports}
            if self.dut.reset in port_names:
                raise ValueError(
                    f"`reset: {{external: true}}` is set but dut.reset "
                    f"'{self.dut.reset}' is an agent port. An external reset must "
                    f"not also be an agent port — remove it from the agent ports "
                    f"or drop `external: true`."
                )
        if self.dut.combinational and self.dut.external_reset:
            raise ValueError(
                "dut.combinational and `reset: {external: true}` are mutually "
                "exclusive (a combinational DUT has no reset)."
            )
        undriven = self.undriven_reset
        if undriven:
            raise ValueError(undriven)
        # M1 — multi-clock / multi-reset validation. A scalar `clock:` with no `resets:`
        # list is single-domain — the checks below run but pass trivially (one clock,
        # the synthesized/absent reset); the legacy tb_top path renders byte-identical.
        clock_names = [c.name for c in self.effective_clocks]
        if len(clock_names) != len(set(clock_names)):
            raise ValueError("clock names must be unique.")
        # (Mixed-unit sanity needs no cross-check here: ClockConfig rejects any
        # unknown unit at the leaf, so every unit that reaches the timescale math
        # is a known SI unit and the scaling is always defined.)
        resets = self.effective_resets
        reset_names = [r.name for r in resets]
        if len(reset_names) != len(set(reset_names)):
            raise ValueError("reset names must be unique.")
        clock_set = set(clock_names)
        for r in resets:
            if r.name in clock_set:
                raise ValueError(
                    f"reset '{r.name}' collides with a clock name — clock and reset "
                    f"nets share the tb_top namespace, so they must differ."
                )
            if r.clock is not None and r.clock not in clock_set:
                raise ValueError(
                    f"reset '{r.name}' names clock '{r.clock}', which is not a "
                    f"declared clock ({', '.join(clock_names)})."
                )
        reset_set = set(reset_names)
        # Under an explicit `resets:` list, dut.reset selects which declared domain
        # binds the DUT's reset port — a name outside the list would be silently
        # ignored (the multi-domain path reads only the list). NB dut.external_reset
        # is deliberately NOT constrained here: the multi path top-drives every
        # declared domain regardless, and the corpus legitimately carries both
        # spellings (examples set true; the minimal form leaves the default false).
        if self.resets and self.dut.reset and self.dut.reset not in reset_set:
            raise ValueError(
                f"dut.reset '{self.dut.reset}' is not one of the declared "
                f"`resets:` domains {sorted(reset_set)} — under a resets: list, "
                f"dut.reset selects which domain binds the DUT's reset port (it "
                f"would otherwise be silently ignored)."
            )
        self._check_dut_clock(clock_set)
        for a in self.agents:
            if a.clock is not None and a.clock not in clock_set:
                raise ValueError(
                    f"agent '{a.name}' names clock '{a.clock}', which is not a "
                    f"declared clock ({', '.join(clock_names)})."
                )
            if a.reset is not None and a.reset not in reset_set:
                raise ValueError(
                    f"agent '{a.name}' names reset '{a.reset}', which is not a "
                    f"declared reset ({', '.join(sorted(reset_set)) or 'none'})."
                )
        # The multi-domain tb_top wires clocks/resets as its own top-level nets, so an
        # agent port sharing a clock/reset net name would double-drive it. (Legacy path
        # allows an agent-driven reset port named `dut.reset` — so multi-domain only.)
        multi = self.multi_domain
        clock_ports = {n for n, _ in self.dut_clock_ports}
        if self.kind == "bench" and not self.subenvs and not multi:
            for a in self.agents:
                for _, p in a.all_ports:
                    if p.name in clock_ports:
                        raise ValueError(
                            f"agent '{a.name}' port '{p.name}' is also dut.clock — "
                            f"the testbench top drives that DUT port from the clock it "
                            f"generates, and would connect it twice. Remove the port "
                            f"from the agent, or correct dut.clock."
                        )
        if multi:
            if clock_ports & reset_set:
                raise ValueError(
                    f"dut.clock '{self.dut.clock}' is also the name of a reset domain "
                    f"— tb_top would connect that DUT port twice."
                )
            for a in self.agents:
                for _, p in a.all_ports:
                    if p.name in clock_ports - clock_set:
                        raise ValueError(
                            f"agent '{a.name}' port '{p.name}' is also dut.clock — "
                            f"tb_top would connect that DUT port twice. Remove it "
                            f"from the agent, or correct dut.clock."
                        )
            net_names = clock_set | reset_set
            for a in self.agents:
                for _, p in a.all_ports:
                    if p.name in net_names:
                        raise ValueError(
                            f"agent '{a.name}' port '{p.name}' collides with a "
                            f"clock/reset net of the same name — rename the port "
                            f"or the domain."
                        )
        # The multi-domain tb_top wires per-AGENT interfaces; it does not yet weave the
        # C3 multi-instantiation (`instances`) wiring. Reject the combo (fail-closed).
        if multi and any(a.instances for a in self.agents):
            raise ValueError(
                "multiple clock/reset domains combined with a multi-instantiated agent "
                "(`instances`) is not supported yet — use one clock domain per bench, "
                "or a single instance per agent."
            )
        if multi and self.subenvs:
            raise ValueError(
                "a subsystem (`subenvs`) bench must not declare top-level `clock:`/"
                "`resets:` lists — a composed clocked block carries its own clock/"
                "reset (the subsystem tb_top generates one per clocked leaf)."
            )
        # M1 — per-agent AGENT-DRIVEN reset ports. `reset_port` names one of the agent's
        # OWN input ports; it is the agent-driven (non-external) path, and combining it
        # with M1 clock/reset domain LISTS is a later slice (fail-closed).
        for a in self.agents:
            if a.reset_port is not None:
                if not any(p.name == a.reset_port for p in a.input_ports):
                    raise ValueError(
                        f"agent '{a.name}': reset_port '{a.reset_port}' is not one of "
                        f"its input ports."
                    )
                if self.dut.external_reset:
                    raise ValueError(
                        f"agent '{a.name}': reset_port is an AGENT-DRIVEN reset "
                        f"and cannot be combined with `reset: {{external: true}}` "
                        f"(an external reset is top-generated, not agent-driven)."
                    )
                if multi:
                    raise ValueError(
                        f"agent '{a.name}': reset_port combined with M1 `clock:`/"
                        f"`resets:` lists is not supported yet (single-clock only)."
                    )
            if a.reset_port_active_low is not None and a.reset_port is None:
                raise ValueError(
                    f"agent '{a.name}': reset_port_active_low requires reset_port."
                )
            # The sequences hold the reset released: `randomize() with {tr.rst_n==1}`.
            # A field that is not random stays 0 — released only when active high.
            held = self.agent_driven_reset(a)
            if held is None or not held.active_low or a not in self.stimulus_agents:
                continue
            port = next(p for p in a.input_ports if p.name == held.name)
            if not (port.randomize and port.rand_mode):
                key = "rand_mode" if port.randomize else "randomize"
                raise ValueError(
                    f"agent '{a.name}' drives the DUT's reset '{held.name}', which has "
                    f"`{key}: false`: its sequences hold the reset released through "
                    f"randomize(), and a field that is not random stays 0, so the "
                    f"first item would fail. Remove `{key}: false` — the reset is "
                    f"not left to chance."
                )
        # A FLAT bench binds EVERY agent's ports to ONE DUT instance, so two agents
        # sharing a port name would double-bind that DUT port (illegal SV). Per-instance
        # (C3 `instances`) and per-leaf (`subenvs`) benches give each a separate DUT and
        # are exempt (and a subenv top has no agents of its own).
        if not self.subenvs and not self.instance_views:
            owner: dict[str, str] = {}
            for a in self.agents:
                for _, p in a.all_ports:
                    if p.name in owner and owner[p.name] != a.name:
                        raise ValueError(
                            f"agents '{owner[p.name]}' and '{a.name}' both have a port "
                            f"'{p.name}' — the flat tb_top binds every agent port to "
                            f"one DUT port, so port names must be unique across agents "
                            f"(give them distinct names, or hand-wire the "
                            f"dut_connections pragma region)."
                        )
                    owner[p.name] = a.name
            # The DUT stub + tb_top thread only the PRIMARY (first) agent's parameters
            # (the module header uses agents[0]'s `#(...)`), so a NON-primary agent's
            # parameters — e.g. a `width_param` port — would reference an undeclared
            # parameter. A parameterized multi-agent flat bench is unmodeled here.
            for a in self.agents[1:]:
                if a.parameters:
                    raise ValueError(
                        f"agent '{a.name}': only the FIRST agent of a flat bench may "
                        f"be parameterized (the DUT stub + tb_top thread just primary "
                        f"agent's parameters) — reorder it first, or use `instances` / "
                        f"`subenvs`."
                    )
        # R1 — tests[].seeds is a REGRESS knob (per-test seed count in the matrix);
        # without a regress: block it renders nothing — a silently inert setting.
        if self.regress is None:
            seedy = [t.name for t in self.tests if t.seeds is not None]
            if seedy:
                raise ValueError(
                    f"tests {seedy} set `seeds`, but there is no `regress:` block — "
                    f"seeds is the per-test seed count in the regression matrix and "
                    f"renders nothing without one."
                )
        for cm in self.coverage_models:
            if cm.agent not in agent_name_set:
                raise ValueError(
                    f"coverage_models references unknown agent '{cm.agent}'."
                )
            # (two entries for one agent are refused by AnalysisConfig, bare or rich)
            # (No orphan wall needed since the analysis fold: a rich coverage
            # entry IS its own routing, so an unwired model is unrepresentable.)
            agent = next(a for a in self.agents if a.name == cm.agent)
            port_by_name = agent.coverable_fields
            for cp in cm.coverpoints:
                if cp.field not in port_by_name:
                    raise ValueError(
                        f"coverage_model[{cm.agent}]: coverpoint field '{cp.field}' is "
                        f"not a port of agent '{cm.agent}'."
                    )
                port = port_by_name[cp.field]
                if (
                    not cp.bins
                    and not cp.transitions
                    and cp.auto_bin_max is None
                    and not port.enum
                    and port.bit_width > 1
                ):
                    raise ValueError(
                        f"coverage_model[{cm.agent}]: coverpoint '{cp.field}' "
                        f"({port.bit_width} bits) needs explicit bins/transitions or "
                        f"an auto_bin_max (auto-partition is only for enum/1-bit "
                        f"fields)."
                    )
                if cp.auto_bin_max is not None and port.enum:
                    raise ValueError(
                        f"coverage_model[{cm.agent}]: coverpoint '{cp.field}' sets "
                        f"auto_bin_max on an enum field, where auto bins are "
                        f"one-per-label — it has no effect (simulators ignore it). "
                        f"Drop it, or add explicit bins."
                    )
                hi = (1 << port.bit_width) - 1
                legal_enum = set(port.enum.values()) if port.enum else None
                # Every binned value (bins + illegal + ignore + integer transition
                # endpoints) must be storable by the coverpoint: a declared enum
                # label for an enum field (others are silently dropped by the
                # simulator, OBINRGE), or within the width range for a plain field.
                checks: list[tuple[int, str]] = []
                for b in cp.all_bins:
                    checks += [(v, f"bin '{b.name}'") for v in b.all_values()]
                for trb in cp.transitions:
                    checks += [
                        (v, f"transition '{trb.name}'") for v in trb.int_endpoints()
                    ]
                for v, where in checks:
                    if legal_enum is not None:
                        if v not in legal_enum:
                            raise ValueError(
                                f"coverage_model[{cm.agent}]: {where} on enum field "
                                f"'{cp.field}' has value {v}, which is not a declared "
                                f"enum label (the simulator would silently drop it)."
                            )
                    elif not (0 <= v <= hi):
                        raise ValueError(
                            f"coverage_model[{cm.agent}]: {where} on '{cp.field}' has "
                            f"value {v} outside 0..{hi} ({port.bit_width} bits)."
                        )
        seqs_by_agent = {a.name: {s.name for s in a.sequences} for a in self.agents}
        for t in self.tests:
            if t.sequence is None:
                continue
            sel = t.sequence
            if sel.agent not in agent_name_set:
                raise ValueError(
                    f"test '{t.name}': sequence selector references unknown agent "
                    f"'{sel.agent}'."
                )
            if sel.name not in seqs_by_agent[sel.agent]:
                raise ValueError(
                    f"test '{t.name}': sequence '{sel.name}' is not a declared "
                    f"sequence of agent '{sel.agent}' (add it to "
                    f"agents[{sel.agent}].sequences)."
                )
            sel_agent = next(a for a in self.agents if a.name == sel.agent)
            if not sel_agent.active:
                raise ValueError(
                    f"test '{t.name}': sequence selector targets passive agent "
                    f"'{sel.agent}' — a passive agent builds no sequencer to run on."
                )
            sel_seq = next(s for s in sel_agent.sequences if s.name == sel.name)
            if sel.count is not None and sel_seq.kind == "nested":
                raise ValueError(
                    f"test '{t.name}': sequence '{sel.name}' is a nested "
                    f"sequence-of-sequences and has no item count to override — set "
                    f"count on its steps instead."
                )
            # The multi-instance test body (C3 `instances` / `count: N`) starts each
            # replica's DEFAULT sequence — it does not consult the selector, so the
            # selector would be validated and then silently dropped (the test would
            # run a different sequence than the one it names, and pass). Fail closed
            # until per-replica selection is a real feature.
            if sel_agent.instances or sel_agent.replicas > 1:
                raise ValueError(
                    f"test '{t.name}': a `sequence` selector is not supported on a "
                    f"multi-instance agent ('{sel.agent}' has "
                    f"{'`instances`' if sel_agent.instances else '`replicas` > 1'}) — "
                    f"the per-replica test body starts each replica's default "
                    f"sequence and would silently ignore the selector."
                )
        # C2 — virtual sequences
        agents_by_name = {a.name: a for a in self.agents}
        vseq_names: set[str] = set()
        for vs in self.virtual_sequences:
            if vs.name in vseq_names:
                raise ValueError(
                    f"virtual_sequences: duplicate vsequence name '{vs.name}'."
                )
            vseq_names.add(vs.name)
            if vs.name == "env_vseq_base":
                raise ValueError(
                    "virtual_sequences: 'env_vseq_base' is a reserved name."
                )
            for step in vs.body:
                ag_obj = agents_by_name.get(step.agent)
                if ag_obj is None:
                    raise ValueError(
                        f"vsequence '{vs.name}': step references unknown agent "
                        f"'{step.agent}'."
                    )
                if not ag_obj.active:
                    raise ValueError(
                        f"vsequence '{vs.name}': step targets passive agent "
                        f"'{step.agent}' — no sequencer is built for it."
                    )
                if ag_obj.is_responder and not ag_obj.is_proactive:
                    raise ValueError(
                        f"vsequence '{vs.name}': step targets RESPONDER agent "
                        f"'{step.agent}'. Its sequencer is owned by its forever "
                        f"responder sequence — a second sequence there would clobber "
                        f"the computed responses with this one's items, and the device "
                        f"would answer garbage while the bench reported PASS. (A "
                        f"`proactive: true` hybrid is exempt: its proactive items are "
                        f"meaningful, not garbage.)"
                    )
                valid_seqs = {s.name for s in ag_obj.sequences} | {
                    ag_obj.default_seq_name
                }
                if step.sequence not in valid_seqs:
                    raise ValueError(
                        f"vsequence '{vs.name}': step sequence '{step.sequence}' is "
                        f"not a library sequence of agent '{step.agent}' (nor its "
                        f"default '{ag_obj.default_seq_name}')."
                    )
        # A test's single-agent `sequence:` must not target a RESPONDER either — the
        # vseq guard above covered only virtual sequences.
        for t_ in self.tests:
            if t_.sequence is None:
                continue
            resp_ag = agents_by_name.get(t_.sequence.agent)
            if (
                resp_ag is not None
                and resp_ag.is_responder
                and not resp_ag.is_proactive
            ):
                raise ValueError(
                    f"test '{t_.name}': `sequence` targets RESPONDER agent "
                    f"'{t_.sequence.agent}'. Its sequencer is owned by its forever "
                    f"responder sequence — a second sequence there would clobber the "
                    f"computed responses, and the device would answer garbage while "
                    f"the bench reported PASS. (A `proactive: true` hybrid is exempt.)"
                )
        # A test may name an explicit vsequence or the auto-default (<project>_vseq).
        valid_vseqs = vseq_names | ({self.auto_vseq_name} - {None})
        if self.subenvs:
            # A subsystem top ALWAYS has `<top>_vseq` — the conductor of every block's
            # stimulus, whatever `auto_virtual_sequences` says and however many
            # boundary agents there are — so a test may always name it, and a
            # declared virtual sequence may not take its name (two classes, one
            # file: the declared ones are generated next to it, #126).
            top_vseq = f"{self.dut.name}_vseq"
            if top_vseq in vseq_names:
                raise ValueError(
                    f"virtual_sequences: '{top_vseq}' is the subsystem top's own "
                    f"virtual sequence (it starts every composed block's stimulus and "
                    f"is always generated) — give the declared one another name. "
                    f"Custom stimulus inside `{top_vseq}` goes in its "
                    f"`vseq_body_pre` / `vseq_body_post` pragma regions."
                )
            valid_vseqs.add(top_vseq)
            # (what `auto_virtual_sequences: false` leaves a test to start, and a
            # declared name that is another generated file's, are rules about the
            # bench that is generated: `_check_as_top`)
        for t in self.tests:
            if t.vseq is not None and t.vseq not in valid_vseqs:
                raise ValueError(
                    f"test '{t.name}': vseq '{t.vseq}' is not a declared vsequence."
                )
        # K0 — the GENERATED DPI-C bridge marshals each primary-agent field as a scalar
        # DPI arg (≤64-bit). That bridge is a convenience for a simple, pure,
        # per-transaction model; a real golden model is usually a LIBRARY and takes the
        # escape hatch instead (see the error text and docs/reference_model_seam.md).
        if self.reference_model.language == "c":
            # the agent the bridge is written for: the sole scoreboard's source
            # (#137 — the first agent's fields were checked, whatever `source` said)
            for _, p in self.sole_scoreboard_source.all_ports:
                if p.bit_width > 64:
                    raise ValueError(
                        f"reference_model.language='c': field '{p.name}' is "
                        f"{p.bit_width} bits, but the GENERATED DPI-C bridge marshals "
                        f"<=64-bit SCALARS by value.\n\n"
                        f"That bridge exists for a SIMPLE, PURE, PER-TRANSACTION model "
                        f"-- one `{self.dut.name}_predict(scalar, scalar, scalar*)`. A "
                        f"REAL golden model is usually a LIBRARY (byte streams, "
                        f"arrays, a handle you step), which does not fit it -- and "
                        f"does not need it.\n\n"
                        f"DO THIS INSTEAD (it works today): keep "
                        f"`reference_model.language: sv`, declare your library's own "
                        f'`import "DPI-C"` (add its package to `project.imports`, or '
                        f"use the tb_pkg `imports` pragma region), and call it from "
                        f"the `prediction_logic` pragma. The predictor is a CLASS, "
                        f"so it can hold state across transactions.\n\n"
                        f"Worked example: examples/hmac/ calls OpenTitan's `cryptoc` C "
                        f"library (open-array byte streams in, an 8-word digest out) "
                        f"exactly that way. See docs/reference_model_seam.md."
                    )
        # All TB-owned typedefs — port enums (`<port>_e`), packed structs
        # (`<port>_<path>_t`) and struct enum members (`<port>_<path>_e`) — share the
        # tb_pkg scope. Names are paths joined by '_', so distinct paths can collide
        # (port 'a' member 'b_c' vs member 'b' → 'c', both 'a_b_c_t'; two enum ports
        # 'op' → 'op_e' x2; a port enum 'hdr_cls' vs a struct member 'hdr'.'cls', both
        # 'hdr_cls_e'). A duplicate emits two conflicting typedefs → a compile error,
        # so reject it at config time.
        seen_td: dict[str, str] = {}
        for a in self.agents:
            for _, p in a.all_ports:
                names = [p.sv_type] if p.enum else []  # <port>_e
                names += [td["name"] for td in p.struct_typedefs]
                where = f"{a.name}.{p.name}"
                for nm in names:
                    if nm in seen_td:
                        raise ValueError(
                            f"TB-owned typedef '{nm}' (from {where}) collides with the "
                            f"one from {seen_td[nm]} — enum/struct typedef names are "
                            f"derived from port + member names and must be unique "
                            f"across the bench. Rename a port or member."
                        )
                    seen_td[nm] = where
        return self

    def coverage_model_for(self, agent_name: str) -> CoverageModel | None:
        """The coverage model targeting `agent_name`, if any (V1)."""
        return next((c for c in self.coverage_models if c.agent == agent_name), None)

    @property
    def regress_jobs(self) -> list[dict]:
        """R1 — every runnable ``+UVM_TESTNAME`` in this bench, with its seed count.

        The union of the declared ``tests:``, the RAL ``reg_test``, and one test per
        C5 ``csr_tests`` kind. Each entry is ``{name, seeds}``; ``seeds`` falls back
        to ``regress.seeds`` when the test does not override it.

        NB the RAL basic register test's CLASS is the bare ``reg_test`` — only its
        FILE is ``<dut>_reg_test.svh`` (see templates/reg_test.svh.j2). A testlist
        that assumes the ``<dut>_`` prefix here emits an unregistered test name and
        the run dies with a UVM factory error.
        """
        default_seeds = self.regress.seeds if self.regress else 1
        jobs = [{"name": t.name, "seeds": t.seeds or default_seeds} for t in self.tests]
        rm = self.register_model
        if rm is not None:
            if rm.reg_test:
                jobs.append({"name": "reg_test", "seeds": default_seeds})
            for csr in rm.csr_test_specs:
                jobs.append(
                    {
                        "name": f"{self.dut.name}_csr_{csr['kind']}_test",
                        "seeds": default_seeds,
                    }
                )
        return jobs

    @property
    def reg_bus_agent(self) -> AgentConfig | None:
        """The agent whose sequencer drives front-door register access."""
        if self.register_model is None:
            return None
        return next(
            (a for a in self.agents if a.name == self.register_model.bus_agent), None
        )

    @property
    def reg_coverage_counts_idle(self) -> bool:
        """Does `register_model.coverage` count the bus's idle cycles as accesses? The
        predictor takes every item of the bus agent's monitor, and without `emit_when:`
        that is one on every clock."""
        rm, bus = self.register_model, self.reg_bus_agent
        return bool(
            rm and rm.coverage and rm.use_predictor and bus and not bus.emit_when
        )

    @classmethod
    def from_yaml(
        cls, path: str | Path, _child: bool = False, _above: tuple[Path, ...] = ()
    ) -> ProjectConfig:
        """Load, validate and — for a subsystem — compose a configuration.

        `_child` is the loader's own: True for a block loaded BY a subsystem (the
        recursion below), with the files that load it in `_above`. The rules of
        `_check_as_top` are about the bench that is generated, so they run for the
        outermost configuration only."""
        path = Path(path)
        source = read_config_file(path)
        raw = source.data
        # F2' — resolve `from_vip` reference entries BEFORE validation so a
        # referenced agent is an ordinary agent for every downstream validator
        # (uniqueness, env wiring); the runtime marks (is_reference/ref_filelist,
        # which make the generator SKIP its source) are applied AFTER validation,
        # so they are never valid user input.
        ref_filelists: dict[str, VipRef] = {}
        if isinstance(raw, dict):
            ref_filelists = _resolve_vip_refs(raw, path.parent)
        if ref_filelists and (
            not isinstance(raw, dict) or raw.get("layout") != "packaged"
        ):
            raise ValueError(
                "consuming an agent by reference (`from_vip`) requires "
                "`layout: packaged` — the referenced VIP is an external package."
            )
        cfg = cls.model_validate(raw)
        cfg._source_path = path
        for a in cfg.agents:
            if a.name in ref_filelists:
                a.is_reference = True
                ref = ref_filelists[a.name]
                a.ref_filelist, a.ref_reset = ref.filelist, ref.reset
                a.ref_reset_active_low = ref.reset_active_low
                a.ref_drive_skew = ref.drive_skew
                for _, wire in a.all_ports:
                    if wire.name in ref.one_wire:
                        wire.width = 1  # what the VIP's interface has, not the type's
                if ref.one_wire:
                    many = len(ref.one_wire) > 1
                    cfg.load_notes.append(
                        f"agent '{a.name}': the VIP was generated by an older version, "
                        f"which gave the port{'s' * many} "
                        f"{', '.join(map(repr, ref.one_wire))} one wire"
                        f"{' each' * many}, though the `type:` has more bits. One wire "
                        f"is taken here too. Generate the VIP again: a port then has "
                        f"the width of its type, or one wire with `width: 1`."
                    )
        cfg.load_notes += cfg._unsized_types(_child)
        cfg.load_notes += cfg._outputs_called_reset(_child)
        cfg._check_vip_coverage()
        # a subsystem top's VIP resets are judged once its blocks are loaded: a
        # boundary agent takes its block's reset, or one that waits for theirs (#145)
        if not cfg.subenvs:
            cfg._check_vip_resets()
            cfg._check_knob_values_and_ports()
        # #132 — the gate is open for a bench that consumes a VIP, which the
        # validators could not see yet (the references are marked above)
        cfg._check_count_parameter()
        # H1 — resolve each child block config relative to this (top) file, then
        # cross-check the composition once all children are loaded.
        if cfg.subenvs:
            base = path.parent
            # A config path composed >=2 times is "shared" → its instances are
            # auto-namespaced (their classes would otherwise collide).
            paths = [(base / s.config).resolve() for s in cfg.subenvs]
            shared = {p for p in paths if paths.count(p) > 1}
            above = (*_above, path.resolve())
            for s, spath in zip(cfg.subenvs, paths):
                child = cls._load_block(s, base, above)
                cfg.load_notes += child.load_notes
                # H1 reuse — namespace this instance's classes (prefix the child's
                # dut/agent/interface/transaction/sequence names) so a config reused
                # more than once does not produce colliding class/file names.
                prefix = s.resolve_prefix(spath in shared)
                cfg.subenv_namespaces[s.name] = prefix
                if prefix:
                    if prefix == "uvm":
                        raise ValueError(
                            f"subenv '{s.name}': the prefix 'uvm' makes UVM's own "
                            f"class names of the block's (`uvm_sequence_item`). "
                            f"Give it another one with `namespace:`."
                        )
                    # Recurse over the WHOLE subtree so a reused subsystem's inner
                    # blocks are prefixed too (leaf → degenerates to the flat body).
                    _apply_namespace_prefix(child, prefix)
                # H1 param propagation — broadcast this instance's overrides to every
                # descendant agent that declares the parameter (a leaf reaches only
                # its own agents; a subsystem reaches its grandchildren).
                if s.params:
                    declared = {
                        p.name
                        for a in _all_descendant_agents(child)
                        for p in a.parameters
                    }
                    for k, v in s.params.items():
                        if k not in declared:
                            raise ValueError(
                                f"subenv '{s.name}': params override '{k}' is not a "
                                f"declared parameter of any agent in block "
                                f"'{child.original_dut_name or child.dut.name}' "
                                f"(declared: {sorted(declared)})."
                            )
                        for a in _all_descendant_agents(child):
                            for p in a.parameters:
                                if p.name == k:
                                    what = f"subenv '{s.name}': params: '{k}'"
                                    _check_fits_type(p.type, v, what)
                        _bake_param(child, k, v)
                cfg.subenv_configs[s.name] = child
            cfg.validate_subenv_composition()
            cfg._check_vip_resets()
            cfg._check_knobs()
            cfg._check_knob_values_and_ports()
        if not _child:
            cfg._check_as_top()
        # a block composed twice is read twice, and says it once
        cfg.load_notes = list(dict.fromkeys([*source.notes, *cfg.load_notes]))
        return cfg

    def _unsized_types(self, block: bool) -> list[str]:
        """A note per port whose `type:` cannot be sized from here (a type of a package,
        `logic [N-1:0]`) and that has no `width:`: the item has the whole type, and the
        interface and the DUT stub one wire. Not refused, because the type may be one
        bit. A VIP's ports are the VIP's to write. `block`: this file is a block of a
        composition, and the note says which."""
        whose = f"block '{self.dut.name}': " if block else ""
        return [
            f"{whose}agent '{a.name}', port '{p.name}': the width of `type: {p.type}` "
            f"cannot be read from it and `width:` is not written, so one wire is "
            f"generated. Write `width:`, the number of bits of the type (`width: 1` if "
            f"it has one)."
            for a in self.generated_agents
            for _, p in a.all_ports
            if p.type and "width" not in p.model_fields_set
        ]

    def _outputs_called_reset(self, block: bool) -> list[str]:
        """A note where the DUT drives a port called like the DEFAULT of `dut.reset`,
        which the file does not write: a reset synchronizer with an output `rst_n`. The
        bench is right (the port is connected as the output it is) and has no reset of
        its own; if the port is the DUT's reset after all, nobody drives it. A name
        that IS written contradicts the port, and is refused
        (`_check_passive_reset`)."""
        d = self.dut
        if self.kind != "bench" or self.subenvs or self.resets or d.combinational:
            return []
        if "reset" in d.model_fields_set or d.external_reset:
            return []
        whose = f"block '{d.name}': " if block else ""
        return [
            f"{whose}agent '{a.name}' lists '{d.reset}' under `outputs`, so the DUT "
            f"drives it, and it is also the name `dut.reset` has when it is not "
            f"written: this bench generates no reset. Name the DUT's reset input in "
            f"`dut.reset`, or write `dut.reset: ''` if it has none."
            for a in self.agents
            if d.reset in [p.name for p in a.output_ports]
        ]

    def _check_vip_coverage(self) -> None:
        """The collector of a VIP's agent is the VIP's own class: coverpoints written
        for it here were validated, and generated nowhere."""
        for cm in self.coverage_models:
            if any(a.name == cm.agent for a in self.referenced_agents):
                raise ValueError(
                    f"analysis.coverage: agent '{cm.agent}' comes from a VIP, and its "
                    f"collector '{cm.agent}_cov' is the VIP's own class: the "
                    f"coverpoints written here would not be generated. Write them in "
                    f"the VIP's configuration and generate the VIP again, and leave "
                    f"`coverage: [{cm.agent}]` here."
                )

    @classmethod
    def _load_block(
        cls, sub: SubenvConfig, base: Path, above: tuple[Path, ...]
    ) -> ProjectConfig:
        """Load the configuration of a composed block. What is wrong in it is said of
        the block, by name and file: the sentence alone (`At least one agent must be
        defined.`) read as a remark on the top's own file, which has an agent. A
        nested block's error passes through every level that composes it."""
        path = base / sub.config
        if path.resolve() in above:
            raise ValueError(
                f"subenv '{sub.name}': its configuration, {sub.config}, is the file "
                f"that composes it (or one further up): a bench cannot contain itself."
            )
        try:
            return cls.from_yaml(path, _child=True, _above=above)
        except FileNotFoundError:
            raise ValueError(
                f"subenv '{sub.name}': its configuration file {sub.config} does not "
                f"exist (looked for in {path.parent.resolve()}). `config:` is a path "
                f"relative to the file that composes the block."
            ) from None
        except ValidationError as exc:
            said = explain(exc, read_config_file(path), cls)
            raise ValueError(f"subenv '{sub.name}' ({sub.config}): {said}") from exc
        except (ValueError, OSError) as exc:
            raise ValueError(f"subenv '{sub.name}' ({sub.config}): {exc}") from exc

    def _check_vip_resets(self) -> None:
        """A VIP and its consumer must agree on the reset of the agent's interface.

        The VIP's `<agent>_if` is generated once, with the VIP: `(input clk)`, or
        `(input clk, input rst_n)` when the VIP has a top-driven reset — and then its
        driver and monitor WAIT for that reset. The CONSUMER instantiates the
        interface, by its own rules. Where the consumer has no top-driven reset to
        connect, the port floats: the bench elaborates with a warning and every
        sequence on that agent hangs. Nothing compared the two.

        A subsystem top can never agree with such a VIP — it is a combinational
        shell, with no reset of its own — and until #142 it did not have to: it
        compiled a copy of the agent it had regenerated in its own, reset-less,
        context. Now that the VIP's own source is what compiles, the mismatch is
        refused, for a flat consumer too.

        The other way round as well: a VIP whose interface takes NO reset, on a bench
        whose top drives one. tb_top instantiates every interface by its OWN rule —
        `.clk(clk), .rst_n(rst_n)` — so it names a port that `(input clk)` does not
        have, and connects the DUT's reset to `<first agent>_if_inst.rst_n`, which
        does not exist either: `generate` exited 0 on a bench that does not
        elaborate. And the VIP's driver and monitor, generated without a reset, do
        not wait for it.

        And by LEVEL, where the manifest says it: the VIP waits for the level its own
        configuration gave the reset (`reset_active_low`); on a bench of the other
        polarity its driver and monitor did not wait: they ran during the reset.

        And by NAME: a VIP generated with `rst_n`, on a bench whose reset is `arst_n`,
        got `.arst_n(arst_n)` on `(input clk, input rst_n)` — exit 0 again.

        What the interface takes is `ref_reset`: the manifest's `reset:` when it names
        a port, else the header of the interface the VIP generated next to it (a
        manifest names no port for an interface without one, and an older manifest
        names none at all). Neither readable: nothing is claimed. What the bench
        connects is `_interface_reset`, read off the template that writes the top.
        """
        for a in self.referenced_agents:
            if a.ref_reset is None:
                continue
            bench = self._interface_reset(a)
            if a.ref_reset == "":
                # a subsystem top connects only the clock of a reset-less VIP (#145)
                if bench is not None and not self.subenvs:
                    raise ValueError(
                        f"agent '{a.name}' comes from a VIP whose interface takes no "
                        f"reset, but this bench drives one ('{bench}') into every "
                        f"interface: tb_top would connect it to a port "
                        f"'{a.interface}' does not have, and the bench would not "
                        f"elaborate — nor would the VIP's driver and monitor wait for "
                        f"it. A VIP and its consumer must agree: generate the VIP with "
                        f"a top-driven reset (`dut.reset` and `reset: {{external: "
                        f"true}}` in its `kind: vip` config), or give this bench no "
                        f"reset."
                    )
                continue
            if self.subenvs:
                # #145 — the top connects the VIP's reset port to the reset of the
                # agent's domain (its block's, or the top's boundary reset), at the
                # level the VIP waits for: that level must be known.
                if self.agent_reset(a) is None:
                    raise ValueError(
                        f"agent '{a.name}' comes from a VIP whose interface takes a "
                        f"reset ('{a.ref_reset}'), and block '{a.block}' has none to "
                        f"give it: the port would float, and the VIP's driver and "
                        f"monitor wait for that reset. Name a block with a reset in "
                        f"`block:`, or leave `block:` out (the top then generates a "
                        f"reset of its own for its boundary agents)."
                    )
                if a.ref_reset_active_low is None:
                    raise ValueError(
                        f"agent '{a.name}' comes from a VIP whose interface takes a "
                        f"reset ('{a.ref_reset}'), and its manifest does not say "
                        f"whether that reset is active low (it was generated before "
                        f"quick-uvm 1.8.0). A subsystem top connects it to a reset of "
                        f"its own and must drive the level the VIP waits for: "
                        f"generate the VIP again."
                    )
                continue
            if bench is None:
                raise ValueError(
                    f"agent '{a.name}' comes from a VIP whose interface takes a reset "
                    f"('{a.ref_reset}'), but this bench has no top-driven reset to "
                    f"connect to it: the port would float, and the VIP's driver and "
                    f"monitor wait for that reset. A VIP and its consumer must agree: "
                    f"give this bench `reset: {{external: true}}` (the testbench top "
                    f"then drives the reset into every interface), or generate the "
                    f"VIP without one."
                )
            if bench != a.ref_reset:
                raise ValueError(
                    f"agent '{a.name}' comes from a VIP whose interface takes the "
                    f"reset '{a.ref_reset}', but this bench connects '{bench}' to it: "
                    f"tb_top would write `.{bench}({bench})` on an interface whose "
                    f"port is '{a.ref_reset}', and the bench would not elaborate. A "
                    f"VIP and its consumer must agree on the reset's name: name this "
                    f"bench's reset '{a.ref_reset}', or generate the VIP with "
                    f"`dut.reset: {bench}`."
                )
            r = None if self.is_selftest else self.agent_reset(a)
            low = r.active_low if r is not None else self.dut.reset_active_low
            if a.ref_reset_active_low is not None and a.ref_reset_active_low != low:
                raise ValueError(
                    f"agent '{a.name}' comes from a VIP that takes '{bench}' as active "
                    f"{'low' if not low else 'high'}, and in this bench it is active "
                    f"{'low' if low else 'high'}: the VIP's driver and monitor would "
                    f"run while the DUT is in reset. A VIP and its consumer must agree "
                    f"on the reset's level: give this bench's reset `active_low: "
                    f"{str(not low).lower()}`, or generate the VIP with `reset: "
                    f"{{external: true, active_low: {str(low).lower()}}}`."
                )

    def _interface_reset(self, agent: AgentConfig) -> str | None:
        """The reset the generated top connects on `agent`'s interface instance, by
        the template that writes it — or None when it connects none. `top.sv.j2`
        connects `agent_reset(agent)` (the single external reset, or the agent's
        entry of a reset list); `selftest_top.sv.j2` has no multi-domain path and
        connects `dut.reset` only when it is external; a subsystem top connects
        its boundary agent's domain reset (#145), at the VIP's level."""
        if self.subenvs:
            r = self.agent_reset(agent)
            return r.name if r is not None else None
        if self.is_selftest:
            d = self.dut
            return d.reset if d.external_reset and d.reset else None
        r = self.agent_reset(agent)
        return r.name if r is not None else None

    def _check_as_top(self) -> None:
        """Rules about the bench that is GENERATED — run by `from_yaml` for the
        outermost configuration only, never for a block loaded by a subsystem
        (whose `tests:` are not generated, and whose files join another bench's).

        Both were first written as ordinary validators, and so fired for a nested
        cluster loaded as a child: `auto_virtual_sequences: false` in a cluster's
        config made its PARENT fail to load, over a test that is never generated."""
        self._check_enum_value_names()
        self._check_passive_reset()
        self._check_num_items_read()
        self._check_clock_halves()
        self._check_drive_delays()
        if not self.is_vip:  # its width is the consumer's to set, and is asked there
            self._check_parameter_widths("")
        if self.subenvs:
            self._check_subsystem_top()
        self._check_clock_net_name()
        # after the above: a subsystem's own refusals say more about the same clash
        self._check_one_file_per_definition()
        if self.subenvs:
            self._check_composed_handles()
        elif self.is_vip:
            _refuse_hidden_classes(self._agent_scopes())
        else:
            self._check_bench_handles()

    def _check_clock_halves(self) -> None:
        """A clock of ONE unit of the bench's -timescale has no half: `clkgen` would
        write `#0`, a loop that never lets time advance. Asked of the bench that is
        generated, because a finer unit elsewhere in it makes the period longer in
        time units, and because a VIP or a combinational block generates no clock from
        its own `clock:`."""
        for who, c, period in self.generated_clocks:
            if period != 1:
                continue
            finer = [u for u in _UNIT_MAG if _UNIT_MAG[u] * 1000 == _UNIT_MAG[c.unit]]
            way_out = (
                f"Write the same clock in the next smaller unit: `period: 1000, "
                f"unit: {finer[0]}`"
                if finer
                else "Give it a longer period (`fs` is the smallest unit)"
            )
            others = [
                f"{whose or 'the clock of this file '}`period: {o.period * 1000}, "
                f"unit: {finer[0]}`"
                for whose, o, _ in self.generated_clocks
                if self.subenvs and finer and (whose, o) != (who, c)
            ]
            if others:
                way_out += (
                    f", and the other clocks of this composition with it, because "
                    f"composed blocks share one time unit: {'; '.join(others)}"
                )
            raise ValueError(
                f"{who}clock '{c.name}': a period of 1 {c.unit} cannot be generated: "
                f"the bench runs in whole {c.unit}, so half a period is no time at all "
                f"and the simulation would hang at time 0. {way_out}."
            )

    def _check_drive_delays(self) -> None:
        """An active agent drives its pins `#<n>` after the clock edge, and `<n>` must
        be inside the clock's period.

        A VIP's number was computed from the VIP's OWN clock and is compiled here under
        THIS bench's -timescale. At a period or more of the clock the agent runs on, the
        stimulus reaches the DUT a cycle or more late — under another unit, a thousand
        times later: never within the test, which then compares the pins' parked values
        and passes. Refused, as `drive_offset_pct: 0..99` does for an ordinary agent. A
        smaller number is right whatever its unit was, so units are not compared.

        The generated scripts compile with a precision of one unit, so the simulator
        rounds the delay: `#1.6` is 2, and in a period of 2 the pins change ON the next
        edge. The DUT takes them a clock late, and what the monitor reads at that edge
        is the simulator's to say: with one right DUT, Questa and VCS passed 41 vectors
        of 41 and Xcelium 2. Refused too, for a VIP and for an ordinary agent, on a
        clocked DUT. (Of a `kind: vip` itself it is a note: its consumers are asked.)

        A combinational block runs on the clock of the composition, and its interface is
        generated from the clock in the block's own file. A few periods late do no harm
        there, because inputs and outputs are sampled together; written in another unit
        it is hundreds of them, and the test ends before the first one.

        Nothing is asked of an agent that does not drive through the clocking block (a
        passive one, a `respond: combinational` one, one with outputs only), where the
        DUT drives the clock (its `period:` is only a hint), or of a VIP with an older
        manifest."""
        unit = self.subsystem_timescale_unit
        if self.subenvs:
            plain = not any(lv.clocked for lv in self.leaf_views)
        else:
            # a VIP has no DUT: the note is for the benches that take it
            plain = self.dut.combinational and not self.is_vip
        # (whose agent it is, the agent, its clock, that clock's period here, whether
        # the DUT it drives is combinational)
        asked: list[tuple[str, AgentConfig, ClockConfig, int, bool]] = [
            ("", a, self.agent_clock(a), self.agent_clock_period_ts(a), plain)
            for a in self.agents
        ]
        for lv in self.leaf_views if self.subenvs else []:
            block = lv.sv.cfg
            for a in block.agents:
                who = f"block '{'.'.join(lv.path)}': "
                # a combinational block sits on the top's clock, not on its own
                on = block if lv.clocked else self
                c = on.agent_clock(a) if lv.clocked else self.clock
                period = on.clock_period_ts(c)
                asked.append((who, a, c, period, not lv.clocked))
                own = block.agent_clock(a)  # what its interface is generated from
                late = own.drive_offset_pct * block.clock_period_ts(own) / 100
                if a.is_reference or lv.clocked or not a.active or late < 10 * period:
                    continue
                if a.is_zero_slack or not (a.input_ports or a.inout_ports):
                    continue
                raise ValueError(
                    f"{who}agent '{a.original_name or a.name}' drives its pins "
                    f"{late:g} {unit} after the clock edge (`output #{late:g}` in "
                    f"{a.interface}.sv, computed from the block's own `clock:`). The "
                    f"block is combinational, so it runs on the composition's clock "
                    f"'{c.name}', whose period is {period} {unit}: the stimulus would "
                    f"reach the DUT many cycles late, or never. Give clock "
                    f"'{own.name}' of the block's configuration the same `period: "
                    f"{c.period}, unit: {c.unit}`."
                )
        for who, a, c, period, combinational in asked:
            if c.observed or not a.active or a.is_zero_slack:
                continue
            if not (a.input_ports or a.inout_ports):
                continue  # nothing to drive
            name = a.original_name or a.name
            if not a.is_reference:
                skew, vip_unit = c.drive_offset_pct * period / 100, unit
            elif a.ref_drive_skew is not None:
                skew, vip_unit = a.ref_drive_skew
            else:
                continue
            if skew > period or (skew == period and not combinational):
                raise ValueError(
                    f"{who}agent '{name}' comes from a VIP whose interface drives its "
                    f"pins {skew} {vip_unit} after the clock edge (`output #{skew}` in "
                    f"{a.interface}.sv). This bench runs in {unit}, where that is "
                    f"{skew} {unit}: not less than the period of its clock "
                    f"'{c.name}', {period} {unit}, so the stimulus would reach the DUT "
                    f"a cycle or more late, or never. Generate the VIP again with a "
                    f"clock like this bench's (`clock: {{period: {c.period}, unit: "
                    f"{c.unit}}}` in its `kind: vip` configuration). A VIP for several "
                    f"benches takes the fastest clock of theirs."
                )
            # Pins that move ON the edge are late for a register. A combinational DUT is
            # sampled whole, inputs and outputs, just before the edge.
            if combinational or int(skew + 0.5) < period:
                continue
            if a.is_reference:
                way_out = (
                    "Give the clock in the VIP's own configuration a smaller "
                    "`drive_offset_pct` and generate the VIP again"
                )
            else:
                way_out = "Give the clock a smaller `drive_offset_pct`"
                finer = [
                    u for u in _UNIT_MAG if _UNIT_MAG[u] * 1000 == _UNIT_MAG[c.unit]
                ]
                # composed blocks share one unit, and so do a VIP and its consumer
                if finer and not self.subenvs and not self.is_vip:
                    way_out += (
                        f", or write it in a finer unit (`period: {c.period * 1000}, "
                        f"unit: {finer[0]}`)"
                    )
            said = (
                f"{who}agent '{name}' drives its pins {skew:g} {unit} after the edge "
                f"of clock '{c.name}' (`output #{skew:g}` in {a.interface}.sv). The "
                f"bench runs in whole {unit}, so that is {period} {unit}, a full "
                f"period: the pins would change on the next edge, where the DUT takes "
                f"them one clock late and what the monitor reads depends on the "
                f"simulator (a right DUT fails in Xcelium). {way_out}."
            )
            if not self.is_vip:
                raise ValueError(said)
            # its own clock runs nothing: each bench that takes the VIP is asked
            self.load_notes.append(
                f"{said} A bench with such a clock and a clocked DUT refuses this VIP; "
                f"one with a slower clock takes it."
            )

    def _check_parameter_widths(self, path: str) -> None:
        """The rules about a port's width, for a port whose width is a parameter: they
        ask the value the parameter has in THIS bench — its default, what an instance
        sets, or a subsystem's `params`. Asked of every level when the bench is
        generated, because a block's own file does not know the last. (A width below 1
        only stands for "to be set", and says nothing.) `path` is where this level is,
        for the messages: "" for the top, else its subenv names."""
        where = f"in '{path}': " if path else ""

        def ask(a: AgentConfig, name: str, most: int, what: str, why: str) -> None:
            fields = {**a.driven_fields, **{q.name: q for q in a.output_ports}}
            port = fields.get(name)
            if port is None or not port.width_param:
                return  # a fixed width was asked where the key is declared
            width = max(a.real_widths(port))
            if width > most:
                raise ValueError(
                    f"{what} is {width} bits (`{port.width_param}` is {width} in this "
                    f"bench) — {why}."
                )

        for a in self.agents:
            who = f"{where}agent '{a.name}': "
            strobe = "it must be 1 bit, a qualifier the bench tests as true or false"
            for key in "emit_when", "request_valid", "request_ready":
                name = getattr(a, key)
                if name is not None:
                    ask(a, name, 1, f"{who}{key}='{name}'", strobe)
            if a.reorder_by is not None:
                what = f"{who}reorder_by='{a.reorder_by}'"
                why = "too wide for the per-ID pick, keep it <= 31"
                ask(a, a.reorder_by, 31, what, why)
            for name, val in a.idle.items():
                port = a.driven_fields[name]
                width = min(a.real_widths(port))
                if port.width_param and 1 <= width < val.bit_length():
                    raise ValueError(
                        f"{who}idle value {val} for port '{name}' does not fit its "
                        f"{width}-bit width (`{port.width_param}` is {width} in this "
                        f"bench)."
                    )
        for s in self.analysis.scoreboards if self.analysis else []:
            who = f"{where}analysis.scoreboards '{s.name}': "
            by_name = {a.name: a for a in self.agents}
            source = by_name.get(s.source)
            monitor = by_name.get(s.monitor) if s.monitor is not None else None
            if s.window is not None and source is not None:
                name = s.window.boundary
                what = f"{who}window.boundary '{name}'"
                ask(source, name, 1, what, "it must be a 1-bit strobe")
            if s.match_key is not None and monitor is not None:
                why = "the key is a 64-bit longint, so the tag must be <= 64 bits"
                what = f"{who}match_key '{s.match_key}'"
                ask(monitor, s.match_key, 64, what, why)
        for c in self.connections:
            ends = [self._connection_port(c.src, True)]
            ends.append(self._connection_port(c.dst, False))
            src, dst = (a.real_widths(p)[0] for a, p in ends)
            if src != dst and min(src, dst) >= 1:
                said = [
                    f"`{p.width_param}` of '{ref}' is {w}"
                    for (_, p), ref, w in zip(ends, (c.src, c.dst), (src, dst))
                    if p.width_param
                ]
                raise ValueError(
                    f"{where}connection '{c.src}' -> '{c.dst}': width mismatch "
                    f"({src}-bit output driving a {dst}-bit input; "
                    f"{', '.join(said)} in this bench) — would silently truncate/pad."
                )

        for name, level in self.subenv_configs.items():
            level._check_parameter_widths(f"{path}.{name}" if path else name)

    def _connection_port(
        self, ref: str, drives: bool
    ) -> tuple[AgentConfig, PortConfig]:
        """The port at one end of a (validated) connection, and its agent. A block
        drives a wire from its `outputs`, a boundary agent from its `inputs`."""
        boundary = self._boundary_endpoint(ref)
        if boundary is not None:
            agents, name = [boundary[0]], boundary[1]
        else:
            _, name, cfg = self._resolve_endpoint(ref, "connection")
            agents = cfg.agents
        return next(
            (a, p)
            for a in agents
            for p in (
                a.input_ports if (boundary is not None) == drives else a.output_ports
            )
            if p.name == name
        )

    def _check_clock_net_name(self) -> None:
        """A single clock's `name` is a net of tb_top: refused when the top declares
        an instance or another net by that name (two declarations of one name). The
        default `clk` is never asked — nothing generated has it."""
        net = self.clock.name
        if self.clocks or net == "clk" or self.is_vip:
            return
        taken: dict[str, str] = {}
        for a in self.agents:
            if not (a.instances or a.replicas > 1):
                taken[f"{a.interface}_inst"] = f"the interface of agent '{a.name}'"
        if self.subenvs:
            if not self.has_shared_clock:
                return  # every block has its own clock: the top's is not generated
            br = self.boundary_reset
            if br is not None:
                taken[br.name] = "the reset of the boundary agents"
            for lv in self.leaf_views:
                taken[f"{lv.pathname}_dut"] = f"the DUT of block '{lv.pathname}'"
                for a in lv.agents:
                    taken[f"{lv.pathname}_{a.interface}_inst"] = (
                        f"an interface of block '{lv.pathname}'"
                    )
                if lv.probes:
                    taken[lv.probe_inst] = (
                        f"the probe interface of block '{lv.pathname}'"
                    )
                if lv.clocked:
                    taken[lv.clock_net] = f"the clock of block '{lv.pathname}'"
                    taken[f"ck_{lv.clock_net}"] = (
                        f"the clock generator of block '{lv.pathname}'"
                    )
                    if lv.reset_net:
                        taken[lv.reset_net] = f"the reset of block '{lv.pathname}'"
        elif self.kind == "bench":
            for iv in self.instance_views:
                taken[iv.if_inst] = f"the interface of instance '{iv.name}'"
                if iv.agent.instances:
                    taken[iv.dut_inst] = f"the DUT of instance '{iv.name}'"
            if not any(a.instances for a in self.agents):
                taken["dut_inst"] = "the DUT"
            if self.probes:
                taken["probe_if"] = "the probe interface"
        if net in taken:
            raise ValueError(
                f"clock '{net}': `clock.name` is the clock's net in {self.top_name}, "
                f"where {taken[net]} already has that name. Give the clock another "
                f"name."
            )

    def _check_num_items_read(self) -> None:
        """A test's `num_items` is the count of the DEFAULT sequences. A test that
        starts a library sequence, or a virtual sequence made of them only, starts
        none: `num_items: 1000` beside `sequence: {name: burst}` sent burst's own
        count, passed, and said nothing.

        The default written out (100) is let through: a dumped configuration has
        it. Asked of the generated bench only — a composed block's tests are not
        generated, and the first one's count is what its default sequence sends
        under the parent's top sequence."""
        nested = {
            (a.name, s.name)
            for a in self.agents
            for s in a.sequences
            if s.kind == "nested"
        }
        for t in self.tests:
            if t.num_items == 100:
                continue
            n = t.num_items
            vs = self._library_vseq(t)
            if t.sequence is not None:
                seq = t.sequence
                where = f"`sequence: {seq.name}`"
                if seq.count is not None:
                    fix = f"this test sends `sequence.count`, {seq.count}"
                elif (seq.agent, seq.name) in nested:
                    fix = (
                        "for the number of items, set `count` on the steps of that "
                        "nested sequence"
                    )
                else:
                    fix = (
                        f"for the number of items, write `sequence: {{agent: "
                        f"{seq.agent}, name: {seq.name}, count: {n}}}`"
                    )
            elif vs is not None:
                where = f"`vseq: {t.vseq}`, whose steps are all library sequences"
                fix = "for the number of items, set `count` on those sequences"
                if any((s.agent, s.sequence) in nested for s in vs.body):
                    fix += " (on the steps of a nested one)"
            else:
                continue
            raise ValueError(
                f"test '{t.name}': `num_items: {n}` is not read next to {where} — "
                f"it is the count of the default sequences, and the generated test "
                f"starts none. Remove it" + (f"; {fix}. " if n else ". ") + "(As a "
                "block of a subsystem, the default sequence sends the count of the "
                "first test that starts it: write it on such a test.)"
            )

    def _check_passive_reset(self) -> None:
        """The DUT's reset is a port of an agent, and of none that DRIVES it: a passive
        agent has no driver, and an `outputs` port is one the DUT drives. The top then
        generates no reset, because an agent declares the port — so the DUT was
        connected to a line nobody assigns, and a run that never reset it ended green.

        A bench whose agents are all passive first (its tests used to start a sequence
        on a null sequencer, and wait now); then the usual pair, an agent that drives
        beside one that watches, where the watching one lists the reset too.

        An `inouts` port with a `pullup` is held by it, and left alone beside an active
        agent. Asked of the generated bench only: the same block composed in a subsystem
        may take that port from another block (`_check_composed_resets`)."""
        d = self.dut
        if self.subenvs:
            self._check_composed_resets()
        if self.kind != "bench" or self.subenvs:
            return
        if not d.reset or d.external_reset or d.combinational or self.resets:
            return
        for owner in self.agents:
            port = owner.reset_port or d.reset
            inputs = [p.name for p in owner.input_ports]
            outputs = [p.name for p in owner.output_ports]
            alone = self.passive_only and port in [
                p.name for kind, p in owner.all_ports if kind != "output"
            ]
            remove = (
                f"Remove `reset_port` and the port '{port}' from the agent"
                if owner.reset_port
                else f"Remove '{port}' from the agent's ports"
            )
            top = "(the testbench top then generates the reset)"
            if alone or (port == d.reset and port in inputs and not owner.active):
                agents = "agent"
                if self.passive_only and len(self.agents) > 1:
                    agents = "agent, as every agent of this bench,"
                raise ValueError(
                    f"the DUT's reset is driven by nobody: '{port}' is a port of agent "
                    f"'{owner.name}', and that {agents} is passive — a passive "
                    f"agent has no driver, so the port would float through every test. "
                    f"{remove} {top}, or make the agent that should drive it active."
                )
            # an output called like the default is the DUT's (`_outputs_called_reset`)
            if d.reset in outputs and "reset" in d.model_fields_set:
                raise ValueError(
                    f"{_reset_as_output(d.reset, owner.name, remove, top)} (its "
                    f"sequences then drive it). {_NOT_THE_RESET}"
                )
            line = next((p for p in owner.inout_ports if p.name == d.reset), None)
            if line is not None and not owner.active and not line.pullup:
                raise ValueError(_undriven_line(d.reset, owner.name, remove, top))

    def _check_composed_resets(self) -> None:
        """`_check_passive_reset` for the blocks of a composition, at every depth. A
        block's DUT takes its reset from the interface of the agent that lists it (port
        names are unique in a block, so that is one agent), and here a `connections:`
        entry of any level may feed that input."""
        fed = {c["dst"] for c in self.all_resolved_connections}
        for lv in self.leaf_views:
            cfg, path = lv.sv.cfg, ".".join(lv.path)
            d, port = cfg.dut, cfg.dut.reset
            if not port or d.external_reset or d.combinational or cfg.resets:
                continue
            for a in cfg.agents:
                name = a.original_name or a.name
                kind, p = next(
                    ((k, p) for k, p in a.all_ports if p.name == port), ("", None)
                )
                remove = f"Remove '{port}' from the agent's ports in the block's file"
                top = "(the testbench top then generates the reset)"
                if p is None or (a.active and kind != "output"):
                    continue
                if kind == "inout":
                    if p.pullup:
                        continue
                    raise ValueError(
                        f"block '{path}': {_undriven_line(port, name, remove, top)}"
                    )
                if kind == "output":
                    if "reset" not in d.model_fields_set:
                        continue  # the DUT's own output (`_outputs_called_reset`)
                    raise ValueError(
                        f"block '{path}': "
                        f"{_reset_as_output(port, name, remove, top)}: an active agent "
                        f"then drives it, and a passive one takes it from a "
                        f"`connections:` entry. {_NOT_THE_RESET}"
                    )
                if f"{lv.pathname}_{a.interface}_inst.{port}" in fed:
                    continue
                raise ValueError(
                    f"block '{path}': the DUT's reset is driven by nobody: '{port}' is "
                    f"an input of agent '{name}', which is passive and has no driver, "
                    f"and no `connections:` entry feeds it. {remove} {top}, or connect "
                    f"it (`connections: [{{from: <block>.<port>, to: {path}.{port}}}]`)"
                    f", or make the agent active."
                )

    def _check_subsystem_top(self) -> None:
        """What `_check_as_top` asks of a subsystem top only."""
        top_vseq = f"{self.dut.name}_vseq"
        # `auto_virtual_sequences: false` means here what it means on a flat bench:
        # a test that names nothing starts the default sequence of the first agent
        # that sends stimulus, not the automatic virtual sequence. On a subsystem
        # top that agent is a BOUNDARY agent; with none there is nothing for such a
        # test to start (#141: the key used to be accepted and ignored — every
        # test started `<top>_vseq`).
        if not self.auto_virtual_sequences and self.stimulus_primary is None:
            idle = [t.name for t in self.tests if t.vseq is None and t.sequence is None]
            if idle:
                raise ValueError(
                    f"`auto_virtual_sequences: false` on a subsystem top leaves "
                    f"test{'s' if len(idle) > 1 else ''} {idle} with nothing to "
                    f"start: a test that names no `vseq:` / `sequence:` then "
                    f"starts the first boundary agent's default sequence, and "
                    f"this top has no active boundary agent. Name `vseq: "
                    f"{top_vseq}` on the test (the composed blocks' stimulus), or "
                    f"leave `auto_virtual_sequences` on."
                )
        # A declared virtual sequence is a FILE now (#126), in the one flat folder
        # the whole composition is generated into. Named like anything else that is
        # generated there — a block's own virtual sequence, a test, the top's env, a
        # sequence — its file replaced the other one: exit 0, a `.bak`, and two
        # packages including one class. The names are the generator's to know, so
        # it is asked (a local import: the generator imports this module).
        if self.virtual_sequences:
            from .generator import Generator

            others: dict[str, int] = {}
            for spec in Generator(self).files_to_generate():
                stem = Path(spec.output).stem
                others[stem] = others.get(stem, 0) + 1
            for vs in self.virtual_sequences:
                if others.get(vs.name, 0) > 1:
                    raise ValueError(
                        f"virtual_sequences: '{vs.name}' is also the name of another "
                        f"generated file of this composition (a test, a class of the "
                        f"top's or of a boundary agent's, or something a composed "
                        f"block generates — its own virtual sequence, a sequence). "
                        f"The whole composition is generated into one folder and "
                        f"compiled into one name space: give the virtual sequence a "
                        f"name of its own."
                    )

    def _check_one_file_per_definition(self) -> None:
        """Two definitions of one name are ONE generated file (#129, #138): the
        second was written over the first, exit 0. Which names those are is the
        generator's to know, so it is asked — `Generator.definition_clash` has the
        rule — rather than a second list kept here (a local import: the generator
        imports this module). Asked at load so that every command that loads a
        configuration refuses what `generate` would.

        Only that question is asked here. Listing the files can fail for a reason
        of its own — a refusal `generate` has always made (a Bender manifest on a
        packaged bench), a file it reads, a defect — and none of those is this
        rule's to report, or to move from `generate` to `resolve`: `generate_all`
        asks again, and says it there."""
        from .generator import Generator

        gen = Generator(self)
        try:
            specs = gen.files_to_generate()
        except Exception:  # see above: `generate` reports it, where it always did
            return
        clash = gen.definition_clash(specs)
        if clash is not None:
            raise ValueError(clash)

    def _check_enum_value_names(self) -> None:
        """The value names of two `enum`s that land in one scope must differ
        (#130).

        A port's `enum:` is a `typedef enum { NAME = v, … } <port>_e;` in the
        agent's item file, and the names of an enum's values are declared in the
        scope the typedef is in — the package. Two enums there that share a value
        name are a duplicate declaration: exit 0, and `*E,DUPIDN` on each shared
        name. Which enums share a package is the layout's: in a flat bench all of
        them (every agent's item is in `<dut>_tb_pkg`), in `layout: packaged` — and
        in a block composed by a subsystem, whatever its own layout — those of ONE
        agent (each agent has a package of its own, so two agents may use the same
        names). An output's enum is a typedef too; an inout gets none. The enum
        members of a `struct:` port are typedefs of the same package.

        The probes' covered enums are typedefs of another scope — the probe
        monitor's CLASS, one per probed block of a composition — where the same holds
        among them (a probe's names may repeat an agent's: the class scope hides the
        package's).

        A rule about the bench that is generated, hence here: a flat block that a
        subsystem composes is generated per agent, and must not be refused for
        names that meet only when it is generated alone.
        """

        def of_agent(a: AgentConfig) -> list[_EnumTypedef]:
            if a.is_reference:
                return []  # the VIP's source, in the VIP's package: not ours
            out: list[_EnumTypedef] = []
            for kind, p in a.all_ports:
                if kind == "inout":
                    continue
                where = f"agent '{a.name}', port '{p.name}'"
                if p.enum:
                    out.append((where, p.sv_type, p.enum, a.name))
                out += [
                    (where, td["name"], td.get("labels") or {}, a.name)
                    for td in p.struct_typedefs
                ]
            return out

        if self.subenvs:
            scopes = [of_agent(a) for a in _all_descendant_agents(self)]
        elif self.layout == "packaged":
            scopes = [of_agent(a) for a in self.agents]
        else:
            scopes = [[td for a in self.agents for td in of_agent(a)]]
        # the probe monitor: the bench's own, or one per probed block
        of_block = [
            (f"block '{'.'.join(v.path)}', ", v.probes) for v in self.leaf_views
        ]
        for whose, probes in of_block or [("", self.probes)]:
            covered = [p for p in probes if p.coverage]
            scopes.append(
                [
                    (f"{whose}probe '{p.name}'", f"{p.name}_e", p.enum, "")
                    for p in covered
                    if p.enum
                ]
                + [
                    (
                        f"{whose}probe '{p.name}'",
                        td["name"],
                        td.get("labels") or {},
                        "",
                    )
                    for p in covered
                    for td in p.struct_typedefs
                ]
            )
        for scope in scopes:
            made = {td[1]: td[0] for td in scope}  # the typedefs are names there too
            for where, td_name, labels, _ in scope:
                for label in labels:
                    if label in made:
                        raise ValueError(
                            f"enum value '{label}' of {where} (`{td_name}`) has the "
                            f"name of the typedef that is generated for "
                            f"{made[label]}, in the same scope: the bench would not "
                            f"compile. Rename the value."
                        )
            seen: dict[str, _EnumTypedef] = {}
            for td in scope:
                where, td_name, labels, agent = td
                for label in labels:
                    prev = seen.setdefault(label, td)
                    if prev is td:
                        continue
                    # another layout helps only where two AGENTS meet
                    own = (
                        " — or use `layout: packaged`, where each agent has a "
                        "package of its own"
                        if agent and prev[3] and prev[3] != agent
                        else ""
                    )
                    place = "package" if agent else "class (the probe monitor)"
                    raise ValueError(
                        f"enum value name '{label}' is declared twice in one "
                        f"{place}: by {prev[0]} (`{prev[1]}`) and by {where} "
                        f"(`{td_name}`). The value names of an `enum:` are "
                        f"declared in the scope its typedef is generated into, so "
                        f"two enums there cannot share one (the bench would not "
                        f"compile). Give the two values different names, for "
                        f"instance prefixed with the port's{own}."
                    )

    @property
    def is_vip(self) -> bool:
        """F2' — a VIP-only generation (packages + manifest, no DUT/env/bench)."""
        return self.kind == "vip"

    @property
    def is_selftest(self) -> bool:
        """F2' — a DUT-less bench that exercises the VIP against itself."""
        return self.kind == "selftest"

    @property
    def generated_agents(self) -> list[AgentConfig]:
        """F2' — the agents whose SOURCE this bench emits: all agents minus the ones
        consumed BY REFERENCE (is_reference, wired from an external VIP). Every
        per-agent source loop iterates THIS, not `agents`, so a referenced agent is
        wired (it stays in `agents`) but never regenerated. With no refs the two are
        identical (byte-identical)."""
        return [a for a in self.agents if not a.is_reference]

    @property
    def referenced_agents(self) -> list[AgentConfig]:
        """F2' — the agents consumed by reference (wired, not generated)."""
        return [a for a in self.agents if a.is_reference]

    @property
    def coverage_models(self) -> list[CoverageModel]:
        """V1 — the rich coverage entries (covergroup content), hoisted from
        `analysis.coverage` (a computed view; the knob lives on the entries).
        An orphaned model is impossible by construction — a rich entry is its
        own routing."""
        return self.analysis.coverage_models if self.analysis is not None else []

    @property
    def reference_model(self) -> ReferenceModelConfig:
        """K0 — the effective SINGLE-flat-scoreboard reference-model config (the
        only shape where `language: c` generates the DPI bridge; every other shape
        is SV-only, fenced in validate_agents). Reads the sole explicit
        `analysis.scoreboards` entry's config; the implicit-scoreboard / multi-sb /
        composition cases get the default SV seam. A computed view — the knob
        itself lives ON the scoreboard entry."""
        sole = self.sole_flat_scoreboard
        return sole.reference_model if sole is not None else ReferenceModelConfig()

    @property
    def sole_flat_scoreboard(self) -> ScoreboardSpec | None:
        """The ONLY declared scoreboard of a bench that is not a subsystem top, or
        None (no `analysis:`, several scoreboards, a composition). It is the shape
        that generates the single `<dut>_*` scoreboard set."""
        if (
            self.analysis is not None
            and not self.subenvs
            and len(self.analysis.scoreboards) == 1
        ):
            return self.analysis.scoreboards[0]
        return None

    @property
    def sole_scoreboard_source(self) -> AgentConfig:
        """The agent whose item the single scoreboard set is typed with when it is
        single-stream: the sole scoreboard's `source`, and the first agent where
        there is no such scoreboard (the implicit one is wired to the first agent).

        #137 — the generator took the first agent for a declared scoreboard too,
        whatever its `source` said, while the env connected the source agent."""
        sole = self.sole_flat_scoreboard
        if sole is not None:
            for a in self.agents:
                if a.name == sole.source:
                    return a
        return self.agents[0]

    @property
    def primary_agent(self) -> AgentConfig:
        """The first agent — used as default for scoreboard/coverage wiring."""
        return self.agents[0]

    @property
    def stimulus_agents(self) -> list[AgentConfig]:
        """Active agents the TEST may start a sequence on.

        A responder's sequencer is OWNED by its forever responder sequence. If the test
        also started a stimulus sequence there, both would feed the same driver and the
        random items would clobber the computed responses — a bench that looks like it
        passes while the device answers garbage. So responders are excluded — EXCEPT a
        HYBRID (`proactive: true`), whose proactive items are meaningful (an
        alert-sender raising alerts), not garbage: it serves the DUT AND initiates, and
        UVM arbitrates its responder sequence against the test's proactive one.
        """
        return [a for a in self.active_agents if (not a.is_responder) or a.is_proactive]

    def subsystem_test_start(self, test: TestConfig) -> tuple[str, str]:
        """What a test of a SUBSYSTEM top starts: (the sequence class, the sequencer
        it is started on, as the test spells it).

        The flat bench's order (test.svh.j2): the test's `vseq:` — a declared
        virtual sequence, or `<top>_vseq` by name; else its `sequence:`, one library
        sequence of a boundary agent; else `<top>_vseq`, the conductor of every
        block's stimulus; and with `auto_virtual_sequences: false`, the default
        sequence of the first boundary agent that sends stimulus. With no such
        agent the top sequence is all there is (`_check_as_top` refuses that for
        the bench that is generated).

        ONE rule, read by `subenv_top_test.svh.j2` and by `resolved()`: until #141
        every test started `<top>_vseq` whatever it named, and nothing said so.
        """
        if test.vseq is not None:
            return test.vseq, "e.vsqr"
        if test.sequence is not None:
            return test.sequence.name, f"e.{test.sequence.agent}_agnt.sqr"
        primary = self.stimulus_primary
        if self.auto_virtual_sequences or primary is None:
            return f"{self.dut.name}_vseq", "e.vsqr"
        return primary.default_seq_name, f"e.{primary.name}_agnt.sqr"

    @property
    def stimulus_primary(self) -> AgentConfig | None:
        """The agent a single-agent test starts its sequence on. NOT `agents[0]` — that
        may be a responder, and starting stimulus there would clobber the computed
        responses with random items (the device would answer garbage while the bench
        reported PASS)."""
        return self.stimulus_agents[0] if self.stimulus_agents else None

    @property
    def default_seq_tests(self) -> list[TestConfig]:
        """#132 — the tests that may start a default sequence: those that do not
        select a library sequence (`sequence:`), which takes its own `count`. On a
        composition, whose default sequences repeat the FIRST such test's count, a
        test that names a virtual sequence of library sequences is not one either;
        on any other bench each test sets its own count, and it is left in."""
        return [
            t
            for t in self.tests
            if t.sequence is None and not (self.subenvs and self._library_vseq(t))
        ]

    def _library_vseq(self, test: TestConfig) -> VseqConfig | None:
        """The declared virtual sequence `test` starts, when every step of it is a
        library sequence — a test that starts no default sequence."""
        default = {a.name: a.default_seq_name for a in self.agents}
        for vs in self.virtual_sequences:
            if vs.name == test.vseq:
                if all(s.sequence != default.get(s.agent) for s in vs.body):
                    return vs
        return None

    @property
    def per_test_items(self) -> bool:
        """#132 — the default sequence takes the RUNNING test's `num_items`.

        `<agent>_seq` is one class, rendered once; it used to repeat the first
        test's count whichever test started it, so a later test's `num_items`
        appeared nowhere in the generated code. When the tests that may start a
        default sequence do not all send the same number of items, each of them
        puts its own in the config DB (`num_items`) and the default sequence
        reads it in `body` — one rule for every way a test reaches the default
        sequence (directly, per instance, through the automatic or a declared
        virtual sequence). A VIP's sequence always reads it, and a bench that
        consumes one (`from_vip`) always sets it: the VIP's tests are the
        consumer's.

        False (byte-identical output) when they all have the same count, on a
        reactive bench (nothing starts a default sequence), and on a
        composition top, whose tests do not reach the blocks' sequences that
        way — `ignored_num_items` says so instead.
        """
        if self.is_vip:
            return True
        if self.subenvs or self.responder_only:
            return False
        tests = self.default_seq_tests
        if tests and any(a.is_reference for a in self.agents):
            return True
        return len({t.num_items for t in tests}) > 1

    @property
    def ignored_num_items(self) -> list[str]:
        """#132 — the tests of a composition whose `num_items` is not what they
        send (`num_items_note` says why). A block's default sequence repeats the
        first test's count of its own configuration, a local boundary agent's the
        first test's here, a VIP boundary agent's its VIP's own count: the tests
        whose count differs from the first test's are named, and every test that
        writes one when a VIP boundary agent sends stimulus (none reaches it)."""
        if not self.subenvs:
            return []
        tests = self.default_seq_tests
        if any(a.is_reference and a.active for a in self.agents):
            return [t.name for t in tests if "num_items" in t.model_fields_set]
        if len({t.num_items for t in tests}) < 2:
            return []
        first = tests[0].num_items
        return [t.name for t in tests if t.num_items != first]

    @property
    def num_items_note(self) -> str:
        """#132 — why a composition's test count is not what it sends, for the
        shape at hand (no boundary agent is mentioned where there is none)."""
        parts = [
            "each block's default sequence repeats the first test's count of its "
            "own configuration"
        ]
        if any(a.active and not a.is_reference for a in self.agents):
            parts.append("a boundary agent's the first test's here")
        if any(a.active and a.is_reference for a in self.agents):
            parts.append("a VIP boundary agent's its VIP's own count")
        return ", ".join(parts)

    @property
    def responder_only(self) -> bool:
        """No TB-initiated stimulus at all: the DUT is the initiator and the reactive
        agent(s) merely serve it (a CPU fetching from a memory model, say)."""
        return bool(self.active_agents) and not self.stimulus_agents

    @property
    def passive_only(self) -> bool:
        """Every agent is passive: nothing drives the DUT's inputs from the bench
        (a DUT that runs by itself, observed). Its tests start no sequence — a
        passive agent creates no sequencer, and up to 1.8.0 the generated test
        started the first agent's sequence on that null handle — and wait, as a
        reactive bench's do. Kept apart from `responder_only`, which other rules
        read (`per_test_items`): only the tests' `run_phase` knows this one."""
        return bool(self.agents) and not self.active_agents

    @property
    def primary_cfg_field(self) -> str:
        """The env-config field that holds the primary agent's virtual interface —
        where a test that only waits counts clock edges. `<agent>_cfg`, or the
        first instance's when the agent is instantiated more than once
        (`replicas` / `instances`: the env config then has `<instance>_cfg` only)."""
        ag = self.primary_agent
        views = [iv for iv in self.instance_views if iv.agent is ag]
        return views[0].cfg_field if views else f"{ag.name}_cfg"

    @property
    def active_agents(self) -> list[AgentConfig]:
        """Agents with a sequencer to drive (active)."""
        return [a for a in self.agents if a.active]

    @property
    def auto_vseq_name(self) -> str | None:
        """Name of the auto-generated default virtual sequence, or None if none
        applies. Explicit `virtual_sequences` win; otherwise a default is
        synthesized for >=2 active agents when `auto_virtual_sequences` is on."""
        if self.virtual_sequences or not self.auto_virtual_sequences:
            return None
        # STIMULUS agents, not active agents: a responder's sequencer is owned by its
        # forever responder sequence, so a vseq must never fire a sequence there.
        if len(self.stimulus_agents) < 2:
            return None
        return f"{self.dut.name}_vseq"

    @property
    def unchecked_stimulus_agents(self) -> list[str]:
        """Checking must scale with stimulus. The default analysis wiring
        scoreboards only the PRIMARY agent, so any other agent that is given
        stimulus is driven and never checked: a green bench with an
        unverified agent, the silent-pass shape one agent over from the
        UNFILLED_PREDICTOR fatal that guards agent #1. Refusing here would tax the
        simple case (two agents must still just work), so — the UNFILLED_PREDICTOR
        pattern at proportionate severity — the generated env raises a loud
        UNCHECKED_AGENT uvm_warning per listed agent instead. Declaring any
        `analysis:` block (even primary-only) is the explicit routing that
        silences it. Empty for every committed example (all multi-agent examples
        declare `analysis:`), so this is byte-identical where it does not apply.

        Whichever way the stimulus comes (`_driven_agents`): the rule used to know
        the auto virtual sequence only, so declaring a virtual sequence over the
        same two agents, or a test that selects a sequence of the second one,
        silenced the warning and left the hole."""
        if self.analysis is not None or not self.agents:
            return []
        primary = self.agents[0].name
        driven = self._driven_agents
        return [a.name for a in self.agents if a.name in driven and a.name != primary]

    @property
    def _driven_agents(self) -> set[str]:
        """The agents this bench's own stimulus reaches, by name.

        Per test, what `test.svh.j2` starts: its `vseq:` (each step's agent), its
        `sequence:`, else the auto virtual sequence, else the default sequence of
        the first stimulus agent. The auto virtual sequence counts whenever it is
        generated, also when no test here runs it: a block may have `tests: []`
        and be driven by the composition it is part of, which starts a sequence on
        every stimulus agent of its blocks.

        A declared virtual sequence no test names drives nothing. Not seen: what is
        written in a marked section, and a `register_model`'s generated tests,
        which check what they read back themselves."""
        driven: set[str] = set()
        if self.auto_vseq_name is not None:
            driven.update(a.name for a in self.stimulus_agents)
        bodies = {v.name: v.body for v in self.virtual_sequences}
        for test in self.tests:
            if test.vseq is not None:
                driven.update(step.agent for step in bodies.get(test.vseq, []))
            elif test.sequence is not None:
                driven.add(test.sequence.agent)
            elif self.stimulus_primary is not None:
                driven.add(self.stimulus_primary.name)
        return driven

    @property
    def uncovered_agents(self) -> list[str]:
        """Agents that LOST their coverage collector by declaring `analysis:`.

        `analysis:` is presence-switched: omit it and the env wires one scoreboard AND
        one coverage collector to the primary agent; declare it and you get exactly what
        is listed. So adding a first scoreboard REMOVES a collector that was there --
        silently, because nothing else changes: the bench still checks correctly, it
        just stops measuring, and `<agent>_cov.svh` is still generated and compiled,
        merely never connected.

        This is the `UNCHECKED_AGENT` hole seen from the other side. That guard covers
        every way inference can make a bench pass FALSELY; nothing covered inference
        that makes a bench silently WEAKER. Same remedy at proportionate severity: a
        warning, not a fatal -- an unmeasured bench is weaker, not wrong.

        Scoped to what was actually LOST, not to an opinion about coverage: the implicit
        wiring only ever covered the primary agent, so only the primary can be listed
        here. Warning about other uncovered agents would be a new policy, not this one.

        Silent when:
          - `analysis:` is absent (the implicit wiring IS the coverage);
          - no scoreboards are declared (nothing was traded for it);
          - the primary agent has a coverage entry (nothing was lost);
          - `coverage:` was written explicitly, even as `[]` -- "measure nothing" on
            purpose, the escape hatch that keeps this from being permanent noise;
          - the bench is a shape that never had the implicit collector
            (`implicit_pair_shape`): a composition, a VIP, or an agent with `replicas`
            / `instances` -- nothing was there to lose.

        Byte-identical for all 51 committed examples.

        The last "silent when" was missing until #121, and the guard fired on a
        `replicas` bench that declared a scoreboard without a `coverage` key: it told
        the user they had traded away a collector that the per-instance env never
        wires (and that `analysis.coverage` cannot even ask for there -- "does not yet
        wire coverage"). `alert_array` and `nchan` met exactly that and were given
        `coverage: []` to quiet it; the key is no longer needed there.
        """
        if self.analysis is None or not self.implicit_pair_shape:
            return []
        if not self.analysis.scoreboards or self.analysis.coverage_declared:
            return []
        primary = self.agents[0].name
        return [] if primary in self.analysis.coverage else [primary]

    @property
    def implicit_pair_shape(self) -> bool:
        """Whether this bench is a SHAPE whose env has the implicit branch at all.

        The implicit pair -- `sbd` + `cov` on the primary agent -- exists only where
        `env.svh.j2` can reach its `{% else %}` branch, and three shapes never do,
        whatever `analysis:` says:

          - a composition (`subenvs`) renders `subenv_top_env.svh.j2`, which has no
            implicit branch -- it wires the blocks' envs;
          - `kind: vip` emits agent packages and a manifest: no env at all;
          - an agent with `replicas` / `instances` takes the `{% if has_instances %}`
            branch: one scoreboard per instance, no collector.

        The shape half of `implicit_analysis_wired`, on its own because
        `uncovered_agents` asks the same question from the other side: a collector
        can only be LOST by declaring `analysis:` where one would have been wired.
        """
        return (
            bool(self.agents)
            and not self.subenvs
            and not self.is_vip
            and not self.instance_views
        )

    @property
    def implicit_analysis_wired(self) -> bool:
        """Whether the implicit pair, `sbd` + `cov` on the primary agent, is rendered.

        `analysis:` absent means implicit MODE; the pair is rendered only if the
        bench is also a shape that has it (`implicit_pair_shape`).

        `resolved()` reported the pair on the three shapes that do not (#121). A
        consumer drew two components that are not in the bench, and writing them into
        `analysis:` -- the obvious way to keep them -- gave a config the validators
        refuse: the collector on a `replicas` bench ("does not yet wire coverage"),
        any analysis at all next to `instances`, both entries on a VIP ("would be
        silently dropped"), and on a composition the collector ("a `subenvs` top
        does not wire `analysis.coverage`") and the single-stream scoreboard ("a
        composition scoreboard is two-stream"). The one entry that IS accepted --
        the scoreboard alone on a `replicas` bench -- renders no component.

        ONE predicate, read by `resolved()` and locked against the generated env in
        test_resolved_config.py: the report and the templates must not drift, since
        agreeing with them is the whole point of the command.
        """
        return self.analysis is None and self.implicit_pair_shape

    @property
    def unchecked_boundary_agents(self) -> list[str]:
        """`UNCHECKED_AGENT` on a composition: the top's own stimulus agents that no
        cross-block scoreboard names.

        The composition's rule, not the flat bench's (`unchecked_stimulus_agents`):
        the top virtual sequence drives EVERY active boundary agent, and nothing is
        wired by default -- so each one is driven and unchecked until a scoreboard
        references it, the primary included, a lone agent included. A BARE endpoint
        (no dot) is a boundary agent of this level; a dotted one reaches into a
        block and does not check the boundary stream.

        Read by `subenv_top_env.svh.j2` (through the generator's level context) and
        by `resolved()`. They used to disagree: the report applied the flat rule to
        a hybrid top and said nothing about a bench that warns at every run (#121).
        """
        if not self.subenvs:
            return []
        touched = {
            ref
            for sb in self.subenv_scoreboards
            for ref in (sb.source, sb.monitor)
            if "." not in ref
        }
        return [a.name for a in self.agents if a.active and a.name not in touched]

    def resolved(self) -> dict[str, object]:
        """The EFFECTIVE topology: what this config actually produces, with provenance.

        The config is a specification whose meaning includes defaults that live here, in
        the generator — so the YAML on disk understates the artifact. Five component
        kinds can appear in a bench without appearing anywhere in the file: the implicit
        scoreboard and coverage collector on the primary agent, the auto virtual
        sequence, the default `test1`, and each agent's `<agent>_seq`. A sixth exists
        on a bench with `replicas` / `instances`: one scoreboard per instance,
        reported under `instances` (the implicit pair is NOT generated there).

        The answer follows the SHAPE, because the templates do:

          - `replicas` / `instances`: no implicit pair; `instances` lists the
            per-instance scoreboards, each with the `owner` its files have in
            `manifest`.
          - a composition (`subenvs`): no implicit pair; the top virtual sequence
            `<top>_vseq` is always generated, so it is always reported, with its
            `mode`; a declared virtual sequence is a class next to it; `guards` are
            the composition's (`unchecked_boundary_agents`). Only the TOP level is
            described: each block's env, guards and virtual sequences are its own
            config's answer, and a nested cluster's `<cluster>_vseq` is not listed.
          - `kind: vip`: agent packages and a manifest, nothing else -- no tests, no
            virtual sequence, no guards. The agents' sequences stay: they ship in
            the packages.

        `wired: false` marks an entry that IS in the YAML, is accepted, and for which
        no component of that name is rendered -- reported because it was written,
        marked because presenting it as part of the bench would be the #121 lie
        told about a declared entry. Two places, each read off the templates:

          - a scoreboard declared on a `replicas` bench (the env holds only the
            per-instance ones);
          - a coverage entry on a VIP (its covergroup ships in the agent package;
            there is no env to hold a collector).

        (A virtual sequence declared on a composition was the third until #126: it
        is rendered now, and no longer marked.)

        The tests a `register_model` generates (`reg_test`, and one
        `<dut>_csr_<kind>_test` per `csr_tests` kind) are listed under `tests` as
        `inferred`, by the name a run takes (#127).

        An agent consumed by reference (`from_vip`) lists its `<agent>_seq` as
        `inferred`, like any agent: the class exists in the bench, though the VIP
        ships it and `generate` writes no file for it here.

        None of that is wrong (`unchecked_stimulus_agents` argues why refusing would
        tax the simple case), but until now the only way to learn what a config MEANT
        was to generate it and read the SystemVerilog. `manifest` cannot answer it
        either: it is byte-identical with and without `analysis:`, because it maps
        files to owners rather than describing topology.

        Every entry carries `origin`: `declared` (written in the YAML) or `inferred`
        (supplied here). That is the half that makes it reviewable — a resolved config
        without provenance answers "what will I get" but not "what did I write".

        `configuration` has the declared fields (`knobs:`) and what each test gives
        them. ABSENT when the bench has no field, of its own or of a block's agents
        and environment. Its shape: `_resolved_knobs`.

        `guards` lists the runtime warnings this config will arm, so the answer to "will
        it complain, and why" needs no simulation.

        Consumers: `quick-uvm resolve` (review, diffing a config change), and QuickUVM
        Architect, which must draw inferred components without reimplementing these
        rules — the drift `manifest` exists to prevent.
        """
        primary = self.agents[0].name if self.agents else None
        declared = self.analysis is not None

        scoreboards: list[dict[str, object]] = []
        coverage: list[dict[str, object]] = []
        if declared and self.analysis is not None:
            # `replicas`: validate_replicas accepts plain single-stream scoreboards,
            # and the per-instance env then renders none by that name (on the default
            # flat layout the bench is byte-identical with the entries, without them,
            # or with them renamed). Reported, because they ARE in the YAML, and
            # marked: the components are `instances`'.
            unrendered = self.shared_dut
            for sb in self.analysis.scoreboards:
                entry: dict[str, object] = {
                    "name": sb.name,
                    "source": sb.source,
                    "origin": "declared",
                }
                if sb.monitor is not None:
                    entry["monitor"] = sb.monitor
                    entry["match"] = sb.match
                if unrendered:
                    entry["wired"] = False
                scoreboards.append(entry)
            # a VIP accepts a RICH coverage entry -- its covergroup renders into the
            # agent package's <agent>_cov.svh -- and has no env to hold the collector
            unwired: dict[str, object] = {"wired": False} if self.is_vip else {}
            coverage = [
                {"agent": a, "origin": "declared", **unwired}
                for a in self.analysis.coverage
            ]
        elif primary is not None and self.implicit_analysis_wired:
            # the `{% else %}` branch of env.svh.j2: one scoreboard literally named
            # `sbd`, plus `cov`, both on the primary agent -- and ONLY where that
            # branch is rendered (`implicit_analysis_wired`, #121)
            scoreboards = [{"name": "sbd", "source": primary, "origin": "inferred"}]
            coverage = [{"agent": primary, "origin": "inferred"}]

        # `replicas` / `instances`: the env holds one scoreboard PER INSTANCE that
        # nobody declared -- and that cannot be declared (an `analysis.scoreboards`
        # entry renders nothing there, or is refused). So it is reported apart:
        # `analysis` keeps meaning "what the YAML could say", and a consumer that
        # writes inferred analysis entries back into the config never writes these.
        instances: list[dict[str, object]] = (
            []
            if self.is_vip
            else [
                {
                    "name": v.name,
                    "agent": v.agent.name,
                    # a replica's name is derived (`<agent>_<i>`); an `instances`
                    # entry carries the name the user gave it
                    "origin": "inferred" if v.shared else "declared",
                    "scoreboard": {
                        "name": v.sb_handle,
                        "origin": "inferred",
                        # how `manifest` names the element that owns its files: by
                        # INSTANCE (`scoreboard:ch_0`), not by handle
                        "owner": f"scoreboard:{v.name}",
                    },
                }
                for v in self.instance_views
            ]
        )

        # `tests` DEFAULTS to [test1]. Absent and an explicitly written
        # `[{name: test1}]` are indistinguishable after validation — the same fence the
        # VIP drop-check uses, and the same limitation.
        default_tests = self.tests == [TestConfig(name="test1")]
        tests = [
            {
                "name": t.name,
                "origin": "inferred" if default_tests else "declared",
            }
            for t in self.tests
        ]

        vseqs: list[dict[str, object]] = [
            {"name": v.name, "origin": "declared"} for v in self.virtual_sequences
        ]
        guards: list[str]
        if self.is_vip:
            # agent packages + a manifest: no test, no virtual sequence, no env to
            # warn from. (A declared test list or virtual sequence is refused on a
            # VIP, so the only test there could be is the default one -- not emitted.)
            tests, vseqs, guards = [], [], []
        elif self.subenvs:
            # what each test starts (`subsystem_test_start`, the template's rule):
            # its own `vseq:` / `sequence:`, the top sequence, or — the automatic
            # sequence off — a boundary agent's default sequence. Not reported on a
            # flat bench, where the test template decides by itself.
            for test_entry, t in zip(tests, self.tests):
                test_entry["starts"] = self.subsystem_test_start(t)[0]
            # the composition's own rules: `<top>_vseq` is generated at every level
            # (with or without boundary agents, whatever `auto_virtual_sequences`
            # says — a parent composition starts it), in the mode `auto_vseq_mode`
            # names, and the env warns about every active boundary agent no
            # scoreboard names. A DECLARED virtual sequence is rendered next to it
            # (#126 — it used to be accepted and given no file, and was reported
            # here as `wired: false`).
            vseqs.append(
                {
                    "name": f"{self.dut.name}_vseq",
                    "origin": "inferred",
                    "mode": self.auto_vseq_mode,
                }
            )
            guards = [f"UNCHECKED_AGENT: {a}" for a in self.unchecked_boundary_agents]
        else:
            auto_vseq = self.auto_vseq_name
            if auto_vseq is not None:
                vseqs.append(
                    {
                        "name": auto_vseq,
                        "origin": "inferred",
                        "mode": self.auto_vseq_mode,
                    }
                )
            guards = [f"UNCOVERED_AGENT: {a}" for a in self.uncovered_agents] + [
                f"UNCHECKED_AGENT: {a}" for a in self.unchecked_stimulus_agents
            ]

        if not self.is_vip:
            # the tests nobody wrote (#127): a `register_model` generates
            # `reg_test` and one `<dut>_csr_<kind>_test` per `csr_tests` kind, each
            # runnable with `+UVM_TESTNAME`. `regress_jobs` is the one list of them
            # — the Makefile's — so the two cannot drift. The NAME is the class's,
            # which is what a run takes: `reg_test` lives in `<dut>_reg_test.svh`.
            written = {t.name for t in self.tests}
            tests += [
                {"name": job["name"], "origin": "inferred"}
                for job in self.regress_jobs
                if job["name"] not in written
            ]

        # local import: models.py is imported BY the package __init__, so a
        # module-level `from . import __version__` would be circular
        from . import __version__

        return {
            "version": __version__,
            "dut": self.dut.name,
            "reset": self._resolved_reset(),
            "analysis": {
                # the distinction that surprises people: the PRESENCE of the key, not
                # its contents, decides whether anything is inferred at all
                "mode": "declared" if declared else "implicit",
                "scoreboards": scoreboards,
                "coverage": coverage,
            },
            "tests": tests,
            "virtual_sequences": vseqs,
            "agents": [
                {
                    "name": a.name,
                    "origin": "declared",
                    # every agent gets one generated sequence it never asked for
                    "sequences": [{"name": a.default_seq_name, "origin": "inferred"}]
                    + [{"name": s.name, "origin": "declared"} for s in a.sequences],
                }
                for a in self.agents
            ],
            # present only on a bench that has instances: every other config's
            # answer stays byte-identical
            **({"instances": instances} if instances else {}),
            # ... and only on a bench that has declared fields
            **self._resolved_knobs([str(t["name"]) for t in tests]),
            "guards": guards,
        }

    def _resolved_knobs(self, tests: list[str]) -> dict[str, object]:
        """`configuration` of `resolved()`: the declared fields of this bench and what
        `tests`, every one that a run can name, give them. Empty without a field.

        {"configuration": {
          "settable": true,
          "containers": [
            {"name": "left.jb", "kind": "agent", "declared_in": "block",
             "file": "jar.yaml",
             "objects": [{"class": "left_jb_cfg",
                          "path": "env_cfg.left_cfg.left_jb_cfg"}],
             "fields": [
               {"address": "left.jb.mode", "name": "mode",
                "enum": {"fast": 0, "slow": 1}, "default": "fast"}]}],
          "tests": {"slow_test": {"left.jb.mode": "slow"}, "reg_test": {}}}}

        - `settable`: whether `tests[].knobs` of this file and `+knob.<address>=` of its
          runs take these addresses. One answer for all. False for `kind: vip`, whose
          consumers give the values: `tests` is empty there, and no object has a `path`.
        - `containers`: each has fields; one without is not listed. `name` is the
          address without the field. `kind` is `env`, `agent` or `test`.
        - `declared_in`: `here` (this file), `block` (a composed block's) or `vip` (an
          agent taken from a VIP, also when it is a block that takes it).
        - `file`: the configuration of the block, as a path from the folder of this
          one, links not followed (`_beside`).
        - `objects`: who has the fields, as a test of this bench writes it
          (`<path>.<name>`), one for each copy of an agent. An enumeration's value is
          `<class>::<value>`. (An agent's own driver reads `cfg.<name>`.)
        - a field's type is the key that the YAML has for it: `width`, `type` or `enum`.
          `description` is there when it is given.
        - `tests`: for each, ONLY what its `knobs:` gives; any other address has its
          default. So the configured value is `tests[t][a] ?? field.default`, and it is
          the default when the two texts are equal. Not what a run ends with: the
          test's own section and the command line come after it.

        A value is always a TEXT, the number decimal or the enumeration's name:
        JavaScript reads the number 18446744073709551615 as another one. Each kind of
        value has one spelling (`0x0A` and `yes` in the YAML are "10" and "1"), and
        `+knob.<address>=` takes it."""
        containers: dict[str, dict[str, object]] = {}
        fields: dict[str, list[dict[str, object]]] = {}
        views = {v.address: v for v in self.knob_views}
        for v in views.values():
            if v.container not in containers:
                whose = "vip" if v.from_vip else "block" if v.block else "here"
                entry: dict[str, object] = {
                    "name": v.container,
                    "kind": v.kind,
                    "declared_in": whose,
                }
                if whose == "block" and v.block and v.block.source_path:
                    entry["file"] = self._beside(v.block.source_path)
                entry["objects"] = [
                    {"class": cls, "path": f"env_cfg.{at}".rstrip(".")}
                    for at, cls in v.places
                ]
                if self.is_vip:  # nothing is made of the class here
                    entry["objects"] = [{"class": v.places[0][1].partition("#")[0]}]
                entry["fields"] = fields[v.container] = []
                containers[v.container] = entry
            k = v.knob
            field: dict[str, object] = {"address": v.address, "name": k.name}
            field |= {
                key: value
                for key in ("width", "type", "enum")
                if (value := getattr(k, key)) is not None
            }
            field["default"] = str(k.default)
            if k.description:
                field["description"] = k.description
            fields[v.container].append(field)
        if not containers:
            return {}
        given = {t.name: t.knobs for t in self.tests}
        return {
            "configuration": {
                "settable": not self.is_vip,
                "containers": list(containers.values()),
                "tests": {
                    name: {
                        address: str(views[address].knob.read(value))
                        for address, value in given.get(name, {}).items()
                    }
                    for name in tests
                },
            }
        }

    def _beside(self, file: Path) -> str:
        """The block's `file`, relative to the folder of this configuration, with `/`.

        Both as the loader took them, links not followed: the YAML's `blk/jar.yaml`
        is that also when this file, or `blk`, is a symbolic link. Where `..` comes
        after a link the text alone leads to another place, so each way is tried on
        the disk, and a file that none leads to (another drive, on Windows) is given
        by its absolute path."""
        folder = (self.source_path or Path()).parent
        for spelling in (file, file.resolve()):
            try:
                path = Path(os.path.relpath(spelling, folder))
                if (folder / path).samefile(file):
                    return path.as_posix()
            except (OSError, ValueError):
                continue
        return file.resolve().as_posix()

    def _resolved_reset(self) -> dict[str, object] | None:
        """Who drives the DUT's reset — `resolved()`'s answer to the one default
        that changes the generated INTERFACES (a top-driven reset is an input port
        of every interface, and every driver and monitor waits for it)."""
        d = self.dut
        if not d.reset or d.combinational:
            return None
        if self.resets:
            return {
                "name": d.reset,
                "driver": "top",
                "origin": "declared",
                "domains": [r.name for r in self.resets],
            }
        if d.external_reset:
            return {
                "name": d.reset,
                "driver": "top",
                "origin": "inferred" if self.reset_driver_inferred else "declared",
            }
        owner = next(
            (
                a.name
                for a in self.agents
                if any(p.name == d.reset for _, p in a.all_ports)
            ),
            None,
        )
        if owner is None:
            return None
        return {"name": d.reset, "driver": f"agent:{owner}", "origin": "declared"}

    @property
    def instance_views(self) -> list[InstanceView]:
        """C3 — the per-instantiation views (env/top/scoreboard) for agents that
        declare `instances`; empty when none do (the legacy per-agent wiring is
        used, byte-identical)."""
        views: list[InstanceView] = []
        for a in self.agents:
            if a.replicas > 1:
                # I-9 — N identical replicas sharing one vectored DUT.
                for i in range(a.replicas):
                    views.append(
                        InstanceView(a, f"{a.name}_{i}", "", shared=True, index=i)
                    )
            for inst in a.instances:
                views.append(
                    InstanceView(a, inst.name, a.instance_param_args_values(inst))
                )
        return views

    @property
    def shared_dut(self) -> bool:
        """I-9 — the bench replicates an agent with `replicas` into ONE vectored DUT (as
        opposed to C3 `instances`, which give each instance its own DUT)."""
        return any(a.replicas > 1 for a in self.agents)

    @property
    def replicas_agent(self) -> AgentConfig | None:
        """The agent replicated by `replicas` (I-9), or None."""
        return next((a for a in self.agents if a.replicas > 1), None)

    @property
    def effective_virtual_sequences(self) -> list[VseqConfig]:
        """The virtual sequences the generator emits: the explicit ones, or the
        auto-default (one base sequence per active agent) for a multi-agent bench."""
        if self.virtual_sequences:
            return self.virtual_sequences
        name = self.auto_vseq_name
        if name is None:
            return []
        return [
            VseqConfig(
                name=name,
                mode=self.auto_vseq_mode,
                body=[
                    VseqStep(agent=a.name, sequence=a.default_seq_name)
                    for a in self.stimulus_agents
                ],
            )
        ]
