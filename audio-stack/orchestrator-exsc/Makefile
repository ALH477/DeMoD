# audio-stack/orchestrator-exsc/Makefile -- build the Exsecutor orchestrator core.
#
# Copyright (C) 2025-2026 DeMoD LLC
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
#
#   make                   emit C11 and build build/json-test and build/control-test with $(CC)
#   make emit-c            emit build/json-test.gen.c and build/control-test.gen.c on an x86-64 host
#   make build-from-c      compile pre-emitted *.gen.c with $(CC)
#                          (e.g. CC='riscv64-linux-gnu-gcc -static' make build-from-c)
#   make ref               build freestanding x86-64 fasmg reference binaries (*.ref)
#   make check             run JSON codec and control-dispatch tests (+ C11-vs-fasmg parity if ref exists)
#   make clean             remove build/

EXSECUTOR_DIR ?= /workspace/src/exsecutor
EXSC          ?= $(EXSECUTOR_DIR)/build/exsc
CC            ?= cc
FASMG         ?= /nix/store/80n8zjni6nc3lbnf86xp5pzih4fhpbzp-fasmg-l8vn/bin/fasmg
FASMG_INCLUDE ?= $(EXSECUTOR_DIR)/vendor/fasmg-x86
SYSCALL_AUDIT ?= $(EXSECUTOR_DIR)/tools/syscall-audit.sh

CFLAGS ?= -std=c11 -O2 -Wall -Wextra -ffp-contract=off -fno-fast-math

JSON_SRCS  := src/json.exsc src/json_test_main.exsc
CTL_SRCS   := src/json.exsc src/control.exsc src/control_test_main.exsc
JSON_HOST  := src/hospes_json_test.c
BUILD      := build
GEN_C      := $(BUILD)/json-test.gen.c
BIN        := $(BUILD)/json-test
REF        := $(BIN).ref
CTL_GEN_C  := $(BUILD)/control-test.gen.c
CTL_BIN    := $(BUILD)/control-test
CTL_REF    := $(CTL_BIN).ref

.PHONY: all emit-c build-from-c ref check clean

all: $(BIN) $(CTL_BIN)

emit-c: $(GEN_C) $(CTL_GEN_C)

build-from-c: $(GEN_C) $(CTL_GEN_C) $(JSON_HOST)
	$(CC) $(CFLAGS) $(GEN_C) $(JSON_HOST) -o $(BIN)
	$(CC) $(CFLAGS) $(CTL_GEN_C) $(JSON_HOST) -o $(CTL_BIN)

ref: $(REF) $(CTL_REF)

$(BUILD):
	mkdir -p $@

$(GEN_C): $(JSON_SRCS) | $(BUILD)
	$(EXSC) aedifica --hospes x86_64-linux --emitte c $(JSON_SRCS) -o $@

$(BIN): $(GEN_C) $(JSON_HOST)
	$(CC) $(CFLAGS) $(GEN_C) $(JSON_HOST) -o $@

$(BUILD)/json-test.asm: $(JSON_SRCS) | $(BUILD)
	$(EXSC) aedifica --hospes x86_64-linux $(JSON_SRCS) -o $@

$(REF): $(BUILD)/json-test.asm
	INCLUDE=$(FASMG_INCLUDE) $(FASMG) $< $@
	chmod +x $@

$(CTL_GEN_C): $(CTL_SRCS) | $(BUILD)
	$(EXSC) aedifica --hospes x86_64-linux --emitte c $(CTL_SRCS) -o $@

$(CTL_BIN): $(CTL_GEN_C) $(JSON_HOST)
	$(CC) $(CFLAGS) $(CTL_GEN_C) $(JSON_HOST) -o $@

$(BUILD)/control-test.asm: $(CTL_SRCS) | $(BUILD)
	$(EXSC) aedifica --hospes x86_64-linux $(CTL_SRCS) -o $@

$(CTL_REF): $(BUILD)/control-test.asm
	INCLUDE=$(FASMG_INCLUDE) $(FASMG) $< $@
	chmod +x $@

check: $(BIN) $(CTL_BIN)
	python3 tests/run-json-tests.py --bin "$(BIN)" $(if $(wildcard $(REF)),--ref "$(REF)",)
	python3 tests/run-control-tests.py --bin "$(CTL_BIN)" $(if $(wildcard $(CTL_REF)),--ref "$(CTL_REF)",)

clean:
	rm -rf $(BUILD)

# --- Supervisor state machine & child argv (PR 5) ---
SUP_SRCS  := src/argv.exsc src/supervisor.exsc src/supervisor_test_main.exsc
SUP_GEN_C := $(BUILD)/supervisor-test.gen.c
SUP_BIN   := $(BUILD)/supervisor-test
SUP_REF   := $(SUP_BIN).ref

.PHONY: supervisor emit-c-supervisor build-from-c-supervisor ref-supervisor check-supervisor

supervisor: $(SUP_BIN)

emit-c-supervisor: $(SUP_GEN_C)

build-from-c-supervisor: $(SUP_GEN_C) $(JSON_HOST)
	$(CC) $(CFLAGS) $(SUP_GEN_C) $(JSON_HOST) -o $(SUP_BIN)

ref-supervisor: $(SUP_REF)

$(SUP_GEN_C): $(SUP_SRCS) | $(BUILD)
	$(EXSC) aedifica --hospes x86_64-linux --emitte c $(SUP_SRCS) -o $@

$(SUP_BIN): $(SUP_GEN_C) $(JSON_HOST)
	$(CC) $(CFLAGS) $(SUP_GEN_C) $(JSON_HOST) -o $@

$(BUILD)/supervisor-test.asm: $(SUP_SRCS) | $(BUILD)
	$(EXSC) aedifica --hospes x86_64-linux $(SUP_SRCS) -o $@

$(SUP_REF): $(BUILD)/supervisor-test.asm
	INCLUDE=$(FASMG_INCLUDE) $(FASMG) $< $@
	chmod +x $@

check-supervisor: $(SUP_BIN)
	python3 tests/run-supervisor-tests.py --bin "$(SUP_BIN)" $(if $(wildcard $(SUP_REF)),--ref "$(SUP_REF)",)
