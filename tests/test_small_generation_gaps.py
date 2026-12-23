"""Benches that were generated without a word and did not do what they say.

* the DUT stub of a single-clock design without a reset never drove its outputs;
* `inouts`: a passive agent put X on the line, a zero-slack responder that answered on
  one was always reported as silent, the one-snapshot monitor did not sample what the
  bench drove, and a response went on driving what the last one drove;
* an `incrementing` sequence lost its index to another name `i` of the agent."""

from __future__ import annotations

import pytest
import yaml

from quick_uvm.generator import Generator
from quick_uvm.models import ProjectConfig


def _ports(**ports):
    return {
        kind: [{"name": n, "width": w} for n, w in names.items()]
        for kind, names in ports.items()
    }


def _files(tmp_path, agent, dut=None, **more):
    cfg = {
        "project": {"name": "t"},
        "dut": {"name": "d", "reset": "", **(dut or {})},
        "agents": [
            {
                "name": "a",
                "interface": "a_if",
                "sequence_item": "a_seq_item",
                **agent,
            }
        ],
        "analysis": {"scoreboards": [{"name": "s", "source": "a"}]},
        "tests": [{"name": "t1"}],
        **more,
    }
    (tmp_path / "c.yaml").write_text(yaml.safe_dump(cfg), "utf-8")
    Generator(ProjectConfig.from_yaml(tmp_path / "c.yaml")).generate_all(tmp_path)
    return {p.name: p.read_text("utf-8") for p in tmp_path.rglob("*.sv*")}


def _block(text, start, end):
    return [x.strip() for x in text.split(start, 1)[1].split(end, 1)[0].splitlines()]


# ---- the stub ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("inputs", "said"),
    [
        ({"en": 1, "din": 8}, ["r_q <= din;", "r_v <= din;"]),
        ({"en": 1}, ["r_q <= '0;", "r_v <= '0;"]),
    ],
)
def test_a_stub_without_a_reset_drives_its_outputs(tmp_path, inputs, said):
    ports = _ports(inputs=inputs, outputs={"q": 8, "v": 1})
    stub = _files(tmp_path, {"ports": ports})["d.sv"]
    assert _block(stub, "always_ff @(posedge clk) begin\n", "  end\n") == said


def test_a_stub_with_a_reset_is_what_it_was(tmp_path):
    ports = _ports(inputs={"din": 8}, outputs={"q": 8})
    dut, reset = {"reset": "rst_n"}, {"external": True}
    stub = _files(tmp_path, {"ports": ports}, dut, reset=reset)["d.sv"]
    assert _block(stub, "negedge rst_n) begin\n", "\n  end\n") == [
        "if (!rst_n) begin",
        "r_q <= '0;",
        "end else begin",
        "r_q <= din;",
        "end",
    ]


# ---- a responder on shared lines -----------------------------------------------

DEVICE = {
    "ports": _ports(outputs={"req": 1}, inouts={"sd": 4}),
    "mode": "responder",
    "respond": "combinational",
    "request_valid": "req",
}


@pytest.mark.parametrize(
    ("idle", "terms"),
    [
        ({"sd_oe": 0}, ["(vif.sd_oe == 4'd0)"]),
        ({"sd_o": 5, "sd_oe": 0}, ["(vif.sd_o == 4'd5)", "(vif.sd_oe == 4'd0)"]),
    ],
)
def test_the_silence_check_reads_the_shared_lines(tmp_path, idle, terms):
    driver = _files(tmp_path, {**DEVICE, "idle": idle})["a_driver.svh"]
    body = _block(driver, "function bit driving_idle ();\n", "    ;\n")
    assert [x for x in body if x] == ["return 1'b1", *(f"&& {t}" for t in terms)]


def _parked(tmp_path, idle):
    driver = _files(tmp_path, {**DEVICE, "idle": idle})["a_driver.svh"]
    return [
        x for x in _block(driver, "task initialize ();", "endtask") if "vif.sd" in x
    ]


