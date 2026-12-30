# Code preservation (pragma sections)

QuickUVM regenerates the whole testbench from your YAML config on every `generate`.
To keep hand-written code across regenerations, write it inside **pragma sections**.

## Marker syntax

```systemverilog
// pragma quickuvm custom <section_name> begin
  // your code here — survives every `quick-uvm generate`
// pragma quickuvm custom <section_name> end
```

- The comment may be `//` (SystemVerilog) **or** `#` (filelists / Makefiles).
- `<section_name>` must be unique within a file.
- Markers must sit on their own line; the generator emits them that way.
- A section whose body is empty (or only the generated default) is treated as
  "untouched" — the freshly rendered default flows through on regen. Which body
  is "only the generated default" is known from a record the generator keeps
  (below): a default generated for an OLDER configuration is still untouched.

## The safety contract (fail-closed)

Modelled on Siemens UVMF's `regen.py`, preservation is **fail-closed**:

| Situation | What happens |
|---|---|
| You edit code inside a fence | Preserved on regen. |
| A fence holds the body QuickUVM generated, never edited, and the configuration now generates another | **Refreshed**: the new body flows through (`[=] ... follows the configuration`). |
| You edited such a body, and the configuration now generates another | Preserved — and **reported** (`[!] ... is kept as you edited it, but what QuickUVM generates there has changed`): review it, or empty the section and generate again to take the new content. |
| A section holding a generated body, never edited, no longer exists | Dropped with its body; nothing of yours is in it, so this is not an orphan. |
| A section you edited no longer exists in the new template (renamed/removed) | **`generate` aborts** with a "potential loss of hand edits" error, listing the orphaned sections. Re-run with `--allow-drop` to proceed (your edit is dropped; the old file is backed up unless you also pass `--no-backup`). |
| A marker is malformed (missing `end`, mismatched name, nested, duplicate) | **`generate` aborts** before writing anything, pointing at the offending line. |
| A marker's spacing was changed (a trailing blank or tab, no blank after `//`, two blanks or a tab between the words) | It is the marker still: the section is preserved, and the regenerated file has the template's spelling again (`status` reports the spelling as a difference until then). |
| A line reads like a marker and is not one (`Pragma`, one word mistyped, text before or after it on the line, `///`, a commented-out marker, a marker quoted in a comment or a string) | **`generate` aborts** before writing anything, pointing at the line: a marker is a comment line of its own. Reword the line, or fix the marker. |
| The whole FILE is no longer generated — its agent, test or scoreboard was renamed or removed — and a section of it holds your code | **Reported**, at every `generate` and by `status`, for as long as the file is there (`[!] a_driver.svh is no longer generated ... and holds code of yours`): nothing compiles it any more. Move the code to the new file, then delete the old one. |
| Any overwrite | A rolling `<file>.bak.<N>` copy is written first — existing backups are never overwritten, so every prior version is kept (disable with `--no-backup`). |

This means a regeneration does not silently lose code that sits between two
markers QuickUVM can read, or between two it can tell were meant as markers. It
cannot tell everything: a marker with two of its words mistyped or run together
(`pragma_quickuvm`), or put in another kind of comment (`/* */`, `//!`), is text
like any other, and what it was meant to fence is written over — with the
rolling `.bak` as the only copy.

A file is known for this bench's by the header QuickUVM writes on it: its own name, and
the `project.name` of the configuration or of one of its composed blocks. So a bench of
another project generated into the same folder is not mentioned, and neither are a file
of yours, a copy under another name, or a filelist (it has no header). `--only` says
nothing about such files: it is not about the whole bench.

**A refused generation writes nothing.** Every file is rendered, merged and
checked before the first one is written, so when `generate` aborts — for a
malformed marker, an orphaned section, any refusal about any file — the output
folder and `quickuvm_sections.json` are exactly as they were. (Up to 1.5.0 the
files were written one by one, and the ones listed before the refused file had
already been replaced.) A write that FAILS half way — a full disk, a read-only
file — is another matter: the files before it are written, and the record says
which.

