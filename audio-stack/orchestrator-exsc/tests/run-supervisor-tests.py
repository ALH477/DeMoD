#!/usr/bin/env python3
# audio-stack/orchestrator-exsc/tests/run-supervisor-tests.py
# Deterministic host-less test suite for the Exsecutor supervisor & argv builder.
#
# Copyright (C) 2025-2026 DeMoD LLC
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
#
# Replays scripted event timelines derived from goldens 01, 05, 06, 07, 08, 09,
# and 15, plus unit tests for backoff, reset, terminal codes 200-204, max
# restarts, argv construction, and the three deliberate divergences from Haskell.
# Verifies byte-for-byte parity when --ref (freestanding fasmg) is provided.

import argparse
import shlex
import subprocess
import sys


class Suite:
    def __init__(self):
        # Each item: (label, kind, cmd_line, expected_line)
        self.cases = []

    def add(self, label, kind, cmd_line, expected_line):
        self.cases.append((label, kind, cmd_line, expected_line))


def build_cases():
    s = Suite()

    # ------------------------------------------------------------------
    # 1. Golden 05 + 01: argv builder defaults, slots, synth instrument:
    # ------------------------------------------------------------------
    s.add("g05:init", "argv", "D", "OK")
    s.add("g05:bin", "argv", "B /work/fake_rt", "OK")
    s.add("g05:slot0", "argv", "L 0 0 /work/fx/a.so", "OK")
    s.add("g05:slot1", "argv", "L 1 0 /work/fx/b.so", "OK")
    s.add(
        "g05:argv-defaults-and-slots",
        "argv",
        "A",
        "OK argc=9 argv=[/work/fake_rt, --core, 4, --faust-slot, 0, /work/fx/a.so, --faust-slot, 1, /work/fx/b.so]",
    )
    # Synth slot prepends instrument:
    s.add("g01:synth-slot1", "argv", "L 1 1 /work/fx/b.so", "OK")
    s.add(
        "g01:argv-synth-prefix",
        "argv",
        "A",
        "OK argc=9 argv=[/work/fake_rt, --core, 4, --faust-slot, 0, /work/fx/a.so, --faust-slot, 1, instrument:/work/fx/b.so]",
    )
    # Already-prefixed instrument: is not doubled
    s.add("g01:synth-already-prefixed", "argv", "L 2 1 instrument:/work/fx/c.so", "OK")
    # Sparse high slot 15
    s.add("g01:slot15", "argv", "L 15 0 /work/fx/z.so", "OK")
    s.add("g01:unload0", "argv", "U 0", "OK")
    s.add(
        "g01:argv-sparse-and-idempotent",
        "argv",
        "A",
        "OK argc=12 argv=[/work/fake_rt, --core, 4, --faust-slot, 1, instrument:/work/fx/b.so, --faust-slot, 2, instrument:/work/fx/c.so, --faust-slot, 15, /work/fx/z.so]",
    )

    # ------------------------------------------------------------------
    # 2. Golden 06: supervision restart (exit 3, exit 0, backoff 200/400)
    # ------------------------------------------------------------------
    s.add("g06:init", "golden-06", "I 2 80 1 100 30000 5000 -1 500", "OK")
    s.add("g06:start", "golden-06", "S 1000000", "OK state=starting actions=[SPAWN(core=2,prio=80,mlock=1,gen=1)]")
    s.add("g06:launch1", "golden-06", "C 101 1010000", "OK state=running actions=[WAKEUP(1060000)]")
    s.add(
        "g06:health1",
        "golden-06",
        "H 1510000",
        "OK status=running pid=101 restarts=0 uptime_us=500000 fail_code=0 fail_msg=none backoff_ms=100 spec_gen=1 next_wakeup_us=1060000",
    )
    # Launch #1 exits after 1.5s with code 3 -> restart #1 in 200ms
    s.add("g06:exit1", "golden-06", "E 101 3 0 2510000", "OK state=restarting actions=[WAKEUP(2710000)]")
    # Tick before deadline does nothing
    s.add("g06:tick-early", "golden-06", "T 2709999", "OK state=restarting actions=[]")
    # Tick at deadline spawns launch #2
    s.add("g06:tick-due1", "golden-06", "T 2710000", "OK state=starting actions=[SPAWN(core=2,prio=80,mlock=1,gen=1)]")
    s.add("g06:launch2", "golden-06", "C 102 2720000", "OK state=running actions=[WAKEUP(2770000)]")
    s.add(
        "g06:health2",
        "golden-06",
        "H 2820000",
        "OK status=running pid=102 restarts=1 uptime_us=1600000 fail_code=0 fail_msg=none backoff_ms=200 spec_gen=1 next_wakeup_us=2770000",
    )
    # Launch #2 exits after 1.5s with code 0 -> restart #2 in 400ms
    s.add("g06:exit2", "golden-06", "E 102 0 0 4220000", "OK state=restarting actions=[WAKEUP(4620000)]")
    s.add("g06:tick-due2", "golden-06", "T 4620000", "OK state=starting actions=[SPAWN(core=2,prio=80,mlock=1,gen=1)]")
    s.add("g06:launch3", "golden-06", "C 103 4630000", "OK state=running actions=[WAKEUP(4680000)]")
    s.add(
        "g06:health3",
        "golden-06",
        "H 4730000",
        "OK status=running pid=103 restarts=2 uptime_us=3100000 fail_code=0 fail_msg=none backoff_ms=400 spec_gen=1 next_wakeup_us=4680000",
    )
    # Clean SIGTERM shutdown
    s.add("g06:shutdown", "golden-06", "X 5000000", "OK state=running actions=[KILL(pid=103,SIGTERM),WAKEUP(10000000)]")
    s.add("g06:reap", "golden-06", "E 103 0 15 5050000", "OK state=stopped actions=[WAKEUP(0)]")

    # ------------------------------------------------------------------
    # 3. Golden 07: heartbeat timeout & no_heartbeat child never timed out
    # ------------------------------------------------------------------
    s.add("g07:init", "golden-07", "I 2 80 1 100 30000 5000 -1 500", "OK")
    s.add("g07:start", "golden-07", "S 1000000", "OK state=starting actions=[SPAWN(core=2,prio=80,mlock=1,gen=1)]")
    s.add("g07:launch1", "golden-07", "C 201 1000000", "OK state=running actions=[WAKEUP(1050000)]")
    # Before any heartbeat (last_hb == 0): never times out even after 2s
    s.add("g07:tick-no-hb-yet", "golden-07", "T 3000000", "OK state=running actions=[WAKEUP(3050000)]")
    # Child starts heartbeating at 3.2s
    s.add("g07:hb1", "golden-07", "P 3200000", "OK")
    # At 3.65s (stale 450ms <= 500ms): healthy
    s.add("g07:tick-450ms", "golden-07", "T 3650000", "OK state=running actions=[WAKEUP(3700000)]")
    # At 3.70s (stale == 500ms, boundary is strictly >): still healthy
    s.add("g07:tick-500ms-exact", "golden-07", "T 3700000", "OK state=running actions=[WAKEUP(3750000)]")
    # At 3.75s (stale 550ms > 500ms): SIGTERM + 5s shutdown deadline
    s.add("g07:tick-550ms-stale", "golden-07", "T 3750000", "OK state=running actions=[KILL(pid=201,SIGTERM),WAKEUP(8750000)]")
    # Child exits on SIGTERM -> restart #1 in 200ms
    s.add("g07:exit1", "golden-07", "E 201 0 15 3800000", "OK state=restarting actions=[WAKEUP(4000000)]")
    s.add("g07:spawn2", "golden-07", "T 4000000", "OK state=starting actions=[SPAWN(core=2,prio=80,mlock=1,gen=1)]")
    # Launch #2 starts at 4.01s with no_heartbeat=1 (last_hb is still 3.2s < 4.01s!)
    s.add("g07:launch2", "golden-07", "C 202 4010000", "OK state=running actions=[WAKEUP(4060000)]")
    # Even 10s later, last_hb (3.2s) < start_us (4.01s), so NOT timed out!
    s.add("g07:tick-no-hb-launch2", "golden-07", "T 14010000", "OK state=running actions=[WAKEUP(14060000)]")
    s.add(
        "g07:health-launch2",
        "golden-07",
        "H 14010000",
        "OK status=running pid=202 restarts=1 uptime_us=12800000 fail_code=0 fail_msg=none backoff_ms=200 spec_gen=1 next_wakeup_us=14060000",
    )

    # ------------------------------------------------------------------
    # 4. Golden 08: SIGINT/SIGTERM shutdown -> SIGKILL after 5000ms -> reap
    # ------------------------------------------------------------------
    s.add("g08:init", "golden-08", "I 2 80 1 100 30000 5000 -1 500", "OK")
    s.add("g08:start", "golden-08", "S 1000000", "OK state=starting actions=[SPAWN(core=2,prio=80,mlock=1,gen=1)]")
    s.add("g08:launch1", "golden-08", "C 301 1000000", "OK state=running actions=[WAKEUP(1050000)]")
    s.add("g08:shutdown", "golden-08", "X 2000000", "OK state=running actions=[KILL(pid=301,SIGTERM),WAKEUP(7000000)]")
    # Child ignores SIGTERM; ticks before 7_000_000 do not escalate
    s.add("g08:tick-4999ms", "golden-08", "T 6999999", "OK state=running actions=[]")
    # At 7_000_000 -> SIGKILL
    s.add("g08:tick-5000ms-sigkill", "golden-08", "T 7000000", "OK state=running actions=[KILL(pid=301,SIGKILL),WAKEUP(0)]")
    # Reaped with SIGKILL (9) -> stopped
    s.add("g08:reap", "golden-08", "E 301 0 9 7010000", "OK state=stopped actions=[WAKEUP(0)]")
    s.add(
        "g08:health-stopped",
        "golden-08",
        "H 8000000",
        "OK status=stopped pid=0 restarts=0 uptime_us=6010000 fail_code=0 fail_msg=none backoff_ms=100 spec_gen=1 next_wakeup_us=0",
    )

    # ------------------------------------------------------------------
    # 5. Golden 09 + Divergence #2: launch failure 204, no running race
    # ------------------------------------------------------------------
    s.add("g09:init", "golden-09", "I 2 80 1 100 30000 5000 -1 500", "OK")
    s.add("g09:start", "golden-09", "S 1000000", "OK state=starting actions=[SPAWN(core=2,prio=80,mlock=1,gen=1)]")
    # Divergence #2: while Starting (before exec confirmed), status is "starting", NOT "running"
    s.add(
        "g09:health-starting",
        "golden-09",
        "H 1005000",
        "OK status=starting pid=0 restarts=0 uptime_us=0 fail_code=0 fail_msg=none backoff_ms=100 spec_gen=1 next_wakeup_us=0",
    )
    # Exec fails via CLOEXEC pipe -> launch_failed(204) -> Failed directly, no restart
    s.add("g09:fail204", "golden-09", "F 204 1010000", "OK state=failed actions=[WAKEUP(0)]")
    s.add(
        "g09:health-failed",
        "golden-09",
        "H 1020000",
        "OK status=failed pid=0 restarts=0 uptime_us=0 fail_code=204 fail_msg=child exec failed before startup completed backoff_ms=100 spec_gen=1 next_wakeup_us=0",
    )
    # Reconfigure (load_fx) is refused when Failed
    s.add("g09:reconfig-refused", "golden-09", "R 2 80 1 500 1030000", "OK accepted=0 state=failed actions=[]")

    # ------------------------------------------------------------------
    # 6. Golden 15: --rt-core 2 argv + affinity across launch, load_fx, crash
    # ------------------------------------------------------------------
    s.add("g15:init", "golden-15", "I 2 80 1 100 30000 5000 -1 500", "OK")
    s.add("g15:bin", "golden-15", "B /work/fake_rt", "OK")
    s.add("g15:argv1", "golden-15", "A", "OK argc=3 argv=[/work/fake_rt, --core, 2]")
    s.add("g15:start", "golden-15", "S 1000000", "OK state=starting actions=[SPAWN(core=2,prio=80,mlock=1,gen=1)]")
    s.add("g15:launch1", "golden-15", "C 401 1010000", "OK state=running actions=[WAKEUP(1060000)]")
    # load_fx slot 0 + reconfigure
    s.add("g15:slot0", "golden-15", "L 0 0 /work/fx/a.so", "OK")
    s.add("g15:reconfig", "golden-15", "R 2 80 1 500 2000000", "OK accepted=1 state=running actions=[KILL(pid=401,SIGTERM),WAKEUP(7000000)]")
    s.add("g15:exit-reconfig", "golden-15", "E 401 0 0 2050000", "OK state=restarting actions=[WAKEUP(2250000)]")
    s.add("g15:spawn2", "golden-15", "T 2250000", "OK state=starting actions=[SPAWN(core=2,prio=80,mlock=1,gen=2)]")
    s.add("g15:argv2", "golden-15", "A", "OK argc=6 argv=[/work/fake_rt, --core, 2, --faust-slot, 0, /work/fx/a.so]")
    s.add("g15:launch2", "golden-15", "C 402 2260000", "OK state=running actions=[WAKEUP(2310000)]")
    # Crash with code 3 -> restart #2 in 400ms
    s.add("g15:crash", "golden-15", "E 402 3 0 3260000", "OK state=restarting actions=[WAKEUP(3660000)]")
    s.add("g15:spawn3", "golden-15", "T 3660000", "OK state=starting actions=[SPAWN(core=2,prio=80,mlock=1,gen=2)]")
    s.add("g15:launch3", "golden-15", "C 403 3670000", "OK state=running actions=[WAKEUP(3720000)]")
    s.add(
        "g15:health3",
        "golden-15",
        "H 3770000",
        "OK status=running pid=403 restarts=2 uptime_us=2140000 fail_code=0 fail_msg=none backoff_ms=400 spec_gen=2 next_wakeup_us=3720000",
    )

    # ------------------------------------------------------------------
    # 7. Unit tests: backoff doubling, cap at 30000ms, >10s reset
    # ------------------------------------------------------------------
    s.add("bk:init", "unit-backoff", "I 4 80 1 100 30000 5000 -1 0", "OK")
    s.add("bk:start", "unit-backoff", "S 0", "OK state=starting actions=[SPAWN(core=4,prio=80,mlock=1,gen=1)]")
    now = 0
    pid = 500
    expected_delays = [200, 400, 800, 1600, 3200, 6400, 12800, 25600, 30000, 30000]
    for idx, d_ms in enumerate(expected_delays, start=1):
        s.add(f"bk:launch-{idx}", "unit-backoff", f"C {pid} {now}", f"OK state=running actions=[WAKEUP({now + 50000})]")
        now += 100000  # 100ms run (<= 10s)
        wake = now + d_ms * 1000
        s.add(f"bk:exit-{idx}", "unit-backoff", f"E {pid} 1 0 {now}", f"OK state=restarting actions=[WAKEUP({wake})]")
        now = wake
        s.add(f"bk:spawn-{idx}", "unit-backoff", f"T {now}", "OK state=starting actions=[SPAWN(core=4,prio=80,mlock=1,gen=1)]")
        pid += 1

    # Boundary: run of exactly 10_000_000 us does NOT reset (still capped at 30000)
    s.add("bk:launch-10s-exact", "unit-backoff", f"C {pid} {now}", f"OK state=running actions=[WAKEUP({now + 50000})]")
    now += 10_000_000
    s.add("bk:exit-10s-exact", "unit-backoff", f"E {pid} 1 0 {now}", f"OK state=restarting actions=[WAKEUP({now + 30_000_000})]")
    now += 30_000_000
    s.add("bk:spawn-after-10s-exact", "unit-backoff", f"T {now}", "OK state=starting actions=[SPAWN(core=4,prio=80,mlock=1,gen=1)]")
    pid += 1

    # Run of 10_000_001 us (> 10s) resets backoff to base 100ms!
    s.add("bk:launch-over-10s", "unit-backoff", f"C {pid} {now}", f"OK state=running actions=[WAKEUP({now + 50000})]")
    now += 10_000_001
    s.add("bk:exit-over-10s", "unit-backoff", f"E {pid} 1 0 {now}", f"OK state=restarting actions=[WAKEUP({now + 100_000})]")
    now += 100_000
    s.add("bk:spawn-after-reset", "unit-backoff", f"T {now}", "OK state=starting actions=[SPAWN(core=4,prio=80,mlock=1,gen=1)]")
    pid += 1

    # Next short crash doubles from 100 -> 200ms
    s.add("bk:launch-post-reset", "unit-backoff", f"C {pid} {now}", f"OK state=running actions=[WAKEUP({now + 50000})]")
    now += 50000
    s.add("bk:exit-post-reset", "unit-backoff", f"E {pid} 1 0 {now}", f"OK state=restarting actions=[WAKEUP({now + 200_000})]")

    # ------------------------------------------------------------------
    # 8. Unit tests: Divergence #1 (reconfigure resets backoff + restarts)
    # ------------------------------------------------------------------
    s.add("div1:init", "unit-divergence", "I 4 80 1 100 30000 5000 -1 500", "OK")
    s.add("div1:start", "unit-divergence", "S 1000", "OK state=starting actions=[SPAWN(core=4,prio=80,mlock=1,gen=1)]")
    # Drive backoff to 800ms via 3 quick crashes (200, 400, 800)
    s.add("div1:c1", "unit-divergence", "C 601 1000", "OK state=running actions=[WAKEUP(51000)]")
    s.add("div1:e1", "unit-divergence", "E 601 1 0 2000", "OK state=restarting actions=[WAKEUP(202000)]")
    s.add("div1:t1", "unit-divergence", "T 202000", "OK state=starting actions=[SPAWN(core=4,prio=80,mlock=1,gen=1)]")
    s.add("div1:c2", "unit-divergence", "C 602 202000", "OK state=running actions=[WAKEUP(252000)]")
    s.add("div1:e2", "unit-divergence", "E 602 1 0 203000", "OK state=restarting actions=[WAKEUP(603000)]")
    s.add("div1:t2", "unit-divergence", "T 603000", "OK state=starting actions=[SPAWN(core=4,prio=80,mlock=1,gen=1)]")
    s.add("div1:c3", "unit-divergence", "C 603 603000", "OK state=running actions=[WAKEUP(653000)]")
    s.add("div1:e3", "unit-divergence", "E 603 1 0 604000", "OK state=restarting actions=[WAKEUP(1404000)]")
    s.add("div1:t3", "unit-divergence", "T 1404000", "OK state=starting actions=[SPAWN(core=4,prio=80,mlock=1,gen=1)]")
    s.add("div1:c4", "unit-divergence", "C 604 1404000", "OK state=running actions=[WAKEUP(1454000)]")
    # Reconfigure #1 resets restarts=0 AND backoff_ms=100 -> next delay is 200ms (not 1600ms!)
    s.add("div1:reconfig1", "unit-divergence", "R 2 80 1 500 1500000", "OK accepted=1 state=running actions=[KILL(pid=604,SIGTERM),WAKEUP(6500000)]")
    s.add("div1:exit-rc1", "unit-divergence", "E 604 0 15 1510000", "OK state=restarting actions=[WAKEUP(1710000)]")
    s.add("div1:spawn-rc1", "unit-divergence", "T 1710000", "OK state=starting actions=[SPAWN(core=2,prio=80,mlock=1,gen=2)]")
    s.add("div1:c5", "unit-divergence", "C 605 1710000", "OK state=running actions=[WAKEUP(1760000)]")
    # Reconfigure #2 immediately after: ALSO 200ms (fixing Haskell's 200/400/800/1600 bug!)
    s.add("div1:reconfig2", "unit-divergence", "R 3 80 1 500 1800000", "OK accepted=1 state=running actions=[KILL(pid=605,SIGTERM),WAKEUP(6800000)]")
    s.add("div1:exit-rc2", "unit-divergence", "E 605 0 15 1810000", "OK state=restarting actions=[WAKEUP(2010000)]")
    s.add("div1:spawn-rc2", "unit-divergence", "T 2010000", "OK state=starting actions=[SPAWN(core=3,prio=80,mlock=1,gen=3)]")

    # ------------------------------------------------------------------
    # 9. Unit tests: All terminal launch codes 200-204 & non-terminal codes
    # ------------------------------------------------------------------
    terminal_cases = [
        (200, "CPU affinity setup failed before exec"),
        (201, "SCHED_FIFO setup failed before exec"),
        (202, "RLIMIT_MEMLOCK setup failed before exec"),
        (203, "mlockall failed before exec"),
        (204, "child exec failed before startup completed"),
    ]
    for code, msg in terminal_cases:
        # Via sup_on_launch_failed from Starting
        s.add(f"term-lf-{code}:init", "unit-terminal", "D", "OK")
        s.add(f"term-lf-{code}:start", "unit-terminal", "S 100", "OK state=starting actions=[SPAWN(core=4,prio=80,mlock=1,gen=1)]")
        s.add(f"term-lf-{code}:fail", "unit-terminal", f"F {code} 200", "OK state=failed actions=[WAKEUP(0)]")
        s.add(
            f"term-lf-{code}:health",
            "unit-terminal",
            "H 300",
            f"OK status=failed pid=0 restarts=0 uptime_us=0 fail_code={code} fail_msg={msg} backoff_ms=100 spec_gen=1 next_wakeup_us=0",
        )
        # Via sup_on_child_exited from Starting (host reports exit without CLOEXEC pipe)
        s.add(f"term-ex-{code}:init", "unit-terminal", "D", "OK")
        s.add(f"term-ex-{code}:start", "unit-terminal", "S 100", "OK state=starting actions=[SPAWN(core=4,prio=80,mlock=1,gen=1)]")
        s.add(f"term-ex-{code}:ex", "unit-terminal", f"E 700 {code} 0 200", "OK state=failed actions=[WAKEUP(0)]")
        s.add(
            f"term-ex-{code}:health",
            "unit-terminal",
            "H 300",
            f"OK status=failed pid=0 restarts=0 uptime_us=0 fail_code={code} fail_msg={msg} backoff_ms=100 spec_gen=1 next_wakeup_us=0",
        )

    # Non-terminal codes 199, 205, and signal exit (term_sig=11) DO restart
    s.add("nonterm:init", "unit-terminal", "D", "OK")
    s.add("nonterm:start", "unit-terminal", "S 100", "OK state=starting actions=[SPAWN(core=4,prio=80,mlock=1,gen=1)]")
    s.add("nonterm:c1", "unit-terminal", "C 710 200", "OK state=running actions=[WAKEUP(50200)]")
    s.add("nonterm:ex199", "unit-terminal", "E 710 199 0 300", "OK state=restarting actions=[WAKEUP(200300)]")
    s.add("nonterm:t1", "unit-terminal", "T 200300", "OK state=starting actions=[SPAWN(core=4,prio=80,mlock=1,gen=1)]")
    s.add("nonterm:c2", "unit-terminal", "C 711 200400", "OK state=running actions=[WAKEUP(250400)]")
    s.add("nonterm:ex205", "unit-terminal", "E 711 205 0 200500", "OK state=restarting actions=[WAKEUP(600500)]")
    s.add("nonterm:t2", "unit-terminal", "T 600500", "OK state=starting actions=[SPAWN(core=4,prio=80,mlock=1,gen=1)]")
    s.add("nonterm:c3", "unit-terminal", "C 712 600600", "OK state=running actions=[WAKEUP(650600)]")
    s.add("nonterm:sig11", "unit-terminal", "E 712 0 11 600700", "OK state=restarting actions=[WAKEUP(1400700)]")

    # ------------------------------------------------------------------
    # 10. Unit tests: max_restarts limit, edge cases (stale pid, starting
    #     reconfig/shutdown, heartbeat SIGKILL escalation, shutdown in Restarting)
    # ------------------------------------------------------------------
    s.add("maxr:init", "unit-edge", "I 4 80 1 100 30000 5000 2 0", "OK")
    s.add("maxr:start", "unit-edge", "S 0", "OK state=starting actions=[SPAWN(core=4,prio=80,mlock=1,gen=1)]")
    s.add("maxr:c1", "unit-edge", "C 801 0", "OK state=running actions=[WAKEUP(50000)]")
    # Stale PID exit is ignored
    s.add("maxr:stale-pid", "unit-edge", "E 999 1 0 1000", "OK state=running actions=[]")
    # Restart 1
    s.add("maxr:e1", "unit-edge", "E 801 1 0 1000", "OK state=restarting actions=[WAKEUP(201000)]")
    s.add("maxr:t1", "unit-edge", "T 201000", "OK state=starting actions=[SPAWN(core=4,prio=80,mlock=1,gen=1)]")
    s.add("maxr:c2", "unit-edge", "C 802 201000", "OK state=running actions=[WAKEUP(251000)]")
    # Restart 2
    s.add("maxr:e2", "unit-edge", "E 802 1 0 202000", "OK state=restarting actions=[WAKEUP(602000)]")
    s.add("maxr:t2", "unit-edge", "T 602000", "OK state=starting actions=[SPAWN(core=4,prio=80,mlock=1,gen=1)]")
    s.add("maxr:c3", "unit-edge", "C 803 602000", "OK state=running actions=[WAKEUP(652000)]")
    # 3rd crash exceeds max_restarts=2 -> Failed("max restarts")
    s.add("maxr:e3", "unit-edge", "E 803 1 0 603000", "OK state=failed actions=[WAKEUP(0)]")
    s.add(
        "maxr:health",
        "unit-edge",
        "H 604000",
        "OK status=failed pid=0 restarts=2 uptime_us=3000 fail_code=1 fail_msg=max restarts backoff_ms=400 spec_gen=1 next_wakeup_us=0",
    )

    # Shutdown while Restarting -> immediately Stopped
    s.add("edge-shut-rest:init", "unit-edge", "D", "OK")
    s.add("edge-shut-rest:start", "unit-edge", "S 0", "OK state=starting actions=[SPAWN(core=4,prio=80,mlock=1,gen=1)]")
    s.add("edge-shut-rest:c1", "unit-edge", "C 810 0", "OK state=running actions=[WAKEUP(50000)]")
    s.add("edge-shut-rest:e1", "unit-edge", "E 810 1 0 1000", "OK state=restarting actions=[WAKEUP(201000)]")
    s.add("edge-shut-rest:shut", "unit-edge", "X 50000", "OK state=stopped actions=[WAKEUP(0)]")

    # Reconfigure while Starting -> kills stale launch immediately on LAUNCHED
    s.add("edge-rc-start:init", "unit-edge", "D", "OK")
    s.add("edge-rc-start:start", "unit-edge", "S 0", "OK state=starting actions=[SPAWN(core=4,prio=80,mlock=1,gen=1)]")
    s.add("edge-rc-start:rc", "unit-edge", "R 2 80 1 500 500", "OK accepted=1 state=starting actions=[]")
    s.add("edge-rc-start:c1", "unit-edge", "C 820 1000", "OK state=running actions=[KILL(pid=820,SIGTERM),WAKEUP(5001000)]")
    s.add("edge-rc-start:e1", "unit-edge", "E 820 0 15 2000", "OK state=restarting actions=[WAKEUP(202000)]")
    s.add("edge-rc-start:t1", "unit-edge", "T 202000", "OK state=starting actions=[SPAWN(core=2,prio=80,mlock=1,gen=2)]")

    # Shutdown while Starting -> kills immediately on LAUNCHED -> Stopped
    s.add("edge-sh-start:init", "unit-edge", "D", "OK")
    s.add("edge-sh-start:start", "unit-edge", "S 0", "OK state=starting actions=[SPAWN(core=4,prio=80,mlock=1,gen=1)]")
    s.add("edge-sh-start:shut", "unit-edge", "X 500", "OK state=starting actions=[]")
    s.add("edge-sh-start:c1", "unit-edge", "C 830 1000", "OK state=running actions=[KILL(pid=830,SIGTERM),WAKEUP(5001000)]")
    s.add("edge-sh-start:e1", "unit-edge", "E 830 0 15 2000", "OK state=stopped actions=[WAKEUP(0)]")

    # Heartbeat timeout -> child ignores SIGTERM -> SIGKILL after 5s -> restarts
    s.add("edge-hb-kill:init", "unit-edge", "I 2 80 1 100 30000 5000 -1 500", "OK")
    s.add("edge-hb-kill:start", "unit-edge", "S 0", "OK state=starting actions=[SPAWN(core=2,prio=80,mlock=1,gen=1)]")
    s.add("edge-hb-kill:c1", "unit-edge", "C 840 1000", "OK state=running actions=[WAKEUP(51000)]")
    s.add("edge-hb-kill:hb", "unit-edge", "P 100000", "OK")
    s.add("edge-hb-kill:stale", "unit-edge", "T 700000", "OK state=running actions=[KILL(pid=840,SIGTERM),WAKEUP(5700000)]")
    s.add("edge-hb-kill:sigkill", "unit-edge", "T 5700000", "OK state=running actions=[KILL(pid=840,SIGKILL),WAKEUP(0)]")
    s.add("edge-hb-kill:reap", "unit-edge", "E 840 0 9 5710000", "OK state=restarting actions=[WAKEUP(5910000)]")

    return s.cases


