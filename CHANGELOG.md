# Changelog

## Unreleased

### Added

- `quick-uvm describe -c cfg.yaml -o tb`: what `manifest` and `resolve` print and what
  `status` says, in one JSON answer. QuickUVM Architect asks all three after every saved
  change, and each was a start of Python of its own. The state of the files is data there
  (`missing`, `differs` with what differs, `design`, `leftover`, `unreadable`), not text
  to take apart; a file that cannot be read is one entry, where `status` stops at it. The
  output of the three commands has not changed, but for what is said under Fixed.
- **The whitebox `probes:` of a block are carried into the bench of a subsystem that
  composes it.** Such a composition was refused. The subsystem's `tb_top` now has a probe
  interface for each composed block with probes, `<path>_probes`, on that block's clock
  and reset (a combinational block: on the clock the top shares), its signals tapped
  inside that block's DUT instance, and handed only to the components of that block's
  environment. A block composed twice, or inside a nested subsystem, is observed once per
  instance: each has its own probe monitor and coverage, and its own `probe_sva` section
  for assertions, which a regeneration keeps. The probes stay in the block's file; in the
  subsystem's own file, next to `subenvs:`, they are refused, and the message says where
  to put them. A probe's `width:` is a number, and `params:` can make the signal wider in
  one instance: `tb_top` compares the two where a block has parameters, and warns
  (`PROBE_WIDTH`) at the start of the run (not for a `type:` of a package, whose width
  is not in the configuration). Names that would meet a probe's in the
  subsystem's bench (a clock or a DUT module named like the probe interface or its
  instance, an agent whose files have the same names, an enum value named like the
  monitor's covergroup) are refused, with both owners named. A bench without composed
  probes is generated as before, byte for byte.

### Changed

- **A combinational block that lists a `reset:`, or whose DUT drives a clock
  (`source: dut`), is refused in a composition.** A subsystem bench puts such a block on
  the clock of the top and gives it nothing else, and it was generated without a word:
  the block's interfaces had a reset port that nothing drove, and every driver and
  monitor waited for it. With an active agent the test never ended; with passive ones it
  passed and had sampled nothing. Remove `reset:` from the block's file: a combinational
  DUT has none to connect. The block's own bench is generated as before.

### Fixed

- `quick-uvm status` names a generated file that it may not open, or that another program
  holds. It ended in a traceback.

## 1.13.0 — 2026-12-31

What a bench checks is now what you would expect it to check: the last answer of a
pipelined responder, a response that never came, an X on a packed output, the item that
belongs to an answer. An error in the configuration is said with its line and with what
to write. And many shapes that `generate` accepted, and that then did not compile or did
not run, are refused or generated right.

**Look at these before you generate an existing bench again** (each has its entry below):

- a passive agent with inputs and outputs on a clocked DUT, when it is the source of a
  single-stream scoreboard, pairs the inputs of one edge with the outputs of the next,
  as an active agent does. A model that was adjusted to the old pairing, or that uses
  `t.valid && t.ready` of one such item, has to change (see the entry);
- a response that never came is an error with `max_latency`, no longer a warning;
- an X on a `packed_dims` or `struct` output is a mismatch, it used to read as 0;
- with a `respond: pipelined` responder the last answer is checked too, so a DUT that
  gets only that one wrong fails now. The run phase waits for the open requests and lasts
  two clocks longer;
- with `seq_item_style: field_macros` the DUT's outputs are compared now, and the inputs
  are not: a mismatch reported now was there before;
- a port with a built-in `type:` and no `width:` has the width of its type now: `{type:
  int}` was one wire and is 32. Write `width: 1` to keep one wire, or remove the `type:`
  if it has a range (`logic [7:0]`);
- the monitor of an agent on a clock the DUT drives, with a reset, starts one item later
  where a two-stream scoreboard pairs it with an ordinary agent on a clock of the
  testbench, or with a VIP (not next to a responder, nor where one of the two has
  `emit_when:`);
- a passive agent with only outputs, on a clock the DUT drives, takes the first edge too
  when it has `emit_when:` or when no scoreboard compares it;
- a clock with an odd period runs at the period you wrote: 5 ns ran at 4 ns. Look at the
  delays and timeouts in your own code;
- a drive delay that rounds to a full clock period of a clocked DUT is refused
  (`period: 2, drive_offset_pct: 80`);
- a test or a sequence named like a member of its UVM class (a test `run` or `e`, a
  sequence `events`), and a scoreboard `<agent>_cfg`, are refused, also where your
  simulator compiled them: rename them;
- a key written twice, a `width:` that contradicts a built-in `type:`, a passive bus
  agent and a few other shapes that did not work are refused.

The first `generate` over an existing bench says, once for each predictor you wrote, that
the section `prediction_logic` is kept and that what QuickUVM generates there has changed.
Your model is kept, and only the example comments and the stub's message are different:
**do not empty the section, or you lose the model.** A model has to change only where an
entry here says so. Some files are listed as updated for a changed comment only, every
`<agent>_cov.svh` among them.

Before the release this was simulated in Xcelium, Questa and VCS: the examples with a
simulation recipe (69 tests), 26 small benches, 85 compositions and QuickUVM Architect's
"Candy Lovers" benches (12 runs), with the same verdicts in the three; and about 960
runs of small benches made for the entries below, many of them also with a DUT that is
wrong on purpose, where the bench has to fail. What they found in the generator was
repaired, and those benches ran again.

- **A bench with `seq_item_style: field_macros` compiles with Xcelium, and compares what
  the DUT answered.** The macros stood above the fields they name, which Xcelium refuses
  (`*E,UNDIDN`); they are below the fields now. Where a tool did accept the old order, no
  output was compared: the outputs were registered with `UVM_NOCOMPARE` and the inputs
  without it, and the model copies the inputs. The outputs are compared now, as the
  `manual` style's `do_compare()` does, and the inputs are not; `fields:` are compared as
  they were. **If you have such a bench running, look at this before you generate it
  again**: a mismatch it reports now was there before.
- **An `enum:` or `type:` field holds the bits that were on the line, also when they are
  no value of the type.** The driver holds its lines at all ones until its first item;
  with `enum: {A: 0, B: 1}` on two bits that is no named value, the monitor's `$cast`
  failed without a word, and the field stayed X. The model predicted from X while the
  DUT had seen 3: a false mismatch on the first vector, in any bench whose monitor
  samples before the first item (no `emit_when:`). The monitor uses a static cast now,
  and a value without a name is printed as bits. (One exception: a `type:` without its
  package that is called like a variable of the monitor, `t`, `tr`, `vif`, `cfg`, `ap`,
  or like a function that every UVM component has, `status`, `report`, `check`, `run`:
  it is copied as in 1.12.0. Written with its package, `my_pkg::status`, it is cast.) A
  covered `enum` probe counted the state BEFORE an unnamed one again; it counts nothing
  there now. An `enum:` or `type:` port as a responder's `request_ready` or as an
  agent-driven reset is assigned with a cast (Xcelium took it without one, slang did
  not). With `reference_model: {language: c}`, an output whose `type:` is more than a
  name (`logic signed [1:0]`) did not compile. An output named `t` or `extr` compiles
  with a C model too.
- **A probe with `struct:` and `coverage: true` is generated.** It ended in a Python
  traceback. The probe monitor declares the struct (nested structs and enums included)
  and has a coverpoint per member, `cp_<probe>_<member>`; an enum member has a bin per
  value. Two paths that give one typedef or coverpoint name, and enum value names that
  two members or probes share, are refused.
- **Other probes that did not compile, or stopped the run at its start.** A `type:`
  without its package, from `project.imports`, was unknown in the probe interface, which
  imports it now. Refused: a probe named `mon_cb` (the interface's clocking block;
  `real` probes alone have none), an enum value or a typedef named like a member of the
  probe monitor, and a covered probe in a `kind: selftest`: it compiled, but that top
  has no probe interface to give it, and the run stopped at once.
- **An output named `eq` is compared.** `do_compare()` has a local variable of that name,
  and compared the local: a right value of the DUT was reported as a mismatch (all 42
  vectors of a bench with 8 bits), and with one bit a wrong value could pass. A port
  named `s` printed the message built so far, and `rhs` or `comparer` did not compile.
  All four are read as `this.<name>` now.
- **A coverage bin or a transition state from 2^31 up is sized** (`32'd2147483648`). Such
  a number does not fit the 32 signed bits tools give an unsized one, and the bin of an
  address range like `[2147483648, 4294967295]` held negative values.
