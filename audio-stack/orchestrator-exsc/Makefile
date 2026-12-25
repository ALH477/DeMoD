# audio-stack/orchestrator-exsc/Makefile -- build the Exsecutor orchestrator core & C11 host.
#
# Copyright (C) 2025-2026 DeMoD LLC
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
#
#   make                       emit C11 with exsc and build test binaries + demod-orchestrator-exsc
#   make BT_MIDI=1             build with BLE-MIDI bridge enabled (links -ldemod_bt or BT_MIDI_LIBS)
#   make emit-c                emit build/*.gen.c via exsc (HOSPES=x86_64-linux or riscv64-linux)
#   make build-from-c          compile build/*.gen.c with $(CC) (e.g. CC='riscv64-linux-gnu-gcc -static')
#   make ref                   build freestanding x86-64 fasmg reference test binaries (*.ref)
#   make check                 run JSON, control, supervisor, ulation, marketplace and bt-midi tests
#   make check-differential    run golden harness in --differential mode over all 16 sessions
#   make clean                 remove build/

EXSC          ?= exsc
CC            ?= cc
HOSPES        ?= x86_64-linux
FASMG         ?= fasmg
FASMG_INCLUDE ?= $(INCLUDE)

CFLAGS     ?= -std=c11 -O2 -Wall -Wextra -Werror -ffp-contract=off -fno-fast-math
HOST_LIBS  ?= -lrt
BT_MIDI    ?= 0

ifeq ($(BT_MIDI),1)
BT_MIDI_CFLAGS := -DDEMOD_BT_MIDI
BT_MIDI_LIBS   ?= -ldemod_bt
else
BT_MIDI_CFLAGS :=
BT_MIDI_LIBS   :=
endif

JSON_SRCS  := src/json.exsc src/json_test_main.exsc
CTL_SRCS   := src/json.exsc src/control.exsc src/control_test_main.exsc
SUP_SRCS   := src/argv.exsc src/supervisor.exsc src/supervisor_test_main.exsc
UL_SRCS    := src/ulation.exsc src/ulation_test_main.exsc
MKT_SRCS   := src/json.exsc src/marketplace.exsc src/marketplace_test_main.exsc
BT_SRCS    := src/ulation.exsc src/bt_midi.exsc src/bt_midi_test_main.exsc
ORCH_SRCS  := src/json.exsc src/control.exsc src/argv.exsc src/supervisor.exsc src/ulation.exsc src/marketplace.exsc src/bt_midi.exsc src/orchestrator_bridge.exsc

JSON_HOST  := src/hospes_json_test.c
ORCH_HOST  := src/hospes_orchestrator.c

BUILD      := build

GEN_C      := $(BUILD)/json-test.gen.c
BIN        := $(BUILD)/json-test
REF        := $(BIN).ref

CTL_GEN_C  := $(BUILD)/control-test.gen.c
CTL_BIN    := $(BUILD)/control-test
CTL_REF    := $(CTL_BIN).ref

SUP_GEN_C  := $(BUILD)/supervisor-test.gen.c
SUP_BIN    := $(BUILD)/supervisor-test
SUP_REF    := $(SUP_BIN).ref

UL_GEN_C   := $(BUILD)/ulation-test.gen.c
UL_BIN     := $(BUILD)/ulation-test
UL_REF     := $(UL_BIN).ref

MKT_GEN_C  := $(BUILD)/marketplace-test.gen.c
MKT_BIN    := $(BUILD)/marketplace-test
MKT_REF    := $(MKT_BIN).ref

BT_GEN_C   := $(BUILD)/bt-midi-test.gen.c
BT_BIN     := $(BUILD)/bt-midi-test
BT_REF     := $(BT_BIN).ref

ORCH_GEN_C := $(BUILD)/orchestrator-core.gen.c
ORCH_BIN   := $(BUILD)/demod-orchestrator-exsc

.PHONY: all orchestrator supervisor emit-c emit-c-supervisor \
        build-from-c build-from-c-supervisor \
        ref ref-supervisor check check-supervisor check-differential clean

all: $(BIN) $(CTL_BIN) $(SUP_BIN) $(UL_BIN) $(MKT_BIN) $(BT_BIN) $(ORCH_BIN)

