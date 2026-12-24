# SPDX-FileCopyrightText: 2025-2026 DeMoD LLC
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial

SHELL := /usr/bin/env bash
BUILD := build
RESULTS := results

.PHONY: all phase1 phase3 phase4 check clean

all: phase1 phase3 phase4

$(BUILD) $(RESULTS):
	mkdir -p $@

# Phase 1: generate deterministic Q1.23 signals & render Faust double CPU reference
phase1: $(BUILD) $(RESULTS)
	python3 scripts/gen_signals.py --out-dir $(BUILD)/inputs
	faust -lang c -double -cn DemodGain faust/demod_gain.dsp -o $(BUILD)/demod_gain_faust.h
	gcc -O2 -Wall -Wextra -Werror -I$(BUILD) faust/render_ref.c -lm -o $(BUILD)/render_ref
	$(BUILD)/render_ref $(BUILD)/inputs $(RESULTS)/phase1_faust
	(cd $(RESULTS)/phase1_faust && sha256sum *.wav | LC_ALL=C sort) > $(RESULTS)/phase1_hashes.txt

# Phase 3: Verilator + Icarus RTL simulation & verification against frozen TOLERANCE.md
phase3: phase1
	verilator --binary --timing -Wall -Wno-DECLFILENAME --Mdir $(BUILD)/obj_dir 		-o Vtb_demod_gain rtl/demod_gain_apb.v tb/tb_demod_gain.v
	iverilog -g2005 -Wall -o $(BUILD)/tb_demod_gain.vvp rtl/demod_gain_apb.v tb/tb_demod_gain.v
	python3 scripts/verify_phase3.py 		--inputs $(BUILD)/inputs 		--faust-dir $(RESULTS)/phase1_faust 		--verilator-bin $(BUILD)/obj_dir/Vtb_demod_gain 		--iverilog-vvp $(BUILD)/tb_demod_gain.vvp 		--out-dir $(RESULTS)/phase3_rtl 		--report $(RESULTS)/phase3_report.json

# Phase 4: Yosys PolarFire synthesis (pre-route estimate only)
phase4: $(RESULTS)
	yosys -s synth/synth_polarfire.ys | tee $(RESULTS)/yosys_polarfire.log

check: all
	@echo "Checking Phase 1 determinism..."
	mkdir -p $(BUILD)/det_check
	$(BUILD)/render_ref $(BUILD)/inputs $(BUILD)/det_check
	(cd $(BUILD)/det_check && sha256sum *.wav | LC_ALL=C sort) > $(BUILD)/det_hashes.txt
	diff -u $(RESULTS)/phase1_hashes.txt $(BUILD)/det_hashes.txt
	@echo "Phase 1 determinism: PASS"

clean:
	rm -rf $(BUILD)