- **More shapes that generated and did not compile.** `register_model.coverage: true`
  with `layout: packaged` (no package had the class; `<dut>_reg_cg` and `<dut>_reg_cb`
  are names of the environment's package there now); a responder with `respond:
  combinational` and no `idle:` (a counter was not declared); `instances` with a reset
  among the agent's ports (connected twice); an output `r_<x>` next to an output `<x>`,
  in the DUT's stub; a line break in `project.name` or `project.author`. A register
  model whose `bus_agent` has `replicas` is refused: it needs one sequencer.
- **Two names that become one in an ordinary bench are refused, with both owners named**,
  as 1.12.0 does for a composition. Each generated and did not compile (one does with
  Xcelium and not with slang: a scoreboard `<agent>_cfg` with `layout: packaged`):
  - a scoreboard `<agent>_agnt`, `<agent>_agent`, `<agent>_cfg` (in both layouts),
    `env_cfg`, `phase` or `type_name`; `vsqr` where the bench has a virtual sequencer,
    `<agent>_cov_h` where the agent has coverage, `probe_mon` where a probe has; an agent
    `env`, an interface `dut`;
  - a library or virtual sequence named like a member of the test that starts it (`seq`,
    `e`, `env_cfg`, `phase`; in a composition too), or a library sequence named like a
    handle of a virtual or nested sequence (`<agent>_seq1`, `step_0`);
  - an item `tr`, `t`, `cfg`, `vif`, `ap`, `req`, `rsp` or `extr`;
  - a port named like a function that the item declares or has from the language, or that
    UVM or the bench calls on it (`randomize`, `create`, `convert2string`, `do_copy`,
    `get_full_name`...), and `compare` or `copy` where a scoreboard or a responder calls
    that function on the item. A port `print`, `clone` or `pack` stays legal;
  - a port named like the type of another port that the item declares after it (`op_e`
    above `op` with an `enum:`; the item lists the outputs, then the inputs, each in your
    order), and with `seq_item_style: field_macros` in any order;
  - a port `tr` when the agent has an `incrementing` sequence or drives the reset;
  - a parameter named like a port, a class or one of the variables (`tr`, `cfg`, `vif`,
    `drv`...) of its agent;
  - a value of a port's `enum:`, or a typedef made for the port, named like a sequence, a
    test or an item of the same package.
- **A passive agent that a single-stream scoreboard compares pairs inputs and outputs as
  an active one does, on a clocked DUT.** An item then holds the inputs that the DUT
  takes at one edge and the outputs that it shows at the next. Before, an input moved by
  another block's register was read after the edge, so it was the input of the next
  edge, and a plain model (`out = in`) failed on almost every vector. The inputs, and
  the reset among them, are read through the clocking block there. It is so for the
  source agent of a scoreboard without a `monitor:`, declared or inferred, also in a
  composed block.
  - A model that computes the outputs from the inputs of the same item, and was adjusted
    to the old pairing, has to lose the adjustment.
  - A model that uses `t.valid && t.ready` of one item, when one of the two is an input
    and the other an output, was right with register-driven inputs, and is not right
    now. Read every input again in the monitor's section `sample_dut_additional`, for
    example `t.valid = vif.cb1.valid;` and `t.data = vif.cb1.data;`. The whole item is
    then taken at one edge, and the model stays as it is. The section is kept when you
    generate again.

  Every other passive agent is read as in 1.12.0: the source or the monitor of a
  two-stream or cross-block scoreboard, an agent that no scoreboard compares, a VIP, an
  agent with inputs only. Active agents and combinational DUTs are unchanged.
- **A passive agent with only outputs, on a clock the DUT drives, can keep the first
  edge**, which is the first bit of a frame when the clock is gated. It is kept when the
  agent has `emit_when:`, or when no scoreboard can compare its stream. Where a
  scoreboard compares the stream, and in a VIP or a composed block, the first edge is
  skipped as before: on a clock that runs from the start, the value on that edge answers
  no request, and every later compare would be one item off. The monitor says which of
  the two it does. With a scoreboard on a gated clock, set `emit_when:`. A passive agent
  that also has inputs starts one clock later, as before.
- **Two monitors that a scoreboard pairs start on the same item, also when the DUT drives
  the clock of one of them and there is a reset.** After the reset an ordinary monitor
  waits for two clock edges and the one on the DUT's clock waited for one, so its stream
  was one item ahead and a right DUT failed for the whole run (39 vectors of 41, in
  Xcelium, Questa and VCS). It waits for two now, where a two-stream scoreboard compares
  it with an ordinary agent on a clock of the testbench, or with a VIP. A responder's
  monitor waits for one, and next to it nothing has changed; nor next to an agent with
  `emit_when:`. A VIP does not know its partner and waits for two: compared with a
  responder it needs `emit_when:`. **Generate such a VIP again together with the bench
  that uses it**, or the two are one item apart. **If a bench was adjusted to this** (an
  `sb_flush`, a model that skips one item), take the adjustment out. An agent that
  is only compared with itself starts where it did, and so does one with `emit_when:`,
  unless it is a passive agent with only outputs (see the entry above).
- **An out-of-order scoreboard takes an answer that comes in the cycle of its request.**
  The two monitors then publish at the same time, in an order that is the simulator's:
  with Xcelium and VCS the answer came first, was an `SB_NOEXP` error, and a right DUT
  failed; with Questa it passed. Such an answer now waits until the end of the time step
  for its request. One that answers nothing is an error as before.
- **`max_latency` fails on a response that never came.** If its window closed while the
  test was running, it is an `SB_LATENCY` error and counts as a failed vector; before,
  it was only the `SB_LEFTOVER` warning. This holds with `sb_flush` too: a DUT that
  never answers is not flushed for ever. The message prints the item that was expected
  first. A response still inside its window when the test ends stays a warning. A test
  that resets the DUT with requests in flight may now fail.
- **`STRANDED_REQUESTS` judges the requests accepted before the test ended, each on its
  own.** A bench whose DUT is still asking at the end no longer fails. The end of the
  run phase waits for the requests accepted by then, and gives up when none of them has
  been answered for 1000 clocks (`m_patience` on the sequencer). One that was never
  answered is an error, whatever was answered after it: with `reorder_policy: priority`
  that is also an id that never gets its turn while a lower one keeps asking. The
  message shows the oldest such request. Code of yours that counts with `m_accepted` and
  `m_answered` still works, also a `response_logic` section that sends its own response,
  or needs none, and says `p_sequencer.m_answered++; continue;`. A parameter of a
  pipelined agent named like a new member of the sequencer (`m_open`, `m_due`,
  `m_taken`, `settle`, `request_accepted`...) is refused.
- **The last answer of a pipelined responder is checked.** The run phase ended on the
  clock edge where the driver took it, which is the edge the monitor samples: the monitor
  saw 3 answers of 4, and a DUT that got the last one wrong passed. The run phase of a
  bench with such a responder now lasts two clocks more. On a clock the DUT drives, the
  wait has a time as well (1000 of the declared periods), because that clock may have
  stopped; so has a VIP, which does not know the clock it will be on.
- **`idle:` works on a `respond: pipelined` responder.** It was accepted and only set
  the first value, so each response stayed on the bus and the DUT took it again every
  clock.
- **A register test no longer fails with `DEAD_RESPONDER`** when the DUT asks its
  responder for nothing while its registers are read. This holds for a bench with a
  register model and for responders that come from a VIP.
- **An X or Z on a `packed_dims` or `struct` output is seen.** Such outputs were 2-state
  in the sequence item, so an X read as 0 and a model that expects 0 passed. In a
  two-stream scoreboard a model that never assigns such an output now fails, as it
  already did for a plain output. The model of a single-stream scoreboard starts from a
  copy of what was observed, so an output it does not assign still passes there.
- **An enum input that is not randomized starts at a legal value**: the label that is 0,
  or else the first one. It used to drive X. The same holds for an enum inside a struct.
  The generated code writes the value and names the label in a comment, so a label may
  have the name of a port or of a UVM method.
- **The text of the stubs is true of the bench it is in.** The predictor's example tests
  a reset only if the item has one. If the reset is a port of another agent, the stub
  says that items are sampled during reset too, and how to keep them away from the
  model. It says where to keep state so that the next generation does not remove it. The
  two-stream predictor says that its response starts at X, or at 0 for an output whose
  `type:` has no X (`int`, `byte`). Both predictors say how far apart the inputs and the
  outputs of one item are (one clock, so `valid && ready` of an item is not the
  handshake; for a passive agent that is read as in 1.12.0, it can be the same edge),
  and what to write to have both at one edge. (Only the stub of a single-stream
  scoreboard on a passive agent of a VIP does not say what to write: the monitor is the
  VIP's.)
- **A DUT reset that an agent declares and none drives is refused.** `dut.reset` as an
  input of a passive agent next to an active one, or written in the file and listed
  under `outputs`, was generated with exit 0: the top took the reset from that agent's
  interface and nobody drove it. The same holds for an `inouts` line of a passive agent
  without a `pullup`. In a composition every block is asked, nested ones too: there a
  `connections:` entry may drive a passive agent's input, and such a block stays legal.
  The message names the block and the agent. Remove the port (the testbench top then
  generates the reset), give it to an active agent's `inputs`, or connect it. A DUT that
  drives a port called `rst_n` while the file does not write `dut.reset` (a reset
  synchronizer) is generated as before, with a note: that bench generates no reset, so
  name the DUT's reset input in `dut.reset`, or write `dut.reset: ''`.
- **An active-low reset or a stepped field that is not random is refused.** `randomize:
  false` or `rand_mode: false` on a reset an agent drives, and `rand_mode: false` on the
  field of an `incrementing` sequence, keep the field at 0, so randomization failed at
  the first or the second item. An active-high reset may still be written that way.
- **An agent port that is also `dut.clock` is refused on every bench with a clocked DUT
  of its own.** The top connected that DUT port twice. The rule was asked only of benches
  with a `clock:` or `reset:` list. A combinational DUT gets no clock from the top, and
  nothing changes there.
- **A built-in `type:` on a port says the port's width.** `type: byte` or `type: logic
  [7:0]` without `width:` gave the item its full type and the interface and the DUT stub
  one wire. The width is the type's now. **If the DUT's port is one wire, write `width:
  1`** next to a type that is a name: `{type: int, width: 1}` generates the one wire it
  did. Next to a type with a range (`logic [7:0]`) that is refused, because the two
  contradict each other: remove the `type:` there. A wider type by name (`int` on 8
  wires) stays legal.
  A VIP's manifest says the width of every port with a `type:`, so a bench that uses the
  VIP has the VIP's wires. In a manifest of an older version such a port without a
  `width:` is one wire, as in the interface that version generated; a note names the
  ports and asks to generate the VIP again.
- **A `type:` whose width cannot be read is said.** For a type of a package, or `logic
  [N-1:0]`, without `width:`, one wire is generated, as before. Every command that reads
  the configuration prints a note now that names the port and asks for `width:`.
- **A parameter value its type does not hold is refused**: a default, an instance's
  value, or a subsystem's `params:`. `type: byte` with 200 gave a bench with -56. The
  message says the range and the value the bench would have had.
- **A consumer that contradicts its VIP is refused.** A bench whose reset has the other
  level than the VIP waits for (the VIP ran during the reset), and coverpoints written
  for a VIP's agent, which were generated nowhere: write them in the VIP's configuration
  and keep `coverage: [<agent>]` in the consumer. A VIP whose manifest does not say the
  level is not judged.
- **A passive `register_model.bus_agent` is refused.** It has no sequencer, and register
  reads and writes are sent through it.
- **A sequence or a test named like a member of its own class is refused**: `body`,
  `start`, `print`, `events`, `starting_phase` and the other names a sequence has from
  UVM (1.2 or IEEE 1800.2), library and virtual sequences alike; and for a test `run`,
  `print`, `build_phase`, `status` and the other names of a `uvm_component`, and the
  generated `e`, `env_cfg` and `factory`. Inside such a class the name is the member and
  not the class. VCS compiled none of those that its own UVM library has; Xcelium and
  Questa compiled some, the tests almost all. Names that only the other UVM version has,
  and those of the language (`randomize`), are refused too. **If you have such a bench
  running, rename the test or the sequence.** The message says what the name is.
- **A sequence that a test starts may not have the name of a member of the test**
  (`status`, `lookup`, `report`...): the test creates it with `<name>::type_id::create`,
  which did not compile. Where only sequences start it, the name stays legal. A sequence
  `factory` is refused where another package starts it: Xcelium's UVM library has a
  `factory` too.
- **More names that did not compile are refused**: an item, or a class of
  `register_model`, named like a member of the generated or UVM classes that create it
  (`write`, `print`, `lookup`), a register adapter `reg2bus`; a port named like a
  function that UVM calls on an item (`set_name`, `get_full_name`, `get_sequence_id`,
  `uvm_report_info`...); a value of a port's `enum:` that is the name of a typedef made
  for a port of the same package (`op_e`).
- **An enum value or typedef named like a generated class is refused where the two
  meet.** In a flat bench that is any class of the one package. With `layout: packaged`,
  and in a composition, it is a class or a sequence of the port's own agent, which is in
  the same package, or a class of another agent or of the environment that the
  environment's or the tests' package names (`b_agent`, `b_cfg`, a sequence a test
  starts), which was ambiguous there. Another agent's class that those packages do not
  name (`b_driver`) stays legal.
- **An odd clock period is the period you wrote.** `clkgen` halved it in whole numbers:
  5 ns ran at 4 ns and 3 ns at 2 ns, exit 0. The two halves are written apart now (the
  high one is one time unit longer), with one clock or several. Even periods generate
  the same text as before.
- **A clock of one time unit is refused.** `period: 1` generated `forever #0`, which
  hangs at time 0. The message says how to write the same clock: `period: 1000, unit:
  ps`. In a composition it also gives the other clocks in that unit, because composed
  blocks share one. Not refused where another clock of the bench has a finer unit, in a
  `kind: vip` configuration, or for a clock the DUT drives.
- **A reset without a `clock:` waits five periods of the first clock** also when the
  clocks have different units; it waited 5 ns next to a 1 us clock.
- **A VIP's drive delay is checked against the bench that uses it.** The delay is
  computed from the VIP's own clock and compiled in the consumer's time unit: 2 ns
  written in ps became 2000 ns, the DUT saw no stimulus and the test passed. The `.qvip`
  manifest records `drive_skew` and `timescale_unit`, and a consumer whose clock period
  is not longer than that delay is refused: generate the VIP again with a clock like the
  bench's (a VIP used on several clocks: with the fastest). Manifests of older versions
  are not judged.
- **A drive delay that rounds to a full clock period is refused on a clocked DUT**, for
  a VIP and for an ordinary agent. With `period: 2, drive_offset_pct: 80` the delay is
  1.6 ns, and a bench that runs in whole ns makes it 2: the pins change on the next
  edge, where the DUT takes them one clock late and what the monitor reads depends on
  the simulator. One right DUT passed with Questa and VCS and failed with Xcelium (39
  vectors of 41). Use a smaller `drive_offset_pct` (for a VIP, in the VIP's own
  configuration, and generate the VIP again). In a bench that is no composition and
  takes no VIP you can also write the clock in a finer unit (`period: 2000, unit: ps`).
  A `kind: vip` configuration gets a note: a bench with a slower clock takes that VIP. A
  combinational DUT is not asked, because its inputs and outputs are sampled together.
- **A combinational block that would drive its pins ten or more periods of the
  composition's clock late is refused.** It runs on the clock of the top, and its
  interface has the drive delay of the clock in the block's own file. The usual cause is
  another unit: written in ps (`period: 10000, unit: ps`) under a top in ns, the pins
  moved 2000 ns after the edge, the DUT saw no stimulus and the test could pass. Give the
  block's clock the period and the unit of the top's.
- **`make regress` elaborates again after an edit of any file in the bench's folder**,
  whatever `regress.filelist` is. With a list that says `-f run.f`, or with `run.f` /
  `compile.f` themselves, an edited driver gave PASS for the code before the edit. The
  files of a VIP that the bench uses, and RTL named only by a nested `-f` list, are
  still not watched: run `make clean` after you edit them.
- **`make regress COV=0` followed by `make regress`** no longer stops with "no coverage
  runs": the pass without coverage has a snapshot of its own (`out/xcelium.d.nocov`).
  The results are printed even when the coverage step fails, and the exit code still
  says that it failed.
- **The simulator scripts and the Makefile have LF line ends on every platform.**
  Generated on Windows and copied to Linux, `sh sim_xcelium.sh +UVM_TESTNAME=t` started
  xrun without any option. The next `generate` replaces a CRLF copy and keeps your
  sections; `status` names such a file.
- **`sim_questa.sh` gives access to the DUT's signals** (`-access=rw+/.`). Without it
  Questa optimizes them away, and the generated register access test (`csr_tests:
  [rw]`), which reads and writes them by path, failed on a right DUT with `Unable to
  read value from 'tb_top.dut_inst...'` (8 errors on `examples/regfile`). The scripts
  for Xcelium and VCS had it already.
- **`sim_questa.sh` compiles all files as one unit** (`-mfcu`), as Xcelium and VCS do.
  Questa compiled each file on its own, so an RTL file that uses a macro defined in an
  earlier file failed there with `Macro ... is undefined` (OpenTitan's `spi_host_fsm.sv`
  in `examples/spi_host`).
- **The coverage of a reset an agent drives compiles in VCS when that port has an `enum:`
  or a `type:`.** The bins ask for the reset's level (`'0`, `'1`), and VCS takes only the
  enum's values in a bin of an enum coverpoint. Xcelium and Questa accepted it.
- **The register adapter compiles when the bus agent's item is called `bus_item` or
  `rw`.**
- **`generate` says when the Makefile's filelist does not exist** (`regress.filelist`,
  by default `../sim/xrun.f`, which you write) and what goes in it, the source of a C
  model and the filelists of the VIPs included. A note: the exit code is 0.
