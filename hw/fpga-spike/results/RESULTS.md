<!--
SPDX-FileCopyrightText: 2025-2026 DeMoD LLC
SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
-->

# DeMoD RISC-V + FPGA Feasibility Spike — Results (Phases 1–4)

- **Branch:** `fpga-spike/gain`
- **Effect:** Plain linear gain (`demod_gain_apb`), Q1.23 signed audio, Q4.20 unsigned gain, round-half-up, saturating, APB3 completer with shadow registers + sample-synchronous `COMMIT` + per-sample linear ramp.
- **Toolchain (pinned in `hw/fpga-spike/flake.nix`):** Faust 2.95.5, Verilator 5.054, GCC 16.2.0, Icarus Verilog 13.0, Yosys 0.72, SoX 14.4.2, Python 3.14 (NumPy 2.5.4, SciPy 1.18.1), REUSE 6.3.0.
- **Evidence labels:**
  - **measured in sim** — directly executed and measured in this repo on x86-64.
  - **synthesis estimate (pre-route)** — Yosys `synth_microchip -family polarfire` cell counts before place-and-route.
  - **NOT AVAILABLE** — cannot be measured with open-source tools.
  - **assumed** — reference figure from vendor specs, not measured here.

---

## Phase 1: Faust CPU Reference Renders

Pure Faust (`faust/demod_gain.dsp`, zero library imports, `-lang c -double`), 48 kHz mono, 9600 samples (0.2 s), 24-bit Signed Integer PCM WAVs (`results/phase1_faust/*.wav`). Determinism verified by `make check` (identical SHA-256 across reruns).

| File | Gain Profile | Label | Status |
|---|---|---|---|
| `impulse.wav` | Constant `0.75` (`-2.50 dB`) | measured in sim | PASS |
| `sine_1khz.wav` | Constant `0.75` (`-2.50 dB`) | measured in sim | PASS |
| `log_sweep.wav` | Constant `0.75` (`-2.50 dB`) | measured in sim | PASS |
| `fullscale_nearclip.wav` | Constant `1.00` (`0.00 dB`) | measured in sim | PASS |
| `fullscale_sat.wav` | Constant `2.00` (`+6.02 dB`) | measured in sim | PASS |
| `knob_change_ramp.wav` | Linear ramp `0.25 -> 1.00` over 256 samples starting at `n=2412` (sine peak) | measured in sim | PASS |
| `knob_change_step.wav` | Unsmoothed step `0.25 -> 1.00` at `n=2412` (click contrast only) | measured in sim | PASS |

SHA-256 hashes recorded in `results/phase1_hashes.txt`.

---

## Phase 2: Register Map & Numeric Format

Documented in `REGMAP.md`:
- Audio: signed Q1.23 (24-bit).
- Gain & ramp step: unsigned Q4.20 (24-bit in bits `[23:0]` of 32-bit APB3 registers; range `[0, 16 - 2^-20]`, up to `+24.08 dB`).
- APB3 completer interface matching Renode DPI `renode_apb3_if` for Phases 5–6.
- Atomicity verified in simulation: writing `GAIN_SHADOW` without `COMMIT` leaves `ACTIVE_GAIN` and `TARGET_GAIN` unchanged (`0x00100000`); `COMMIT` latches both shadows simultaneously on the next `sample_valid` strobe.

---

## Phase 3: RTL Simulation & Frozen Tolerance Verification

All bounds were frozen in `TOLERANCE.md` before comparison:
- RTL (Verilator) vs fixed-point model (`scripts/fx_model.py`): **0 LSB** + exact register trace.
- RTL (Icarus Verilog) vs RTL (Verilator): **0 LSB** + exact register trace.
- RTL vs Faust double reference (`.f64`): max abs error `<= 2^-20` FS (`9.537e-7`) and SNR `>= 100.0 dB`.
- Saturation: zero wrap-around / sign flips; `SAT_SEEN` & `SAT_COUNT` exact.
- Click-free ramp: max `|y[n] - y[n-1]|` over `n = 2411..2672` `<= 0.070` FS.

