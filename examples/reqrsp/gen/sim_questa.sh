#!/bin/sh
# Siemens Questa runner (qrun, single call) -- reqrsp. Run:
#   sh sim_questa.sh +UVM_TESTNAME=<test>
# qrun auto-creates the work library, so no separate `vlib work` is needed.
# `-access` keeps the DUT's signals visible: a register test reads and writes them by path.
# `-mfcu` compiles all files as one unit, as xrun and vcs do: a macro defined in one file is
# known in the next.
exec qrun \
  -uvm \
  -mfcu \
  -access=rw+/. \
  -timescale 1ns/1ns \
  -top tb_top \
  -f compile.f \
  "$@"
