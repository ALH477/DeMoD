<!--
SPDX-FileCopyrightText: 2025-2026 DeMoD LLC
SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
-->

# DeMoD RISC-V + FPGA Feasibility Spike — Final Results (Phases 1–6)

- **Branch:** `fpga-spike/gain`
- **Effect:** Plain linear gain (`demod_gain_apb`), Q1.23 signed audio, Q4.20 unsigned gain, round-half-up, saturating, APB3 completer with shadow registers + sample-synchronous `COMMIT` + per-sample linear ramp.
- **Target SoC:** Microchip PolarFire SoC (BeagleV-Fire / MPFS025T).
- **Fabric base address:** `0x4000_0000` (PolarFire SoC MSS FIC3 256 MB APB3 fabric window; exact BeagleV-Fire gateware offset **assumed** until confirmed on hardware).
- **Toolchain (pinned in `hw/fpga-spike/flake.nix`):** Faust 2.95.5, Verilator 5.054, GCC 16.2.0, riscv64-unknown-linux-gnu-gcc 16.2.0, Icarus Verilog 13.0, Yosys 0.72, Renode 1.17.1, SoX 14.4.2, Python 3.14 (NumPy 2.5.4, SciPy 1.18.1), REUSE 6.3.0.
- **Evidence labels:**
  - **measured in sim** — directly executed and measured in this repo on x86-64.
  - **synthesis estimate (pre-route)** — Yosys `synth_microchip -family polarfire` cell counts before place-and-route.
  - **assumed** — reference figure from vendor specs or unconfirmed board gateware offset, not measured here.
  - **NOT AVAILABLE** — cannot be measured with open-source tools (requires Microchip Libero SoC).
  - **NOT TESTED** — requires physical PolarFire SoC + audio codec hardware.

---

## Consolidated Results Table

| Phase / Metric | Result | Label | Status |
|---|---|---|---|
| Phase 1: Faust double CPU reference (7 WAVs, 48 kHz, 24-bit) | Byte-exact deterministic across reruns (SHA-256 verified) | measured in sim | **PASS** |
| Phase 2: APB3 register map & Q1.23/Q4.20 format | Shadow regs + sample-synchronous `COMMIT` + linear ramp (`REGMAP.md`) | measured in sim | **PASS** |
| Phase 3: Verilator vs bit-exact FX model (6 signals) | `0 LSB` max diff on all 6 signals + exact register traces | measured in sim | **PASS** |
| Phase 3: Icarus Verilog vs Verilator cross-check (6 signals) | `0 LSB` max diff on all 6 signals | measured in sim | **PASS** |
| Phase 3: RTL vs Faust double (6 signals) | Max err `<= 1.192e-7` FS (bound `<= 2^-20`), SNR `137.19–144.18 dB` (bound `>= 100 dB`) | measured in sim | **PASS** |
| Phase 3: Saturation & click-free ramp | 6000 saturations, 0 wrap-around; ramp max step `0.06488` FS (bound `<= 0.070` FS) | measured in sim | **PASS** |
| Phase 4: Yosys PolarFire synthesis | 893 LUTs (~3.9% of 23k LEs **assumed**), 214 SLE, 4 `MACC_PA` (~5.9% of 68 **assumed**), 0 RAM | synthesis estimate (pre-route) | **PASS** |
| Phase 4: Post-route timing slack / Fmax | Requires Microchip Libero SoC (no open-source PolarFire P&R) | NOT AVAILABLE | **NOT AVAILABLE** |
| Phase 5: End-to-end Renode + Verilator + `src/ipc/demod_control.c` | 3 live `set_param` commits (`0.25 -> 1.0 -> 0.5`), `10,079` samples (`0.210 s`), `0 LSB` vs FX, `138.33 dB` SNR, all ramps `<= 0.06526` FS | measured in sim | **PASS** |
| Phase 6: Mid-stream RISC-V CPU stall (`e51 IsHalted true`) | `6,096` samples (`127.0 ms` at 48 kHz) streamed uninterrupted while CPU halted & control `ping` timed out; `0 LSB` diff, max step `0.03263` FS (no gaps/glitches); clean post-resume `set_param(1.0)` (`13,056` total samples, `0 LSB` vs FX, `136.84 dB` SNR) | measured in sim | **PASS** |
| Hardware latency, I2S/TDM codec, PLL/clock jitter, FIC3 timing, power | Requires BeagleV-Fire + physical audio codec | NOT TESTED | **NOT TESTED** |
| REUSE license compliance (`reuse lint`) | 0 errors; `GPL-3.0-only OR LicenseRef-DeMoD-Commercial` | measured in sim | **PASS** |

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
- APB3 completer interface matching Renode DPI `renode_apb3_if`.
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