- **What `register_model.coverage` counts is said as it is.** With the predictor (the
  default) every item the bus agent's monitor publishes at a register's address is an
  access: raw bus traffic too and, without `emit_when:` on that agent, idle cycles. The
  collector's header and the docs say it, and `generate` prints a note for such a bench.
  The counting itself has not changed.
- **A key written twice is refused, with both lines.** A second `agents:` (or `inputs:`,
  `tests:`, ...) in one block replaced the first without a word, and half the bench was
  missing. The same holds in a composed block's file and in a VIP manifest. Merge keys
  (`<<:`) stay legal. A file that wrote a key twice and generated from the last one has
  to drop one of them.
- **A configuration is UTF-8, with or without a byte-order mark, on every machine.** On
  Windows it was read in the code page: an accented name came out as another one, and a
  byte-order mark refused the file. A file saved in the Windows code page is still read,
  as Windows-1252, with a note that shows the first word it had to guess and asks to
  save the file as UTF-8 (Romanian saved in the code page 1250 shows `º` for `ş` there).
  A UTF-8 file with a damaged character is refused, with the line and the word: read in
  the code page, every other accented letter in it would come out wrong. `width: 7:0` is
  no longer read as the number 420.
- **`generate > log.txt` and `--help | more` no longer fail on Windows** with a
  UnicodeEncodeError: a character the stream cannot take is written in ASCII (`->`). A
  generated file that an editor saved in another encoding is named with its line, and
  nothing is written.
- **An unknown key or a wrong value says the line, the entry and what to write**: `line
  12, agent 'cmd', input 'x': unknown key 'widht'. Did you mean 'width'?`, in place of
  pydantic's location, tag and link. There are hints for `on` / `off` / `yes` / `no` /
  `NULL`, numbers and dates used as names, for `uvm_version: 1.2` without quotes, for
  `width: [7:0]`, for a `range:` that is not two numbers, and for `reset: rst_n` at the
  top level. A date that does not exist (`2020-13-45`) says its line. A rule about the
  file as a whole (a test that names an unknown virtual sequence, a clock that is too
  short, a missing `dut:`) has no line. A VIP manifest that has lost its `agents:`, or an
  agent's `config:` or `filelist:`, is named with what it lacks; one that has lost only
  some of an agent's ports is still taken.
- **An error in a composed block names the block and its file**, a missing block file
  too; nested blocks chain. A bench that composes itself is refused.
- **`add-test` keeps the comments and the layout of the configuration**, its line ends
  and its encoding. Where there is no plain place for the entry the file is written out
  anew, with the original in `<file>.bak.<N>`, and the command says so. A configuration
  without `tests:` keeps its default `test1`, and the Makefile of a bench with
  `regress:` is regenerated, so `make regress` runs the new test.
- **Code left in a file that the configuration does not generate is said**, by
  `generate` and by `status`: rename an agent and its old `<agent>_driver.svh` stays in
  the folder, with your code in it; rename the DUT and every `<dut>_...` file does. The
  note says that the file may also belong to another bench of the same project in that
  folder. Not mentioned: the filelists (move the sources you added in their sections, as
  in `<dut>_env_pkg.f`, yourself), another project's bench, the files of an agent taken
  from a VIP, files that a filelist of yours or a VIP's manifest names, and another
  packaged bench whose configuration stands next to this one.
- **The `bit_bash` and `rw` tests of `examples/regfile` and `examples/rvtimer` can
  fail.** Their bus had no enable, so every idle cycle was published as a read of the
  register just written: the predictor copied what the DUT held into the register model,
  and a DUT that stored a wrong bit passed both tests. The bus has an `en` now and the
  agent `emit_when: en`. **Look at your own register bench**: a bus agent whose monitor
  publishes idle cycles as reads has the same blind spot. Give it `emit_when: <its
  valid>`, or let the adapter's `bus2reg` give an idle item an address that is no
  register's.
- **`status` lists the files not generated yet**, says when nothing is generated, and no
  longer calls a change of the configuration an edit of the file.
- The help of `generate`, the README and docs/defaults.md no longer name keys and
  classes that do not exist; the README says what a DUT without a reset port writes.
- **Commands start faster**: the compiled templates are kept in the user's cache folder
  (about 0.9 s of processor time less per command, measured on `examples/yapp`). The
  generated text is the same, and a cache that cannot be used is done without.

## 1.12.0 — 2026-12-29

A block that is composed more than once, or with `namespace:`, may have its own
scoreboards, coverage, nested sequences and virtual sequences. With `namespace:` it may
also have an agent taken from a VIP. And two names of a composition that become one in
the generated code are refused, with both owners named.

**Look at these before you generate an existing composition again**:

- a boundary agent called like a block, and a block called `<agent>_cfg`, are refused.
  Both ran with Xcelium: give one of the two another name;
