# Makefile -- build the golden capture harness helpers.
#
# Copyright (C) 2025-2026 DeMoD LLC
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
#
#   make                      build fake_rt, shm_dump and the test-only shim
#   make update ORCHESTRATOR=path/to/demod-orchestrator   regenerate golden/
#   make check  ORCHESTRATOR=path/to/demod-orchestrator   verify golden/
#   make determinism ORCHESTRATOR=... [RUNS=3]            capture RUNS times
#   make lint                                               check sessions and goldens are well-formed (no orchestrator needed)
#
# ORCHESTRATOR must be the Haskell demod-orchestrator (e.g. the result of
# "nix build .#demod-orchestrator" at the repository root).

CC ?= cc
CFLAGS ?= -std=c11 -D_GNU_SOURCE -O2 -Wall -Wextra
ORCHESTRATOR ?=
RUNS ?= 3
BUILD = build

.PHONY: all update check determinism lint clean need-orchestrator

all: $(BUILD)/fake_rt $(BUILD)/shm_dump $(BUILD)/rt_priv_shim.so

$(BUILD):
	mkdir -p $(BUILD)

$(BUILD)/fake_rt: fake_rt.c ../../orchestrator/cbits/demod_shm.h ../../ipc/include/demod_commands.h | $(BUILD)
	$(CC) $(CFLAGS) -o $@ fake_rt.c -lm

$(BUILD)/shm_dump: shm_dump.c ../../orchestrator/cbits/demod_shm.h ../../orchestrator/cbits/demod_marketplace_shm.h | $(BUILD)
	$(CC) $(CFLAGS) -o $@ shm_dump.c

$(BUILD)/rt_priv_shim.so: shim/rt_priv_shim.c | $(BUILD)
	$(CC) $(CFLAGS) -shared -fPIC -o $@ $< -ldl

need-orchestrator:
	@test -n "$(ORCHESTRATOR)" || { echo "set ORCHESTRATOR=/path/to/demod-orchestrator" >&2; exit 2; }

update: all need-orchestrator
	./capture.py --orchestrator "$(ORCHESTRATOR)" --update

check: all need-orchestrator
	./capture.py --orchestrator "$(ORCHESTRATOR)" --check

lint:
	./capture.py --lint

determinism: all need-orchestrator
	./capture.py --orchestrator "$(ORCHESTRATOR)" --runs $(RUNS)

clean:
	rm -rf $(BUILD) __pycache__
