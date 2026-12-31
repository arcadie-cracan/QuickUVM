#!/bin/sh
# Siemens Questa runner (qrun, single call) -- reqrsp. Run:
#   sh sim_questa.sh +UVM_TESTNAME=<test>
# qrun auto-creates the work library, so no separate `vlib work` is needed.
# `+acc` keeps the DUT's signals visible: a register test reads and writes them by path.
exec qrun \
  -uvm \
  +acc \
  -timescale 1ns/1ns \
  -top tb_top \
  -f compile.f \
  "$@"
