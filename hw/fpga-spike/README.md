<!--
SPDX-FileCopyrightText: 2025-2026 DeMoD LLC
SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
-->

# DeMoD RISC-V + FPGA Feasibility Spike (Plain Gain)

This directory implements phases 1–4 of the DeMoD hybrid RISC-V + FPGA
feasibility spike targeting PolarFire SoC (BeagleV-Fire / MPFS025T) using an
open-source simulation and synthesis toolchain.

## Scope

- **Effect:** Plain linear gain with Q1.23 audio, Q4.20 unsigned gain
  coefficient, saturating round-half-up arithmetic, shadow registers with
  sample-synchronous `COMMIT`, and per-sample linear ramping in fabric for
  click-free parameter updates.
- **Control interface:** APB3 completer (`demod_gain_apb`), matching the
  Renode DPI `apb3_completer` co-simulation path for phases 5–6.
- **Licensing:** `GPL-3.0-only OR LicenseRef-DeMoD-Commercial`, matching
  `audio-stack/`. No Faust STK-licensed library code is used (`demod_gain.dsp`
  has zero library imports).
- **Toolchain & limitations:**
  - Golden CPU reference: Faust 2.95.5 (`-lang c -double`).
  - RTL simulation: Verilator 5.054 (with GCC) cross-checked against Icarus
    Verilog 13.0.
  - Resource estimation: Yosys 0.72 `synth_microchip -family polarfire`
    (**synthesis estimate (pre-route)** only).
  - Place-and-route / timing slack: **NOT AVAILABLE** (requires Microchip
    Libero SoC; no open-source PolarFire place-and-route tool exists).

## Reproducing

Enter the pinned devShell and run `make all`:

```bash
nix develop ./hw/fpga-spike --command make -C hw/fpga-spike all
```

Individual targets:
- `make phase1` — generate deterministic Q1.23 test signals and render Faust
  CPU double-precision reference WAVs + SHA-256 hashes.
- `make phase3` — compile and run Verilator and Icarus testbenches, run the
  bit-exact Python fixed-point model, and verify every signal against the
  frozen bounds in `TOLERANCE.md`.
- `make phase4` — run Yosys PolarFire synthesis and save
  `results/yosys_polarfire.log`.
- `make check` — run all phases and check determinism.

## Key Documents

- `REGMAP.md` — APB3 register map, numeric formats (Q1.23 / Q4.20),
  rounding/saturation, atomicity, and ramp behaviour.
- `TOLERANCE.md` — Frozen verification bounds committed before Phase 3
  comparisons.
- `results/RESULTS.md` — Consolidated pass/fail evidence and resource table.
