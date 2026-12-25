#!/usr/bin/env python3
# audio-stack/orchestrator-exsc/tests/run-ulation-tests.py
# Deterministic host-less test suite for pure-Exsecutor Ulation & NoteTracker.
#
# Copyright (C) 2025-2026 DeMoD LLC
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
#
# Tests:
#   1. Pitch/MIDI math (freqToMidi, midiToFreq, freqToCents, isInTune, midiToNoteName)
#      against exact IEEE-754 double reference matching DeMoD.Ulation.YIN & DeMoD.Note.Pitch.
#   2. Event-ring NaN framing (PONG=90, XRUN=1, FX_LOADED=101, FX_ERROR=102, unknown=77)
#      including interleaved audio and frames split across read batches.
#   3. YIN pitch detection across guitar range (E2=82.41Hz, A2=110Hz, A3=220Hz,
#      A4=440Hz matching fake_rt, A5=880Hz, E6=1318.51Hz), silence, out-of-range
#      tones (50Hz, 2000Hz), and detuned tones.
#   4. Hysteretic NoteTracker state machine (disabled, off/on thresholds, stable_windows=2,
#      out-of-tune >5 cents rejected, note-to-note NoteOff+NoteOn, cmd ring full drop
#      preserving state, and end-to-end audio -> YIN -> NoteTracker).
#   5. Byte-for-byte parity against --ref (freestanding fasmg) and/or --qemu (riscv64).

import argparse
import math
import shlex
import struct
import subprocess
import sys


def f32(x):
    return struct.unpack("<f", struct.pack("<f", float(x)))[0]


def hs_round(x):
    # Python's round() on float is IEEE round-half-to-even, same as Haskell's round.
    return int(round(x))


def py_midi_to_freq(note):
    return 440.0 * (2.0 ** ((note - 69.0) / 12.0))


def py_freq_to_midi(freq):
    if freq <= 0.0:
        return -1
    return hs_round(69.0 + 12.0 * math.log2(freq / 440.0))


def py_freq_to_cents(freq, midi):
    return 1200.0 * math.log2(freq / py_midi_to_freq(midi))


