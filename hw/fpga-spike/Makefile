# SPDX-FileCopyrightText: 2025-2026 DeMoD LLC
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial

SHELL := /usr/bin/env bash
BUILD := build
RESULTS := results
COSIM_BUILD := $(BUILD)/cosim
COLIB := $(RENODE_ROOT)/src/Plugins/CoSimulationPlugin/IntegrationLibrary

.PHONY: all phase1 phase3 phase4 cosim-build phase5 phase6 check clean

all: phase1 phase3 phase4 phase5 phase6

$(BUILD) $(RESULTS) $(COSIM_BUILD):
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
	verilator --binary --timing -Wall -Wno-DECLFILENAME --Mdir $(BUILD)/obj_dir \
		-o Vtb_demod_gain rtl/demod_gain_apb.v tb/tb_demod_gain.v
	iverilog -g2005 -Wall -o $(BUILD)/tb_demod_gain.vvp rtl/demod_gain_apb.v tb/tb_demod_gain.v
	python3 scripts/verify_phase3.py \
		--inputs $(BUILD)/inputs \
		--faust-dir $(RESULTS)/phase1_faust \
		--verilator-bin $(BUILD)/obj_dir/Vtb_demod_gain \
		--iverilog-vvp $(BUILD)/tb_demod_gain.vvp \
		--out-dir $(RESULTS)/phase3_rtl \
		--report $(RESULTS)/phase3_report.json

# Phase 4: Yosys PolarFire synthesis (pre-route estimate only)
phase4: $(RESULTS)
	yosys -s synth/synth_polarfire.ys | tee $(RESULTS)/yosys_polarfire.log

# Phases 5-6 build: bare-metal RV64 firmware, unmodified DeMoD control client CLI,
# and Verilator + Renode DPI co-simulation binary (uses Renode's installed IntegrationLibrary)
cosim-build: $(COSIM_BUILD)
	@test -n "$(RENODE_ROOT)" || (echo "ERROR: RENODE_ROOT not set (enter nix develop ./hw/fpga-spike)" && exit 1)
	riscv64-unknown-linux-gnu-gcc -march=rv64imac -mabi=lp64 -mcmodel=medany -O2 \
		-ffreestanding -nostdlib -fno-stack-protector -no-pie -static \
		-Wall -Wextra -Werror -Wl,--nmagic -Wl,--no-warn-rwx-segments \
		-T firmware/link.ld firmware/start.S firmware/main.c \
		-o $(COSIM_BUILD)/firmware.elf
	gcc -O2 -Wall -Wextra -Werror -I../../include -I../../audio-stack/ipc/include \
		../../src/ipc/demod_control.c cosim/demod_ctl_cli.c \
		-o $(COSIM_BUILD)/demod_ctl_cli
	verilator --binary --timing --assert -j 4 \
		-Wno-WIDTHEXPAND -Wno-WIDTHTRUNC -Wno-TIMESCALEMOD -Wno-DECLFILENAME -Wno-CASEINCOMPLETE -Wno-UNSIGNED \
		--Mdir $(COSIM_BUILD)/obj_dir \
		-o Vsim_demod_gain \
		+incdir+"$(COLIB)/hdl/includes" \
		-CFLAGS "-I$(COLIB)" \
		"$(COLIB)/hdl/renode_pkg.sv" \
		"$(COLIB)/hdl/imports/renode_ahb_pkg.sv" \
		"$(COLIB)/hdl/imports/renode_axi_pkg.sv" \
		"$(COLIB)/hdl/modules/apb3/renode_apb3_if.sv" \
		"$(COLIB)/hdl/modules/apb3/renode_apb3_requester.sv" \
		"$(COLIB)/hdl/modules/renode_inputs.sv" \
		"$(COLIB)/hdl/modules/renode.sv" \
		rtl/demod_gain_apb.v \
		cosim/sim_demod_gain.sv \
		"$(COLIB)/libs/socket-cpp/Socket/Socket.cpp" \
		"$(COLIB)/libs/socket-cpp/Socket/TCPClient.cpp" \
		"$(COLIB)/src/communication/socket_channel.cpp" \
		"$(COLIB)/src/renode_dpi.cpp"

# Phase 5: End-to-end Renode PolarFire SoC + Verilator DPI co-sim over existing control socket
phase5: phase1 cosim-build
	rm -rf $(RESULTS)/phase5_cosim
	python3 cosim/run_cosim.py \
		--mode phase5 \
		--repl cosim/polarfire_demod.repl \
		--firmware $(COSIM_BUILD)/firmware.elf \
		--verilator-bin $(COSIM_BUILD)/obj_dir/Vsim_demod_gain \
		--bridge cosim/control_bridge.py \
		--ctl-cli $(COSIM_BUILD)/demod_ctl_cli \
		--input-hex $(BUILD)/inputs/sine_1khz.hex \
		--out-dir $(RESULTS)/phase5_cosim \
		--tmp-dir $(COSIM_BUILD)/phase5_tmp

# Phase 6: Mid-stream RISC-V CPU stall test (e51 halted while FPGA audio keeps streaming)
phase6: phase1 cosim-build
	rm -rf $(RESULTS)/phase6_stall
	python3 cosim/run_cosim.py \
		--mode phase6 \
		--repl cosim/polarfire_demod.repl \
		--firmware $(COSIM_BUILD)/firmware.elf \
		--verilator-bin $(COSIM_BUILD)/obj_dir/Vsim_demod_gain \
		--bridge cosim/control_bridge.py \
		--ctl-cli $(COSIM_BUILD)/demod_ctl_cli \
		--input-hex $(BUILD)/inputs/sine_1khz.hex \
		--out-dir $(RESULTS)/phase6_stall \
		--tmp-dir $(COSIM_BUILD)/phase6_tmp

check: all
	@echo "Checking Phase 1 determinism..."
	mkdir -p $(BUILD)/det_check
	$(BUILD)/render_ref $(BUILD)/inputs $(BUILD)/det_check
	(cd $(BUILD)/det_check && sha256sum *.wav | LC_ALL=C sort) > $(BUILD)/det_hashes.txt
	diff -u $(RESULTS)/phase1_hashes.txt $(BUILD)/det_hashes.txt
	@echo "Phase 1 determinism: PASS"

clean:
	rm -rf $(BUILD)