## The DUT's file: a stub until you replace it

`<dut>.sv` is generated as a stub, and it is the one file you are invited to
replace whole. Two ways to make it your design, and both survive a regeneration:

- **Fill the stub in.** Write the logic in its `dut_logic` section. The module's
  port list keeps following the configuration; your body is kept like any other
  section.
- **Replace the file** with your design. A `<dut>.sv` with something in it and
  none of QuickUVM's markers (no marker line, and none that reads like one) is
  taken for yours: `generate` does not render, merge or write it, lists it as `[=]` and
  says so in a line of its own, and `status` reports it as your design. Its
  ports are then yours to keep in step with the configuration. To get the stub
  back, delete the file and generate.

What decides is the marker lines, read as the merge reads them: a stub with one
marker deleted or mistyped is still a stub, and the merge refuses it as it
refuses any malformed file. A design that merely mentions the words in a comment
stays yours; one that quotes a whole marker is refused the same way. The
file is found by its name: rename `dut.name` and the new `<dut>.sv` is a stub
again, with your design left under the old name.

(Up to 1.5.0 a replaced file had no marked section to keep, so it was rewritten
as the stub at the next `generate`, with the design moved to a `.bak`: exit 0,
and a bench that compiled the stub.) Real RTL that lives elsewhere is named in
`sim.rtl_filelist`, which `compile.f` then reads in place of the stub.

## Generated bodies follow the configuration (`quickuvm_sections.json`)

Some sections are not empty hooks: they ship a body the generator writes from the
configuration — the DUT instance in `tb_top.sv`, the DUT stub, the predictor, the
clock and reset generators (see "Available sections"). Such a body has to change
when the configuration does: add an agent, and the DUT instance gains its ports.

The body on disk alone cannot say whether it is yours. A default generated for
the previous configuration differs from the new default exactly as a hand edit
does — and so does a default from which you deliberately DELETED a line. So the
generator keeps a small record next to the generated files,
`quickuvm_sections.json`: for each section it wrote a body into, a fingerprint of
that body. On the next `generate`:

- the body still carries its fingerprint → it was never edited → the new body
  replaces it;
- it does not → it is yours → it is kept, and reported once if what QuickUVM
  generates there has changed in the meantime.

The record holds fingerprints only (no code, no paths, no timestamp), lists only
sections that have a generated body, and regenerates byte-identically. A file that is no
longer generated stays in it until you delete the file. **Keep it
with the generated files** — commit it with them, copy it with them.

Without the record (an output folder generated by QuickUVM 1.3.0 or older, or one
copied without it) nothing can be told apart, so nothing is taken: every body that
differs from the new default is kept, as it always was, `generate` names what it
kept (`[!] kept as found: tb_top.sv:dut_connections, ...`) and starts the record.
If the configuration changed since that folder was generated, compare those
sections with a fresh generation once — before this record existed, a bench
generated again after an agent was added kept its old DUT instance, with the new
agent's ports unconnected.

## CLI

```bash
quick-uvm generate -c cfg.yaml -o tb/            # fail-closed, writes .bak backups
quick-uvm generate -c cfg.yaml -o tb/ --allow-drop   # proceed past orphaned sections
quick-uvm generate -c cfg.yaml -o tb/ --no-backup    # skip .bak files
quick-uvm status   -c cfg.yaml -o tb/            # classify every file (see below)
```

`status` reports, per file:
- **user-modified** — fenced sections you have edited (will be preserved).
- **user-modified, and the generated content has changed since** — the same, for a
  section whose generated body is no longer what it was when you edited it.
- **generated content, never edited (regen will refresh)** — a generated body the
  configuration has outgrown.
- **ORPHANED (will be LOST)** — edited sections with no home in the new template.
- **differs from what this configuration generates (regen will overwrite)** — the text
  outside the sections is not what a regen would write: the configuration has changed
  since, or the file was edited there by hand. The two look the same from here.
