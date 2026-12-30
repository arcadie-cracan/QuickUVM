"""Phase C4a — front-door register-model (RAL) integration.

The reg block is generated externally (reggen); QuickUVM generates the adapter
skeleton (reg2bus/bus2reg as pragmas), the env/test wiring (build+lock model,
map.set_sequencer, optional explicit-prediction predictor), and an optional
hw_reset/bit_bash register test. Omitting `register_model` changes nothing.
"""

import re

import pytest
import yaml
from click.testing import CliRunner

from quick_uvm.cli import main
from quick_uvm.generator import Generator
from quick_uvm.models import (
    AgentConfig,
    DutConfig,
    PortConfig,
    ProjectConfig,
    ProjectMeta,
    RegisterModelConfig,
)
from quick_uvm.models import (
    TestConfig as TConf,
)


def _ag(n="spi"):
    return AgentConfig(
        name=n,
        interface=f"{n}_if",
        sequence_item=f"{n}_trans",
        ports={
            "outputs": [PortConfig(name="rsp_data", width=8, randomize=False)],
            "inputs": [PortConfig(name="cmd_addr", width=8)],
        },
    )


def _rm(**over):
    base = dict(
        package="angle_sensor_regs_uvm_pkg",
        block="angle_sensor_regs_c",
        map="default_map",
        bus_agent="spi",
        adapter="spi_reg_adapter",
    )
    base.update(over)
    return RegisterModelConfig(**base)


def _cfg(register_model=None, agents=None, uvm_version="1.2"):
    return ProjectConfig(
        project=ProjectMeta(name="t", uvm_version=uvm_version),
        dut=DutConfig(name="d"),
        agents=agents or [_ag()],
        tests=[TConf(name="t1")],
        register_model=register_model,
    )


# ---- default: no register model => no reg artifacts ------------------------


def test_no_register_model_emits_nothing(tmp_path):
    Generator(_cfg()).generate_all(tmp_path)
    assert not (tmp_path / "spi_reg_adapter.svh").exists()
    assert not (tmp_path / "d_reg_test.svh").exists()
    assert "reg_model" not in (tmp_path / "d_env.svh").read_text()
    assert "uvm_reg" not in (tmp_path / "d_tb_pkg.sv").read_text()


# ---- front-door RAL integration -------------------------------------------


def test_adapter_and_reg_test_generated(tmp_path):
    Generator(_cfg(_rm())).generate_all(tmp_path)
    a = (tmp_path / "spi_reg_adapter.svh").read_text()
    assert "class spi_reg_adapter extends uvm_reg_adapter" in a
    assert "function uvm_sequence_item reg2bus" in a
    assert "function void bus2reg" in a
    # protocol mapping is user code (pragmas)
    assert "pragma quickuvm custom reg2bus begin" in a
    assert "pragma quickuvm custom bus2reg begin" in a
    rt = (tmp_path / "d_reg_test.svh").read_text()
    assert "uvm_reg_hw_reset_seq" in rt and "uvm_reg_bit_bash_seq" in rt
    assert "env_cfg.reg_model" in rt


def test_model_built_and_locked_in_test_base(tmp_path):
    Generator(_cfg(_rm())).generate_all(tmp_path)
    t = (tmp_path / "d_base_test.svh").read_text()
    assert 'angle_sensor_regs_c::type_id::create("reg_model")' in t
    assert "env_cfg.reg_model.build();" in t
    assert "env_cfg.reg_model.lock_model();" in t


def test_env_wires_sequencer_and_predictor(tmp_path):
    Generator(_cfg(_rm(use_predictor=True))).generate_all(tmp_path)
    e = (tmp_path / "d_env.svh").read_text()
    # Handle is named distinctly from the class so a user adapter named
    # "reg_adapter" can't shadow its own type (uvm_reg_adapter create).
    assert "spi_reg_adapter bus_adapter;" in e
    assert "uvm_reg_predictor #(spi_trans) reg_predictor;" in e
    assert "default_map.set_sequencer(spi_agnt.sqr, bus_adapter);" in e
    assert "spi_agnt.ap.connect(reg_predictor.bus_in);" in e
    assert "default_map.set_auto_predict(0);" in e


