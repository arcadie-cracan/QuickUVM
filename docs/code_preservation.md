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
| Any overwrite | A rolling `<file>.bak.<N>` copy is written first — existing backups are never overwritten, so every prior version is kept (disable with `--no-backup`). |

This means a regeneration does not silently lose code that sits between two
markers QuickUVM can read, or between two it can tell were meant as markers. It
cannot tell everything: a marker with two of its words mistyped or run together
(`pragma_quickuvm`), or put in another kind of comment (`/* */`, `//!`), is text
like any other, and what it was meant to fence is written over — with the
rolling `.bak` as the only copy.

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
sections that have a generated body, and regenerates byte-identically. **Keep it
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
- **out-of-band edits** — changes to *generated* (non-fenced) regions, which a regen
  will overwrite.
- **MALFORMED MARKERS** — a regen would fail closed until fixed.

A clean tree reports "Clean: every file matches the generator."

## Available sections

Empty fences (write custom code here):

| File | Sections |
|---|---|
| `<trans>.svh` | `class_item_additional`, `do_copy_additional`, `do_compare_additional`, `convert2string_additional` |
| `<agent>_cfg.svh` / `<dut>_env_cfg.svh` | `config_var_additional` |
| `<adapter>.svh` (register_model) | `class_item_additional`, `new_additional`, `reg2bus`, `bus2reg` |
| `reg_test.svh` (register_model) | `reg_test_pre`, `reg_test_post` |
| `<if>.sv` | `signals_additional`, `clocking_block_additional` |
| `<agent>_driver.svh` | `class_item_additional`, `initialize_additional`, `drive_item_additional` |
| `<agent>_monitor.svh` | `class_item_additional`, `sample_dut_additional` |
| `<agent>_agent.svh` | `class_item_additional`, `build_phase_additional`, `connect_phase_additional` |
| `<agent>_cov.svh` | `class_item_additional`, `coverpoints_additional` |
| `<agent>_seq.svh` | `class_item_additional`, `do_item_constraints` |
| `<dut>_env.svh` | `class_item_additional`, `build_phase_additional`, `connect_phase_additional` |
| `<dut>_base_test.svh` | `class_item_additional`, `build_phase_additional` |
| `<test>.svh` | `build_phase_additional` (before the configuration exists), `config_additional` (after), `run_phase_additional` |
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
| `<trans>.svh` | `convert2string_additional` |

`quickuvm_sections.json` lists exactly the ones of your bench.

### A parameter of your own, from the test to the driver

Three sections are enough:

```systemverilog
// cmd_cfg.svh, config_var_additional: declare it, with its default
int unsigned max_hold = 0;

// cmd_driver.svh, drive_item_additional: use it (the item stays on the pins longer)
repeat ($urandom_range(cfg.max_hold)) @vif.cb1;

// slow_test.svh, config_additional: change it, for this test only
env_cfg.cmd_cfg.max_hold = 20;
```

The agent hands `cfg` to its driver, monitor and sequencer when it creates them, so
the field is there from their `build_phase` on. A sequence reaches it through its
sequencer: declare `` `uvm_declare_p_sequencer(cmd_sequencer) `` in its
`class_item_additional` and read `p_sequencer.cfg.max_hold`. On a subsystem bench a
block's agent is `env_cfg.<block>_cfg.<agent>_cfg`.

A test has two sections around `super.build_phase`. In `build_phase_additional`,
before it, `env_cfg` is still null: that is the place of a factory override or a
`uvm_config_db::set`. In `config_additional`, after it, the configuration is complete
and the environment is not built yet.
