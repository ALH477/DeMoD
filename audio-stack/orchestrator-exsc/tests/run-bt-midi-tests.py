#!/usr/bin/env python3
# audio-stack/orchestrator-exsc/tests/run-bt-midi-tests.py
# Deterministic host-less test suite for pure-Exsecutor BT-MIDI bridge.
#
# Copyright (C) 2025-2026 DeMoD LLC
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial

import argparse
import math
import shlex
import struct
import subprocess
import sys


def f32(x):
    return struct.unpack("<f", struct.pack("<f", float(x)))[0]


def py_ref_hz(midi):
    if midi < 0:
        return 440.0
    return 440.0 * (2.0 ** ((midi - 69.0) / 12.0))


def py_pitch_wheel(hz, midi):
    hz_f = f32(hz)
    if hz_f == 0.0:
        return 8192
    ref = py_ref_hz(midi)
    semi = math.log2(hz_f / ref) * 12.0
    scaled = int(round(8192.0 + semi * 4096.0))
    return max(0, min(16383, scaled))


def py_float_to_cc(v):
    vf = max(0.0, min(1.0, float(f32(v))))
    return int(round(vf * 127.0))


def run_bin(cmd, lines):
    inp = "\n".join(lines) + "\n"
    p = subprocess.run(cmd, input=inp.encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
    return p.stdout.decode().splitlines()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", required=True)
    ap.add_argument("--ref")
    ap.add_argument("--qemu")
    opts = ap.parse_args()

    cmds = []
    expected = []

    # 1. Pitch wheel vectors
    wheel_vectors = [
        (0.0, -1), (440.0, 69), (440.0, -1),
        (466.16376, 69), (415.3047, 69),  # +-1 semitone
        (493.8833, 69), (391.9954, 69),   # +-2 semitones (clamp 16383 / 0)
        (880.0, 69), (220.0, 69),         # way out of range (clamp)
        (82.4069, 40), (110.0, 45), (329.6276, 64),
    ]
    for hz, midi in wheel_vectors:
        cmds.append(f"W {hz:.6f} {midi}")
        expected.append(f"W {py_pitch_wheel(hz, midi)}")

    # 2. floatToCC vectors
    cc_vectors = [-0.5, 0.0, 0.25, 0.5, 0.75, 1.0, 1.5]
    for v in cc_vectors:
        cmds.append(f"C {v:.6f}")
        expected.append(f"C {py_float_to_cc(v)}")

    # 3. Full diff sequence
    cmds.append("I")
    expected.append("OK")

    # No-op step (same as initial: pitch=0, midi=-1, bpm=120, bypass=0)
    cmds.append("S 0.0 -1 120.0 0")
    expected.append("M 0")

    # Pitch change to 440Hz A4 (midi 69) -> wheel 8192 = lsb 0x00, msb 0x40 -> ef0040
    cmds.append("S 440.0 69 120.0 0")
    expected.append("M 1 ef0040")

    # Sub-threshold pitch jitter (0.05 Hz <= 0.1 Hz, same midi) -> no emit
    cmds.append("S 440.05 69 120.0 0")
    expected.append("M 0")

    # Tempo change to 128 BPM -> clamped to 127 -> c07f
    cmds.append("S 440.05 69 128.0 0")
    expected.append("M 1 c07f")

    # Tempo change to 95.6 BPM -> round 96 = 0x60 -> c060
    cmds.append("S 440.05 69 95.6 0")
    expected.append("M 1 c060")

    # FX param change on slot 0 (0.5 -> 64 = 0x40) and slot 3 (1.0 -> 127 = 0x7f)
    cmds.append("P 0 0.5")
    expected.append("OK")
    cmds.append("P 3 1.0")
    expected.append("OK")
    cmds.append("S 440.05 69 95.6 0")
    expected.append("M 2 b00040 b3007f")

    # Bypass mask change: bit 0 and bit 15 set (1 + 32768 = 32769) -> 16 CCs #127
    cmds.append("S 440.05 69 95.6 32769")
    bypass_msgs = []
    for slot in range(16):
        val = 127 if slot in (0, 15) else 0
        bypass_msgs.append(f"{0xb0 | slot:02x}7f{val:02x}")
    expected.append("M 16 " + " ".join(bypass_msgs))

    out_c = run_bin([opts.bin], cmds)
    failed = 0
    for i, (exp, got) in enumerate(zip(expected, out_c)):
        if exp != got:
            print(f"FAIL vector {i} ({cmds[i]}): expected={exp!r} got={got!r}")
            failed += 1
    if len(out_c) != len(expected):
        print(f"FAIL length: expected {len(expected)} got {len(out_c)}")
        failed += 1

    if opts.ref:
        out_ref = run_bin([opts.ref], cmds)
        if out_ref != out_c:
            print("FAIL: fasmg ref output differs from C")
            failed += 1
    if opts.qemu:
        out_q = run_bin(shlex.split(opts.qemu), cmds)
        if out_q != out_c:
            print("FAIL: qemu riscv64 output differs from C")
            failed += 1

    total = len(expected)
    print(f"bt-midi-tests: {total - failed}/{total} passed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