def test_no_predictor_uses_auto_predict(tmp_path):
    Generator(_cfg(_rm(use_predictor=False))).generate_all(tmp_path)
    e = (tmp_path / "d_env.svh").read_text()
    assert "reg_predictor" not in e
    assert "default_map.set_auto_predict(1);" in e


def test_reg_test_can_be_disabled(tmp_path):
    Generator(_cfg(_rm(reg_test=False))).generate_all(tmp_path)
    assert not (tmp_path / "d_reg_test.svh").exists()
    assert "d_reg_test.svh" not in (tmp_path / "d_tb_pkg.sv").read_text()
    # adapter still generated
    assert (tmp_path / "spi_reg_adapter.svh").exists()


def test_tb_pkg_imports_reg_package(tmp_path):
    Generator(_cfg(_rm())).generate_all(tmp_path)
    p = (tmp_path / "d_tb_pkg.sv").read_text()
    assert "import angle_sensor_regs_uvm_pkg::*;" in p
    assert '`include "spi_reg_adapter.svh"' in p


# ---- backdoor (C4b) --------------------------------------------------------


def test_backdoor_root_adds_hdl_path(tmp_path):
    Generator(_cfg(_rm(backdoor_root="top.dut_inst.regs_inst"))).generate_all(tmp_path)
    t = (tmp_path / "d_base_test.svh").read_text()
    assert 'env_cfg.reg_model.add_hdl_path("top.dut_inst.regs_inst");' in t


def test_no_backdoor_root_no_hdl_path(tmp_path):
    Generator(_cfg(_rm())).generate_all(tmp_path)
    assert "add_hdl_path(" not in (tmp_path / "d_base_test.svh").read_text()


def test_backdoor_door_sets_default_door_uvm12(tmp_path):
    # default uvm_version == "1.2"
    Generator(_cfg(_rm(backdoor_root="top.r", reg_test_door="backdoor"))).generate_all(
        tmp_path
    )
    rt = (tmp_path / "d_reg_test.svh").read_text()
    assert "set_default_door(UVM_BACKDOOR);" in rt


def test_backdoor_uvm11d_uses_explicit_mirror(tmp_path):
    Generator(
        _cfg(_rm(backdoor_root="top.r", reg_test_door="backdoor"), uvm_version="1.1d")
    ).generate_all(tmp_path)
    rt = (tmp_path / "d_reg_test.svh").read_text()
    # 1.1d built-ins hardcode front-door -> explicit per-register backdoor mirror
    assert "mirror(status, UVM_CHECK, UVM_BACKDOOR)" in rt
    assert "set_default_door(UVM_BACKDOOR);" not in rt
    assert "get_registers(regs)" in rt


def test_frontdoor_door_no_backdoor_call(tmp_path):
    Generator(_cfg(_rm())).generate_all(tmp_path)
    rt = (tmp_path / "d_reg_test.svh").read_text()
    assert "set_default_door(UVM_BACKDOOR);" not in rt
    assert "UVM_CHECK, UVM_BACKDOOR" not in rt


# ---- custom front-door (C4c) -----------------------------------------------


def test_frontdoor_generated_and_wired(tmp_path):
    Generator(_cfg(_rm(frontdoor="spi_reg_frontdoor"))).generate_all(tmp_path)
    fd = tmp_path / "spi_reg_frontdoor.svh"
    assert fd.exists()
    c = fd.read_text()
    assert "extends uvm_reg_frontdoor" in c
    assert "pragma quickuvm custom frontdoor_body begin" in c
    assert "rg.get_address(rw_info.map)" in c
    t = (tmp_path / "d_base_test.svh").read_text()
    assert 'spi_reg_frontdoor::type_id::create("reg_fd")' in t
    assert "set_frontdoor(reg_fd," in t
    assert '`include "spi_reg_frontdoor.svh"' in (tmp_path / "d_tb_pkg.sv").read_text()