orchestrator: $(ORCH_BIN)

supervisor: $(SUP_BIN)

emit-c: $(GEN_C) $(CTL_GEN_C) $(SUP_GEN_C) $(UL_GEN_C) $(MKT_GEN_C) $(BT_GEN_C) $(ORCH_GEN_C)

emit-c-supervisor: $(SUP_GEN_C)

$(BUILD):
	mkdir -p $@

$(GEN_C): $(JSON_SRCS) | $(BUILD)
	$(EXSC) aedifica --hospes $(HOSPES) --emitte c $(JSON_SRCS) -o $@

$(BIN): $(GEN_C) $(JSON_HOST) | $(BUILD)
	$(CC) $(CFLAGS) $(GEN_C) $(JSON_HOST) -o $@

$(BUILD)/json-test.asm: $(JSON_SRCS) | $(BUILD)
	$(EXSC) aedifica --hospes x86_64-linux $(JSON_SRCS) -o $@

$(REF): $(BUILD)/json-test.asm | $(BUILD)
	INCLUDE=$(FASMG_INCLUDE) $(FASMG) $< $@
	chmod +x $@

$(CTL_GEN_C): $(CTL_SRCS) | $(BUILD)
	$(EXSC) aedifica --hospes $(HOSPES) --emitte c $(CTL_SRCS) -o $@

$(CTL_BIN): $(CTL_GEN_C) $(JSON_HOST) | $(BUILD)
	$(CC) $(CFLAGS) $(CTL_GEN_C) $(JSON_HOST) -o $@

$(BUILD)/control-test.asm: $(CTL_SRCS) | $(BUILD)
	$(EXSC) aedifica --hospes x86_64-linux $(CTL_SRCS) -o $@

$(CTL_REF): $(BUILD)/control-test.asm | $(BUILD)
	INCLUDE=$(FASMG_INCLUDE) $(FASMG) $< $@
	chmod +x $@

$(SUP_GEN_C): $(SUP_SRCS) | $(BUILD)
	$(EXSC) aedifica --hospes $(HOSPES) --emitte c $(SUP_SRCS) -o $@

$(SUP_BIN): $(SUP_GEN_C) $(JSON_HOST) | $(BUILD)
	$(CC) $(CFLAGS) $(SUP_GEN_C) $(JSON_HOST) -o $@

$(BUILD)/supervisor-test.asm: $(SUP_SRCS) | $(BUILD)
	$(EXSC) aedifica --hospes x86_64-linux $(SUP_SRCS) -o $@

$(SUP_REF): $(BUILD)/supervisor-test.asm | $(BUILD)
	INCLUDE=$(FASMG_INCLUDE) $(FASMG) $< $@
	chmod +x $@

$(UL_GEN_C): $(UL_SRCS) | $(BUILD)
	$(EXSC) aedifica --hospes $(HOSPES) --emitte c $(UL_SRCS) -o $@

$(UL_BIN): $(UL_GEN_C) $(JSON_HOST) | $(BUILD)
	$(CC) $(CFLAGS) $(UL_GEN_C) $(JSON_HOST) -o $@

$(BUILD)/ulation-test.asm: $(UL_SRCS) | $(BUILD)
	$(EXSC) aedifica --hospes x86_64-linux $(UL_SRCS) -o $@

$(UL_REF): $(BUILD)/ulation-test.asm | $(BUILD)
	INCLUDE=$(FASMG_INCLUDE) $(FASMG) $< $@
	chmod +x $@

$(MKT_GEN_C): $(MKT_SRCS) | $(BUILD)
	$(EXSC) aedifica --hospes $(HOSPES) --emitte c $(MKT_SRCS) -o $@

$(MKT_BIN): $(MKT_GEN_C) $(JSON_HOST) | $(BUILD)
	$(CC) $(CFLAGS) $(MKT_GEN_C) $(JSON_HOST) -o $@

$(BUILD)/marketplace-test.asm: $(MKT_SRCS) | $(BUILD)
	$(EXSC) aedifica --hospes x86_64-linux $(MKT_SRCS) -o $@

$(MKT_REF): $(BUILD)/marketplace-test.asm | $(BUILD)
	INCLUDE=$(FASMG_INCLUDE) $(FASMG) $< $@
	chmod +x $@