| Signal | Label | Verilator vs FX Model (LSB) | Verilator vs Icarus (LSB) | Max Abs Err vs Faust Double (FS) | SNR vs Faust Double (dB) | Saturations / Sign Flips | Ramp Max Step (FS) | Result |
|---|---|---|---|---|---|---|---|---|
| `impulse` | measured in sim | 0 | 0 | `0.000e+00` | `inf` | 0 / 0 | — | **PASS** |
| `sine_1khz` | measured in sim | 0 | 0 | `5.960e-08` | `137.22` | 0 / 0 | — | **PASS** |
| `log_sweep` | measured in sim | 0 | 0 | `5.960e-08` | `137.19` | 0 / 0 | — | **PASS** |
| `fullscale_nearclip` | measured in sim | 0 | 0 | `0.000e+00` | `inf` | 0 / 0 | — | **PASS** |
| `fullscale_sat` | measured in sim | 0 | 0 | `1.192e-07` | `142.30` | 6000 / 0 | — | **PASS** |
| `knob_change_ramp` | measured in sim | 0 | 0 | `5.960e-08` | `144.18` | 0 / 0 | `0.06488` (unsmoothed contrast: `0.37607`) | **PASS** |

Machine-readable report: `results/phase3_report.json`. RTL WAVs: `results/phase3_rtl/*.wav`.

---

## Phase 4: Yosys PolarFire Synthesis

Command: `yosys -s synth/synth_polarfire.ys` (`synth_microchip -family polarfire -top demod_gain_apb`), full log in `results/yosys_polarfire.log`. Yosys `CHECK` pass reported 0 problems.

| Resource | Count | Label | Notes |
|---|---|---|---|
| `ARI1` (arithmetic / carry LUT) | 222 | synthesis estimate (pre-route) | Ramp/saturation/counter adders & comparators |
| `CFG2` (2-input LUT) | 199 | synthesis estimate (pre-route) | Combinational logic |
| `CFG3` (3-input LUT) | 164 | synthesis estimate (pre-route) | Combinational logic |
| `CFG4` (4-input LUT) | 308 | synthesis estimate (pre-route) | Combinational logic |
| Total LUTs (`CFG*` + `ARI1`) | 893 | synthesis estimate (pre-route) | ~3.9% of 23k LEs on MPFS025T (**assumed** device capacity) |
| `SLE` (flip-flops) | 214 | synthesis estimate (pre-route) | APB registers, shadows, active state, counters, output reg |
| `MACC_PA` (PolarFire math blocks) | 4 | synthesis estimate (pre-route) | 24x24 signed/unsigned multiply (~5.9% of 68 blocks on MPFS025T, **assumed**) |
| RAM (`LSRAM` / `uSRAM`) | 0 | synthesis estimate (pre-route) | Pure register + streaming datapath |
| `CLKINT` / `INBUF` / `OUTBUF` | 1 / 70 / 59 | synthesis estimate (pre-route) | Standalone top-level IO buffers (not present inside SoC wrapper) |
| **Post-route timing slack / Fmax** | **NOT AVAILABLE** | **NOT AVAILABLE** | Requires Microchip Libero SoC; no open-source PolarFire place-and-route exists. Fmax is unknown. |

---

## Licensing & Compliance

- `reuse lint`: **PASS** (0 errors, 100% copyright and licence coverage; `hw/fpga-spike/**` annotated as `GPL-3.0-only OR LicenseRef-DeMoD-Commercial` in `REUSE.toml` plus per-file SPDX headers).

---

## Readiness for Phases 5–6

- `rtl/demod_gain_apb.v` exposes a zero-wait-state APB3 completer port list matching Renode's DPI `renode_apb3_if`.
- `SAMPLE_COUNT` (`0x18`) provides direct hardware evidence for the Phase 6 CPU-stall test (continuing to increment while the RISC-V hart is halted).
- Next steps (Phases 5–6): wrap `demod_gain_apb` in a Renode DPI `sim.sv` peripheral on `polarfire-soc.repl`, write bare-metal e51 firmware + x86 JSON-lines control-socket bridge, and run the end-to-end knob-update and CPU-stall tests.