def test_no_frontdoor_no_file(tmp_path):
    Generator(_cfg(_rm())).generate_all(tmp_path)
    assert not list(tmp_path.glob("*frontdoor*"))
    assert "set_frontdoor" not in (tmp_path / "d_base_test.svh").read_text()


# ---- validation ------------------------------------------------------------


def test_unknown_bus_agent_rejected():
    with pytest.raises(Exception, match="register_model.bus_agent references unknown"):
        _cfg(_rm(bus_agent="nope"))


def test_backdoor_door_requires_root():
    with pytest.raises(Exception, match="requires backdoor_root"):
        _rm(reg_test_door="backdoor")  # no backdoor_root


def test_reg_test_disables_datapath_scoreboard(tmp_path):
    Generator(_cfg(_rm())).generate_all(tmp_path)
    rt = (tmp_path / "d_reg_test.svh").read_text()
    assert 'uvm_config_db#(bit)::set(this, "*", "sb_enable", 0);' in rt
    cmp = (tmp_path / "d_comparator.svh").read_text()
    assert 'uvm_config_db#(bit)::get(this, "", "sb_enable", enabled)' in cmp
    assert "if (!enabled) begin" in cmp


def test_disabled_scoreboard_reports_info_not_novec(tmp_path):
    # A deliberately-disabled scoreboard comparing 0 transactions must NOT warn
    # (NOVEC); that warning is reserved for an *enabled* scoreboard that saw none.
    Generator(_cfg(_rm())).generate_all(tmp_path)
    cmp = (tmp_path / "d_comparator.svh").read_text()
    assert "else if (!enabled)" in cmp
    novec = cmp.index("NOVEC")
    assert "else if (VECT_CNT == 0)" in cmp[:novec]  # NOVEC guarded by enabled+0


# ---- handle/class collision regression -------------------------------------


def test_adapter_handle_distinct_from_class(tmp_path):
    # A user adapter literally named "reg_adapter" must not have the env handle
    # shadow its own type (handle::type_id::create would fail to bind).
    Generator(_cfg(_rm(adapter="reg_adapter"))).generate_all(tmp_path)
    e = (tmp_path / "d_env.svh").read_text()
    assert "reg_adapter bus_adapter;" in e
    assert 'bus_adapter = reg_adapter::type_id::create("bus_adapter");' in e
    assert "reg_adapter reg_adapter;" not in e


# ---- C5 — RAL-driven CSR test library --------------------------------------


def test_csr_test_specs_maps_kinds_to_builtin_seqs():
    rm = _rm(csr_tests=["hw_reset", "bit_bash", "rw", "mem_walk", "shared"])
    specs = rm.csr_test_specs
    assert [s["kind"] for s in specs] == [
        "hw_reset",
        "bit_bash",
        "rw",
        "mem_walk",
        "shared",
    ]
    assert [s["seq"] for s in specs] == [
        "uvm_reg_hw_reset_seq",
        "uvm_reg_bit_bash_seq",
        "uvm_reg_access_seq",
        "uvm_mem_walk_seq",
        "uvm_reg_shared_access_seq",
    ]


def test_no_csr_tests_emits_none(tmp_path):
    Generator(_cfg(_rm())).generate_all(tmp_path)
    assert not list(tmp_path.glob("*_csr_*_test.svh"))
    # byte-identical guarantee: no csr trace leaks into the package include list.
    assert "csr" not in (tmp_path / "d_tb_pkg.sv").read_text()


def test_csr_tests_coexist_with_reg_test(tmp_path):
    # csr_tests adds tests alongside reg_test; it does not replace it.
    Generator(_cfg(_rm(reg_test=True, csr_tests=["hw_reset"]))).generate_all(tmp_path)
    assert (tmp_path / "d_reg_test.svh").exists()
    assert (tmp_path / "d_csr_hw_reset_test.svh").exists()
    p = (tmp_path / "d_tb_pkg.sv").read_text()
    assert '`include "d_reg_test.svh"' in p
    assert '`include "d_csr_hw_reset_test.svh"' in p


