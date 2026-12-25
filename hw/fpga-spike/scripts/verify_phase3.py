#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2025-2026 DeMoD LLC
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
"""Phase 3 verification runner: Verilator + Icarus vs fx_model and Faust double."""

import argparse
import json
import math
import os
import struct
import subprocess
import sys
from typing import Dict, List
import numpy as np

from fx_model import run_fx_model

SR = 48000
Q23_SCALE = float(1 << 23)
MAX_ERR_BOUND = 2.0 ** -20        # Frozen in TOLERANCE.md
MIN_SNR_DB = 100.0                # Frozen in TOLERANCE.md
MAX_RAMP_STEP_FS = 0.070          # Frozen in TOLERANCE.md

CASES = [
    {
        "name": "impulse",
        "in_name": "impulse",
        "gain_init": 0x0C0000,    # 0.75
        "gain_target": 0x0C0000,
        "change_sample": -1,
        "ramp_step": 0,
        "expect_sat": False,
        "click_check": False,
    },
    {
        "name": "sine_1khz",
        "in_name": "sine_1khz",
        "gain_init": 0x0C0000,    # 0.75
        "gain_target": 0x0C0000,
        "change_sample": -1,
        "ramp_step": 0,
        "expect_sat": False,
        "click_check": False,
    },
    {
        "name": "log_sweep",
        "in_name": "log_sweep",
        "gain_init": 0x0C0000,    # 0.75
        "gain_target": 0x0C0000,
        "change_sample": -1,
        "ramp_step": 0,
        "expect_sat": False,
        "click_check": False,
    },
    {
        "name": "fullscale_nearclip",
        "in_name": "fullscale_nearclip",
        "gain_init": 0x100000,    # 1.0
        "gain_target": 0x100000,
        "change_sample": -1,
        "ramp_step": 0,
        "expect_sat": False,
        "click_check": False,
    },
    {
        "name": "fullscale_sat",
        "in_name": "fullscale_sat",
        "gain_init": 0x200000,    # 2.0 (+6.02 dB)
        "gain_target": 0x200000,
        "change_sample": -1,
        "ramp_step": 0,
        "expect_sat": True,
        "click_check": False,
    },
    {
        "name": "knob_change_ramp",
        "in_name": "knob_change_ramp",
        "gain_init": 0x040000,    # 0.25
        "gain_target": 0x100000,  # 1.00
        "change_sample": 2412,
        "ramp_step": 0x000C00,    # 0.75 / 256 -> 256-sample linear ramp
        "expect_sat": False,
        "click_check": True,
    },
]


def read_hex_q23(path: str) -> List[int]:
    out: List[int] = []
    with open(path, "r", encoding="ascii") as f:
        for line in f:
            s = line.strip()
            if not s:
                continue
            v = int(s, 16)
            if v & 0x800000:
                v -= 0x1000000
            out.append(v)
    return out


def read_trace(path: str) -> Dict[str, int]:
    d: Dict[str, int] = {}
    with open(path, "r", encoding="ascii") as f:
        for line in f:
            line = line.strip()
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            d[k] = int(v, 0)
    return d


def write_wav_24bit(path: str, samples_q23: List[int], sr: int = SR) -> None:
    n = len(samples_q23)
    data = bytearray(n * 3)
    for i, s in enumerate(samples_q23):
        u = s & 0xFFFFFF
        data[3 * i + 0] = u & 0xFF
        data[3 * i + 1] = (u >> 8) & 0xFF
        data[3 * i + 2] = (u >> 16) & 0xFF
    with open(path, "wb") as f:
        f.write(struct.pack("<4sI4s", b"RIFF", 36 + len(data), b"WAVE"))
        f.write(struct.pack("<4sIHHIIHH", b"fmt ", 16, 1, 1, sr, sr * 3, 3, 24))
        f.write(struct.pack("<4sI", b"data", len(data)))
        f.write(data)


def run_sim(cmd_base: List[str], in_hex: str, out_hex: str, trace: str, tc: dict, n: int) -> None:
    cmd = cmd_base + [
        f"+IN_HEX={in_hex}",
        f"+OUT_HEX={out_hex}",
        f"+TRACE={trace}",
        f"+NSAMPLES={n}",
        f"+GAIN_INIT={tc['gain_init']:x}",
        f"+GAIN_TARGET={tc['gain_target']:x}",
        f"+CHANGE_SAMPLE={tc['change_sample']}",
        f"+RAMP_STEP={tc['ramp_step']:x}",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"Sim failed ({cmd[0]}): {res.stdout}\n{res.stderr}")