def run_batch(cmd, lines):
    payload = ("\n".join(lines) + "\n").encode("utf-8")
    proc = subprocess.run(cmd, input=payload, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"command {cmd} exited {proc.returncode}\nstderr:\n{proc.stderr.decode('utf-8', 'replace')}"
        )
    out_lines = proc.stdout.decode("utf-8", "replace").splitlines()
    if len(out_lines) != len(lines):
        raise RuntimeError(f"command {cmd}: expected {len(lines)} lines, got {len(out_lines)}")
    return proc.stdout, out_lines


def main():
    ap = argparse.ArgumentParser(description="Run deterministic Exsecutor supervisor & argv tests.")
    ap.add_argument("--bin", required=True, help="Primary binary command (e.g. build/supervisor-test or 'qemu-riscv64 build/supervisor-test.riscv64')")
    ap.add_argument("--ref", help="Optional reference binary (e.g. build/supervisor-test.ref) for byte-for-byte parity")
    args = ap.parse_args()

    cases = build_cases()
    cmd_lines = [c[2] for c in cases]

    primary_cmd = shlex.split(args.bin)
    raw_out, got_lines = run_batch(primary_cmd, cmd_lines)

    passed = 0
    failed = 0
    counts = {}

    for (label, kind, _cmd_line, expected), got in zip(cases, got_lines):
        counts[kind] = counts.get(kind, 0) + 1
        if got == expected:
            passed += 1
        else:
            failed += 1
            print(f"FAIL [{label}]:\n  expected: {expected!r}\n  got:      {got!r}", file=sys.stderr)

    parity_msg = ""
    if args.ref:
        ref_cmd = shlex.split(args.ref)
        ref_out, _ = run_batch(ref_cmd, cmd_lines)
        if ref_out == raw_out:
            passed += 1
            parity_msg = f" + C11-vs-ref parity OK ({len(raw_out)} bytes identical)"
        else:
            failed += 1
            print("FAIL [C11-vs-ref parity]: stdout differs!", file=sys.stderr)

    summary = ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))
    print(f"supervisor-tests [{args.bin}]: {passed} passed, {failed} failed ({summary}){parity_msg}")
    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()