def test_csr_tests_generate_per_kind_files(tmp_path):
    Generator(_cfg(_rm(csr_tests=["hw_reset", "rw"]))).generate_all(tmp_path)
    assert (tmp_path / "d_csr_hw_reset_test.svh").exists()
    assert (tmp_path / "d_csr_rw_test.svh").exists()
    assert not (tmp_path / "d_csr_bit_bash_test.svh").exists()


def test_csr_test_runs_correct_builtin_seq(tmp_path):
    Generator(_cfg(_rm(csr_tests=["bit_bash"]))).generate_all(tmp_path)
    t = (tmp_path / "d_csr_bit_bash_test.svh").read_text()
    assert "class d_csr_bit_bash_test extends d_base_test" in t
    assert "uvm_reg_bit_bash_seq seq;" in t
    assert "seq.model = env_cfg.reg_model;" in t
    assert "seq.start(null);" in t
    # RAL is the checker => data-path scoreboard disabled
    assert 'uvm_config_db#(bit)::set(this, "*", "sb_enable", 0);' in t


def test_csr_tests_included_in_tb_pkg(tmp_path):
    Generator(_cfg(_rm(csr_tests=["hw_reset", "rw"]))).generate_all(tmp_path)
    p = (tmp_path / "d_tb_pkg.sv").read_text()
    assert '`include "d_csr_hw_reset_test.svh"' in p
    assert '`include "d_csr_rw_test.svh"' in p


def test_duplicate_csr_tests_rejected():
    with pytest.raises(Exception, match="csr_tests has duplicate kinds"):
        _rm(csr_tests=["rw", "hw_reset", "rw"])


def test_unknown_csr_test_kind_rejected():
    with pytest.raises(Exception, match="csr_tests"):
        _rm(csr_tests=["nope"])


@pytest.mark.parametrize(
    "field,value",
    [
        ("adapter", "bus_adapter"),
        ("block", "reg_model"),
        ("frontdoor", "reg_fd"),
        ("adapter", "reg_predictor"),
    ],
)
def test_class_name_colliding_with_env_handle_rejected(field, value):
    # A user class name equal to a generated env handle would shadow its own type.
    with pytest.raises(Exception, match="collides with a generated env handle"):
        _rm(**{field: value})


# ---- V2: register functional coverage from the RAL ------------------------


def test_reg_coverage_off_by_default(tmp_path):
    """`coverage` defaults False — no collector, no wiring (byte-identical)."""
    Generator(_cfg(_rm())).generate_all(tmp_path)
    assert not (tmp_path / "d_reg_cov.svh").exists()
    assert "reg_cov" not in (tmp_path / "d_env.svh").read_text()
    assert "d_reg_cov.svh" not in (tmp_path / "d_tb_pkg.sv").read_text()


def test_reg_coverage_generates_collector_and_wiring(tmp_path):
    """`coverage: true` emits the collector, wires it in the env, and packages it."""
    Generator(_cfg(_rm(coverage=True))).generate_all(tmp_path)
    cov = tmp_path / "d_reg_cov.svh"
    assert cov.exists()
    txt = cov.read_text()
    # a uvm_reg_cbs callback + the collector + a per-register covergroup
    assert "extends uvm_reg_cbs" in txt
    assert "function void post_predict" in txt
    assert "covergroup cg" in txt
    assert "uvm_reg_field_cb::add" in txt
    assert 'uvm_info("REG_COV"' in txt
    # env: declared, built, and installed after the reg model is wired
    env = (tmp_path / "d_env.svh").read_text()
    assert "d_reg_cov reg_cov_h;" in env
    assert 'reg_cov_h = d_reg_cov::type_id::create("reg_cov_h", this);' in env
    assert "reg_cov_h.install(env_cfg.reg_model);" in env
    # packaged
    assert "d_reg_cov.svh" in (tmp_path / "d_tb_pkg.sv").read_text()