## Phase 5: End-to-End Co-Simulation (Renode PolarFire SoC + Verilator + Control Socket)

- **Label:** `measured in sim`
- **Path exercised:** Unmodified `src/ipc/demod_control.c` (`demod_ctl_cli`, `DEMOD_CONTROL_SOCK`) -> `cosim/control_bridge.py` (exact `DeMoD.Control` JSON-lines protocol) -> Renode `mmuart1` `ServerSocketTerminal` -> bare-metal RV64IMAC `e51` firmware (`firmware/main.c`) -> APB3 MMIO at `0x4000_0000` (FIC3 window, **assumed** board offset) -> Renode DPI `CoSimulatedPeripheral` -> Verilated `demod_gain_apb` clocked at `3.072 MHz` (`64 * 48 kHz` I2S BCLK).
- **Input signal:** `sine_1khz` (48 kHz, 0.5 FS, 1 kHz sine).
- **Knob sequence:** `set_param(0,0,0.25)` -> `set_param(0,0,1.0)` -> `set_param(0,0,0.5)`, each with `RAMP_STEP = 0x000C00` (256-sample linear ramp).
- **Measured results:**
  - Total output: `10,079` samples (`0.210 s` at 48 kHz) written to `results/phase5_cosim/phase5.wav`.
  - Commits observed in RTL trace: sample `288` (`0x040000`), sample `3216` (`0x100000`), sample `7056` (`0x080000`).
  - RTL vs bit-exact fixed-point model (replaying observed commit samples): **0 LSB** across all `10,079` samples.
  - RTL vs ideal double reference: max abs error `5.960e-08` FS (`<= 2^-20`), SNR **138.33 dB** (`>= 100 dB`).
  - Click-free ramp check: max `|y[n] - y[n-1]|` = `0.065263` FS across all 3 ramps (`<= 0.070` FS).
  - End-of-run `get_health` readback: `ID = 0x444d0100`, `ACTIVE_GAIN = TARGET_GAIN = 0x080000` (`0.5`), `SAT_COUNT = 0`, `SAMPLE_COUNT = 10,032`.
- **Artifacts:** `results/phase5_cosim/phase5.wav`, `results/phase5_cosim/phase5_report.json`, `results/phase5_cosim/phase5_trace.log`.

---

## Phase 6: Mid-Stream RISC-V CPU Stall & Recovery

- **Label:** `measured in sim`
- **Scenario:** Stream `sine_1khz` through the Phase 5 stack, commit gain `0.5` (`0x080000`), record `SAMPLE_COUNT`, halt the active RISC-V hart (`e51 IsHalted true` while `u54_1..4` are already halted, so all 5 PolarFire SoC harts are frozen), verify the control path stalls, let the FPGA fabric stream > 100 ms of audio autonomously, resume `e51` (`e51 IsHalted false`), read `SAMPLE_COUNT`, and commit a new knob change `0.5 -> 1.0`.
- **Measured results:**
  - Pre-stall `get_health`: `SAMPLE_COUNT = 3,216`, `ACTIVE_GAIN = TARGET_GAIN = 0x080000` (`0.5`).
  - While halted (`e51 IsHalted == True`): control-socket `ping` returned `rc = 1` (`{"ok":false,"err":"firmware timeout (cpu stalled)"}`), confirming the RISC-V control plane was genuinely frozen.
  - Post-resume `get_health`: `SAMPLE_COUNT = 10,032` — **6,096 audio samples (127.0 ms at 48 kHz)** processed autonomously by the FPGA fabric while every RISC-V core was halted.
  - Stall-window audio continuity (`n = 3,216..9,312`): **0 LSB** difference vs fixed-point model; max sample-to-sample step `0.032632` FS (matching theoretical 1 kHz sine at `0.5 * 0.5` FS = `0.032725` FS — **zero gaps, zero drops, zero glitches**).
  - Post-resume recovery: `set_param(0,0,1.0)` committed cleanly at sample `9,312`, ramping click-free (`0.065263` FS `<= 0.070` FS); end-of-run `get_health` read `SAMPLE_COUNT = 13,056`, `ACTIVE_GAIN = TARGET_GAIN = 0x100000` (`1.0`), `STATUS = 0x8`.
  - Full recording (`13,056` samples, `0.272 s`): **0 LSB** vs fixed-point model, max abs error `5.960e-08` FS, SNR **136.84 dB**.
- **Artifacts:** `results/phase6_stall/phase6.wav`, `results/phase6_stall/phase6_report.json`, `results/phase6_stall/phase6_trace.log`.

---

## What Needs a Real Board (`NOT TESTED` / `NOT AVAILABLE`)