- a copy of a VIP agent's files in the output folder is refused for an agent inside a
  block too, as it was for the bench's own. Move your code into the VIP, then delete
  the copy.

A bench without `subenvs:` is generated as with 1.11.0.

Before the release this was simulated (Xcelium 25.09): 84 small compositions with a real
DUT and a real model — 18 kinds of block, each composed once, twice, with `namespace:`
and nested; then a VIP agent in a block, scoreboards between blocks, and names close to
the refused ones. Each ran twice: as it is, and with one DUT made wrong, where only the
scoreboards of that DUT may fail. 46 of them were not generated by 1.11.0, or did not
elaborate. The usual set ran too: the 48 examples with a simulation recipe, 64 tests;
`make regress` of `spi_host` and of `memslave`; the benches of 1.11.0's own entries; and
QuickUVM Architect's "Candy Lovers" benches, twelve runs. All as expected.

- **A block composed twice, or with `namespace:`, may have its own scoreboards,
  coverage, nested sequences and virtual sequences.** The prefix renamed the block's
  agents and sequences, and nothing inside the block that names them: the environment
  connected `ag_agnt`, which it had declared as `u0_ag_agnt`, and a nested sequence
  started `s1`, now `u0_s1` — `generate` exited 0 and the bench did not elaborate. With
  a two-stream scoreboard, or with several, it stopped with a `KeyError`. A block that
  declares a virtual sequence was refused when it was composed twice; each use has its
  own class now, `<block>_<sequence>`. A block that is composed once, without
  `namespace:`, is generated as before. A name that only the prefix makes illegal is
  refused (`first` and `match` give the reserved word `first_match`).
- **An agent taken from a VIP keeps its names in such a block.** Its package was
  imported as `u0_io_pkg`; the VIP has `io_pkg`. One block with a VIP agent composed
  twice is refused: a VIP's classes have one name. In any composed block, the VIP's
  filelist is chained by a relative path now, as everywhere else. A file of the bench
  with the name of one of the VIP's is refused, and so is a copy of the VIP's files in
  the output folder, as on a flat bench.
- **Two names of a composition that become one in the generated code are refused**, with
  both owners named. They exited 0 and did not elaborate: an agent `u0_ag` next to a
  block `u0` with an agent `ag`; a block called `<agent>_agnt`, `<agent>_agent`,
  `<module>_env`, `vsqr`, `env_cfg` or `phase`; a cross-block scoreboard called like a
  block; an interface called like the DUT module of a block.
  **Two of them ran with Xcelium 25.09 and need a new name now**: a boundary agent
  called like a block, and a block called `<agent>_cfg`. The handle of the block's
  configuration, or of the block, hides the agent's class `<agent>_cfg` there; slang
  refuses that (`'u0_cfg' is not a type`), Xcelium takes the class. For the first,
  `u0.<port>` in a connection could also mean either.

## 1.11.0 — 2026-12-29

1.10.0 brought a parameter of your own from a test to the driver, the monitor and the
sequencer of an agent. Now the model reads the same value, an agent's sequences reach it
without a line of yours, and a regression can run one test with several values.

**Look at these before you generate an existing bench again**; the entries below say
what to do:

- a member named `env_cfg` that you declared in a predictor or a scoreboard is now
  declared twice;
- a sequence that you start on a sequencer of another class stops with `DCLPSQ`;
- a `PLUSARGS` variable of your own in the Makefile is passed to the simulator twice;
- `sequence_item: env_cfg` is refused, and so is a responder agent called `m`, `get`,
  `set` or `m_set_p`.

Every bench gets new lines: the `env_cfg` handles, the macro in the sequences and the new
sections of the tests. Your code in the marked sections stays as it is.

Before the release the candidate was simulated (Xcelium 25.09): the 48 examples with a
simulation recipe, 64 tests; `make regress` of `spi_host`, all eight runs, and of
`memslave`; QuickUVM Architect's "Candy Lovers" benches, twelve runs; and small benches
for the entries below that change generated code. All passed. Some of the small benches
were run again with a mistake put in on purpose, and failed, as they should.

- **The predictor and the scoreboard have the configuration (changes generated
  output).** Each has a handle `env_cfg`, set by its parent: `predict()` reads
  `env_cfg.<agent>_cfg.<field>`. Before, a value that both the agent and the model needed
  was written twice. **Look at this before you generate an existing bench again**: if you
  declared a member named `env_cfg` in the `class_item_additional` of a predictor or a
  scoreboard, it is now declared twice and does not compile; delete yours.
- **An agent's sequences can read `p_sequencer.cfg` (changes generated output).** The
  line `` `uvm_declare_p_sequencer `` is now the default body of their
  `class_item_additional`; a section with your own code stays as it is, and is named when
  you generate. A sequence you start on a sequencer of another class now stops with
  `DCLPSQ`: replace the line with a comment there.
- **`regress.runs`: the same test with other values.** `{name, test, plusargs, seeds}`
  adds a run to the regression, with its own folder and coverage and no test class of its
  own. `make run RUN=<name>` runs one; `$(TEST)` is the test that runs.
- **`PLUSARGS` in the generated Makefile.** `make run TEST=t PLUSARGS="+KNOB=3"`, and the
  same for `make regress`. `plusargs.txt` in the run's folder keeps them, and the line
  that says how to reproduce a failure repeats them. **Look at this before you generate an
  existing bench again**: if your `extra_make_vars` already passes a variable called
  `PLUSARGS` to the simulator, it is now passed twice; delete yours and keep the default.
- **A test has a section between the creation of its sequence and its start.**
  `sequence_additional`, where the test gives the sequence the values it needs. A bench
  with several instances starts several sequences, and one where no agent sends stimulus
  starts none: neither has it.
- **The register tests have the `config_additional` section**, like the tests of `tests:`.
- **`status` reports a section you emptied where QuickUVM generates a body.** It said
  "Clean", and the next generation wrote the body back. An edited section that used to be
  generated empty and now has a body is reported too, by `status` and once by `generate`.
- **`sequence_item: env_cfg` is refused**: that is the name of the new handle.
- **A responder agent called `m`, `get`, `set` or `m_set_p` is refused.** Its
  sequence needs its sequencer, whose name inside a sequence is UVM's: it was generated and
  did not compile.
- `examples/spi_host` runs its other three SPI modes and the dual and quad reads in
  `make regress`; its mode is one setting of the SPI agent's configuration.
  `examples/memslave` keeps its data key there, for the responder and the model.

## 1.10.0 — 2026-12-29

A parameter of your own now has a way from a test to the driver, the monitor and the
sequences of an agent. The other entries are about benches that did not check what they
seemed to: a probe lost in a composition, an agent nobody checks, a monitor that started
one transfer late.

**Look at these before you generate an existing bench again**; the entries below say
what to do:

- a member named `cfg` that you declared in a driver or a monitor is now declared twice;
- a composed block with `probes:` is refused;
- a bench without `analysis:` may start to report `UNCHECKED_AGENT`.

Every bench gets new lines: the `cfg` handles and the new section of the tests. Your code
in the marked sections stays as it is.

Before the release the candidate was simulated (Xcelium 25.09): QuickUVM Architect's
"Candy Lovers" benches, nine tests; the 48 examples with a simulation recipe, 64 tests,
each next to 1.9.0's; and small benches for the new configuration path and for
`UNCHECKED_AGENT`. All passed but `examples/memslave_zs`, which failed with 1.9.0 too.
That is the monitor entry below; it and the two other examples that entry changes were
simulated again after the fix, and pass.


- **An agent's configuration reaches its driver, monitor and sequencer (changes generated
  output).** `<agent>_cfg.svh` invites you to add fields, and only the agent had the
  object. Now each of the three has a handle `cfg`, set by the agent when it creates them;
  a sequence reads it as `p_sequencer.cfg`. **Look at this before you generate an existing
  bench again**: if you declared a member named `cfg` in the `class_item_additional` of a
  driver or a monitor, it is now declared twice and does not compile. Delete yours, and
  the assignment you wrote for it in the agent.
- **A test has a section where it can change the configuration (changes generated
  output).** `config_additional` comes after `super.build_phase`: `env_cfg` is filled in
  there and the environment is not built yet. `build_phase_additional` comes before, where
  `env_cfg` is still null; it stays the place of a factory override. Subsystem tests have
  the new section too. `docs/code_preservation.md` shows a parameter's way from the test
  to the driver.
- **A composed block with `probes:` is refused.** The subsystem top connects no probe
  interface, so the probes of a block were lost: with `coverage:` its monitor found no
  `<dut>_probe_vif` in the config DB, and without it nothing was said. Keep the probes in a
  configuration of the block's own bench, and compose one without them.
- **A bench with `layout: packaged` includes its probe monitor.** The environment created
  it and no package held its class, so the bench did not compile (`*E,NOIPRT`).
- **The monitor of a responder sees the DUT's first transfer (changes generated
  output).** With `respond: combinational` or `respond: prefetch` it waited one clock
  before its first sample, and the DUT starts its first transfer on that clock. With
  `combinational` the scoreboard of a correct DUT could report errors
  (`examples/memslave_zs` had four, since 1.2.0); with `prefetch` the first sample was
  missing and nothing said so. The wait is for an agent that sends stimulus, and only
  such a monitor has it now.
- **`UNCHECKED_AGENT` is raised whatever drives the agent (changes generated
  output).** Without `analysis:` the one scoreboard is on the first agent, and the
  environment warns at run time about every other agent that is driven and not checked.
  It did so only under the automatic virtual sequence: with a declared
  `virtual_sequences:` over the same agents, a test that selects a sequence of the second
  one, or a first agent that is passive, the bench passed and nothing said that a stream
  was not verified. Now each agent that a test's `vseq:`, its `sequence:` or the default
  sequence drives is named. **A bench you already have may start to report this warning**:
  declare `analysis:` with the scoreboards you want, or, to keep the first agent's only,
  write that one. `resolve` lists the same agents under `guards`. The message says
  "driven by this bench's sequences" instead of "by the auto virtual sequence". No
  bench of `examples/` gets the warning because of this.

## 1.9.0 — 2026-12-23

What a review of the whole schema found: configurations that exited 0 and gave a
bench that could not compile, keys that were accepted and changed nothing, and
benches that ran and did not do what they said. **Configurations that exited 0 are
now refused**, by every command that loads one: names that are no SystemVerilog
names, a port declared twice, a key that had no effect where it was written, and a
parameterized port too wide for its use. Each message says what to write instead.
The rest is in the generated files: the DUT stub has the clocks and the resets
`tb_top` connects, an inout whose width is a parameter is driven bit by bit, a
passive agent leaves a shared line alone, and a bench whose agents are all passive
runs.

**Look at these before you generate an existing bench again**; the entries below say
what to do:

- next to a list of resets, the DUT's clock port is `dut.clock`, whatever the clock is
  called;
- a composed block with a list of one clock or reset is connected by that name;
- a responder's answer starts with its shared lines released (`rsp.<n>_oe`);
- an output with `pullup` is a net, which only an `assign` can drive.

Of the 81 configurations of `examples/`, 70 generate the same files as with 1.8.0. The
others differ in the DUT stub (clock lists), in the tests of a bench whose agents are
all passive, and in one line of the interface of an agent with `inouts`.

Before the release the candidate was simulated (Xcelium 25.09): QuickUVM Architect's
"Candy Lovers" benches, nine tests, with the figures recorded before; `odbus`, and
`spi_host` in the four SPI modes; and nineteen small benches for what this release
changes, each next to 1.8.0's output. All ran as expected. Of 1.8.0's, three were
refused, three did not elaborate, eleven showed the fault, and two are controls: a
responder left without an answer, which both report. What is refused now has no bench
to run.

### A DUT stub without a reset, shared lines, a name `i`

- **The stub of a single-clock DUT without a reset drives its outputs.** Its
  `always_ff` was empty, so every output stayed X. Each output takes an input now, as
  in the stub with a reset, or 0.
- **A passive agent with `inouts` leaves the line alone.** Nothing gave `<n>_oe` a value
  there, and an X enable puts X on the line, over the DUT. It starts at 0 in the
  interface now.
- **A `respond: combinational` agent that answers on `inouts` is not reported as
  silent.** The check behind `SILENT_RESPONDER` did not look at the `idle:` values of
  `<n>_o` / `<n>_oe`; and a non-zero one is parked from time 0, as an input's is.
- **The monitor samples `<n>_o` / `<n>_oe` where inputs and outputs are sampled
  together** (a combinational DUT, `respond: combinational`). The transaction said 0
  for both, whatever the bench drove. They are in the interface's `mon_cb` now.
- **A response starts with the shared lines released.** The responder sequence copied
  `<n>_oe` from the request, so a response could go on driving what the last one drove.
  **If your `response_logic` relied on that, set `rsp.<n>_oe` in it.**
- **An `incrementing` sequence steps its field when the agent has a port, a parameter or
  a `fields:` entry named `i`.** Inside the constraint that name hid the loop's index.

### Rules about a width ask the parameter's value

A port with `width_param` counted as 1 bit wide in the rules that ask how wide a port
is. They ask the value the parameter has in the generated bench now: its default, what
one of the agent's `instances` sets, or a subsystem's `params`. (A `kind: vip` is asked
where it is used.)

- **`connections` between blocks compare the real widths.** An 8-bit parameterized
  output into `width: 8` was refused, and into a 1-bit input, or from `W: 16` into
  `W: 4`, it was accepted and truncated.
- **Refused now, as with a fixed `width`:** a parameterized port wider than 1 bit in
  `emit_when`, `request_valid`, `request_ready` or `window.boundary` (the bench tested
  whether ANY bit is 1), wider than 31 bits in `reorder_by`, or than 64 in `match_key`.

### An inout with `width_param` has an enable per bit

An `inouts` port whose width is a parameter was rendered as a 1-bit line,
`assign sd = sd_oe ? sd_o : 1'bz;`: one driven bit drove the whole bus, and a release
let go of bit 0 only, holding the others at 0 against the DUT.