# ---- #134: a front-door read returns what the driver copies into the item ---


def _section(text, name):
    begin = f"// pragma quickuvm custom {name} begin"
    end = f"// pragma quickuvm custom {name} end"
    return text[text.index(begin) + len(begin) : text.index(end)]


def test_bus_agent_driver_says_where_read_data_comes_from(tmp_path):
    """#134 — the generated driver drives the request only; a read through the
    register model returns the item's value (0) unless the driver copies the
    DUT's answer into it. The bus agent's section says so, with its real ports;
    the section stays comments only (no protocol logic is generated)."""
    Generator(_cfg(_rm())).generate_all(tmp_path)
    sec = _section((tmp_path / "spi_driver.svh").read_text(), "drive_item_additional")
    assert "REGISTER READS" in sec
    assert "tr.rsp_data = vif.cb1.rsp_data;" in sec
    # the latency and the read guard are part of the example
    assert "if (<tr is a read>) begin" in sec
    assert "@vif.cb1;" in sec
    assert "bus2reg" in sec
    assert all(
        line.strip().startswith("//") for line in sec.splitlines() if line.strip()
    )


def test_only_the_bus_agent_driver_gets_the_note(tmp_path):
    """Another agent of the same bench, and a bench without a register model,
    keep the empty section."""
    aux = AgentConfig(
        name="aux",
        interface="aux_if",
        sequence_item="aux_trans",
        ports={
            "outputs": [PortConfig(name="aux_out", width=8, randomize=False)],
            "inputs": [PortConfig(name="aux_in", width=8)],
        },
    )
    agents = [_ag("spi"), aux]
    Generator(_cfg(_rm(), agents=agents)).generate_all(tmp_path / "rm")
    aux = _section(
        (tmp_path / "rm" / "aux_driver.svh").read_text(), "drive_item_additional"
    )
    assert aux.strip() == ""
    Generator(_cfg()).generate_all(tmp_path / "none")
    spi = _section(
        (tmp_path / "none" / "spi_driver.svh").read_text(), "drive_item_additional"
    )
    assert spi.strip() == ""


def test_bus_agent_note_lists_inouts_and_handles_no_outputs(tmp_path):
    """The sampled lines are the item's fields the DUT drives: outputs and the
    resolved inout lines. With neither, the note says the agent has nowhere to
    carry the read data."""
    inout = AgentConfig(
        name="spi",
        interface="spi_if",
        sequence_item="spi_trans",
        ports={
            "inputs": [PortConfig(name="cmd_addr", width=8)],
            "inouts": [PortConfig(name="sda", width=1)],
        },
    )
    Generator(_cfg(_rm(), agents=[inout])).generate_all(tmp_path / "io")
    sec = _section(
        (tmp_path / "io" / "spi_driver.svh").read_text(), "drive_item_additional"
    )
    assert "tr.sda = vif.cb1.sda;" in sec
    bare = AgentConfig(
        name="spi",
        interface="spi_if",
        sequence_item="spi_trans",
        ports={"inputs": [PortConfig(name="cmd_addr", width=8)]},
    )
    Generator(_cfg(_rm(), agents=[bare])).generate_all(tmp_path / "bare")
    sec = _section(
        (tmp_path / "bare" / "spi_driver.svh").read_text(), "drive_item_additional"
    )
    assert "samples none of the DUT's outputs" in sec
    assert "vif.cb1" not in sec
    a = _section((tmp_path / "bare" / "spi_reg_adapter.svh").read_text(), "bus2reg")
    assert "rw.data   = tr.rsp_data;" in a