Simulation proves protocol, fixed-point arithmetic, APB3 register atomicity, and architectural isolation between soft-RT RISC-V control and hard-RT FPGA DSP. It **cannot** validate the following, all of which require a physical BeagleV-Fire (MPFS025T) + audio codec + Microchip Libero SoC:

1. **Place-and-route timing slack & Fmax (`NOT AVAILABLE`):** Yosys gives pre-route PolarFire cell counts only. Real Fmax on `MACC_PA` + 24-bit saturation/ramp logic must be closed in Microchip Libero SoC.
2. **Real PolarFire SoC FIC3 APB3 bus timing & BeagleV-Fire gateware address map (`NOT TESTED`):** `0x4000_0000` is the MSS FIC3 window in PolarFire SoC architecture, but exact BeagleV-Fire SYZYGY/cape gateware address decoding, wait states, and Linux/UIO/devmem access must be verified on board.
3. **Audio clock domain crossing (CDC) (`NOT TESTED`):** In simulation, APB3 `pclk` and the audio sample divider share one `3.072 MHz` clock. On real hardware, MSS `PCLK` (e.g., 50–125 MHz) and audio `MCLK/BCLK` (12.288 / 3.072 MHz from a low-jitter audio oscillator or fractional PLL) are asynchronous; the shadow-to-active `COMMIT` handshake will need a proper 2-FF toggle/pulse synchronizer (the shadow/commit architecture already cleanly supports this).
4. **Physical I2S/TDM codec interface & analog performance (`NOT TESTED`):** DAC/ADC framing, LRCLK/BCLK polarity, analog noise floor, THD+N, DC offset, and physical click/pop suppression on power-up or mute.
5. **Hardware audio clock jitter & drift (`NOT TESTED`):** Crystal/PLL phase noise and sample-rate accuracy at 48/96 kHz.
6. **Real-world control-to-audio latency (`NOT TESTED`):** End-to-end latency from TERMINUS UI -> Linux control socket -> FIC3 APB3 write -> `COMMIT` -> DAC output.
7. **Power, thermals, and multi-effect fabric capacity (`NOT TESTED`):** Static/dynamic power draw of the MPFS025T fabric and scaling from plain gain (~4% LUTs, ~6% `MACC_PA` **assumed**) to a multi-slot DeMoD FX chain (filters, delay, reverb, dynamics).

---

## Go / No-Go Recommendation

**Recommendation: CONDITIONAL GO — proceed to BeagleV-Fire (MPFS025T) hardware prototype bring-up.**

**Why GO for hardware bring-up:**
- **Zero wire-protocol or UI churn:** The existing `DeMoD.Control` JSON-lines protocol and unmodified `src/ipc/demod_control.c` client drove the FPGA effect directly with zero changes.
- **Bit-exact, click-free DSP:** `0 LSB` error vs fixed-point model across Verilator, Icarus, and Renode co-sim, `136–144 dB` SNR vs Faust double, zero saturation wrap-around, and click-free ramps (`<= 0.0653` FS vs `0.3761` FS unsmoothed).
- **Hard-RT isolation proven:** Halting all 5 RISC-V harts for `127 ms` produced `6,096` uninterrupted, bit-exact audio samples with zero gaps or glitches, and control recovered cleanly on resume.
- **Modest pre-route footprint:** `893` LUTs (~3.9% of MPFS025T, **assumed**) and `4` `MACC_PA` (~5.9%, **assumed**), leaving ample headroom for an initial multi-effect prototype.

**Conditions before committing to production silicon or a full FX suite:**
1. Run Microchip Libero SoC P&R on `demod_gain_apb` + a 2-FF CDC bridge between MSS `PCLK` and audio `BCLK` to obtain real Fmax and timing slack.
2. Bring up a real I2S codec on BeagleV-Fire and measure hardware latency, clock jitter, and analog THD+N.
3. Validate one stateful/feedback effect (e.g. biquad/one-pole filter or short delay using `LSRAM`) in Libero P&R to establish realistic multi-slot `MACC_PA` / `LSRAM` budgets.

---

## Licensing & Third-Party Notices

- **DeMoD spike files (`hw/fpga-spike/**`):** `GPL-3.0-only OR LicenseRef-DeMoD-Commercial`, annotated in `REUSE.toml` and per-file SPDX headers. `reuse lint`: **PASS** (0 errors).
- **Third-party tools & libraries (consumed via pinned Nix flake, not vendored):**
  - **Renode 1.17.1** and `IntegrationLibrary` (including `socket-cpp`): **MIT License** (Antmicro).
  - **Faust 2.95.5**: `faust/demod_gain.dsp` uses zero Faust library imports (no STK-licensed code).
