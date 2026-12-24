<!--
SPDX-FileCopyrightText: 2025-2026 DeMoD LLC
SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
-->

# Register Map and Numeric Format (`demod_gain_apb`)

## 1. Numeric Format

| Quantity | Format | Width | Range | Resolution (1 LSB) | Justification |
|---|---|---|---|---|---|
| Audio sample (`in_sample`, `out_sample`) | Signed Q1.23 (two's complement) | 24-bit | `[-1.0, +1.0 - 2^-23]` (`[-8388608, +8388607]`) | `2^-23` (`1.192e-7`, `-138.5 dBFS`) | Standard 24-bit I2S audio word width |
| Gain coefficient (`GAIN_SHADOW`, `ACTIVE_GAIN`, `TARGET_GAIN`) | Unsigned Q4.20 | 24-bit (bits `[23:0]` of 32-bit word) | `[0.0, 16.0 - 2^-20]` (`-inf dB` to `+24.08 dB`) | `2^-20` (`9.537e-7`) | Covers `0 dB` (`0x00100000`), `+6.02 dB` (`0x00200000`), `+12.04 dB` (`0x00400000`) with `< 2^-21` quantization error at full scale and clean PolarFire `MACC_PA` mapping |
| Ramp step (`RAMP_STEP_SHADOW`, `active_ramp_step`) | Unsigned Q4.20 | 24-bit (bits `[23:0]` of 32-bit word) | `[0.0, 16.0 - 2^-20]` per sample | `2^-20` per sample | Same scale as gain; `0` = immediate jump on commit (no ramp) |

### Arithmetic Pipeline (per `sample_valid` strobe)

1. **Gain ramp update** (before multiplying the current sample):
   - If `commit_pending == 1`:
     - `target_gain <= gain_shadow`
     - `active_ramp_step <= ramp_step_shadow`
     - `commit_pending <= 0`
     - `committed_once <= 1`
     - The newly latched `target_gain` and `active_ramp_step` are used immediately for the ramp step on this sample strobe.
   - Compute `next_active_gain`:
     - If `eff_ramp_step == 0`: `next_active_gain = eff_target_gain`.
     - Else if `active_gain < eff_target_gain`:
       `next_active_gain = (eff_target_gain - active_gain <= eff_ramp_step) ? eff_target_gain : (active_gain + eff_ramp_step)`.
     - Else if `active_gain > eff_target_gain`:
       `next_active_gain = (active_gain - eff_target_gain <= eff_ramp_step) ? eff_target_gain : (active_gain - eff_ramp_step)`.
     - Else: `next_active_gain = active_gain`.
2. **Multiply, round-half-up, and saturate**:
   - `prod = $signed(in_sample) * $signed({1'b0, next_active_gain})` — 49-bit signed exact product in `Q5.43`.
   - Round-half-up: `rounded = (prod + 49'sd524288) >>> 20` (where `524288 = 2^19`), yielding a signed `Q5.23` value.
   - Saturate to signed 24-bit `Q1.23`:
     - If `rounded > 29'sd8388607`: `out_sample <= 24'sd8388607`, set `sat_seen <= 1`, `sat_count <= sat_count + 1`.
     - Else if `rounded < -29'sd8388608`: `out_sample <= -24'sd8388608`, set `sat_seen <= 1`, `sat_count <= sat_count + 1`.
     - Else: `out_sample <= rounded[23:0]`.
3. **Control overrides**:
   - If `CONTROL.ENABLE == 0`: `out_sample <= 24'sd0` (mute; ramp and `SAMPLE_COUNT` still advance).
   - Else if `CONTROL.BYPASS == 1`: `out_sample <= in_sample` (bit-exact passthrough; saturation counter not incremented).
4. **Output strobe & counter**:
   - `out_valid <= 1` for one `pclk` cycle on the cycle `out_sample` is registered.
   - `SAMPLE_COUNT <= SAMPLE_COUNT + 1` (32-bit wrapping).

## 2. Bus Interface (APB3 Completer)

Compatible with Renode DPI `renode_apb3_if` (`pclk`, `presetn`, `paddr`, `pwrite`, `psel`, `penable`, `pwdata`, `prdata`, `pready`, `pslverr`):
- Data width: 32 bits.
- Address width: 8-bit byte offset (word-aligned `paddr[7:2]`; upper address bits decoded by interconnect/Renode).
- Wait states: 0 (`pready = 1'b1`).
- Error response: `pslverr = 1'b0`.
- Writes take effect on `posedge pclk` when `psel && penable && pwrite`.
- Reads return register data combinationally/registered on `psel && !pwrite`.

## 3. Register Map

| Offset | Name | Access | Reset Value | Fields & Description |
|---|---|---|---|---|
| `0x00` | `ID` | RO | `0x444D0100` | Magic `"DM"` (`0x444D`), major `0x01`, minor `0x00`. |
| `0x04` | `CONTROL` | RW | `0x00000001` | `[0]` `ENABLE` (1=run, 0=mute); `[1]` `BYPASS` (1=passthrough); `[2]` `SOFT_RESET` (W1S self-clearing: resets `active_gain`/`target_gain`/`gain_shadow` to `1.0`, `sample_count`/`sat_count` to `0`, clears `commit_pending` and `sat_seen`). |
| `0x08` | `GAIN_SHADOW` | RW | `0x00100000` | `[23:0]` pending unsigned Q4.20 gain (`1.0` = `0x00100000`). Does not affect audio until `COMMIT`. |
| `0x0C` | `RAMP_STEP_SHADOW` | RW | `0x00001000` | `[23:0]` pending unsigned Q4.20 per-sample linear ramp step (default `4096` = `1.0/256`, i.e. 256 samples = 5.33 ms at 48 kHz; `0` = immediate). |
| `0x10` | `COMMIT` | WO | `0x00000000` | Write bit `[0] = 1` to arm `commit_pending`. Latches `GAIN_SHADOW` and `RAMP_STEP_SHADOW` atomically on the next `sample_valid` strobe. Reads as `0`. |
| `0x14` | `STATUS` | RO/W1C | `0x00000000` | `[0]` `COMMIT_PENDING` (RO); `[1]` `RAMPING` (RO: `active_gain != target_gain`); `[2]` `SAT_SEEN` (RO, W1C: write 1 to clear); `[3]` `COMMITTED_ONCE` (RO). |
| `0x18` | `SAMPLE_COUNT` | RO | `0x00000000` | 32-bit free-running count of processed audio samples (`sample_valid` strobes). |
| `0x1C` | `ACTIVE_GAIN` | RO | `0x00100000` | `[23:0]` currently applied unsigned Q4.20 gain. |
| `0x20` | `TARGET_GAIN` | RO | `0x00100000` | `[23:0]` committed target unsigned Q4.20 gain. |
| `0x24` | `SAT_COUNT` | RO | `0x00000000` | 32-bit count of output samples that saturated to Q1.23 bounds. |

## 4. Atomicity Guarantee

- Each APB3 write is a single 32-bit cycle-atomic bus transfer on `pclk`.
- Writing `GAIN_SHADOW` or `RAMP_STEP_SHADOW` modifies only shadow storage; the DSP datapath never reads shadow registers directly unless `commit_pending` is asserted on a `sample_valid` strobe.
- Because `COMMIT` is armed only after all shadow writes finish, and both `target_gain` and `active_ramp_step` are copied on the same `posedge pclk` edge as `sample_valid`, a coefficient update can never be observed half-updated or mid-sample.
- If a second `GAIN_SHADOW` write arrives while `commit_pending == 1` (before the next `sample_valid`), the latest shadow value is latched when `sample_valid` arrives. Firmware should write shadows first and `COMMIT` last.
