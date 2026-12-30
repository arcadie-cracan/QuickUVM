"""An output is SAMPLED: its field must be able to hold the X the check is there to see.

A plain-width output was `logic`; one with `packed_dims`, and the members of a `struct`,
were `bit`, so an X or a Z of the design was a 0 before the compare read it, and a model
that expects 0 passed. An input is driven: it stays 2-state, except an enum, whose type is
4-state and which therefore needs a legal value to start from.
"""

import re

import pytest

from quick_uvm.generator import Generator
from quick_uvm.models import ProjectConfig

_BASE = {
    "project": {"name": "t"},
    "dut": {"name": "d", "clock": "clk", "reset": "rst_n"},
    "reset": {"external": True},
    "tests": [{"name": "t1"}],
}
_STRUCT = [
    {"name": "ok"},
    {"name": "arr", "packed_dims": [2, 3]},
    {"name": "n", "struct": [{"name": "v", "width": 3}]},
]


def _gen(tmp_path, **cfg):
    config = ProjectConfig.model_validate({**_BASE, **cfg})
    Generator(config).generate_all(tmp_path, backup=False)
    return config


def _item(tmp_path, inputs=(), outputs=(), **cfg):
    agent = {
        "name": "a",
        "interface": "a_if",
        "sequence_item": "a_item",
        "ports": {
            "inputs": [{"name": "x", "width": 8}, *inputs],
            "outputs": [{"name": "y", "width": 8}, *outputs],
        },
    }
    _gen(tmp_path, agents=[agent], **cfg)
    return (tmp_path / "a_item.svh").read_text()


def _new(sv: str) -> str:
    new = sv[sv.index("function new") :]
    return new[: new.index("endfunction")]


def _typedefs(sv: str) -> str:
    return sv[: sv.index("class a_item")]


def test_a_packed_or_struct_output_can_hold_an_x(tmp_path):
    sv = _item(
        tmp_path,
        outputs=[
            {"name": "pd", "packed_dims": [2, 4]},
            {"name": "so", "struct": _STRUCT},
        ],
    )
    assert re.search(r"logic \[1:0\]\[3:0\] pd;", sv)
    # one `bit` member would not make the struct 2-state, but it would hide that member
    assert "bit" not in re.findall(r"^\s*(\w+)", _typedefs(sv), re.M)
    assert "logic ok;" in _typedefs(sv) and "logic [2:0] v;" in _typedefs(sv)


def test_an_input_of_the_same_shape_is_unchanged(tmp_path):
    sv = _item(
        tmp_path,
        inputs=[
            {"name": "pd", "packed_dims": [2, 4]},
            {"name": "si", "struct": _STRUCT},
        ],
    )
    assert re.search(r"rand bit \[1:0\]\[3:0\] pd;", sv)
    assert "bit ok;" in _typedefs(sv) and "logic" not in _typedefs(sv)


def test_a_type_the_user_wrote_is_left_alone(tmp_path):
    sv = _item(
        tmp_path, outputs=[{"name": "u", "width": 8, "type": "bit signed [7:0]"}]
    )
    assert re.search(r"bit signed \[7:0\] u;", sv)


@pytest.mark.parametrize("off", [{"randomize": False}, {"rand_mode": False}])
@pytest.mark.parametrize(
    "labels, start",
    [({"ADD": 1, "NOP": 0}, (0, "NOP")), ({"M1": 1, "M2": 2}, (1, "M1"))],
    ids=["the label that is 0", "else the first"],
)
def test_an_enum_that_is_not_randomized_starts_at_a_legal_value(
    tmp_path, off, labels, start
):
    sv = _item(tmp_path, inputs=[{"name": "op", "width": 2, "enum": labels, **off}])
    new = _new(sv)
    assert f"    //   op = {start[1]}\n    void'($cast(op, 2'd{start[0]}));\n" in new


def test_so_do_the_enums_inside_a_struct(tmp_path):
    inner = {"name": "k", "width": 2, "enum": {"KA": 1, "KB": 2}}
    struct = [{"name": "ok"}, {"name": "n", "struct": [inner]}]
    sv = _item(tmp_path, inputs=[{"name": "s", "struct": struct, "randomize": False}])
    # packed: the last member has the low bits, `ok` is above them
    assert "    //   s.n.k = KA\n    s = 3'h1;\n" in _new(sv)


def test_a_struct_starts_with_each_member_in_its_own_bits(tmp_path):
    def enum(name, value):
        return {"name": name, "width": 3, "enum": {f"{name}_L": value, f"{name}_M": 7}}

    struct = [enum("p", 5), {"name": "arr", "packed_dims": [2, 3]}, enum("q", 6)]
    struct += [{"name": "z", "width": 4}]
    sv = _item(tmp_path, inputs=[{"name": "s", "struct": struct, "randomize": False}])
    assert f"    s = 16'h{0b101_000000_110_0000:x};\n" in _new(sv)


_NAMES = ["x", "run", "copy", "get_name", "name"]  # fields of the item, methods of UVM


@pytest.mark.parametrize("label", _NAMES)
@pytest.mark.parametrize("port", ["mode", "name"])
@pytest.mark.parametrize("shape", ["enum", "struct"])
def test_the_start_is_not_written_with_a_name_the_class_hides(
    tmp_path, label, port, shape
):
    """`x` is a port and `copy` a method of the item: inside its class the bare label is
    that one, and `mode = copy;` did not compile."""
    typed = {"width": 2, "enum": {label: 0, "OTHER": 1}}
    if shape == "struct":
        typed = {"struct": [{"name": "ok"}, {"name": "k", **typed}]}
    port = {"name": port, "randomize": False, **typed}
    new = _new(_item(tmp_path, inputs=[{"name": "run"}, port]))
    field = "this.name" if port["name"] == "name" else port["name"]
    start = f"{field} = 3'h0;" if shape == "struct" else f"void'($cast({field}, 2'd0));"
    lines = [ln.strip() for ln in new.splitlines() if "//" not in ln]
    # nor with the typedef's name: a port `mode_e` is a field of the same class
    assert start in lines


def test_nothing_is_assigned_where_nothing_starts_at_x(tmp_path):
    sv = _item(
        tmp_path,
        inputs=[
            {"name": "op", "width": 2, "enum": {"NOP": 0}},  # randomized
            {"name": "s", "struct": [{"name": "ok"}], "randomize": False},  # `bit`
        ],
        outputs=[{"name": "st", "width": 2, "enum": {"S0": 0}}],  # sampled
    )
    assert "a legal value to start from" not in sv
