#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2025-2026 DeMoD LLC
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
"""Bit-exact fixed-point model of demod_gain_apb (Q1.23 audio, Q4.20 gain)."""

from typing import Dict, List, Tuple

Q23_MIN = -(1 << 23)
Q23_MAX = (1 << 23) - 1
GAIN_UNITY = 0x100000
DEFAULT_RAMP_STEP = 0x001000


def run_fx_model(
    in_samples_q23: List[int],
    gain_init: int,
    gain_target: int,
    change_sample: int,
    ramp_step: int,
) -> Tuple[List[int], Dict[str, int]]:
    gain_shadow = gain_init & 0xFFFFFF
    ramp_step_shadow = 0
    commit_pending = True
    committed_once = False

    target_gain = GAIN_UNITY
    active_ramp_step = DEFAULT_RAMP_STEP
    active_gain = GAIN_UNITY
    sat_seen = False
    sample_count = 0
    sat_count = 0

    out: List[int] = []
    for i, x in enumerate(in_samples_q23):
        if change_sample >= 0 and i == change_sample:
            gain_shadow = gain_target & 0xFFFFFF
            ramp_step_shadow = ramp_step & 0xFFFFFF
            commit_pending = True

        eff_target = gain_shadow if commit_pending else target_gain
        eff_step = ramp_step_shadow if commit_pending else active_ramp_step

        if eff_step == 0:
            next_gain = eff_target
        elif active_gain < eff_target:
            if (eff_target - active_gain) <= eff_step:
                next_gain = eff_target
            else:
                next_gain = active_gain + eff_step
        elif active_gain > eff_target:
            if (active_gain - eff_target) <= eff_step:
                next_gain = eff_target
            else:
                next_gain = active_gain - eff_step
        else:
            next_gain = active_gain

        if commit_pending:
            target_gain = gain_shadow
            active_ramp_step = ramp_step_shadow
            commit_pending = False
            committed_once = True

        active_gain = next_gain
        sample_count = (sample_count + 1) & 0xFFFFFFFF

        # Signed Q1.23 * unsigned Q4.20 + 2^19, arithmetic >> 20
        prod = x * next_gain
        shifted = (prod + (1 << 19)) >> 20
        if shifted > Q23_MAX:
            y = Q23_MAX
            sat_seen = True
            sat_count = (sat_count + 1) & 0xFFFFFFFF
        elif shifted < Q23_MIN:
            y = Q23_MIN
            sat_seen = True
            sat_count = (sat_count + 1) & 0xFFFFFFFF
        else:
            y = shifted

        out.append(y)

    ramping = 1 if active_gain != target_gain else 0
    status = (
        (1 if commit_pending else 0)
        | (ramping << 1)
        | ((1 if sat_seen else 0) << 2)
        | ((1 if committed_once else 0) << 3)
    )
    trace = {
        "id": 0x444D0100,
        "active_pre_commit": GAIN_UNITY,
        "target_pre_commit": GAIN_UNITY,
        "status_end": status,
        "sample_count_end": sample_count,
        "active_gain_end": active_gain,
        "target_gain_end": target_gain,
        "sat_count_end": sat_count,
    }
    return out, trace