def py_note_name(midi):
    if midi < 0 or midi > 127:
        return "---"
    names = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
    return "%s%d" % (names[midi % 12], (midi // 12) - 1)


def py_yin_detect(window, sr=48000.0, thresh=0.15, min_f=75.0, max_f=1400.0):
    half_w = len(window) // 2
    tau_min = max(2, math.floor(sr / max_f))
    tau_max = min(half_w - 1, math.ceil(sr / min_f))
    df = [0.0] * (tau_max + 2)
    cmndf = [1.0] * (tau_max + 2)
    cum = 0.0
    for tau in range(1, tau_max + 2):
        s = 0.0
        for j in range(half_w):
            d = window[j] - window[j + tau]
            s += d * d
        df[tau] = s
        cum += s
        cmndf[tau] = 1.0 if cum < 1.0e-10 else (s * tau / cum)

    best = None
    for tau in range(tau_min, tau_max + 1):
        if cmndf[tau] < thresh:
            best = tau
            while best + 1 <= tau_max and cmndf[best + 1] < cmndf[best]:
                best += 1
            break
    if best is None:
        return (0.0, 0.0, -1)

    if 1 <= best < half_w - 1:
        a, b, c = cmndf[best - 1], cmndf[best], cmndf[best + 1]
        denom = 2.0 * (a - 2.0 * b + c)
        refined = float(best) if abs(denom) < 1.0e-10 else (best + (a - c) / denom)
    else:
        refined = float(best)

    freq = sr / refined
    conf = max(0.0, min(1.0, 1.0 - cmndf[best]))
    midi = py_freq_to_midi(freq)
    if min_f <= freq <= max_f:
        return (freq, conf, midi)
    return (0.0, 0.0, -1)


class Suite:
    def __init__(self):
        self.cases = []

    def add(self, label, kind, cmd_line, expected_line):
        self.cases.append((label, kind, cmd_line, expected_line))


def feed_sine_window(suite, label_prefix, hz, amp=0.5, n_samples=2048, sr=48000.0):
    """Feed n_samples of sin(2*pi*hz*n/sr) in 64-sample batches; return exact f64 window."""
    ring = [0.0] * 2048
    wp = 0
    for start in range(0, n_samples, 64):
        vals = []
        for i in range(64):
            n = start + i
            raw = int(round(amp * math.sin(2.0 * math.pi * hz * n / sr) * 1.0e7))
            vals.append(str(raw))
            ring[wp] = float(f32(raw * 1.0e-7))
            wp = (wp + 1) % 2048
        cmd = "S 64 " + " ".join(vals)
        suite.add("%s:batch%d" % (label_prefix, start // 64), "yin", cmd, "OK hop=1")
    window = [ring[(wp + i) % 2048] for i in range(2048)]
    return window


def build_cases():
    s = Suite()

    # ------------------------------------------------------------------
    # 1. Pitch / MIDI math helpers
    # ------------------------------------------------------------------
    test_freqs = [
        0.0,
        -10.0,
        82.406889,     # E2 (MIDI 40)
        110.0,         # A2 (MIDI 45)
        220.0,         # A3 (MIDI 57)
        261.625565,    # C4 (MIDI 60)
        277.182631,    # C#4 (MIDI 61)
        440.0,         # A4 (MIDI 69)
        441.27,        # A4 + ~4.99 cents (in tune)
        441.30,        # A4 + ~5.11 cents (out of tune)
        438.74,        # A4 - ~4.96 cents (in tune)
        438.70,        # A4 - ~5.12 cents (out of tune)
        880.0,         # A5 (MIDI 81)
        1318.510228,   # E6 (MIDI 88)
        8.175799,      # C-1 (MIDI 0)
        12543.853951,  # G9 (MIDI 127)
    ]
    for f in test_freqs:
        f_micro = int(round(f * 1.0e6))
        exact_f = f_micro * 1.0e-6
        midi = py_freq_to_midi(exact_f)
        if midi >= 0:
            m2f_micro = hs_round(py_midi_to_freq(midi) * 1.0e6)
            cents = py_freq_to_cents(exact_f, midi)
            cents_micro = hs_round(cents * 1.0e6)
            intune = 1 if abs(cents) <= 5.0 else 0
        else:
            m2f_micro = 0
            cents_micro = 0
            intune = 0
        exp = "OK midi=%d name=%s m2f=%d cents=%d intune=%d" % (
            midi, py_note_name(midi), m2f_micro, cents_micro, intune
        )
        s.add("math:%.3fHz" % f, "math", "M %d" % f_micro, exp)

    # ------------------------------------------------------------------
    # 2. Event-ring NaN framing (matching fake_rt.c + 10-ulation-pitch)
    # ------------------------------------------------------------------
    s.add("evt:reset", "evt", "R", "OK")
    # PONG: [NaN, 90]
    s.add("evt:pong-nan", "evt", "N", "OK hop=0")
    s.add("evt:pong-code", "evt", "V 90", "OK hop=0")
    # XRUN: [NaN, 1, 3]
    s.add("evt:xrun-nan", "evt", "N", "OK hop=0")
    s.add("evt:xrun-code", "evt", "V 1", "OK hop=0")
    s.add("evt:xrun-pay", "evt", "V 3", "OK hop=0")
    # FX_LOADED: [NaN, 101, 2]
    s.add("evt:loaded-nan", "evt", "N", "OK hop=0")
    s.add("evt:loaded-code", "evt", "V 101", "OK hop=0")
    s.add("evt:loaded-pay", "evt", "V 2", "OK hop=0")
    # FX_ERROR: [NaN, 102, 5]
    s.add("evt:err-nan", "evt", "N", "OK hop=0")
    s.add("evt:err-code", "evt", "V 102", "OK hop=0")
    s.add("evt:err-pay", "evt", "V 5", "OK hop=0")
    # Unknown: [NaN, 77]
    s.add("evt:unk-nan", "evt", "N", "OK hop=0")
    s.add("evt:unk-code", "evt", "V 77", "OK hop=0")
    s.add(
        "evt:counts-1",
        "evt",
        "C",
        "OK pong=1 xrun=1 fx_loaded=1 fx_error=1 unknown=1",
    )
    # Second XRUN + PONG interleaved with 64 zero audio samples -> hop=1
    s.add("evt:xrun2-nan", "evt", "N", "OK hop=0")
    s.add("evt:xrun2-code", "evt", "V 1", "OK hop=0")
    s.add("evt:xrun2-pay", "evt", "V 99", "OK hop=0")
    s.add("evt:audio64", "evt", "S 64 " + " ".join(["0"] * 64), "OK hop=1")
    s.add(
        "evt:counts-2",
        "evt",
        "C",
        "OK pong=1 xrun=2 fx_loaded=1 fx_error=1 unknown=1",
    )
    # Silence detection -> no pitch
    s.add(
        "evt:silence-detect",
        "yin",
        "D",
        "OK stepped=1 freq_milli=0 conf_10k=0 midi=-1 name=--- det=1",
    )

    # ------------------------------------------------------------------
    # 3. YIN pitch detection across guitar range + out-of-range
    # ------------------------------------------------------------------
    yin_tones = [
        ("E2-82.41Hz", 82.406889),
        ("A2-110Hz", 110.0),
        ("A3-220Hz", 220.0),
        ("A4-440Hz", 440.0),
        ("A5-880Hz", 880.0),
        ("E6-1318.5Hz", 1318.510228),
        ("low-50Hz-oor", 50.0),
        ("high-2000Hz-oor", 2000.0),
    ]
    for name, hz in yin_tones:
        s.add("yin:%s:reset" % name, "yin", "R", "OK")
        win = feed_sine_window(s, "yin:" + name, hz)
        # Drain the 31 extra accumulated hops? No, we only call D once after feeding
        # 2048 samples (since_hop = 2048 >= 64), which extracts the exact 2048-sample window!
        freq, conf, midi = py_yin_detect(win)
        exp = "OK stepped=1 freq_milli=%d conf_10k=%d midi=%d name=%s det=1" % (
            hs_round(freq * 1000.0),
            hs_round(conf * 10000.0),
            midi,
            py_note_name(midi),
        )
        s.add("yin:%s:detect" % name, "yin", "D", exp)

    # ------------------------------------------------------------------
    # 4. NoteTracker hysteretic state machine (DeMoD.Note.Tracker)
    # ------------------------------------------------------------------
    s.add("nt:reset", "tracker", "R", "OK")
    # Disabled tracker emits nothing
    s.add("nt:disabled", "tracker", "K 440000 9900 69 1000 64", "OK count=0 dropped=0 ev=[]")
    # Enable tracker
    s.add("nt:enable", "tracker", "E 1", "OK")
    # Window 1 of A4 (440 Hz, conf 0.99) -> pending (stableCount=1 < 2), no emit
    s.add("nt:a4-w1", "tracker", "K 440000 9900 69 2000 64", "OK count=0 dropped=0 ev=[]")
    # Window 2 of A4 -> NoteOn(slot=0, note=69, vel=100)
    s.add("nt:a4-w2", "tracker", "K 440000 9900 69 3000 64", "OK count=1 dropped=0 ev=[ON(0:69:100)]")
    # Window 3 of A4 -> already current, no emit
    s.add("nt:a4-w3", "tracker", "K 440000 9900 69 4000 64", "OK count=0 dropped=0 ev=[]")
    # Hysteresis dead-zone (conf=0.50, between 0.30 and 0.70) -> holds note, no emit
    s.add("nt:deadzone", "tracker", "K 440000 5000 69 5000 64", "OK count=0 dropped=0 ev=[]")
    # Out-of-tune B4 (495.5 Hz is > +5.6 cents sharp of 493.883 Hz) -> ignored!
    s.add("nt:out-of-tune-1", "tracker", "K 495500 9900 71 6000 64", "OK count=0 dropped=0 ev=[]")
    s.add("nt:out-of-tune-2", "tracker", "K 495500 9900 71 7000 64", "OK count=0 dropped=0 ev=[]")
    # In-tune E4 (329.628 Hz, MIDI 64): window 1 -> pending
    s.add("nt:e4-w1", "tracker", "K 329628 9800 64 8000 64", "OK count=0 dropped=0 ev=[]")
    # Command ring full (avail=6 < 7 needed for NoteOff+NoteOn) -> dropped=1, state unchanged!
    s.add("nt:e4-w2-full", "tracker", "K 329628 9800 64 9000 6", "OK count=0 dropped=1 ev=[]")
    # Retry with room (avail=7) -> NoteOff(69) + NoteOn(64)
    s.add(
        "nt:e4-w2-ok",
        "tracker",
        "K 329628 9800 64 10000 7",
        "OK count=2 dropped=0 ev=[OFF(0:69:0),ON(0:64:100)]",
    )
    # Confidence drops below off_threshold (0.29 < 0.30), ring full (avail=2 < 3) -> dropped=1
    s.add("nt:off-full", "tracker", "K 0 2900 -1 11000 2", "OK count=0 dropped=1 ev=[]")
    # Retry with avail=3 -> NoteOff(64)
    s.add("nt:off-ok", "tracker", "K 0 2900 -1 12000 3", "OK count=1 dropped=0 ev=[OFF(0:64:0)]")
    # Confidence stays low with no current note -> no emit
    s.add("nt:off-idle", "tracker", "K 0 0 -1 13000 64", "OK count=0 dropped=0 ev=[]")

    # ------------------------------------------------------------------
    # 5. End-to-end audio -> YIN -> NoteTracker (440 Hz A4)
    # ------------------------------------------------------------------
    s.add("e2e:reset", "e2e", "R", "OK")
    s.add("e2e:enable", "e2e", "E 1", "OK")
    win440 = feed_sine_window(s, "e2e:440", 440.0)
    f440, c440, m440 = py_yin_detect(win440)
    exp440 = "OK stepped=1 freq_milli=%d conf_10k=%d midi=%d name=%s det=1" % (
        hs_round(f440 * 1000.0), hs_round(c440 * 10000.0), m440, py_note_name(m440)
    )
    s.add("e2e:detect1", "e2e", "D", exp440)
    s.add("e2e:track1", "e2e", "T 20000 64", "OK count=0 dropped=0 ev=[]")
    exp440_2 = exp440.replace("det=1", "det=2")
    s.add("e2e:detect2", "e2e", "D", exp440_2)
    s.add("e2e:track2", "e2e", "T 30000 64", "OK count=1 dropped=0 ev=[ON(0:69:100)]")

    # ------------------------------------------------------------------
    # 6. Bounded hop step & adaptive YIN pacing policy
    # ------------------------------------------------------------------
    s.add("bounded:policy-fast", "policy", "P 1200", "OK max_floats=1024 max_hops=1 budget_us=2000 delay_us=5000")
    s.add("bounded:policy-slow", "policy", "P 18000", "OK max_floats=1024 max_hops=1 budget_us=2000 delay_us=18000")
    s.add("bounded:policy-cap", "policy", "P 250000", "OK max_floats=1024 max_hops=1 budget_us=2000 delay_us=100000")
    s.add("bounded:reset", "policy", "R", "OK")
    # Less than 1 hop -> no step, no skips
    s.add("bounded:subhop", "policy", "B", "OK stepped=0 skipped=0 since=0 det=0 midi=-1")
    # Feed a full 2048-sample 440 Hz window (32 hops) without stepping, then 1 bounded step:
    # skips 31 intermediate hops, resets since_hop=0, detects A4 (MIDI 69).
    feed_sine_window(s, "bounded:440", 440.0)
    s.add("bounded:step-skip", "policy", "B", "OK stepped=1 skipped=31 since=0 det=1 midi=69")
    # Immediate second bounded step has since_hop=0 -> no-op
    s.add("bounded:step-noop", "policy", "B", "OK stepped=0 skipped=31 since=0 det=1 midi=69")

    return s


def run_binary(cmd, stdin_text):
    proc = subprocess.run(
        cmd,
        input=stdin_text.encode("utf-8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            "command %r exited %d: %s"
            % (cmd, proc.returncode, proc.stderr.decode("utf-8", "replace"))
        )
    return proc.stdout.decode("utf-8").splitlines()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", required=True, help="C-emitted ulation-test binary")
    ap.add_argument("--ref", help="freestanding fasmg ulation-test.ref binary")
    ap.add_argument("--qemu", help="optional extra command (e.g. 'qemu-riscv64 build/ulation-test.riscv64')")
    opts = ap.parse_args()

    suite = build_cases()
    stdin_text = "\n".join(c[2] for c in suite.cases) + "\n"

    got_bin = run_binary(shlex.split(opts.bin), stdin_text)
    if len(got_bin) != len(suite.cases):
        sys.stderr.write(
            "FAIL: --bin line count mismatch: got %d, expected %d\n"
            % (len(got_bin), len(suite.cases))
        )
        return 1

    fails = 0
    for (label, kind, _cmd, exp), got in zip(suite.cases, got_bin):
        if got != exp:
            fails += 1
            if fails <= 20:
                sys.stderr.write("FAIL [%s/%s]\n  exp: %s\n  got: %s\n" % (kind, label, exp, got))

    if opts.ref:
        got_ref = run_binary(shlex.split(opts.ref), stdin_text)
        if got_ref != got_bin:
            fails += 1
            sys.stderr.write("FAIL: --ref parity mismatch against --bin\n")
            for idx, (a, b) in enumerate(zip(got_bin, got_ref)):
                if a != b:
                    sys.stderr.write("  first diff at line %d (%s): bin=%r ref=%r\n" % (idx, suite.cases[idx][0], a, b))
                    break

    if opts.qemu:
        got_qemu = run_binary(shlex.split(opts.qemu), stdin_text)
        if got_qemu != got_bin:
            fails += 1
            sys.stderr.write("FAIL: --qemu parity mismatch against --bin\n")
            for idx, (a, b) in enumerate(zip(got_bin, got_qemu)):
                if a != b:
                    sys.stderr.write("  first diff at line %d (%s): bin=%r qemu=%r\n" % (idx, suite.cases[idx][0], a, b))
                    break

    if fails:
        sys.stderr.write("ulation tests: %d failure(s) out of %d cases\n" % (fails, len(suite.cases)))
        return 1

    targets = ["bin"]
    if opts.ref:
        targets.append("ref(fasmg)")
    if opts.qemu:
        targets.append("qemu(riscv64)")
    print("ulation tests: %d/%d PASS (byte-identical across: %s)" % (len(suite.cases), len(suite.cases), ", ".join(targets)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
