#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2025-2026 DeMoD LLC
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
"""Generate deterministic 48 kHz Q1.23 mono test signals for Phase 1 & Phase 3."""

import argparse
import math
import os
import struct
import numpy as np

SR = 48000
N = 9600  # 0.2 s at 48 kHz
Q23_SCALE = 1 << 23  # 8388608
Q23_MIN = -(1 << 23)
Q23_MAX = (1 << 23) - 1


def float_to_q23(x: np.ndarray) -> np.ndarray:
    q = np.rint(x * Q23_SCALE).astype(np.int64)
    return np.clip(q, Q23_MIN, Q23_MAX).astype(np.int32)


def write_wav_24bit(path: str, samples_q23: np.ndarray, sr: int = SR) -> None:
    n = len(samples_q23)
    data_bytes = bytearray(n * 3)
    for i, s in enumerate(samples_q23):
        v = int(s) & 0xFFFFFF
        data_bytes[3 * i + 0] = v & 0xFF
        data_bytes[3 * i + 1] = (v >> 8) & 0xFF
        data_bytes[3 * i + 2] = (v >> 16) & 0xFF
    byte_rate = sr * 3
    block_align = 3
    data_size = len(data_bytes)
    riff_size = 36 + data_size
    with open(path, "wb") as f:
        f.write(struct.pack("<4sI4s", b"RIFF", riff_size, b"WAVE"))
        f.write(struct.pack("<4sIHHIIHH", b"fmt ", 16, 1, 1, sr, byte_rate, block_align, 24))
        f.write(struct.pack("<4sI", b"data", data_size))
        f.write(data_bytes)


def write_hex_24bit(path: str, samples_q23: np.ndarray) -> None:
    with open(path, "w", encoding="ascii") as f:
        for s in samples_q23:
            f.write(f"{int(s) & 0xFFFFFF:06x}\n")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", required=True)
    args = ap.parse_args()
    os.makedirs(args.out_dir, exist_ok=True)

    n = np.arange(N, dtype=np.float64)
    t = n / SR

    # 1. impulse: +0.5 FS at n=16
    sig_impulse = np.zeros(N, dtype=np.float64)
    sig_impulse[16] = 0.5

    # 2. sine_1khz: 1 kHz, 0.5 FS
    sig_sine = 0.5 * np.sin(2.0 * math.pi * 1000.0 * t)

    # 3. log_sweep: 20 Hz to 20 kHz over 0.2 s, 0.5 FS
    f0, f1, T = 20.0, 20000.0, N / SR
    k = math.log(f1 / f0)
    phase = 2.0 * math.pi * f0 * (T / k) * (np.exp(t * k / T) - 1.0)
    sig_sweep = 0.5 * np.sin(phase)

    # 4. fullscale_nearclip: 1 kHz, 0.999 FS
    sig_nearclip = 0.999 * np.sin(2.0 * math.pi * 1000.0 * t)

    # 5. fullscale_sat: 1 kHz, 0.9 FS (will saturate at +6 dB / 2.0x gain)
    sig_sat = 0.9 * np.sin(2.0 * math.pi * 1000.0 * t)

    # 6. knob_change_ramp (and knob_change_step): 1 kHz, 0.5 FS
    sig_knob = 0.5 * np.sin(2.0 * math.pi * 1000.0 * t)

    signals = {
        "impulse": sig_impulse,
        "sine_1khz": sig_sine,
        "log_sweep": sig_sweep,
        "fullscale_nearclip": sig_nearclip,
        "fullscale_sat": sig_sat,
        "knob_change_ramp": sig_knob,
    }

    for name, arr in signals.items():
        q23 = float_to_q23(arr)
        write_hex_24bit(os.path.join(args.out_dir, f"{name}.hex"), q23)
        write_wav_24bit(os.path.join(args.out_dir, f"{name}.wav"), q23)

    print(f"Generated {len(signals)} Q1.23 signals ({N} samples @ {SR} Hz) in {args.out_dir}")


if __name__ == "__main__":
    main()