- **not generated yet** — a file of this configuration that is not in the folder.
- **no longer generated by this configuration, and holds code of yours** — see the table
  above.
- **MALFORMED MARKERS** — a regen would fail closed until fixed.

A clean tree reports "Clean: every file matches the generator."; a folder with none of
the files, "Nothing is generated in <folder> yet".

## Available sections

Empty fences (write custom code here):

| File | Sections |
|---|---|
| `<trans>.svh` | `class_item_additional`, `do_copy_additional`, `do_compare_additional`, `convert2string_additional` |
| `<agent>_cfg.svh` / `<dut>_env_cfg.svh` | `config_var_additional` |
| `<adapter>.svh` (register_model) | `class_item_additional`, `new_additional`, `reg2bus`, `bus2reg` |
| `<dut>_reg_test.svh`, `<dut>_csr_<kind>_test.svh` (register_model) | `config_additional`, `reg_test_pre` / `csr_test_pre`, `reg_test_post` / `csr_test_post` |
| `<if>.sv` | `signals_additional`, `clocking_block_additional` |
| `<agent>_driver.svh` | `class_item_additional`, `initialize_additional`, `drive_item_additional` |
| `<agent>_monitor.svh` | `class_item_additional`, `sample_dut_additional` |
| `<agent>_agent.svh` | `class_item_additional`, `build_phase_additional`, `connect_phase_additional` |
| `<agent>_cov.svh` | `class_item_additional`, `coverpoints_additional` |
| `<agent>_seq.svh` | `do_item_constraints` |
| `<dut>_env.svh` | `class_item_additional`, `build_phase_additional`, `connect_phase_additional` |
| `<dut>_base_test.svh` | `class_item_additional`, `build_phase_additional` |
| `<test>.svh` | `build_phase_additional` (before the configuration exists), `config_additional` (after), `sequence_additional` (the sequence exists and has not started; only where the test starts one sequence: not with several instances, nor where no agent sends stimulus), `run_phase_additional` |
| `<dut>_comparator.svh` / `<dut>_predictor.svh` | `class_item_additional` |
| `<dut>_tb_pkg.sv` | `imports`, `sequences_additional` |
| `pkg.f` / `run.f` | `extra_pkg_files`, `extra_run_args` |

Fences that ship with a **generated body** you may replace or edit in place (your
edits override it; an untouched one follows the configuration — see above). Among
them:

