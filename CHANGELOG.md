# Changelog

## Unreleased

### A subsystem top does what its configuration says

Six things a bench with `subenvs` accepted and did not do — each validated, each
exited 0 with no warning. Found from QuickUVM Architect's "Create subenv" on a bench
that has agents of its own. **Every committed example regenerates byte-identically**;
what changes is the output of configurations that used one of these.

- **The boundary agents' clock** (#140). A subsystem top instantiates its own
  (boundary) agents' interfaces on `clk`, and declared and drove that net only when no
  composed block was clocked, or when at least one was combinational. With EVERY block
  clocked — each on its own `<block>_clk` — `clk` was an implicit, undriven wire: the
  bench elaborated with a warning (`*W,CSINFI implicit wire has no fanin`) and its
  test never ended. The top now declares and drives `clk` whenever it has boundary
  agents. That clock is generated from the TOP's `clock:` under the clocked blocks'
  `-timescale`, and nothing scales one into the other — so the two units must now
  agree whenever something is on `clk` (see the refusals below).
- **A declared virtual sequence is generated** (#126): `<name>.svh`, a class over the
  top's boundary agents, next to `<top>_vseq`. It used to get no file.
- **A test starts what it names** (#141). Every test of a subsystem top started
  `<top>_vseq`. Now, as on a flat bench: its `vseq:` (a declared one, or `<top>_vseq`
  by name), else its `sequence:` (a library sequence of a boundary agent, with the
  `count` override), else `<top>_vseq`. A test that names one runs that and nothing
  else — the composed blocks' stimulus is `<top>_vseq`'s.
- **`auto_vseq_mode` and `auto_virtual_sequences` are read** (#141).
  `auto_vseq_mode: sequential` starts `<top>_vseq`'s sequences one after another
  instead of in a `fork … join`. With `auto_virtual_sequences: false` a test that
  names nothing starts the first boundary stimulus agent's default sequence, as on a
  flat bench; `<top>_vseq` is still generated (a parent composition starts it, and a
  test may name it).
- **A `from_vip` boundary agent is referenced** (#142). Its source was generated
  again inside the bench — eleven files — and the bench compiled that copy, not the
  VIP. The top test package's filelist now chains the VIP's own with `-F`, as a flat
  bench's env package does, and no agent file is generated. The VIP's manifest
  (`.qvip`) now records the reset port of each agent's interface (a new `reset:` key,
  written only when there is one), because the consumer instantiates that interface
  and the two must agree.
- **`sim:` generates its files** (#143): `compile.f` and one wrapper per requested
  tool, as on a flat bench. A subsystem's `compile.f` has no DUT stub line — the
  composed blocks' RTL comes from `sim.rtl_filelist` or the `extra_compile_files`
  block. A composed block's C reference model (`<block>_reference_model.c`) is passed
  to the simulator by the wrappers, and is now listed in the subsystem's `run.f` too
  (it was generated and compiled by nothing).

**What a tool or a user will notice**

- `quick-uvm resolve`, on a composition: a declared virtual sequence is no longer
  marked `"wired": false`; the top sequence's entry carries its `mode`; and each test
  says what it `starts` (`{"name": "t", "origin": "declared", "starts": "<class>"}`).
  A flat bench's tests are reported as before.
- One difference from a flat bench, on purpose: declaring `virtual_sequences` does not
  REPLACE the automatic one. `<top>_vseq` is how the composed blocks get their
  stimulus, so it stays, and a test that names nothing still starts it.
- **New refusals when the configuration is loaded**, each for a configuration that
  exited 0 and did something else:
  - a declared virtual sequence of a subsystem top named like ANOTHER generated file
    of the composition — `<top>_vseq`, a test, the top's env, a sequence, or anything
    a composed block generates (its own virtual sequence of that name): the whole
    composition is one folder and one name space, and the two files were one;
  - `auto_virtual_sequences: false` on a subsystem top with no active boundary agent
    and a test that names neither `vseq:` nor `sequence:` (nothing for it to start).
    Asked of the bench that is generated only — not of a cluster composed by another;
  - a subsystem top whose `clock:` unit differs from its clocked blocks', when it has
    boundary agents or a combinational block (the default is 10 ns: a top over `ps`
    blocks needs `clock: {period: …, unit: ps}`). The mixed shape generated the
    wrong period before, in silence;
  - a `from_vip` agent whose VIP interface takes a reset the consumer cannot connect:
    always on a subsystem top (it has no reset), and on a flat bench without a
    top-driven reset. Only for a VIP generated from this version on — an older
    manifest does not say, and is not judged;
  - `sim: {bender: true}` on a packaged bench or a subsystem. It was already refused,
    by a bare exception out of `generate`, `list` and `manifest`.
- **New refusals at `generate`**, about what is already in the output folder
  (nothing is written, nothing is deleted):
  - a generated copy of a `from_vip` agent's files next to the bench — see
    "Upgrading" below;
  - `clk` declared or driven twice in a subsystem's top.

**Upgrading a subsystem bench generated by an earlier version**

- *A `from_vip` boundary agent.* The earlier versions wrote the agent's files into
  the bench (`<agent>_if.sv`, `<agent>_driver.svh`, … `<agent>_pkg.sv`). They are no
  longer generated, and they must go: the VIP's `<agent>_pkg.sv` is now compiled from
  the VIP's folder, and its `` `include``s would resolve to the stale copies first
  (`+incdir+.`, and the simulator runs in the bench's folder). `generate` refuses and
  lists them; move anything hand-written in them into the VIP, delete them, generate
  again.
- *The hand-written clock.* If the missing `clk` was worked around by declaring it in
  a marked region of the top (`logic clk; clkgen #(10) ck (clk);`), remove those
  lines: the top declares it now, and `generate` refuses the duplicate.
- *Files that are generated now.* `compile.f`, `sim_<tool>.sh` and
  `<virtual sequence>.svh` did not exist for a subsystem; a hand-written file of one
  of those names is replaced, as any unmarked file is (a `.bak.N` is kept unless
  `--no-backup`).

**Known, and not changed here**

- (#145) A subsystem top's boundary agents have no reset, and start driving at the
  first `clk` edge, while every clocked block is held in reset for five edges of its own
  clock. A test that only runs a short boundary sequence can end before the blocks
  leave reset (the simulated `sequence:` test ended at 35 ns, the blocks' resets are
  released after 45), and a scoreboard from a boundary agent to a clocked block's
  agent would compare two streams that do not start together (read in the generated
  code; no such scoreboard was simulated).
- A composed LEAF's own `virtual_sequences`, `auto_vseq_mode` and
  `auto_virtual_sequences` are still not read by the composition: `<top>_vseq` starts
  each of its agents' default sequences. (A nested cluster's `auto_vseq_mode` is.)
- Still accepted and without effect on a subsystem top: `num_items` of any test but
  the first, `project.imports` in the top test package, `dut.unverified_ports`,
  `kind: selftest`.

Simulated on Xcelium 25.09 (by hand, not in CI): two clocked blocks, three boundary
agents — one consumed from a VIP — run through the generated `sim_xcelium.sh`; four
tests, each starting what it names, and the sequential / automatic-off variants. All
end with 0 errors, and the elaboration warning is gone. Also simulated: a bench
generated by 1.3.0 and regenerated in place runs the STALE copy of the VIP's sequence
(the reason for the refusal above); and a composed block's C reference model is
compiled and called, through the wrapper and through `run.f`.

### Legal configurations that did not produce a bench

- **A composition with `tests: []` generates** (#124). `tests: []` is a legal
  configuration, and on a bench with `subenvs` `generate` crashed with a Jinja
  traceback (`list object has no element 0`): the comment at the head of the
  subsystem `run.f` named `tests[0]`. With no test declared it now names
  `<dut>_base_test` — the one test class that is generated; it builds the env and
  starts no sequence, and the comment says so. With a test declared the output is
  unchanged.
- **`replicas` / `instances` where the env is packaged are refused** (#125). The
  packaged env package (`<dut>_env_pkg.sv`) knows the single scoreboard and the
  declared set, not the per-instance one: it included files that are not generated
  (four, with at most one declared scoreboard) and left the per-instance files
  that ARE generated included by nothing — exit 0. This is read from the generated
  includes; no simulator was run. Two routes reached it, and both are now
  validation errors:
  - `replicas` on `layout: packaged`. That covers `kind: selftest` and a bench that
    consumes the agent by reference (`from_vip`), which are packaged. Agent
    `instances` already had a fence of this kind.
  - a block with `replicas` or `instances` composed under `subenvs`: every composed
    block is emitted as an env package, whatever its own `layout` says, and the
    subsystem top wired a single interface for the whole array.

  **These refuse configurations that used to exit 0.** A `kind: vip` with `replicas`
  is not refused — it emits agent packages and no env package — but nothing
  generated can consume it yet: a by-reference consumer is packaged.
- **Locked against the output**: for the top configuration of every example
  directory, every `` `include`` in a generated file names a generated file, every
  generated `.svh` is included by something, and every generated `.sv` / `.c` is
  named in a generated filelist.

## 1.3.0 — 2026-11-28

One change since 1.2.0: `quick-uvm resolve` now answers by the bench's shape. Its
JSON gains two keys (`instances`, `wired`) and reports less on three shapes, so a
tool that reads it should be checked against this section; two details of the
generated env change, neither met by a committed example. The schema is
untouched — no key was added, removed or changed its meaning.

### `resolve` follows the bench's shape (#121)

**Changes the output of `quick-uvm resolve`** on three bench shapes. Generated
testbenches change in TWO cases, both in the env and both marked below ("The
guard", "The env's advice"); every committed example regenerates
byte-identically.

`resolve` mirrors the templates, and nothing compared the two. It applied the
plain bench's rules everywhere, so on an agent with `replicas` / `instances`, on
`kind: vip` and on a composition (`subenvs`, with or without a boundary agent)
the answer to "what will I get" was wrong in several ways at once.

- **The implicit pair.** Without an `analysis:` key `resolve` reported scoreboard
  `sbd` and a coverage collector on the first agent, `origin: inferred`,
  whenever there was an agent. The env renders that pair only on a plain bench
  (and a `selftest`). On the three shapes neither component is generated, and a
  consumer that wrote the reported entries back into the config — the natural
  way to keep them — got a config that is refused: the collector on `replicas`,
  any analysis next to `instances`, both entries on a VIP and on a composition.
  `resolve` now reports the pair only where it is rendered
  (`ProjectConfig.implicit_analysis_wired`); `analysis.mode` is still `implicit`
  there — the key is absent, nothing is inferred for it.
- **New: `instances`.** A bench with `replicas` / `instances` DOES hold
  components nobody declared — one scoreboard per instance. They are reported
  under a new top-level key, present only on such a bench:
  `instances: [{name, agent, origin, scoreboard: {name, origin, owner}}]`. The
  instance's `origin` is `inferred` for a replica (its name is derived) and
  `declared` for an `instances` entry; the scoreboard's is always `inferred`;
  `owner` is the element that owns its files in `manifest`
  (`scoreboard:<instance>`). Kept out of `analysis` on purpose: they cannot be
  declared there, and `analysis` stays "what the YAML could say".
- **New: `wired: false`.** Marks an entry that is in the YAML, is accepted, and
  is rendered as no component — it was reported like any declared entry. Three
  places: a scoreboard declared on a `replicas` bench (the env holds only the
  per-instance ones; on the default flat layout the bench is byte-identical with
  the entry, without it, or with it renamed), a virtual sequence declared on a
  composition (only `<top>_vseq` is generated), and a coverage entry on a VIP
  (its covergroup ships in the agent package; there is no env to hold a
  collector). The key appears only on such entries.
- **A composition's guards and virtual sequence.** A subsystem top always
  generates `<top>_vseq`, which drives every active boundary agent, and its env
  raises `UNCHECKED_AGENT` for each one no scoreboard names. `resolve` applied
  the flat rules instead (a virtual sequence from two stimulus agents up, the
  primary agent excused) and so reported no virtual sequence and, for a top with
  one boundary agent, no guard — for a bench that warns at every run. It now
  reports both; the rule lives in one place
  (`ProjectConfig.unchecked_boundary_agents`), read by the template and the
  report.
- **A VIP.** `kind: vip` emits agent packages and a manifest. `resolve` reported
  the default `test1`, an auto virtual sequence and `UNCHECKED_AGENT` guards for
  it; `tests`, `virtual_sequences` and `guards` are now empty there. The agents'
  sequences are still listed — they ship in the packages.
- **Scope, stated.** On a composition `resolve` describes the top level only:
  each block's env, guards and virtual sequences are its own config's answer.
  Still not reported, on any shape: the tests a `register_model` generates
  (`<dut>_reg_test` and one per `csr_tests` kind).
- **The guard (changes generated output).** `UNCOVERED_AGENT` — "declaring this
  scoreboard cost you the implicit collector" — also fired on a `replicas` bench
  that declared a scoreboard without a `coverage` key, where there never was a
  collector and none can be asked for. It is no longer rendered or reported
  there. `alert_array` and `nchan` carry `coverage: []` from when it was needed
  to quiet that warning; it is harmless and no longer required.
- **The env's advice (changes generated output).** The `UNCHECKED_AGENT` comment
  in a composition's env told the user to add a `subenv_scoreboards:` entry, a
  key that is rejected; it now names `analysis.scoreboards`. A comment only, in
  the env of a composition with an unchecked boundary agent.
- **Locked against the output.** Each shape has a test that compares the report
  with what the generator writes. Scoreboards and collectors are compared in
  both directions (everything the env declares is reported, and the reverse),
  on generated fixtures and on every committed example; tests and virtual
  sequences in one (what is reported is shipped).

## 1.2.0 — 2026-11-21

Everything merged since 1.1.0: a reset nobody drives is now driven by the
testbench top, `quick-uvm resolve`, opt-in multi-vendor simulation filelists
(`sim:`), a runtime guard for coverage dropped by declaring `analysis:`, and two
portability fixes. The schema additions are opt-in (`sim:`); no key was removed
or changed its meaning. Two changes alter generated output — the monitor startup
(every bench; the committed examples were regenerated with it) and the reset
inference (configs in one shape, described below).

### A reset nobody drives

**Changes generated output** for configs in one shape — which did not elaborate
before; every committed example regenerates byte-identically (none is in that
shape).

- **The shape.** A single-reset bench wires `dut.reset` one of two ways: the top
  generates it (`reset: {external: true}`) or an agent drives it (the port is one
  of that agent's ports). With NEITHER — and `dut.reset` defaults to `rst_n`,
  `external` to false, so a config that said nothing about the reset was in it —
  the config validated, `generate` exited 0, and `tb_top` connected the DUT to
  `<first agent>_if_inst.<reset>`, a signal that interface does not have. Xcelium
  rejects it at elaboration (`*E,CUVUNF`). In a composition the same leaf config
  failed more quietly: the subsystem top gave the leaf's DUT no reset connection
  at all.
- **Inference.** An UNSET `reset.external` now resolves to the top-driven reset
  when no agent declares the reset port (`_infer_reset_driver`): there is exactly
  one way left to drive it. The same rule applies to every `kind`, so a `vip` and
  the bench or `selftest` around it agree on whether the interfaces take the
  reset. `quick-uvm resolve` gained a `reset` entry — `{name, driver: top |
  agent:<name>, origin: declared | inferred}`. Never inferred for a combinational
  DUT, a reset domain list, a subsystem top, or next to a `reset_port`.
  **If you regenerate a bench in this shape:** its interfaces gain a reset input
  and its drivers/monitors wait for the reset; regenerate a VIP together with the
  benches that consume it by reference.
- **A wall for the contradiction.** An explicit `external: false` with no agent
  declaring the port, or an agent `reset_port` next to a `dut.reset` that names a
  different, undeclared port, is a validation error that names the ways out.
- **`kind: selftest` with a top-driven reset** now generates the reset in the
  self-test top and passes it to the interfaces. It used to instantiate them with
  the clock only: the reset was an unconnected input the drivers waited on
  forever (exit 0, a self-test that hangs at time 0).
- **Static gate.** `svcheck.find_dangling_dut_connections` checks, on the
  generated (merged) top, that every signal the `dut_connections` pragma uses is
  declared — in the top or in the interface it is taken from. It runs over every
  example in `tests/test_undriven_reset.py`, next to the type-shadowing gate: the
  check that stands in for a simulator on hosted CI.

### `quick-uvm resolve` — the effective topology, with provenance

- **`quick-uvm resolve -c <yaml> [-o file]`** (and the pure
  `ProjectConfig.resolved()`) prints what a config MEANS, including the
  components the generator supplies without the YAML naming them: the implicit
  scoreboard and coverage collector on the primary agent, the auto virtual
  sequence, the default `test1`, each agent's `<agent>_seq`. Every entry carries
  `origin: declared | inferred`; `guards` lists the runtime warnings the config
  arms (`UNCOVERED_AGENT`, `UNCHECKED_AGENT`). Read-only: it writes nothing.
  `manifest` cannot answer this — it maps files to owners and is byte-identical
  either side of the implicit/declared switch.
- Known limit: a hand-written `tests: [{name: test1}]` is indistinguishable from
  the default and is reported as `inferred`.

### Checking

- **`UNCOVERED_AGENT` warning.** `analysis:` is presence-switched: omit it and the
  env wires a scoreboard AND a coverage collector to the primary agent; declare it
  and only what is listed is wired. Declaring a first scoreboard therefore removed
  a collector that was already there, with no signal anywhere. The env now emits a
  `uvm_warning` naming the primary agent when that happens
  (`ProjectConfig.uncovered_agents`). `coverage: []` written explicitly means
  "measure nothing" and stays silent. No generated output changes for the
  committed examples (`alert_array` and `nchan` now say `coverage: []`, which is
  what they meant).

### Simulation filelists (opt-in `sim:`)

- **Portable `compile.f` + one run script per vendor.** A `sim:` block generates a
  tool-neutral `compile.f` (TB sources, the real DUT RTL via `rtl_filelist`,
  include dirs — no tool switches; a language server reads the same file) and a
  thin `sim_<tool>.sh` per entry of `tools: [xcelium, vcs, questa]` that adds only
  that vendor's UVM / timescale / access switches. Absent ⇒ byte-identical.
  Validated on `examples/reqrsp` with Xcelium, Questa and VCS (0 UVM_ERROR,
  30/30). The RTL is referenced with plain `-f` and run-dir-relative paths: `-F`
  is not portable across the three. See `docs/filelist_generation_analysis.md`.
- **`sim.bender: true`** additionally emits a `Bender.yml`, making the bench a
  Bender package (`bender script vsim | vcs | verilator | flist-plus …`). The
  referenced RTL filelist is inlined (nested `-f`/`-F` are not expanded). Flat
  layout only; `packaged` is refused with an error.

### Fixes

- **Monitor startup is portable. Changes generated output** (every monitor; all
  committed examples regenerated). The single-stream monitor primes one clock
  before its first pairing, so a simulator that schedules the driver's first drive
  after the monitor's first sample (Questa, VCS) no longer pairs the reset output
  with the first stimulus — four examples reported exactly one spurious mismatch
  there, which Xcelium's scheduling masked. Responder / request-fifo monitors are
  exempt.
- **Filelists use POSIX separators.** On Windows the referenced-VIP line came out
  as `-F ..\..\f2_iovip\gen\io_pkg.f`: the byte-identity gate failed on any
  Windows regeneration, and xrun/qrun/vcs read the backslash as an escape, so the
  chained VIP package did not resolve.

### Examples and repository

- **`examples/yapp`** — a packet router (1→3 demux by a 2-bit address, one cycle
  of latency, address 3 drops) checked by a single agent that drives the input and
  observes all three outputs. Green on Xcelium and Questa; the backing bench of
  the QuickUVM Architect walkthrough.
- `.gitattributes` normalises line endings to LF, so a Windows checkout no longer
  drifts from the committed `gen/` trees.

## 1.1.0 — 2026-07-22

Generation manifest + per-item incremental regeneration. Additive and
backward-compatible; the schema is unchanged (every committed example regenerates
byte-identically).

- **`quick-uvm manifest -c <yaml> [-o <dir>]`** — a JSON map of config **element →
  generated files**, grouped by owner (`agent:<name>`, `scoreboard:<name>`,
  `test:<name>`, `vseq:<name>`, `register_model`, `probes`, `vip`) plus an
  `aggregate` group (the whole-config files — packages, filelists, top, env,
  clkgen, DUT stub, Makefile — that must be co-regenerated on any structural
  add/remove/rename). With `-o`, each file carries an on-disk `exists` flag. The
  owner is captured where the element is known, so it is correct even where the
  filename drops the element's name (a flat scoreboard `sbd` →
  `<dut>_scoreboard.svh`). Powers per-item incremental regen and downstream
  tooling (QuickUVM Architect's "not generated" decorations).
- **`generate --only` is now repeatable** — pass `--only <file>` once per file to
  regenerate exactly one element (e.g. all of an agent's files) in a single
  invocation; a single `--only` still works. Pragma preservation and backups are
  unchanged under scoping. An `--only` value that matches no generated file now
  warns instead of silently regenerating nothing.
- Internal: `FileSpec` gained an `owner` field (the two above read it); it does not
  affect rendering.

## 1.0.0 — 2026-07-20

First stable release. QuickUVM is a Python/Jinja2 UVM testbench generator in the
Paradigm Works `uvmtb_template` style: a YAML config in, a complete, runnable,
Xcelium-proven UVM bench out — with user code preserved across regenerations in
pragma-delimited regions, and a schema that refuses to mean nothing (unknown
keys, contradictory knobs, and silently-inert settings are validation errors,
not surprises).

### Why 1.0 now

- **The v0.9 → v1.0 parity roadmap is complete** (`docs/parity_roadmap.md`):
  every tier — composition, multi-clock, reactive agents, VIP reuse, regression
  infrastructure, register coverage — has shipped with a committed, simulating
  example.
- **The schema philosophy audit** (`docs/schema_philosophy_audit.md`) confirmed
  the founding claim — *simple by default, powerful when needed* — 18 findings
  confirmed, 0 refuted, and its entire hardening plan has landed (fail-closed at
  the key layer, the value layer, and the render layer).
- **A six-target reproduce campaign** (`docs/reproduce_campaign_results.md`)
  measured QuickUVM against real industrial benches — OpenTitan (`rv_timer`,
  `spi_host`, alert_handler, entropy_src), UVMF/Caliptra SHA-512 accelerator,
  PULP AXI, lowRISC Ibex — converting each predicted failure into either a
  shipped feature or a documented, honest boundary.
- **Every committed example is CI-gated to regenerate byte-identically** and the
  corpus is Xcelium-green; features ship only after a mutation proof (a test
  that cannot fail proves nothing — so each checker is shown to fire).

### The capability surface

**Core generation.** ~13-line YAML → a complete bench (interface, seq_item,
driver/monitor/sequencer/agent, env, scoreboard split into
predictor/comparator/reference-model seams, base+concrete tests, tb_top,
clkgen, filelists). Flat or `packaged` layout; `kind: bench | vip | selftest`.

**Agents.** Initiator and reactive **responder** agents (`respond: on_request |
prefetch | combinational | pipelined` with per-ID `reorder_by:` out-of-order
responses), **hybrid** responders (`proactive: true`), replica arrays
(`replicas: N` onto one vectored DUT), parameterized multi-instance agents
(`instances:`), bidirectional/open-drain ports (`inouts`, mandatory pullup),
rich port types (enums with symbolic coverage, structs, packed dims, user
types), per-agent clock/reset domains, sequence libraries, field_macros or
manual item style.

**Checking & observability.** `analysis:` is the single checking section:
scoreboards (single- or two-stream, `in_order`/`out_of_order`, `match_key`,
`max_latency` windows in both modes, windowed N:1 statistics via `window:`,
per-scoreboard reference model incl. `language: c` DPI), functional coverage
(bare routing entries or rich covergroup definitions), whitebox probes
(verbatim-XMR `probes:` with enum/struct/real types and probe coverage), and
RAL-driven per-register coverage (`register_model.coverage: true`).

**Registers.** External RAL wiring (`register_model:`), generic adapter +
predictor, frontdoor/backdoor, custom frontdoors, and the C5 CSR suite
(`hw_reset`, `bit_bash`, `rw`, `mem_walk`, `shared`).

**Composition & reuse.** Subsystem benches from reusable block envs
(`subenvs`, ≥2, nested, shared-config auto-namespacing, integer param
propagation), physical inter-block `connections` with fail-closed
width/driver/passivity rules, cross-block scoreboards, **boundary agents**
(top-level agents alongside subenvs), standalone versioned **VIPs**
(`kind: vip` + `.qvip` manifest) consumed by reference (`from_vip:`), and
DUT-less VIP self-tests (`kind: selftest`).

**Clocks & resets.** Multi-clock (`clock:` list, per-domain clkgens, one
resolved timescale), DUT-sourced clocks (`source: dut`), multi-reset domains,
external reset generators — `clock:` and `reset:` are symmetric unions; port
names live on `dut`.

**Regression.** Opt-in `regress:` → a generated Makefile (elaborate-once
tests×seeds matrix, coverage merge) with a severity-based verdict (xrun exits 0
on UVM_ERROR; the Makefile does not).

**Guard rails.** ~245 fail-closed validators with *teaching errors* (a renamed
or moved key tells you its new spelling); generated **runtime** guards where a
wall cannot see the problem: `UNFILLED_PREDICTOR`, `UNCHECKED_AGENT`, dead-
responder and stranded-request liveness, `SB_LATENCY`/`SB_LEFTOVER`. Pragma
preservation is fail-closed too (`--allow-drop` to discard orphaned regions,
`.bak` backups by default).

**Waivers (new in this release).** `dut.unverified_ports:` — a first-class
port-coverage waiver for scan/test/debug pins, validated against the schema's
own knowledge (an agent-connected port cannot be waived) and rendered into the
generated bench; RTL-aware tooling (QuickUVM Architect) consumes it.

### Schema stability

1.0.0 freezes the grammar documented in the README schema block. From here,
renames and moves ship with teaching errors (the old spelling errors out
naming the new one), and behavior-affecting changes bump the minor version.
Downstream tooling can gate on `quick-uvm --version`.

### Upgrading from 0.9.x

The 0.9.x → 1.0 grammar consolidation renamed or moved these keys — each old
spelling now produces a validation error stating the replacement:
`trans_style` → `seq_item_style` · `transaction` → `sequence_item` ·
`count` → `replicas` · top-level `resets:`/`dut.external_reset`/
`dut.reset_active_low` → the `reset:` union · `clocks:` → `clock:` list ·
`agent_refs` → `agents:` entries with `from_vip` · `coverage_models` → rich
`analysis.coverage` entries · top-level `reference_model` → per-scoreboard ·
`subenv_scoreboards` → `analysis.scoreboards` with dotted endpoints. Unknown
keys (including `x_`-prefixed ones) are rejected everywhere.