def compute_snr_db(ref: np.ndarray, err: np.ndarray) -> float:
    sig_pow = float(np.sum(ref * ref))
    err_pow = float(np.sum(err * err))
    if err_pow == 0.0:
        return float("inf")
    return 10.0 * math.log10(sig_pow / err_pow)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--inputs", required=True)
    ap.add_argument("--faust-dir", required=True)
    ap.add_argument("--verilator-bin", required=True)
    ap.add_argument("--iverilog-vvp", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--report", required=True)
    args = ap.parse_args()

    os.makedirs(args.out_dir, exist_ok=True)
    work_dir = os.path.join(os.path.dirname(args.verilator_bin), "..", "sim_tmp")
    os.makedirs(work_dir, exist_ok=True)

    # Also measure Faust unsmoothed step click for contrast
    step_f64 = np.fromfile(os.path.join(args.faust_dir, "knob_change_step.f64"), dtype=np.float64)
    unsmoothed_step_max_delta = float(np.max(np.abs(np.diff(step_f64[2411:2673]))))

    all_pass = True
    results = []

    for tc in CASES:
        name = tc["name"]
        in_hex = os.path.join(args.inputs, f"{tc['in_name']}.hex")
        in_q23 = read_hex_q23(in_hex)
        n = len(in_q23)

        # 1. Bit-exact fixed-point model
        fx_out, fx_trace = run_fx_model(
            in_q23, tc["gain_init"], tc["gain_target"], tc["change_sample"], tc["ramp_step"]
        )

        # 2. Verilator simulation
        v_hex = os.path.join(work_dir, f"{name}_verilator.hex")
        v_trace_path = os.path.join(work_dir, f"{name}_verilator.trace")
        run_sim([args.verilator_bin], in_hex, v_hex, v_trace_path, tc, n)
        v_out = read_hex_q23(v_hex)
        v_trace = read_trace(v_trace_path)

        # 3. Icarus Verilog simulation
        i_hex = os.path.join(work_dir, f"{name}_iverilog.hex")
        i_trace_path = os.path.join(work_dir, f"{name}_iverilog.trace")
        run_sim(["vvp", args.iverilog_vvp], in_hex, i_hex, i_trace_path, tc, n)
        i_out = read_hex_q23(i_hex)
        i_trace = read_trace(i_trace_path)

        # Save RTL WAV
        write_wav_24bit(os.path.join(args.out_dir, f"{name}.wav"), v_out)

        # Compare Verilator vs fx_model & Icarus
        v_arr = np.array(v_out, dtype=np.int64)
        fx_arr = np.array(fx_out, dtype=np.int64)
        i_arr = np.array(i_out, dtype=np.int64)

        max_lsb_vs_fx = int(np.max(np.abs(v_arr - fx_arr)))
        max_lsb_vs_iv = int(np.max(np.abs(v_arr - i_arr)))
        trace_match_fx = (v_trace == fx_trace)
        trace_match_iv = (v_trace == i_trace)

        # Compare Verilator vs Faust double reference
        faust_ref = np.fromfile(os.path.join(args.faust_dir, f"{name}.f64"), dtype=np.float64)
        rtl_f64 = v_arr.astype(np.float64) / Q23_SCALE
        err = rtl_f64 - faust_ref
        max_abs_err = float(np.max(np.abs(err)))
        snr_db = compute_snr_db(faust_ref, err)

        # Saturation & wrap-around check
        in_arr = np.array(in_q23, dtype=np.int64)
        sign_flips = int(np.sum((in_arr != 0) & ((in_arr > 0) != (v_arr > 0)) & (v_arr != 0)))
        sat_seen = bool((v_trace["status_end"] >> 2) & 1)
        sat_count = int(v_trace["sat_count_end"])
        if tc["expect_sat"]:
            sat_ok = sat_seen and (sat_count > 0) and (sign_flips == 0)
        else:
            sat_ok = (not sat_seen) and (sat_count == 0) and (sign_flips == 0)

        # Click-free ramp check
        max_ramp_delta = None
        click_ok = True
        if tc["click_check"]:
            max_ramp_delta = float(np.max(np.abs(np.diff(rtl_f64[2411:2673]))))
            click_ok = max_ramp_delta <= MAX_RAMP_STEP_FS

        passed = (
            max_lsb_vs_fx == 0
            and max_lsb_vs_iv == 0
            and trace_match_fx
            and trace_match_iv
            and max_abs_err <= MAX_ERR_BOUND
            and snr_db >= MIN_SNR_DB
            and sat_ok
            and click_ok
        )
        if not passed:
            all_pass = False

        entry = {
            "signal": name,
            "samples": n,
            "max_lsb_verilator_vs_fx": max_lsb_vs_fx,
            "max_lsb_verilator_vs_iverilog": max_lsb_vs_iv,
            "reg_trace_match_fx": trace_match_fx,
            "reg_trace_match_iverilog": trace_match_iv,
            "max_abs_err_vs_faust_double": max_abs_err,
            "snr_db_vs_faust_double": "inf" if math.isinf(snr_db) else round(snr_db, 2),
            "sat_seen": sat_seen,
            "sat_count": sat_count,
            "sign_flips": sign_flips,
            "max_ramp_delta_fs": round(max_ramp_delta, 6) if max_ramp_delta is not None else None,
            "pass": passed,
        }
        results.append(entry)

        snr_str = "inf" if math.isinf(snr_db) else f"{snr_db:.2f}"
        print(
            f"[{'PASS' if passed else 'FAIL'}] {name:20s} "
            f"lsb_fx={max_lsb_vs_fx} lsb_iv={max_lsb_vs_iv} "
            f"max_err={max_abs_err:.3e} snr={snr_str} dB "
            f"sat={sat_count} flips={sign_flips}"
            + (f" ramp_max_step={max_ramp_delta:.5f} (unsmoothed={unsmoothed_step_max_delta:.5f})" if max_ramp_delta is not None else "")
        )

    report = {
        "label": "measured in sim",
        "frozen_bounds": {
            "max_lsb_vs_fx": 0,
            "max_lsb_vs_iverilog": 0,
            "max_abs_err_vs_faust_double": MAX_ERR_BOUND,
            "min_snr_db": MIN_SNR_DB,
            "max_ramp_delta_fs": MAX_RAMP_STEP_FS,
        },
        "contrast_unsmoothed_step_max_delta_fs": round(unsmoothed_step_max_delta, 6),
        "all_pass": all_pass,
        "cases": results,
    }
    with open(args.report, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
        f.write("\n")

    if not all_pass:
        sys.exit(1)


if __name__ == "__main__":
    main()