| File | Section |
|---|---|
| `<dut>.sv` | `dut_logic` |
| `<dut>_reference_model.svh` | `prediction_logic` |
| `tb_top.sv` | `dut_connections` (the DUT instance), `reset_generator` |
| `clkgen.sv` | `clock_generator` |
| `<agent>_seq.svh`, each library sequence | `class_item_additional` (`` `uvm_declare_p_sequencer ``) |
| `<trans>.svh` | `convert2string_additional` |

`quickuvm_sections.json` lists exactly the ones of your bench. A section you empty gets
its generated body back; to keep it without one, leave a comment in it.

### A parameter of your own, from the test to the driver and the model

Three sections are enough:

```systemverilog
// cmd_cfg.svh, config_var_additional: declare it, with its default
int unsigned max_hold = 0;

// cmd_driver.svh, drive_item_additional: use it (the item stays on the pins longer)
repeat ($urandom_range(cfg.max_hold)) @vif.cb1;

// slow_test.svh, config_additional: change it, for this test only
env_cfg.cmd_cfg.max_hold = 20;
```

These have a way to the field already:

| Where | How it reads the field |
|---|---|
| the agent's driver, monitor | `cfg.max_hold` |
| the agent's sequences | `p_sequencer.cfg.max_hold` |
| the predictor, the scoreboard, the environment, a test | `env_cfg.cmd_cfg.max_hold` |
| a virtual sequence | `p_sequencer.cmd_sqr.cfg.max_hold` (an active agent) |
| a sequence of ANOTHER agent | the test gives it the value, see below |

Some benches have other names for the same things; `<dut>_env_cfg.svh` and
`<dut>_virtual_sequencer.svh` list them:

- on a subsystem, a block's agent is `env_cfg.<block>_cfg.cmd_cfg` in the tests and in a
  cross-block scoreboard, and `p_sequencer.<block>_cmd_sqr` in a virtual sequence. One
  level further down: `env_cfg.<subsystem>_cfg.<block>_cfg.cmd_cfg` and
  `p_sequencer.<subsystem>_vsqr.<block>_cmd_sqr`;
- the configuration of a subsystem's boundary agent is `env_cfg.<agent>_cfg_h`;
- in a block composed twice, or with `namespace: true`, the agent's name begins with the
  block's in every one of these: `env_cfg.u_a_cfg.u_a_cmd_cfg`,
  `p_sequencer.u_a_u_a_cmd_sqr`;
- with `replicas` there is one per instance, `env_cfg.cmd_0_cfg`, and with `instances`
  one per name, `env_cfg.<instance>_cfg`.

The comparator and the coverage collector have no handle. Declare a field in their
`class_item_additional` and set it in the environment's `connect_phase_additional`, e.g.
`<scoreboard>.cmp.<field> = env_cfg.cmd_cfg.max_hold;`.

So write a value that both the agent and the model need once, in the configuration
(`examples/memslave` does: `data_key`). A reference model in C is the exception: its
bridge is generated and passes the transaction's fields only.

The handles are set by the parent right after it creates the component, so they are
there from its `build_phase` on.

A sequence declares its sequencer in the default body of `class_item_additional`. If you
have your own code in that section, add the line
`` `uvm_declare_p_sequencer(cmd_sequencer) `` to it. A responder's own sequence
(`<agent>_responder_seq`) has the line outside the section: do not add it there. The
line is left out, and cannot be added, for an agent called `m`, `p`, `get`, `set` or
`m_set_p` (inside a sequence `m_sequencer` is a member of UVM's), and for one whose item,
parameter or library sequence is called `p_sequencer`.

An agent must work without its neighbours, so its sequences do not see their
configuration. When a value of one agent matters to a sequence of another, the test
passes the value on, between the sequence's creation and its start:

```systemverilog
// mode_test.svh, sequence_additional (the test's `sequence:` is a sequence of `bus`)
seq.cpol = env_cfg.spi_cfg.cpol;
```

A test has two sections around `super.build_phase`. In `build_phase_additional`,
before it, `env_cfg` is still null: that is the place of a factory override or a
`uvm_config_db::set`. In `config_additional`, after it, the configuration is complete
and the environment is not built yet.

### The same test with other values

A value can also come from the command line. Read it once, in `config_additional`:

```systemverilog
void'($value$plusargs("MAX_HOLD=%d", env_cfg.cmd_cfg.max_hold));
```

`make run TEST=slow_test PLUSARGS="+MAX_HOLD=20"` then runs it with that value, and
`regress.runs` puts such runs in the regression, without a test class for each:

```yaml
regress:
  seeds: 5
  runs:
    - {name: hold20, test: slow_test, plusargs: {MAX_HOLD: 20}, seeds: 2}
```

`make regress` runs `slow_test` as before and `hold20` next to it, each in its own
folder (`out/runs/hold20.1`) with its own coverage; `make run RUN=hold20` runs it alone.
In the Makefile `TEST` is the test that runs and `RUN` the name of the run.
`plusargs.txt` in the folder says what the run was given. `KEY:` with no value is a bare
`+KEY`. YAML reads `0x10` as 16 and `010` as 8: quote a value that must stay as written.

`sb_enable` is there for a test that must not be checked: `uvm_config_db#(bit)::set(this,
"*", "sb_enable", 0)` in `build_phase_additional` stops the comparators. The predictor
still runs.

If a value does not arrive, add `+UVM_CONFIG_DB_TRACE`: it lists every `set` and `get`.
