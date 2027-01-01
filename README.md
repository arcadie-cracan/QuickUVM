# QuickUVM

**v1.13.0** — stable; the schema is frozen since 1.0.0 with a teaching-error
deprecation policy. See [CHANGELOG.md](CHANGELOG.md).

A Python/Jinja2 UVM testbench generator based on the
[Paradigm Works `uvmtb_template`](https://github.com/cliffordcummings/uvmtb_template)
style (Cliff Cummings / Sunburst Design).

User-written code is preserved across regenerations via **pragma sections**
inspired by the Siemens UVMF framework:

```systemverilog
// pragma quickuvm custom prediction_logic begin
  // your code here — survives every `quick-uvm generate`
// pragma quickuvm custom prediction_logic end
```

Preservation is **fail-closed**: if a regeneration would orphan code you wrote (a
section the new template no longer emits) or finds a malformed marker, `generate`
aborts before writing anything, and a rolling `<file>.bak.<N>` backup is taken on every
overwrite (existing backups are never overwritten). A section that holds a body QuickUVM
generated — the DUT instance, the stubs — follows the configuration for as long as you have
not edited it; `quickuvm_sections.json`, written next to the generated files, is the record
that tells the two apart.
See [`docs/code_preservation.md`](docs/code_preservation.md) for the full contract, the
list of available sections, and the `status` command; a comparison against UVMF, Doulos
Easier UVM, icdk uvmgen and gen_uvm is in [`docs/comparison.md`](docs/comparison.md).

---

## Design philosophy — simple by default, powerful when needed

QuickUVM aims to keep the promise in its name — **quick adoption, low barrier to entry, a
gentle learning curve** — while scaling up to complex, industrial-grade functional
verification. Borrowing the KDE Community principle, it should be **simple by default and
powerful when needed**: trivial for a student or a single-block bring-up, yet capable of
growing into a full industrial environment.

This is a design constraint on every feature, not just a slogan:

- **The simple path stays simple.** A few lines of YAML produce a running bench; the flat,
  single-package default is never harder to reach because advanced capability exists.
- **Complexity is opt-in and additive.** New capabilities (multi-agent analysis, register
  models, …) are off by default and leave output **byte-identical** when unused —
  progressive disclosure, never a tax on the basic case.
- **Sane defaults, with escape hatches.** Good defaults out of the box; the escape hatch
  for arbitrary complexity is the pragma/user-code regions, not an ever-growing config.
- **Useful in education *and* industry.** The teaching/small-block use case is a
  first-class goal, not a stepping stone to be engineered away.

Every roadmap phase (see [`docs/parity_roadmap.md`](docs/parity_roadmap.md)) is judged
against this "simplicity budget."

---

## Installation

```bash
python -m venv .venv
source .venv/bin/activate
pip install .
```

Or in editable / dev mode:

```bash
pip install -e ".[dev]"
```

**Requirements:** Python ≥ 3.10, Jinja2, PyYAML, Click, Pydantic v2.

---

## Quick start

```bash
# 1. scaffold a config
quick-uvm init --name my_dut --output my_dut.yaml

# 2. edit my_dut.yaml (ports, tests, …)

# 3. generate the testbench
quick-uvm generate --config my_dut.yaml --output tb/

# 4. add your logic inside the pragma sections, then regenerate freely
quick-uvm generate --config my_dut.yaml --output tb/
```

---

## CLI reference

| Command | Description |
|---|---|
| `quick-uvm generate` | Generate (or regenerate) all files. Fail-closed; `--allow-drop` / `--no-backup` to override |
| `quick-uvm init` | Scaffold a starter YAML config |
| `quick-uvm list` | List files that would be generated (dry-run table) |
| `quick-uvm resolve` | Print the effective configuration as JSON: defaults applied, with provenance (`inferred`); with `knobs:`, every field, its address and what each test gives it |
| `quick-uvm manifest` | Print a JSON map of each configuration element to the files it generates |
| `quick-uvm describe` | `manifest`, `resolve` and `status` in one JSON answer, for a tool that asks all three after every change: one start instead of three |
| `quick-uvm add-test` | Write a new test at the end of `tests:` (comments and layout stay) and regenerate the files that list the tests |
| `quick-uvm status` | What a regeneration would do to each file: create it, change it, keep your code; code that would be lost, malformed markers, and files this configuration does not generate that may hold code of yours |

Run `quick-uvm <command> --help` for full option details.

---

## Config format

The file is YAML, in UTF-8 (with or without a byte-order mark). A key written twice in
one block is refused, and an error names the line and the entry it is about. YAML reads
`on`, `off`, `yes` and `no` as true / false: a name spelled like that is written in
quotes (`enum: {"OFF": 0, "ON": 1}`).

```yaml
project:
  name: simple_reg
  author: you
  year: 2026
  uvm_version: "1.2"   # "1.2" (default) or "1.1d" — selects version-specific UVM APIs

dut:
  name: simple_reg
  clock: clk
  reset: rst_n           # the reset PORT. Left out, it is `rst_n`: a DUT that has no
                         # reset port must say so with `reset: ""`, or the testbench
                         # top connects a port the DUT does not have.
  combinational: false   # opt-in: the DUT is purely combinational (no clock/reset).
                         # The clock is kept as a TB cadence (one vector/cycle) but
                         # NOT connected to the DUT; the stub is always_comb; and the
                         # monitor samples inputs+outputs together (0-cycle latency)
                         # race-free via a monitor clocking block. The cadence period
                         # must exceed the DUT's combinational settling time.
  unverified_ports: [scan_en, test_mode]
                         # port-coverage waiver: DUT ports deliberately OUT of
                         # verification scope (scan/test/debug pins). Not checked
                         # against the RTL (the generator never sees it), but a
                         # waived port that an agent also connects is rejected.
                         # Rendered as a comment above dut_inst in tb_top;
                         # RTL-aware tooling (QuickUVM Architect) reads it to
                         # silence port-not-covered diagnostics.

clock:
  period: 10             # 2 or more, odd too; for 1 ns write {period: 1000, unit: ps}
  unit: ns
  drive_offset_pct: 20
  # name: core_clk     # the clock NET of tb_top (default `clk`). The DUT's port
                       # is dut.clock above: `.clk(core_clk)`. (In a LIST of
                       # clocks the name is the DUT's port too, and dut.clock
                       # is one of the listed names, or left out.)

# Reset config mirrors clock: a MAPPING for the single reset, or a LIST of
# domains (multi-reset). dut.reset above is just the PORT name, like dut.clock.
reset:
  active_low: true
  external: false   # WHO DRIVES THE RESET. true: a generated top-level reset
                    # generator (every interface takes the reset as an input;
                    # reset-gates driver + monitor). false: an agent — the port
                    # must be one of its ports (as `rst_n` is below). UNSET: the
                    # top drives it unless an agent declares the port, and
                    # `quick-uvm resolve` reports the choice as `inferred`.
                    # `false` with no agent declaring the port is an error.

agents:
  - name: reg
    interface: reg_if
    sequence_item: reg_seq_item
    seq_item_style: manual   # or field_macros
    active: true
    knobs:            # opt-in: fields of reg_cfg, which the driver, the monitor, the
                      # sequences and the model can read. Exactly one of `width:` (1 to
                      # 64 bits, unsigned), `type: int` and `enum:`
      - {name: idle_cycles, width: 8, default: 0, description: "clocks after an item"}
      - {name: mode, enum: {fast: 0, slow: 1}, default: fast}
    ports:
      inputs:
        - name: din
          width: 16
          randomize: true
        - name: rst_n
          width: 1
          randomize: true
      outputs:
        - name: dout
          width: 16
          randomize: false
        # - {name: irq_n, pullup: true}   # a line the DUT pulls low or RELEASES:
                                          # reads 1 when nobody drives it

tests:
  - name: test_rand
    num_items: 100   # items of the default sequences. A test that selects a library
                     # sequence says `sequence: {agent:, name:, count:}` instead
  - name: slow_test
    knobs: {reg.idle_cycles: 3, reg.mode: slow, test.bursts: 20}   # <container>.<knob>

# Optional — fields that belong to no agent: of the environment (`env.<knob>`), and of
# the tests (`test.<knob>`: one declaration, each test has its value).
# A run changes any of them: the simulator's +knob.reg.idle_cycles=9 +knob.test.bursts=2.
# A mistyped address, a value that does not fit, `+knobs.` or `+knob=` stops the run.
knobs:
  env:
    - {name: expect_error, width: 1, default: 0}
  test:
    - {name: bursts, width: 8, default: 1, description: "how often a test repeats its sequence"}

# Optional — declarative analysis routing (multi-agent). When omitted, a single
# scoreboard + coverage collector are wired to the first agent (legacy behaviour).
analysis:
  coverage: [reg]                 # one <agent>_cov collector per listed agent
  scoreboards:
    - {name: sbd, source: reg}    # <dut>_scoreboard, fed by the source agent's `ap`
                                  # (<dut>_<name>_scoreboard when there are several)

# Optional — front-door register model (RAL). The uvm_reg_block is generated
# externally (e.g. reggen/SystemRDL); QuickUVM generates the adapter skeleton
# (reg2bus/bus2reg = pragma sections you fill), env/test wiring, and a reg test.
register_model:
  package: angle_sensor_regs_uvm_pkg   # external uvm_reg package to import
  block:   angle_sensor_regs_c         # uvm_reg_block class
  map:     default_map
  bus_agent: reg                       # agent whose sequencer drives front-door
  adapter:   reg_adapter
  use_predictor: true                  # explicit prediction via the agent ap
  reg_test:      true                  # generate hw_reset + bit_bash test
  # Backdoor (optional): point at the regfile instance so peek/poke hit RTL
  # storage (needs the reg block to carry hdl_path slices). reg_test_door=backdoor
  # runs the register test via backdoor (sidesteps bus protocol quirks).
  backdoor_root: top.dut_inst.regs_inst
  reg_test_door: backdoor              # frontdoor (default) | backdoor
  frontdoor: reg_frontdoor             # generate+install a custom uvm_reg_frontdoor (body = pragma)

# Optional — K2 whitebox probes: OBSERVE-only taps of INTERNAL DUT signals (never
# driven). `path` is relative to the DUT instance; a generated probe interface + a
# passive probe monitor let you assert/cover buried state (FSM, FIFO level, ...).
# A block that a subsystem composes (`subenvs:`) takes its probes along: each composed
# instance is observed on its own. They are written here, in the block's file, and not
# in the subsystem's.
probes:
  - {name: fifo_lvl,  path: u_core.u_fifo.fill_level, width: 4, coverage: true}
  - {name: fsm_state, path: u_core.state_q, enum: {IDLE: 0, RUN: 1, DONE: 2}, width: 2, coverage: true}
  - {name: dsp_acc,   path: u_dsp.acc, real: true}   # SVA-checkable; not covergroup-legal
  - name: req                                        # a packed struct: one coverpoint per member
    path: u_core.req_q
    struct: [{name: op, width: 2, enum: {RD: 0, WR: 1}}, {name: len, width: 6}]
    coverage: true
```

See [`examples/regfile/`](examples/regfile/) (RAL) and [`examples/wbx/`](examples/wbx/)
(whitebox probes) for working examples; the first one has `knobs:` too. How such a field
gets its value, and where it is read:
[`docs/code_preservation.md`](docs/code_preservation.md#a-parameter-of-your-own-from-the-test-to-the-driver-and-the-model).

---

## Generated file set

For a DUT `<dut>`, agent `<ag>` (whose transaction class is the `sequence_item:` name,
e.g. `<ag>_seq_item`), and test `<t>`, QuickUVM generates:

```
clkgen.sv             <dut>.sv (stub)       <ag>_if.sv
<ag>_seq_item.svh     <ag>_cfg.svh          <ag>_sequencer.svh
<ag>_driver.svh       <ag>_monitor.svh      <ag>_agent.svh
<ag>_cov.svh          <ag>_seq.svh
<dut>_predictor.svh   <dut>_comparator.svh  <dut>_scoreboard.svh
<dut>_reference_model.svh
<dut>_env_cfg.svh     <dut>_env.svh         <dut>_base_test.svh
<t>.svh               tb_top.sv             <dut>_tb_pkg.sv
pkg.f                 run.f                 (+ Makefile with `regress:`)
(+ <dut>_plusargs.svh with `knobs:`, and <dut>_test_cfg.svh with `knobs: test:`)
```

---

## Coding standards

QuickUVM has two codebases with different stakes, plus the Jinja bridge — each has a
short, **tool-enforced** style guide (CI runs them on every PR):

- [`docs/style_python.md`](docs/style_python.md) — the generator: **Ruff** (format + lint)
  + **mypy** (lenient→ratchet), via `pre-commit` and CI.
- [`docs/style_systemverilog.md`](docs/style_systemverilog.md) — the **generated UVM**
  (the product): Cliff Cummings / Sunburst baseline, 100-column, `_seq_item` transaction
  naming, gated by **Verible** lint in CI.
- [`docs/style_templates.md`](docs/style_templates.md) — `*.j2` template hygiene
  (no `{%-` strips, isolated pragma markers, deterministic output).

The generated output follows the Paradigm Works flat-package style: all components in a
single `tb_pkg.sv`, interface passing via `uvm_config_db`, clocking-block-driven I/O, and
`extern` method bodies in separate `.svh` files.

---

## License

The `uvmtb_template/` reference files are copyright Paradigm Works / Cliff Cummings and included here for reference only — see [`uvmtb_template/LICENSE`](uvmtb_template/LICENSE).

The QuickUVM generator code (`quick_uvm/`, `tests/`, `examples/`, templates) is released under the MIT License — see [`LICENSE`](LICENSE).