$(BT_GEN_C): $(BT_SRCS) | $(BUILD)
	$(EXSC) aedifica --hospes $(HOSPES) --emitte c $(BT_SRCS) -o $@

$(BT_BIN): $(BT_GEN_C) $(JSON_HOST) | $(BUILD)
	$(CC) $(CFLAGS) $(BT_GEN_C) $(JSON_HOST) -o $@

$(BUILD)/bt-midi-test.asm: $(BT_SRCS) | $(BUILD)
	$(EXSC) aedifica --hospes x86_64-linux $(BT_SRCS) -o $@

$(BT_REF): $(BUILD)/bt-midi-test.asm | $(BUILD)
	INCLUDE=$(FASMG_INCLUDE) $(FASMG) $< $@
	chmod +x $@

$(ORCH_GEN_C): $(ORCH_SRCS) | $(BUILD)
	$(EXSC) aedifica --hospes $(HOSPES) --emitte c $(ORCH_SRCS) -o $@

$(ORCH_BIN): $(ORCH_GEN_C) $(ORCH_HOST) | $(BUILD)
	$(CC) $(CFLAGS) $(BT_MIDI_CFLAGS) $(ORCH_GEN_C) $(ORCH_HOST) -o $@ $(HOST_LIBS) $(BT_MIDI_LIBS)

build-from-c: | $(BUILD)
	$(CC) $(CFLAGS) $(GEN_C) $(JSON_HOST) -o $(BIN)
	$(CC) $(CFLAGS) $(CTL_GEN_C) $(JSON_HOST) -o $(CTL_BIN)
	$(CC) $(CFLAGS) $(SUP_GEN_C) $(JSON_HOST) -o $(SUP_BIN)
	$(CC) $(CFLAGS) $(UL_GEN_C) $(JSON_HOST) -o $(UL_BIN)
	$(CC) $(CFLAGS) $(MKT_GEN_C) $(JSON_HOST) -o $(MKT_BIN)
	$(CC) $(CFLAGS) $(BT_GEN_C) $(JSON_HOST) -o $(BT_BIN)
	$(CC) $(CFLAGS) $(BT_MIDI_CFLAGS) $(ORCH_GEN_C) $(ORCH_HOST) -o $(ORCH_BIN) $(HOST_LIBS) $(BT_MIDI_LIBS)

build-from-c-supervisor: | $(BUILD)
	$(CC) $(CFLAGS) $(SUP_GEN_C) $(JSON_HOST) -o $(SUP_BIN)

ref: $(REF) $(CTL_REF) $(SUP_REF) $(UL_REF) $(MKT_REF) $(BT_REF)

ref-supervisor: $(SUP_REF)

check: $(BIN) $(CTL_BIN) $(SUP_BIN) $(UL_BIN) $(MKT_BIN) $(BT_BIN)
	python3 tests/run-json-tests.py --bin "$(BIN)" $(if $(wildcard $(REF)),--ref "$(REF)",)
	python3 tests/run-control-tests.py --bin "$(CTL_BIN)" $(if $(wildcard $(CTL_REF)),--ref "$(CTL_REF)",)
	python3 tests/run-supervisor-tests.py --bin "$(SUP_BIN)" $(if $(wildcard $(SUP_REF)),--ref "$(SUP_REF)",)
	python3 tests/run-ulation-tests.py --bin "$(UL_BIN)" $(if $(wildcard $(UL_REF)),--ref "$(UL_REF)",)
	python3 tests/run-marketplace-tests.py --bin "$(MKT_BIN)" $(if $(wildcard $(MKT_REF)),--ref "$(MKT_REF)",)
	python3 tests/run-bt-midi-tests.py --bin "$(BT_BIN)" $(if $(wildcard $(BT_REF)),--ref "$(BT_REF)",)

check-supervisor: $(SUP_BIN)
	python3 tests/run-supervisor-tests.py --bin "$(SUP_BIN)" $(if $(wildcard $(SUP_REF)),--ref "$(SUP_REF)",)

check-differential: $(ORCH_BIN)
	$(MAKE) -C tests all
	python3 tests/capture.py --orchestrator "$(CURDIR)/$(ORCH_BIN)" --differential

clean:
	rm -rf $(BUILD)