- **Each bit is driven and released by its own `_oe` bit**, as with a fixed `width`;
  with `open_drain` too, where a fixed width still has to be 1.
- **An agent with `instances` connects its inouts to the DUTs.** With a clocked DUT they
  were left out of the port list, at any width.
- **`idle` values of a port with `width_param`** are written at the parameter's width,
  and checked against the value the parameter has in the generated bench: its default,
  or what a subsystem's `params` sets. Any value above 1 was refused ("does not fit its
  1-bit width").
- **Refused now, as for inputs and outputs:** a `width_param` that names no parameter of
  the agent, and a transaction field (`fields`) with the name of an inout or of its
  `_o` / `_oe`. Both were written out as SystemVerilog that is not legal.
- **An inout named `i`** (more than one bit wide), or one whose width is a parameter
  named `i`, is no longer hidden by the loop over the bits.

### The DUT stub has the ports `tb_top` connects

With a LIST of clocks or resets, `tb_top` connected every domain to the DUT, and the
generated stub had `dut.clock` and `dut.reset` only: the bench did not elaborate until
the real RTL was in place, and every output of the stub was on one clock.

- **The stub has a port per clock and per reset**, and registers each agent's outputs on
  the clock and the reset (with its polarity) that agent runs on. A clock the DUT
  drives (`source: dut`) is an output of the stub, and toggles. An untouched stub
  follows at the next generation (told by the folder's `quickuvm_sections.json`), and a
  design copied over it is left alone, as before. Logic typed INTO the stub is kept and
  reported, while the ports above it follow the configuration: a stub edited around
  `clk` has to use the listed names.
- **A combinational DUT gets no clock and no reset from `tb_top`** next to such a list:
  it has no port for them. (One that drives a clock, `source: dut`, is a clock path: it
  keeps the clocks, and its stub has them.)
- **`dut.clock: clk_i` with one clock and a list of resets** connects `.clk_i(<clock>)`.
  It connected a port named like the clock, whatever `dut.clock` said: a configuration
  whose RTL has that port must drop its `dut.clock`.
- **A block of a subsystem with a list of ONE clock or reset** is connected by that name,
  as in its own bench: the subsystem's top wrote `.clk(…)`, and `.(…)` for a reset
  when `dut.reset` was empty. A block whose RTL port is `clk` writes a mapping,
  `clock: {name: ca}`, not a list.
- **A `dut.clock` that is not in the `clock:` list is refused**, as `dut.reset` is:
  nothing was connected to it. (The default, `clk`, says nothing next to a list; a VIP
  and a selftest, which connect no DUT, are not asked.) A `dut.clock` that is no legal
  name is refused as well.
- **`respond: combinational` with `dut.clock` other than `clk`**: the driver waited on
  `vif.<dut.clock>`, and the interface's clock port is always `clk`.

### Keys that did nothing are used or refused

Found by changing every key of the schema and comparing the generated files: these
were accepted without a word and changed nothing, or only text that could not do
what the key says. No example of the repository used one.

Used now:

- **`pullup` on an output**: a line the DUT may release (an interrupt line) is a net
  with a weak 1 in the interface, so it reads 1 when nobody drives it. (Hand-written
  code that assigns that signal in an `always` block, as a self-test's loopback may,
  must use `assign` now.)
- **`constraint`, `randomize: false` and `rand_mode: false` on an inout.** The
  constraint is over what the bench drives, `<n>_o` and `<n>_oe`; one that names the
  sampled line `<n>` is refused. `randomize: false` leaves the line released until a
  sequence drives it.

Refused, with what to write instead (a default written out is still accepted):

- **`num_items` on a test that starts no default sequence**: next to `sequence:`, or
  to a `vseq:` made of library sequences only. `num_items: 1000` beside a sequence
  of 16 items sent 16 and passed. Write `sequence: {..., count: 1000}`.
- **`max_latency` on a scoreboard without a `monitor`**: both values come from one
  transaction, so there is no latency to measure.
- **`virtual_sequences` and `vseq:` with `replicas`**: the environment assigned an
  agent handle a replicated bench does not declare.
- `open_drain` on an input or an output, `pullup` on an input; `enum`, `type` and
  `struct` on an inout.
- `count` on a nested sequence; a field's `min_size` / `max_size` next to
  `bound_size: false` or `randomize: false`.
- `reset: {active_low: false}` with an empty `dut.reset`.
- `sim`, `top_name`, `auto_virtual_sequences: false` and `dut.unverified_ports` on a
  `kind: vip`, like the bench-level sections already refused there. (A VIP with a
  parameterized agent may keep `auto_virtual_sequences: false`: it was told to write
  it when it had a second active agent, and no longer needs it.)

A VIP generated by an earlier version whose manifest holds one of these keys has to
be generated again; the message says so.

On a composition, a test whose `vseq:` starts library sequences only is no longer the
one whose `num_items` the default sequences repeat: the first test that starts them is.

### Configurations that exited 0 are now refused

Names, widths and lists whose generated SystemVerilog no compiler accepts (found
by a review of the schema). They are refused where the configuration is
validated, so by every command that loads one. A configuration whose output
compiled is still accepted, with the exceptions each entry names: `width: 0`,
and a parameter type outside the ones listed.

- **An agent's `interface` and `sequence_item`, a test's `name` and a port's
  `name` are SystemVerilog identifiers.** At most a space was refused: a test
  `my-test` generated `class my-test`, a port `9dout` `logic [7:0] 9dout;`, an
  interface `wire` `interface wire`. Each is declared by that very name, so a
  reserved word is refused too. An agent's `name` only ever starts a name
  (`<agent>_driver`): `my-agent` is refused, a reserved word is not
  (`int_driver` is legal).
- **The reserved words are the whole list of IEEE 1800-2017** (Annex B) for a
  name that is written as it is: `input`, `output`, `sequence`, `property`,
  `new`, `this` and about a hundred and seventy more were let through. That is
  the names above and the ones already checked against the shorter list — a
  clock, a reset, a scoreboard, a sequence, a virtual sequence, a subenv, a
  probe, a parameter, a field, a struct member, an enum label, a coverage bin
  or cross, `top_name`, and the `dut.name` of a bench that instantiates its DUT
  (`module <dut>`). A name that only starts a generated name keeps the list it
  always had, because its output compiles: an instance of a parameterized agent
  (`small` and `large` are `small_agnt` and `large_agnt`), a subenv
  `namespace`, the `dut.name` of a subsystem top or of a selftest (`<dut>_env`)
  and of a VIP (which has no DUT module), an `unverified_ports` entry. A name
  that ends with a line break is no longer taken for an identifier.
- **A DUT or an agent cannot be named `uvm`.** The generated classes are named
  after it: `class uvm_env extends uvm_env`, `class uvm_agent extends
  uvm_agent`. (A VIP generates no environment, so its `dut.name` is not asked.
  Other names that give one of UVM's class names — a `sequence_item:
  uvm_sequence_item` — are not looked for.)
- **A port is declared once per agent.** The same name twice in `inputs`, in
  `outputs` or in `inouts` declared the signal twice in the interface and the
  item. (A name in both `inputs` and `outputs` was already refused.)
- **An agent port cannot be named `clk` or `cb1`.** Every agent interface takes
  its clock as the port `clk` (`interface a_if (input clk, ...)`), whatever the
  clock domain is called, and names its clocking block `cb1`: such a port was a
  second declaration of the name.
- **A port's and a probe's `width` is at least 1.** `width: 0` and `width: -3`
  generated a 1-bit signal without a word (a shape that compiled).
- **`analysis.coverage` names an agent once.** `coverage: [a, a]` (or a rich
  entry and a bare one for the same agent) declared and created the collector
  twice in the environment. Two rich entries for one agent were already
  refused, as `coverage_models: duplicate model` — a key nobody writes; all
  three shapes now get one message, about `analysis.coverage`.
- **An agent parameter's `type` is a type its interface can declare it with.**
  `type: banana` generated `parameter banana W = 8` in the interface's header
  and in every class of the agent. Accepted: `int`, `integer`, `longint`,
  `shortint`, `byte`, `time`, `bit`, `logic`, `reg` — with `signed` /
  `unsigned`, and the last three with packed ranges (`logic [15:0]`) —, `real`,
  `shortreal`, `realtime`, an implicit type (`signed [7:0]`, `[7:0]`), and a
  type named with its scope (`pkg::width_t`, `$unit::width_t`). Refused
  although it can compile: a bare type name (the header is outside the agent's
  package, so only a type of the compilation unit is visible there — write
  `$unit::width_t`), and an anonymous `struct` / `enum`. What a range holds is
  not read.
- **`project.imports` entries are package names.** `['9bad pkg']` generated
  `import 9bad pkg::*;`; an entry written `pkg::*` is refused with the form to
  write (`pkg`).

### Changed in what is generated

- **A bench whose agents are all passive lets the DUT run.** Each of its tests
  started the first agent's default sequence on `e.<agent>_agnt.sqr`, a
  sequencer a passive agent never creates (a null handle at run time). They
  now wait `num_items` periods of that agent's clock and start nothing, as the
  tests of a responder-only bench do; the test's comment says that an agent
  left passive by mistake is the other reading. Only the `run_phase` of the
  tests changes: the other files of such a bench, and every file of a bench
  with an active agent, are byte for byte what they were. The register test a
  `register_model` adds is one of those other files — it still runs its
  register sequences through the bus agent, passive or not.

  Such a bench is refused when the DUT's reset is one of an agent's ports
  (`reset_port` included): nothing drives it, and the tests, which no longer
  start a sequence, would run to their end over a DUT that was never reset.
  Remove the port from the agent and the testbench top generates the reset.
  This is asked of the bench that is generated, not of a block a subsystem
  composes, which may take that port from another block.

### Fixed

- **A single clock's `name` is the clock net of `tb_top`.** `clock: {name:
  core_clk}` passed validation and was then refused by `generate` with a message
  about a marked section; on a combinational DUT, a self-test and a subsystem top
  the name was dropped, and a probe on a combinational DUT was connected to a net
  nobody declared. The net, its generator (`ck_core_clk`), the reset's release and
  every interface use the name now. The DUT's port is still `dut.clock`:
  `.clk(core_clk)`, or `.sysclk(core_clk)` with `dut.clock: sysclk`. A bench that
  leaves the name at `clk` is generated as before. With a list of
  clocks the name is the DUT's port as well; with a list of resets it is only when
  `dut.clock` is left at `clk`. A `kind: vip` has no top, and the name does nothing
  there. Refused: a name the top
  gives to something else (an instance, a block's clock or reset), and a marked
  section of an existing top that still uses `clk`, which would be left undriven —
  the message shows the line and the name to write.
- **`quick-uvm init` writes a starter that generates.** It wrote
  `dut.reset_active_low`, a key moved to the top-level `reset:` block at 1.0.0,
  so the README's quick start failed on its second command. And it refuses a
  `--name` / `--dut` its starter cannot use — `my-proj`, a reserved word,
  `clkgen`, `tb_top`, `uvm` — before anything is written: the starter is loaded
  the way `generate` loads it, so the refusal comes from `init` and not from
  the `generate` its output recommends.

## 1.8.0 — 2026-12-22

Two things a generated bench did without a word. A subsystem top's own (boundary)
agents started their stimulus while the composed blocks were still in reset, and
a test could end before the blocks left it (#145): they now wait for a reset the
top generates, or — with the new agent key `block:` — run in a composed block's
clock and reset domain; a VIP with a reset is now accepted at a subsystem top.
And a front-door register read returned the request item's 0, because nothing
said that the bus agent's driver must copy the DUT's answer into it (#134): the
driver's marked section says so now — comments only. A bench without boundary
agents over clocked blocks with a reset, or without a register model, generates
byte for byte what it did. Before the release the candidate was simulated
(Xcelium 25.09): QuickUVM Architect's "Candy Lovers" benches, nine tests, with
the figures recorded before; and six benches for #145, one generated by 1.7.0 as
the control. 1.7.0's boundary agent drove at 7 ns and its test ended at 35 ns,
with the blocks released at 45 ns; the candidate's boundary reset was released at
55 ns and the agent drove at 77 ns, at 67 ns on its block's reset with `block:`,
and a VIP with a reset ran at the top, with and without `block:`.

### Changed in what is generated

- **The register bus agent's driver says where a read's data comes from** (#134).
  With `register_model:` a front-door read returns what the adapter's `bus2reg`
  finds in the item the driver was given, and the generated driver drives the
  request only: left as generated, every read returns the request item's value
  (0) while the monitor, the predictor's mirror and the data-path scoreboard look
  healthy. The timing of a read is the protocol's, so no code is generated for
  it; the `drive_item_additional` section of `register_model.bus_agent`'s driver
  now holds a comment that says so, with an example over the agent's own ports
  (`tr.<out> = vif.cb1.<out>;`, the resolved inout lines included, a `$cast` for
  an `enum:` or `type:` port as the monitor has), or that the agent samples none
  of the DUT's outputs; with `frontdoor:` it says that the front door reads the
  item. The adapter's `bus2reg` example names one of those fields (it named
  `tr.rsp_data` whatever the ports were), and its constructor says that with
  `provides_responses = 0` bus2reg is handed the REQUEST item, names the driver
  (or says that a `from_vip` agent's driver is the VIP's), and what a response
  item needs. Only comments change; another agent's driver and a bench without
  a register model are byte for byte what they were, and a section you filled is
  kept. An untouched section of an existing bench takes the new comment at the
  next generation (#139); a `bus2reg` section you filled is kept and, once, named
  in the output ("what QuickUVM generates there has changed — review it").
  `examples/ahb_regs`, `regfile` and `rvtimer` are regenerated: their adapter's
  constructor comment and their sections record change; the sections they fill
  are unchanged.
- **A subsystem top's boundary agents wait for the blocks' reset** (#145). The
  top's own agents sat on the shared `clk` with no reset: their interface took
  none, their driver did not wait, and their stimulus started at time 0 while the
  composed blocks were still in reset (a test ended at 35 ns, before the blocks
  left reset at 45 ns). Where a composed block is clocked and has a top-driven
  reset, or a `from_vip` agent's interface takes one, the top now declares `rst_n`
  for the boundary agents that name no `block` and generates it: asserted at time
  0, released on an edge of `clk` once every clocked block is out of its own
  reset (a marked section, `reset_generator_rst_n`). Their interfaces take it
  (`host_if host_if_inst (.clk(clk), .rst_n(rst_n));`), and their driver and
  monitor wait for it, as on a flat bench with a reset (with `assertions: true`
  their interface now also gets the sample X-check of an output, which is
  generated only where there is a reset to gate it). Over
  combinational blocks only, blocks without a reset, or boundary agents that are
  all reset-less VIPs, the top is byte for byte what it was, and so is every
  committed example. A block whose reset its own agent drives is not waited for:
  the top has no net of it, and a test that runs only a boundary sequence never
  releases it. Simulated (Xcelium 25.09) on the shape of the issue: before, the
  boundary agent drove at 7 ns and the test ended at 35 ns, with the blocks
  released at 45 ns; now `rst_n` is released at 55 ns, the agent drives at 77 ns
  (at 67 ns with `block:`, on its block's reset), and a reset-aware VIP at the
  top runs; 0 errors in each.

### Added

- **`block:` on a boundary agent** (#145): `{name: host, ..., block: c1}` puts the
  agent in a composed block's clock and reset domain — its interface takes
  `.clk(c1_clk), .rst_n(c1_rst_n)`, its clock period is the block's, and it waits
  for that block's reset. Also on a `from_vip` entry (`{name, from_vip, block}`),
  where it replaces the clock and reset domain the VIP's own configuration named.
  When every boundary agent names a block and no block is combinational, nothing
  runs on the top's `clk`: it is not generated, and the top's `clock:` unit no
  longer has to be the blocks'.
  Refused: `block:` on a bench without `subenvs`, a name that is no composed
  block, a nested subsystem, a combinational block or a block whose reset its own
  agent drives, and `block:` next to the agent's own `clock:` / `reset:`.
- **A VIP's manifest says the level of its interface's reset**
  (`reset_active_low`, next to `reset:`), so that a subsystem top can drive the
  port at the level the VIP's driver and monitor wait for — through `!` when the
  VIP's level and the domain's differ.
- **A reset-aware `from_vip` boundary agent is accepted on a subsystem top**
  (refused since 1.4.0): it takes its block's reset, or the top's `rst_n`. A VIP
  whose interface takes no reset gets the clock only.

### Refused now

- A reset-aware `from_vip` boundary agent whose `block` has no reset, and one
  whose VIP was generated before this version (its manifest does not say the
  reset's level — generate the VIP again).
- A boundary agent with a port named `rst_n` (or its block's reset port) when the
  top connects a reset to its interface: the two would be one name.

## 1.7.0 — 2026-12-22

One thing QuickUVM did with exit 0 that nobody asked for: every test that started
a default sequence sent the FIRST test's `num_items` (#132, found from QuickUVM
Architect's side, whose Tests section had been saying so under each Items row).
The schema is untouched, and a bench whose tests all send one count generates
byte for byte what it did. **Refused now**, where the configuration is loaded: an
agent parameter named `count` where the sequence declares a member of that name.
Before the release the candidate was simulated (Xcelium 25.09): QuickUVM
Architect's "Candy Lovers" benches, nine tests, with the figures recorded before
(this fix does not change them); and four benches whose tests send different
counts — the default sequence started directly, through the automatic and
through a declared virtual sequence, and a bench that consumes a VIP. Each test
sent its own count, and a count set in a test's own section won; 1.6.0's output
of the same benches sent the first test's count in every test, and the VIP's 100
in the consumer's.

### Fixed in what is generated

- **A test's `num_items` is what the default sequence sends in that test** (#132).
  `<agent>_seq` is one class, rendered once, and it repeated the FIRST test's
  `num_items` whichever test started it: a later test's count appeared nowhere in
  the generated code (exit 0; with the tests swapped, both sent the other count).
  When the tests that may start a default sequence (those without `sequence:`) do
  not all send the same number of items, each of them now puts its own `num_items`
  in the config DB at the top of its `build_phase` (a `set` of your own in the
  section below it wins), and the default sequence reads it in `body` (`count`,
  the first test's when nothing is set). One rule for every way a test reaches the
  default sequence: directly, one per instance, and through the automatic or a
  declared virtual sequence. A VIP's sequence always reads it, and a bench that
  consumes a VIP (`from_vip`) always sets it — `examples/f2_con` and
  `f2_selftest` sent the VIP's 100 items, not their test's 10. `add-test`, when
  the new count is the first one that differs, regenerates the default sequences
  and the other tests with it. A bench whose tests all send one count — every
  bench with one test, every reactive bench, and the sequence-library benches
  whose other tests select a library sequence — generates byte for byte what it
  did; so does a composition, whose tests do not reach the blocks' sequences that
  way: `generate` and `add-test` name each test there whose `num_items` is not
  what it sends. An agent parameter named `count` is refused where it would be a
  second declaration of that member: in the default sequence behind this rule,
  and in every library sequence (it did not compile before either).

## 1.6.0 — 2026-12-20

Things QuickUVM did with exit 0 that nobody asked for: benches that did not
compile, a design replaced by the stub, hand-written code lost under a marker
with a blank after it. Most were found from QuickUVM Architect's side and
reported (#127, #129, #130, #131, #133, #136, #137, #138); two were met by
readers of a tutorial and in review, and never filed. **Configurations that
exited 0 are now refused**, where the configuration is loaded — so by every
command that loads one (`generate`, `resolve`, `manifest`, `list`, `status`,
`add-test`): two definitions that would be written to one file, and enum value
names shared within a package. **`generate` also refuses** a line that reads like
a section marker and is not one. The rest needs no change to a configuration:
the bench's only scoreboard is typed with its `source` agent's item, a constraint
is rendered as one statement, a refused generation writes nothing, a design
copied over the DUT stub is left alone, a marker keeps its section however it is
spaced, and `resolve` lists the tests a register model generates. The schema is
untouched, and a bench those two fixes in generated code do not touch generates
byte for byte what it did. Before the release the candidate was simulated
(Xcelium 25.09): QuickUVM Architect's "Candy Lovers" benches, nine tests, as
before; a bench whose only scoreboard is on its second agent, flat and packaged,
which 1.5.0 generated with `*E,TYCMPAT` at elaboration; and a bench with
constraints written with their `;`, which 1.5.0's output did not compile.

### Fixed in what is generated

- **The bench's only scoreboard is typed with its `source` agent's item** (#137).
  A single-stream scoreboard that is the only one declared was typed — predictor,
  comparator, scoreboard, reference model — with the FIRST agent's item whatever
  its `source` said, while the env connected the source agent's monitor: exit 0,
  `*E,TYCMPAT` at elaboration (`*E,NOTCLM` for a windowed one, whose model read the
  first agent's fields). It follows `source` now, as the two-stream scoreboard and
  the per-scoreboard sets always did. So does the C predictor: the bridge and the
  `.c` stub marshal the source agent's fields, and the 64-bit limit is checked on
  those fields — a wide field on the first agent no longer refuses a bridge that
  does not carry it, and one on the source agent no longer gets through. In a
  block composed more than once the source is found by the name it was declared
  with (the block's agents are renamed per use). A bench whose scoreboard is on the
  first agent, or inferred, generates byte for byte what it did.
- **A constraint is rendered as one statement** (#131). An entry of `constraints:`
  and a port's `constraint:` were written `<entry>;`, whatever the entry was. One
  that already ends with `;` became `;;`, an empty statement, which a constraint
  block does not allow; `if (…) { … }` got a `;` after its `}`, the same error; and
  `x != 0 // why` lost its `;` in the comment. The `;` is now added only where the
  statement needs one — not after the entry's own `;`, not after the `}` of a
  constraint set (`if`, `else`, `foreach`, `->`), and before a trailing `//`
  comment, not inside it. A `}` that closes an expression (`inside {…}`, `dist {…}`,
  `unique {…}`, a concatenation — after the equivalence `<->` too) still gets its
  `;`. What stands before a `{` is read as code: a `)` or a `//` inside a string
  literal is neither. A plain entry is rendered exactly as before. One reading
  to know: a `{…}` that is the WHOLE body of an `if`, an `else` or a `->` is taken
  for a constraint set, as the grammar takes it — a bare concatenation there
  (`a -> {b, c}`) gets no `;` any more; parenthesize it, or end the entry yourself.
- **The refusal of a virtual-sequence step names the default sequence as it is**
  (#133): `<agent>_seq`. It said `<agent>_sequence`, a name the same check refuses.

### Configurations that exited 0 are now refused

- **Two definitions that would be written to one file** (#129, #138). Everything a
  bench generates goes into one folder, a file per definition, named after it. Two
  definitions of one name were one file: the second was written over the first
  within the run — "1 updated" and a `.bak.0` in an EMPTY output folder — and the
  bench compiled with one of them missing. The ways in were a library sequence
  named like a sequence of another agent, like a test, a virtual sequence, another
  agent's `<agent>_seq` or one of its classes; two agents naming one `interface` or
  one `sequence_item`; and, in a composition, any of these across blocks. Refused,
  naming the file and whose the two are. The names are compared WITHOUT letter
  case: `Bus_if.sv` and `bus_if.sv` are one file on Windows and macOS, and a
  configuration travels. Not refused: one name for two files that are not the same
  one (a class `a_if` in `a_if.svh` beside the interface `a_if` in `a_if.sv`), and
  ONE sequence item with one content for two agents that each have a package of
  their own (two boundary agents of a subsystem top with the same ports). Nothing
  else listed twice is one definition: two tests of one name were included twice by
  the tests' package, and two agents on one `interface` are two `<interface>_inst`
  in the top, whatever the file's text. `generate` asks the same question before
  it writes anything, so a configuration built in memory is refused too
  (`GenerationError`), with the output folder untouched. The refusal names what
  the two files are — "sequence 'smoke' of agent 'a', and test 'smoke'".
- **A name of a VIP agent's files, in the bench that consumes it** (`from_vip`).
  The VIP's files are not generated in the bench, so no second file gave the
  clash away: a local agent on the VIP's `interface` was two `io_if_inst` in the
  top, a local sequence named `io_driver` a second class of that name — and the
  NEXT `generate` then refused the folder for holding "a stale copy" of the VIP
  that the first one had written. Refused at load.
- **A composed block's name that the top generates too.** A special case of the
  above that an existing test asserted as legal: a block's virtual sequence named
  like the top's test loaded, and generated the test over the block's sequence —
  the block's env package then included a `uvm_test`. A name that is a file only
  when the block is generated alone (the block's own test) is still free. A block
  that declares a virtual sequence cannot be composed twice: its agents' classes
  are prefixed per use, its virtual sequences are not, and both uses wrote one
  file — refused, and said so.
- **A test or a sequence named like a class of the register model's**: `reg_test`
  (in `<dut>_reg_test.svh`), `<dut>_reg_cg`, `<dut>_reg_cb`. No file name gives
  these away — the bench defined the class twice. Refused when a register model
  generates them and the two land in one package: any of them in the flat layout,
  a TEST named `reg_test` in the packaged one.
- **`add-test` with a name the configuration cannot take** wrote the test over the
  file of that name (`add-test -n <agent>_driver`: the agent's driver, exit 0). It
  is refused now, and the YAML — which the command had already rewritten — is put
  back as it was.
- **Enum value names that meet in one package** (#130). A port's `enum:` is a
  `typedef enum` in the agent's item file, and its value names are declared in the
  package: two enums there that share a name are a duplicate declaration
  (`*E,DUPIDN`). Refused per package — the whole bench in the flat layout, ONE
  agent in `layout: packaged` and in a block that a subsystem composes (whatever
  the block's own layout: it is generated with a package per agent there, and two
  agents may share names). An output's enum counts, an inout's does not (it gets
  no typedef), and so do the enum members of a `struct:` port. The covered enums
  of two probes are typedefs of one class, the probe monitor, and are held to the
  same rule there (a composed block's probes too) — by the language's rule; that
  pair was not compiled.

### Changed in `generate`

- **A refused generation writes nothing.** Files were rendered, merged and written
  one by one, so a refusal about a late file — a malformed marker, hand-written
  code in a section that no longer exists, the generator's own checks of `tb_top`
  — came after the files listed before it had been replaced. One of those is the
  DUT's file: a run that exited 1 with "Refusing to overwrite to avoid losing
  hand-written code" had already written the stub over the design. Every file is
  planned (rendered, merged, checked) before the first is written now: a refused
  run leaves the folder and `quickuvm_sections.json` exactly as they were, and a
  refused FIRST run leaves no folder. The CLI's message ends with "Nothing was
  written."; the merge error no longer claims a backup that a refused run never
  made (it says what `--allow-drop` would then do, backups off included). A
  write that fails half way — a full disk, a read-only file — is not a refusal,
  and still leaves the files before it written. A successful run writes what it
  did, file for file and in the record.
- **`add-test` is one generation.** It generated the test's file, then the
  package that includes it, in two runs: a refusal about the package left the
  test written, the YAML changed, and a traceback. It is one run now — refused,
  it writes nothing and puts the YAML back — and it regenerates the package the
  layout really has: `<dut>_test_pkg.sv` on a packaged bench and on a
  composition, where the flat name matched no file and the new test was compiled
  by nothing (exit 0).
- **The design copied over the DUT stub is left alone** (#136). The stub's header
  says "replace with your actual DUT"; a file replaced that way had no marked
  section to keep, so the next `generate` rewrote it as the stub — exit 0, one
  `[~]` line among twenty unchanged, the design in a `.bak`, and a bench that
  compiled a module whose outputs drive themselves. A `<dut>.sv` with something
  in it and none of QuickUVM's markers is taken for the user's design now: not rendered, merged or written, listed with
  a new status `kept` (`[=]` in the CLI, with a line that says what was kept and
  that deleting the file brings the stub back), and counted in the summary line
  only when there is one (`…, 1 kept.`). `status` reports it as the user's
  design instead of a difference. A stub edited in place keeps its markers and
  is merged as before: its ports follow the configuration, its body is kept —
  and one with a marker deleted or mistyped is still refused as malformed, not
  taken for a design. An empty file is written as the stub again. The record
  keeps what was last generated in the stub. `generate_all` returns the new
  status, so a caller that counts statuses sees `kept` for at most that one
  file. Not covered: the file is found by its name, so after `dut.name` is
  changed the new `<dut>.sv` is a stub and the design stays under the old name;
  and `manifest` still lists a kept file like any generated one.

### Changed in `resolve`

- **The tests a `register_model` generates are listed** (#127): `reg_test` and one
  `<dut>_csr_<kind>_test` per `csr_tests` kind, each `origin: inferred`, after the
  declared tests, by the name `+UVM_TESTNAME` takes (`reg_test` is the class; its
  file is `<dut>_reg_test.svh`). They come from `regress_jobs`, the Makefile's
  list, so the two cannot drift. The every-example test now compares the tests in
  the generated tree with the report both ways. Unchanged, and now written down:
  an agent consumed by reference (`from_vip`) lists its `<agent>_seq` as
  `inferred` like any agent, though the VIP ships the class.

### A marker written almost right no longer loses the code under it

The merger had two patterns for one marker, and they disagreed. A `begin` marker
followed by a blank or a tab was a marker to the validation and not to the
capture: the file was "well formed", its section was not there, and the next
`generate` wrote the default body over the user's — exit 0, one `[~]` line, the
code in a `.bak` only. A PAIR of markers with no blank after `//`, with two,
with a capital `Pragma` or a typo in a word was no marker to either pattern,
with the same end; and a marker quoted inside a section cut the section short
at the quote.

- **The spacing of a marker is free.** A trailing blank or tab, no blank or
  several after `//`, tabs between the words: it is the marker, the section is
  kept, and the regenerated file has the template's spelling again. Until then
  `status` reports the spelling as a difference, as it did. Only blanks and tabs:
  a no-break space or a form feed after `begin` — which the validation used to
  take for the end of the line, and the capture did not — is refused.
- **A line that reads like a marker and is not one is refused** before anything
  is written, with its line number, and `--allow-drop` does not lift it. Three
  shapes: a comment line that opens with `pragma quickuvm` in any case and
  spacing; the whole shape of a marker anywhere in a line (text before it,
  `///`, a commented-out marker, one quoted in a comment or a string); a
  comment line of a marker's five words with ONE of the first three mistyped
  (`// pragam quickuvm custom x begin`). A line that merely mentions the words
  is a body like any other.
- **Refused now, merged before**: markers written `///`, a commented-out pair
  (`// // pragma …`), a comment in a body that opens with `pragma quickuvm` or
  quotes another section's marker. Each merged only as long as nothing in the
  file made the capture stop early; the line is named, and rewording it is the
  way on.
- **The DUT's file** (#136) is judged by the same lines: a design is a
  `<dut>.sv` with no marker line and none that reads like one. A comment that
  merely mentions `pragma quickuvm` no longer makes it a stub to be written
  over.

Not seen, still: a marker with two of its words mistyped or run together
(`pragma_quickuvm`), or one in another kind of comment (`/* */`, `//!`) — text
like any other, and what it fenced is written over, with the rolling `.bak` as
the only copy. What a section's body is has not moved, so the
record of generated bodies (`quickuvm_sections.json`) reads as before.

## 1.5.0 — 2026-12-01

A VIP and the bench that consumes it now agree on the reset of the agent's
interface in both directions and by name; 1.4.0 checked one direction only.
**Configurations that exited 0 are now refused**, each on a bench that did not
elaborate or hung: a VIP without a reset on a bench whose top drives one, a VIP
reset of another name than the bench's, a VIP with a reset on a selftest under a
reset list, and a gate or switch primitive (`buf`, `and`, …) used as a name. Two
fixes need no change to a configuration: the reset of a VIP generated before 1.4.0
is now read from its interface, and the `-F` to a consumed VIP no longer depends
on how the output folder is spelled. The schema and the `.qvip` format are
untouched. Before the release the candidate was simulated (Xcelium 25.09): QuickUVM
Architect's "Candy Lovers" benches, nine tests, and the VIP reset shapes.

### A VIP and its consumer agree on the reset, both ways

- **A `from_vip` agent whose VIP interface takes NO reset, on a bench whose top
  drives one, is now refused.** `generate` exited 0 on a bench that does not
  elaborate: tb_top instantiated `io_if io_if_inst (.clk(clk), .rst_n(rst_n));` on
  the VIP's `interface io_if (input clk);`, and — the VIP agent first — connected
  the DUT's reset to `io_if_inst.rst_n`, which does not exist. The VIP's driver and
  monitor, generated without a reset, would not have waited for it either. Every
  top-driven reset is refused there: `reset: {external: true}`, the reset inferred
  for an unset `external`, a reset list. 1.4.0 checked only the other direction.
- **…and on the reset's name.** A VIP generated with `rst_n`, on a bench whose reset
  is `arst_n`, got `io_if io_if_inst (.clk(clk), .arst_n(arst_n));` on
  `(input clk, input rst_n)` — exit 0 again. Refused now, naming both.
- **A selftest under a reset list is judged by what its top writes.** The selftest
  top has no multi-domain path: under a `reset:` list it instantiates every interface
  on the clock alone. A VIP with a reset was let through there (its port floated, and
  its driver waited for ever) — now refused; a VIP without one agrees with it.
- **What a VIP's interface takes is read from the interface when the manifest does
  not say.** The `.qvip` names a reset port only when there is one, and a manifest
  written before 1.4.0 names none at all; the generator now reads the header of the
  `<interface>.sv` the VIP generated next to its manifest. So the 1.4.0 refusal of
  a VIP that takes a reset (on a subsystem top, on a bench without a top-driven
  reset) now also applies to a VIP generated by an earlier version. With neither
  the key nor a readable interface, nothing is judged, as before. The manifest
  format is unchanged.

### Two smaller fixes

- **The `-F` to a consumed VIP is relative to the output folder as it is spelled
  on disk.** The VIP's filelist is resolved when its manifest is read; the output
  folder was not. Two spellings of one folder — a Windows 8.3 short name
  (`C:\Users\JOHNDO~1\…`), a symbolic link — gave a path that climbed to their
  common root and came back down the other spelling: right on the machine that
  generated it, wrong once the bench is copied. It is now `-F ../vip/gen/io_pkg.f`
  wherever the generator runs from.
- **The gate and switch primitives are reserved words** (`and`, `or`, `not`, `buf`,
  `bufif0`, `nmos`, `tran`, `pullup`, … — IEEE 1800 §28). `dut: {name: buf}` was
  accepted and generated a stub `module buf` that no simulator parses; such a name
  is now refused wherever a reserved word is.

## 1.4.0 — 2026-11-30

Three changes since 1.3.0, each about a bench doing what its configuration says.
`generate` over an existing output folder lets a generated section body follow the
configuration when it was never edited — one new file in every output folder,
`quickuvm_sections.json`. A subsystem top (`subenvs`) does six things it used to accept
and ignore. And two legal configurations that produced no bench do. **Several
configurations that exited 0 are now refused**, each listed where it is introduced;
`quick-uvm resolve` and the VIP manifest (`.qvip`) each gain a key, so a tool that
reads either should be checked against this section. The schema is untouched — no
key was added, removed or changed its meaning.

### Regeneration: a generated section body follows the configuration

**Changes what `generate` does over an existing output folder, and adds one file
to every output folder** (`quickuvm_sections.json`). A fresh generation is
byte-identical apart from that file; every committed example gains it and is
otherwise unchanged.

- **A bench generated again after the configuration changed kept the bodies
  generated for the old one.** Some marked sections ship a generated body that
  follows the configuration: the DUT instance in `tb_top.sv`
  (`dut_connections`), the DUT stub (`dut_logic`), the predictor
  (`prediction_logic`), the clock and reset generators. The merger kept any body
  that differed from the freshly rendered default — and a default rendered for
  the previous configuration differs from it exactly as a hand edit does. So:
  generate with one agent, add a second, generate again, and `tb_top.sv` kept
  the one-agent DUT instance; the new agent's ports were not connected to the
  DUT, exit 0 (`12 created, 8 updated`). A fresh output folder connected them.
  `docs/code_preservation.md` had always said "an untouched default is
  regenerated"; that held only while the default did not change.
- **The generator now records what it generated**, in `quickuvm_sections.json`
  next to the generated files: per section with a generated body, a fingerprint
  of that body — nothing else (no code, no path, no timestamp; it regenerates
  byte-identically). A body that still carries its fingerprint was never edited,
  and the new body replaces it: `[=]  tb_top.sv: section "dut_connections"
  follows the configuration (never edited)`. Comparing texts could not do this:
  a default from which a line was deliberately DELETED (a connection removed
  from the DUT instance) is a subset of the new default and must be kept — only
  the fingerprint tells it from an old default.
- **An edited body is kept, as before — and reported when what QuickUVM
  generates there has changed**: `[!]  tb_top.sv: section "dut_connections" is
  kept as you edited it, but what QuickUVM generates there has changed`. Once,
  at the change. Emptying the section and generating again takes the new body.
  `quick-uvm status` shows both states before a regeneration.
- **A generated body, never edited, goes with a section that no longer exists**
  instead of being refused as orphaned user code. This is what refused
  `reference_model.language` switched to `c` over a generated bench whose
  SystemVerilog stub nobody had touched (#135); an EDITED body is refused as
  before.
- **An output folder without the record** (generated by 1.3.0 or older, or
  copied without the file) behaves as it always did: nothing can be told apart
  there, so every differing body is kept. `generate` names what it kept
  (`[!]  kept as found: tb_top.sv:dut_connections, ...`) and starts the record.
  If the configuration changed since such a folder was generated, compare those
  sections with a fresh generation once.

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
  (nothing is deleted; the first stops before any file is written, the second leaves
  the top as it was):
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