def test_adapter_example_reads_a_real_field(tmp_path):
    """The bus2reg example names a field the driver can fill (it named
    `tr.rsp_data` whatever the agent's ports), and the constructor says that
    the request item is what bus2reg is handed."""
    ag = AgentConfig(
        name="spi",
        interface="spi_if",
        sequence_item="spi_trans",
        ports={
            "outputs": [PortConfig(name="miso", width=8, randomize=False)],
            "inputs": [PortConfig(name="cmd_addr", width=8)],
        },
    )
    Generator(_cfg(_rm(), agents=[ag])).generate_all(tmp_path)
    a = (tmp_path / "spi_reg_adapter.svh").read_text()
    assert "rw.data   = tr.miso;" in _section(a, "bus2reg")
    assert "rsp_data" not in a
    assert "REQUEST item" in a


def _uncomment(sec):
    return "\n".join(
        line.strip()[2:].strip() for line in sec.splitlines() if line.strip()
    )


def test_bus_agent_note_casts_enum_and_typed_ports(tmp_path):
    """An `enum:` or `type:` port's item field is not the interface's logic
    vector: the example casts it, as the generated monitor does (an uncast copy
    does not compile). The adapter's example reads the widest PLAIN field."""
    ag = AgentConfig(
        name="spi",
        interface="spi_if",
        sequence_item="spi_trans",
        ports={
            "outputs": [
                PortConfig(
                    name="resp", width=2, enum={"OKAY": 0, "ERR": 1}, randomize=False
                ),
                PortConfig(name="flag", width=1, randomize=False),
                PortConfig(name="rdata", width=16, randomize=False),
            ],
            "inputs": [PortConfig(name="cmd_addr", width=8)],
        },
    )
    Generator(_cfg(_rm(), agents=[ag])).generate_all(tmp_path)
    code = _uncomment(
        _section((tmp_path / "spi_driver.svh").read_text(), "drive_item_additional")
    )
    assert "tr.resp = resp_e'(vif.cb1.resp);" in code
    assert "tr.resp = vif.cb1.resp;" not in code
    assert "tr.rdata = vif.cb1.rdata;" in code
    assert "tr.flag = vif.cb1.flag;" in code
    a = _section((tmp_path / "spi_reg_adapter.svh").read_text(), "bus2reg")
    assert "rw.data   = tr.rdata;" in a


def test_bus_agent_note_with_a_custom_frontdoor(tmp_path):
    """With `frontdoor:` the reads go through the front door, not bus2reg: the
    driver's note and the adapter's constructor say so."""
    Generator(_cfg(_rm(frontdoor="spi_fd"))).generate_all(tmp_path)
    sec = _section((tmp_path / "spi_driver.svh").read_text(), "drive_item_additional")
    assert "the front door spi_fd reads THIS item" in sec
    assert "rw_info.value[0]" in sec
    assert "tr.rsp_data = vif.cb1.rsp_data;" in sec
    a = (tmp_path / "spi_reg_adapter.svh").read_text()
    assert "front door spi_fd is installed on every" in a
    assert "provides_responses" not in a


def test_adapter_constructor_names_the_driver_and_the_response_rule(tmp_path):
    """Without a front door the constructor names the bus agent's driver file
    and says what a response item needs (put_response for register items)."""
    Generator(_cfg(_rm())).generate_all(tmp_path)
    a = (tmp_path / "spi_reg_adapter.svh").read_text()
    assert "spi_driver.svh, its drive_item_additional section" in a
    assert "put_response()" in a


def test_a_passive_bus_agent_is_refused():
    bus = _ag().model_dump(exclude_unset=True)
    with pytest.raises(ValueError, match="bus_agent 'spi' is passive") as e:
        _cfg(_rm(), [AgentConfig(**{**bus, "active": False})])
    assert "Set `active: true`" in str(e.value)
    # a passive agent that is not the bus stays legal
    watcher = {
        "name": "mon",
        "interface": "mon_if",
        "sequence_item": "mon_item",
        "active": False,
        "ports": {"inputs": [{"name": "sel"}], "outputs": [{"name": "q"}]},
    }
    _cfg(_rm(), [_ag(), AgentConfig.model_validate(watcher)])


# ---- an item named like a variable of the adapter's methods ------------------