def test_the_shared_lines_are_parked_on_idle(tmp_path):
    """Before the first clock edge too: the silence check compares with it."""
    assert _parked(tmp_path, {"sd_o": 5, "sd_oe": 0}) == [
        "vif.sd_oe <= 1'b0;",
        "vif.sd_o  <= 4'd5;",
    ]
    assert _parked(tmp_path, {"sd_oe": 3}) == [
        "vif.sd_oe <= 4'd3;",
        "vif.sd_o  <= '0;",
    ]


@pytest.mark.parametrize("active", [True, False])
def test_the_enable_has_a_value_without_a_driver(tmp_path, active):
    """`X ? value : 'z` is X, on a line the DUT drives."""
    ports = _ports(inputs={"en": 1}, inouts={"sd": 4, "sda": 1})
    text = _files(tmp_path, {"ports": ports, "active": active})["a_if.sv"]
    assert "logic [3:0] sd_oe = '0;" in text
    assert "logic sda_oe = '0;" in text


@pytest.mark.parametrize("combinational", [True, False])
@pytest.mark.parametrize("respond", ["on_request", "pipelined"])
def test_a_response_starts_with_the_line_released(tmp_path, combinational, respond):
    agent = {**DEVICE, "respond": respond}
    if respond == "pipelined":
        ports = _ports(outputs={"req": 1, "id": 4}, inouts={"sd": 4})
        agent.update(ports=ports, reorder_by="id")
    text = _files(tmp_path, agent, {"combinational": combinational})
    seq = _block(text["a_responder_seq.svh"], "rsp.copy(req);", "endtask")
    seam = seq.index("// pragma quickuvm custom response_logic begin")
    assert any(x.startswith("rsp.sd_oe = '0;") for x in seq[:seam])


@pytest.mark.parametrize("zero_slack", [True, False])
def test_one_snapshot_has_what_the_bench_drove(tmp_path, zero_slack):
    if zero_slack:
        files = _files(tmp_path, {**DEVICE, "idle": {"sd_oe": 0}})
    else:
        agent = {"ports": _ports(inputs={"en": 1}, inouts={"sd": 4})}
        files = _files(tmp_path, agent, {"combinational": True})
    snapshot = _block(files["a_if.sv"], "clocking mon_cb", "endclocking")
    assert "input sd;" in snapshot
    assert "input sd_o, sd_oe;" in snapshot
    monitor = files["a_monitor.svh"]
    for name in "sd", "sd_o", "sd_oe":
        assert monitor.replace("  =", " =").count(f"t.{name} = vif.mon_cb.{name};") == 1


# ---- the index -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("ports", "params", "index"),
    [
        (_ports(inputs={"din": 8}, outputs={"q": 1}), {}, "i"),
        (_ports(inputs={"din": 8, "i": 1}, outputs={"q": 1}), {}, "local::i"),
        (_ports(inputs={"din": 8}, outputs={"i": 1}), {}, "local::i"),
        (_ports(inputs={"din": 8}, inouts={"i": 1}), {}, "local::i"),
        (_ports(inputs={"din": 8}, outputs={"q": 1}), {"i": 3}, "local::i"),
        (_ports(inputs={"din": 8}, outputs={"q": 1}), {"W": 3}, "i"),
    ],
)
def test_the_index_is_the_loops(tmp_path, ports, params, index):
    _index(tmp_path, ports, params, index)


def test_the_index_is_not_a_transaction_only_field(tmp_path):
    ports = _ports(inputs={"din": 8}, outputs={"q": 1})
    _index(tmp_path, ports, {}, "local::i", fields=[{"name": "i"}])


def _index(tmp_path, ports, params, index, **more):
    agent = {
        "ports": ports,
        "parameters": [{"name": k, "default": v} for k, v in params.items()],
        "sequences": [{"name": "inc", "kind": "incrementing", "field": "din"}],
        **more,
    }
    text = _files(tmp_path, agent)["inc.svh"]
    assert f"tr.din == 8'({index});" in text
    assert "do_item(tr, i);" in text
