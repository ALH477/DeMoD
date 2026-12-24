<!--
SPDX-FileCopyrightText: 2025-2026 DeMoD LLC
SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
-->

# Frozen Verification Tolerances (Committed Before Phase 3)

These bounds are frozen prior to running RTL-vs-reference comparisons in Phase 3.
Any signal failing a bound is reported as **FAIL**; bounds are not loosened after
observing simulation output.

## 1. Test Corpus (48 kHz, mono, 9600 samples = 0.2 s, Q1.23 inputs)

| Signal | Input description | Gain setting | Purpose |
|---|---|---|---|
| `impulse` | Single sample `+0.5` FS at `n=16`, zeros elsewhere | `0.75` (`-2.50 dB`) | Exact gain scaling & latency |
| `sine_1khz` | 1 kHz sine, amplitude `0.5` FS (200 cycles) | `0.75` (`-2.50 dB`) | Steady-state tonal accuracy & SNR |
| `log_sweep` | 20 Hz to 20 kHz logarithmic chirp, amplitude `0.5` FS | `0.75` (`-2.50 dB`) | Broadband amplitude accuracy |
| `fullscale_nearclip` | 1 kHz sine, amplitude `0.999` FS | `1.0` (`0.00 dB`) | Near-full-scale headroom, zero saturation |
| `fullscale_sat` | 1 kHz sine, amplitude `0.9` FS | `2.0` (`+6.02 dB`) | Saturation without wrap-around, `SAT_SEEN` / `SAT_COUNT` |
| `knob_change_ramp` | 1 kHz sine, amplitude `0.5` FS | APB3 step `0.25 -> 1.0` at `n=2412` (positive sine peak, worst-case phase), `RAMP_STEP=0x00000C00` (256-sample ramp = 5.33 ms) | Atomic commit, ramp accuracy, click-free transition |

## 2. Frozen Pass/Fail Bounds

1. **RTL (Verilator) vs Bit-Exact Fixed-Point Model (`scripts/fx_model.py`):**
   - **0 LSB** difference on every sample of every signal (bit-exact).
   - Register readbacks (`ID`, `SAMPLE_COUNT`, `ACTIVE_GAIN`, `TARGET_GAIN`, `STATUS`, `SAT_COUNT`) must match exactly.
2. **RTL (Icarus Verilog) vs RTL (Verilator):**
   - **0 LSB** difference on every sample of every signal (bit-exact simulator cross-check).
3. **RTL vs Faust Double Reference (`demod_gain.dsp`, `-lang c -double`):**
   - **Max absolute error:** `<= 2^-20` FS (`9.536743e-7`, `-120.41 dBFS`) on every sample of every signal.
     - *Derivation from format:* Q4.20 gain quantization error is at most `0.5 * 2^-20 = 2^-21` FS at full scale; Q1.23 round-half-up output error is at most `0.5 * 2^-23 = 2^-24` FS. Combined worst-case error is `2^-21 + 2^-24 = 5.36e-7 < 2^-20`. At positive full-scale saturation (`+1.0` in float vs `1.0 - 2^-23` in Q1.23), the difference is `1 LSB = 2^-23 = 1.19e-7 < 2^-20`.
   - **SNR:** `>= 100.0 dB` on all steady-state and ramped signals (`sine_1khz`, `log_sweep`, `fullscale_nearclip`, `fullscale_sat`, `knob_change_ramp`, and `impulse` over its active energy).
4. **Saturation & Wrap-Around Check (`fullscale_sat` and `fullscale_nearclip`):**
   - `fullscale_nearclip`: `SAT_SEEN == 0` and `SAT_COUNT == 0`.
   - `fullscale_sat`: `SAT_SEEN == 1`, `SAT_COUNT > 0` (exact match to fixed-point model), and **zero sign-flip / wrap-around** (`sign(y[n]) == sign(x[n])` for all `x[n] != 0`).
5. **Click-Free Knob-Change Check (`knob_change_ramp`):**
   - Input is a 1 kHz sine at `A = 0.5` FS ramping gain from `0.25` to `1.0` over 256 samples (`n = 2412..2667`, starting at positive sine peak `sin(pi/2) = +1.0`).
   - Theoretical max sample-to-sample step of a 1 kHz sine at 48 kHz with final amplitude `0.5` FS is `0.5 * 2 * pi * 1000 / 48000 = 0.06545` FS; the ramp contributes at most `0.5 * 0.75 / 256 = 0.00146` FS.
   - **Frozen bound:** Maximum `|y[n] - y[n-1]|` across the ramp window `n = 2411..2672` must be `<= 0.070` FS (compared to the unsmoothed Faust step reference `knob_change_step`, which is recorded alongside for contrast).