def _load_with_item(folder, item):
    """from a file, as a user writes it: every rule about the name is asked"""
    agent = _ag().model_dump(mode="json", exclude_defaults=True, exclude_none=True)
    agent["sequence_item"] = item
    model = _rm().model_dump(mode="json", exclude_defaults=True)
    cfg = {"project": {"name": "t"}, "dut": {"name": "d"}, "agents": [agent]}
    (folder / "c.yaml").write_text(yaml.safe_dump(cfg | {"register_model": model}))
    return ProjectConfig.from_yaml(folder / "c.yaml")


def test_an_item_tr_is_the_monitors_to_refuse(tmp_path):
    with pytest.raises(ValueError, match="'tr', which the generated spi_monitor"):
        _load_with_item(tmp_path, "tr")


@pytest.mark.parametrize("item", ["bus_item", "rw"])
def test_the_adapter_reaches_an_item_its_arguments_hide(tmp_path, item):
    """`bus2reg(uvm_sequence_item bus_item, ...)` hid the class `bus_item`: exit 0, and
    a bench that did not compile. UVM's argument names stay, for they are the
    override's; the class is reached by another name."""
    Generator(_load_with_item(tmp_path, item)).generate_all(tmp_path)
    adapter = (tmp_path / "spi_reg_adapter.svh").read_text()
    assert f"  typedef {item} bus_tr_t;\n" in adapter
    assert 'bus_tr_t tr = bus_tr_t::type_id::create("reg2bus_tr");' in adapter
    assert "    bus_tr_t tr;\n" in adapter
    assert not re.search(rf"^\s+{item} \w+( =|;)", adapter, re.M)
    assert "bus2reg(uvm_sequence_item bus_item, ref uvm_reg_bus_op rw)" in adapter


def test_the_adapter_of_any_other_item_is_as_it_was(tmp_path):
    Generator(_cfg(_rm())).generate_all(tmp_path)
    adapter = (tmp_path / "spi_reg_adapter.svh").read_text()
    assert "bus_tr_t" not in adapter
    assert 'spi_trans tr = spi_trans::type_id::create("reg2bus_tr");' in adapter


# ---- what register coverage counts -------------------------------------------


def _bus(tmp_path, emit_when=None, **over):
    """`generate` on a bench with a register model: its output, and the collector"""
    agent = _ag().model_dump(mode="json", exclude_defaults=True, exclude_none=True)
    agent["ports"]["inputs"].append({"name": "vld", "width": 1})
    if emit_when:
        agent["emit_when"] = emit_when
    model = _rm(**over).model_dump(mode="json", exclude_defaults=True)
    cfg = {"project": {"name": "t"}, "dut": {"name": "d"}, "agents": [agent]}
    config = tmp_path / "c.yaml"
    config.write_text(yaml.safe_dump(cfg | {"register_model": model}))
    out = tmp_path / "tb"
    done = CliRunner().invoke(main, ["generate", "-c", str(config), "-o", str(out)])
    assert done.exit_code == 0, done.output
    cov = out / "d_reg_cov.svh"
    return done.output, cov.read_text() if cov.exists() else ""


def test_register_coverage_says_that_idle_cycles_count(tmp_path):
    """the monitor publishes on every clock and the predictor takes every item"""
    said, cov = _bus(tmp_path, coverage=True)
    assert "counts idle bus cycles: agent 'spi' has no `emit_when:`" in said
    assert "The monitor publishes one on EVERY clock" in cov


@pytest.mark.parametrize(
    "over, header",
    [
        ({"coverage": True, "emit_when": "vld"}, "only the items with `vld` set"),
        ({"coverage": True, "use_predictor": False}, "made through the register model"),
        ({}, ""),  # no coverage
    ],
)
def test_no_note_where_idle_cycles_do_not_count(tmp_path, over, header):
    said, cov = _bus(tmp_path, **over)
    assert "idle bus cycles" not in said
    assert header in cov and "EVERY clock" not in cov
