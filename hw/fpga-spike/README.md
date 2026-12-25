<!--
SPDX-FileCopyrightText: 2025-2026 DeMoD LLC
SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
-->

# DeMoD RISC-V + FPGA Feasibility Spike (Plain Gain)

This directory implements **Phases 1–6** of the DeMoD hybrid RISC-V + FPGA
feasibility spike targeting PolarFire SoC (BeagleV-Fire / MPFS025T) using a
reproducible open-source simulation and synthesis toolchain.

## Goal & Architecture

Demonstrate in simulation that one DeMoD UI control knob updates one Faust
effect (plain linear gain) running in FPGA fabric, with RISC-V handling soft
real-time control and FPGA logic owning the hard real-time sample clock and
DSP datapath so audio keeps streaming even if the RISC-V CPU stalls:

```
Unmodified DeMoD C client (src/ipc/demod_control.c, via $DEMOD_CONTROL_SOCK)
    |  JSON-lines over AF_UNIX (exact DeMoD Control.hs wire protocol, unchanged)
    v
Host control bridge (cosim/control_bridge.py)
    |  ASCII commands over TCP -> Renode MMUART1 ServerSocketTerminal
    v
Renode 1.17.1 PolarFire SoC (platforms/cpus/polarfire-soc.repl)
  e51 RISC-V bare-metal firmware (firmware/main.c, RV64IMAC)
    |  APB3 MMIO writes to 0x4000_0000 (PolarFire SoC MSS FIC3 APB3 window;
    |  exact BeagleV-Fire gateware base offset is assumed until confirmed on HW)
    v
Renode DPI CoSimulatedPeripheral <--> Verilator 5.054 (cosim/sim_demod_gain.sv)
  demod_gain_apb (rtl/demod_gain_apb.v, 3.072 MHz = 64 * 48 kHz I2S BCLK)
    |  Autonomous 48 kHz Q1.23 audio streaming, shadow regs + COMMIT + linear ramp
    v
24-bit PCM 48 kHz WAV output verified bit-exact (0 LSB) vs fixed-point model
```

## Scope & Rules

- **Effect:** Plain linear gain with Q1.23 signed audio, Q4.20 unsigned gain
  coefficient, saturating round-half-up arithmetic, shadow registers with
  sample-synchronous `COMMIT`, and per-sample linear ramping in fabric for
  click-free parameter updates.
- **No modifications outside `hw/fpga-spike/`:** GUI framework, audio-stack,
  and wire protocol (`DeMoD.Control`) are untouched. Phase 5–6 tests link
  `src/ipc/demod_control.c` directly without modifying it.
- **Licensing:** `GPL-3.0-only OR LicenseRef-DeMoD-Commercial`, matching
  `audio-stack/`. No Faust STK-licensed library code is used (`demod_gain.dsp`
  has zero library imports).
- **Third-party IP & tools (provided by pinned Nix flake, not vendored):**
  - **Renode 1.17.1** and its `Plugins/CoSimulationPlugin/IntegrationLibrary`
    (including bundled `socket-cpp`): **MIT License** (Antmicro). Referenced
    directly via `$RENODE_ROOT` from `pkgs.renode` in `flake.nix`.
  - **Faust 2.95.5**, **Verilator 5.054**, **Icarus Verilog 13.0**,
    **Yosys 0.72**, **GCC / riscv64 cross-GCC 16.2.0**: provided by pinned
    nixpkgs in `flake.nix`.
  - No `renode-dpi-examples` (Apache-2.0) files are vendored.
- **What is NOT TESTED / NOT AVAILABLE:**
  - Place-and-route, Fmax, and timing slack: **NOT AVAILABLE** (requires
    Microchip Libero SoC; no open-source PolarFire P&R exists).
  - Real-board hardware latency, I2S/TDM codec, PLL/crystal clock jitter,
    FIC3 physical bus timing, and power/thermals: **NOT TESTED** (requires
    physical BeagleV-Fire / MPFS025T hardware).

## Reproducing

All tools (including Renode 1.17.1 and the `riscv64` cross-compiler) are
pinned in `hw/fpga-spike/flake.nix`. Run everything from the repository root:

```bash
nix develop ./hw/fpga-spike --command make -C hw/fpga-spike check
```

Individual targets (inside `nix develop ./hw/fpga-spike`):
- `make phase1` — generate deterministic Q1.23 test signals and render Faust
  CPU double-precision reference WAVs + SHA-256 hashes.
- `make phase3` — compile and run Verilator and Icarus testbenches, run the
  bit-exact Python fixed-point model, and verify every signal against the
  frozen bounds in `TOLERANCE.md`.
- `make phase4` — run Yosys PolarFire synthesis and save
  `results/yosys_polarfire.log`.
- `make cosim-build` — build bare-metal `firmware.elf`, `demod_ctl_cli`
  (linking unmodified `src/ipc/demod_control.c`), and Verilator DPI binary
  `Vsim_demod_gain` against `$RENODE_ROOT`.
- `make phase5` — run end-to-end Renode + Verilator knob control over
  `$DEMOD_CONTROL_SOCK`, emit `results/phase5_cosim/phase5.wav`, and verify
  0-LSB match and click-free ramps.
- `make phase6` — run mid-stream RISC-V CPU stall (`e51 IsHalted true`),
  prove uninterrupted FPGA audio streaming (`results/phase6_stall/phase6.wav`),
  and verify clean post-resume knob control.
- `make check` — run Phases 1–6 plus Phase 1 SHA-256 determinism check.

## Key Documents

- `REGMAP.md` — APB3 register map, numeric formats (Q1.23 / Q4.20),
  rounding/saturation, atomicity, and ramp behaviour.
- `TOLERANCE.md` — Frozen verification bounds committed before Phase 3
  comparisons.
- `results/RESULTS.md` — Consolidated pass/fail table, real-board gaps, and
  go/no-go recommendation.
