#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2025-2026 DeMoD LLC
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
"""
Automated Renode + Verilator DPI co-simulation runner for:
  - Phase 5: End-to-end knob control over the unmodified DeMoD AF_UNIX
             control socket (src/ipc/demod_control.c -> control_bridge.py ->
             Renode PolarFire SoC MMUART1 -> bare-metal e51 firmware ->
             APB3 FIC3 0x4000_0000 -> Verilated demod_gain_apb).
  - Phase 6: Mid-stream RISC-V CPU stall (e51 IsHalted true) demonstrating
             uninterrupted FPGA audio streaming, bit-exact sample continuity,
             and clean recovery on resume.
"""

import argparse
import json
import math
import os
import re
import socket
import struct
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple

SR = 48000
Q23_MIN = -(1 << 23)
Q23_MAX = (1 << 23) - 1
Q23_SCALE = float(1 << 23)
Q20_ONE = 1 << 20
GAIN_UNITY = 0x100000
DEFAULT_RAMP_STEP = 0x001000
MAX_ERR_BOUND = 2.0 ** -20
MIN_SNR_DB = 100.0
MAX_RAMP_STEP_FS = 0.070


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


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


def write_wav_24bit(path: str, samples_q23: List[int], sr: int = SR) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    n = len(samples_q23)
    data = bytearray(n * 3)
    for i, s in enumerate(samples_q23):
        v = max(Q23_MIN, min(Q23_MAX, s))
        if v < 0:
            v += 1 << 24
        data[3 * i + 0] = v & 0xFF
        data[3 * i + 1] = (v >> 8) & 0xFF
        data[3 * i + 2] = (v >> 16) & 0xFF
    byte_rate = sr * 3
    block_align = 3
    data_size = len(data)
    riff_size = 36 + data_size
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", riff_size, b"WAVE",
        b"fmt ", 16, 1, 1, sr, byte_rate, block_align, 24,
        b"data", data_size,
    )
    with open(path, "wb") as f:
        f.write(header)
        f.write(data)


def parse_trace(trace_path: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    commits: List[Dict[str, Any]] = []
    controls: List[Dict[str, Any]] = []
    with open(trace_path, "r", encoding="ascii") as f:
        for line in f:
            parts = line.strip().split()
            if not parts:
                continue
            kv = {}
            for p in parts[1:]:
                if "=" in p:
                    k, v = p.split("=", 1)
                    kv[k] = v
            if parts[0] == "COMMIT":
                commits.append({
                    "sample": int(kv["sample"]),
                    "gain": int(kv["gain"], 16),
                    "ramp": int(kv["ramp"], 16),
                    "time_ns": kv.get("time_ns", ""),
                })
            elif parts[0] == "CONTROL":
                controls.append({
                    "sample": int(kv["sample"]),
                    "val": int(kv["val"], 16),
                    "time_ns": kv.get("time_ns", ""),
                })
    return commits, controls


def run_multi_event_fx_model(
    in_loop: List[int],
    n_samples: int,
    commits: List[Dict[str, Any]],
) -> Tuple[List[int], List[float]]:
    """Bit-exact Q1.23/Q4.20 fixed-point model + ideal double reference for multi-commit streams."""
    by_sample: Dict[int, List[Dict[str, Any]]] = {}
    for c in commits:
        by_sample.setdefault(c["sample"], []).append(c)

    target_gain = GAIN_UNITY
    active_ramp_step = DEFAULT_RAMP_STEP
    active_gain = GAIN_UNITY

    out_fx: List[int] = []
    out_dbl: List[float] = []
    in_len = len(in_loop)

    for i in range(n_samples):
        x = in_loop[i % in_len]
        if i in by_sample:
            ev = by_sample[i][-1]
            target_gain = ev["gain"] & 0xFFFFFF
            active_ramp_step = ev["ramp"] & 0xFFFFFF

        if active_ramp_step == 0:
            next_gain = target_gain
        elif active_gain < target_gain:
            if (target_gain - active_gain) <= active_ramp_step:
                next_gain = target_gain
            else:
                next_gain = active_gain + active_ramp_step
        elif active_gain > target_gain:
            if (active_gain - target_gain) <= active_ramp_step:
                next_gain = target_gain
            else:
                next_gain = active_gain - active_ramp_step
        else:
            next_gain = active_gain

        active_gain = next_gain

        prod = x * next_gain
        shifted = (prod + (1 << 19)) >> 20
        if shifted > Q23_MAX:
            y = Q23_MAX
        elif shifted < Q23_MIN:
            y = Q23_MIN
        else:
            y = shifted
        out_fx.append(y)

        # Ideal double-precision reference using the exact ramp gain trajectory
        xf = x / Q23_SCALE
        gf = next_gain / float(Q20_ONE)
        yf = max(-1.0, min(1.0, xf * gf))
        out_dbl.append(yf)

    return out_fx, out_dbl


class RenodeMonitor:
    ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")

    def __init__(self, host: str, port: int) -> None:
        self.sock: Optional[socket.socket] = None
        last_err: Optional[Exception] = None
        for _ in range(80):
            try:
                s = socket.create_connection((host, port), timeout=5.0)
                s.settimeout(5.0)
                self.sock = s
                break
            except OSError as exc:
                last_err = exc
                time.sleep(0.25)
        if self.sock is None:
            raise RuntimeError(f"Could not connect to Renode monitor on {host}:{port}: {last_err}")
        self._drain_until_prompt(timeout=15.0)

    def _clean(self, raw: bytes) -> str:
        # Strip telnet IAC sequences and ANSI CSI escapes
        out = bytearray()
        i = 0
        n = len(raw)
        while i < n:
            b = raw[i]
            if b == 0xFF and i + 2 < n:
                i += 3
                continue
            out.append(b)
            i += 1
        s = out.decode("utf-8", errors="replace")
        return self.ANSI_RE.sub("", s)

    def _drain_until_prompt(self, timeout: float = 15.0) -> str:
        assert self.sock is not None
        buf = b""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            rem = max(0.05, deadline - time.monotonic())
            self.sock.settimeout(rem)
            try:
                chunk = self.sock.recv(4096)
            except socket.timeout:
                break
            if not chunk:
                break
            buf += chunk
            cleaned = self._clean(buf)
            if "(monitor) " in cleaned or "(machine-0) " in cleaned:
                return cleaned
        return self._clean(buf)

    def cmd(self, text: str, timeout: float = 15.0) -> str:
        assert self.sock is not None
        self.sock.sendall((text.strip() + "\n").encode("utf-8"))
        return self._drain_until_prompt(timeout=timeout)

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None


def run_ctl(ctl_bin: str, sock_path: str, args: List[str], timeout: float = 5.0) -> Tuple[int, str]:
    env = os.environ.copy()
    env["DEMOD_CONTROL_SOCK"] = sock_path
    proc = subprocess.run(
        [ctl_bin] + args,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def get_health(ctl_bin: str, sock_path: str) -> Tuple[int, Dict[str, Any]]:
    rc, out = run_ctl(ctl_bin, sock_path, ["raw", '{"v":1,"id":"h","op":"get_health"}'])
    try:
        return rc, json.loads(out)
    except json.JSONDecodeError:
        return rc, {"raw": out}


def wait_for_samples(trace_path: str, target_samples: int, timeout: float = 30.0) -> int:
    deadline = time.monotonic() + timeout
    last = 0
    while time.monotonic() < deadline:
        if os.path.exists(trace_path):
            with open(trace_path, "r", encoding="ascii") as f:
                for line in f:
                    if line.startswith("PROGRESS "):
                        for p in line.split()[1:]:
                            if p.startswith("sample="):
                                last = int(p.split("=", 1)[1])
        if last >= target_samples:
            return last
        time.sleep(0.15)
    return last


def run_session(args: argparse.Namespace) -> Dict[str, Any]:
    os.makedirs(args.out_dir, exist_ok=True)
    tmp_dir = args.tmp_dir or args.out_dir
    os.makedirs(tmp_dir, exist_ok=True)
    mon_port = find_free_port()
    uart_port = find_free_port()
    sock_path = os.path.join(tempfile.gettempdir(), f"demod-fpga-{args.mode}-{os.getpid()}.sock")

    out_hex = os.path.join(tmp_dir, f"{args.mode}.hex")
    out_wav = os.path.join(args.out_dir, f"{args.mode}.wav")
    trace_log = os.path.join(args.out_dir, f"{args.mode}_trace.log")
    renode_log = os.path.join(tmp_dir, f"{args.mode}_renode.log")
    hdl_log = os.path.join(tmp_dir, f"{args.mode}_hdl.log")
    bridge_log = os.path.join(tmp_dir, f"{args.mode}_bridge.log")

    for p in (out_hex, trace_log, sock_path):
        if os.path.exists(p):
            os.unlink(p)

    renode_f = open(renode_log, "w", encoding="utf-8")
    hdl_f = open(hdl_log, "w", encoding="utf-8")
    bridge_f = open(bridge_log, "w", encoding="utf-8")

    renode_proc: Optional[subprocess.Popen[Any]] = None
    hdl_proc: Optional[subprocess.Popen[Any]] = None
    bridge_proc: Optional[subprocess.Popen[Any]] = None
    mon: Optional[RenodeMonitor] = None

    events_log: List[Dict[str, Any]] = []

    try:
        renode_proc = subprocess.Popen(
            ["renode", "--disable-xwt", "--plain", "--port", str(mon_port)],
            stdout=renode_f,
            stderr=subprocess.STDOUT,
        )
        mon = RenodeMonitor("127.0.0.1", mon_port)

        mon.cmd("using sysbus")
        mon.cmd("mach create")
        mon.cmd(f"machine LoadPlatformDescription @{os.path.abspath(args.repl)}")
        mon.cmd("showAnalyzer mmuart0 Antmicro.Renode.Analyzers.LoggingUartAnalyzer")
        mon.cmd(f'emulation CreateServerSocketTerminal {uart_port} "uart1_term" false')
        mon.cmd("connector Connect mmuart1 uart1_term")
        mon.cmd(f"sysbus LoadELF @{os.path.abspath(args.firmware)}")
        mon.cmd("e51 PC 0x80000000")
        mon.cmd("u54_1 IsHalted true")
        mon.cmd("u54_2 IsHalted true")
        mon.cmd("u54_3 IsHalted true")
        mon.cmd("u54_4 IsHalted true")

        conn_out = mon.cmd("fpga ConnectionParameters")
        m = re.search(r"(\d+)\s+(\d+)\s+([0-9.]+)", conn_out)
        if not m:
            raise RuntimeError(f"Could not parse fpga ConnectionParameters: {conn_out!r}")
        rx_port, tx_port, host_ip = m.group(1), m.group(2), m.group(3)

        hdl_proc = subprocess.Popen(
            [
                os.path.abspath(args.verilator_bin),
                f"+RENODE_RECEIVER_PORT={rx_port}",
                f"+RENODE_SENDER_PORT={tx_port}",
                f"+RENODE_ADDRESS={host_ip}",
                f"+INPUT_HEX={os.path.abspath(args.input_hex)}",
                f"+OUTPUT_HEX={os.path.abspath(out_hex)}",
                f"+TRACE_LOG={os.path.abspath(trace_log)}",
            ],
            stdout=hdl_f,
            stderr=subprocess.STDOUT,
        )

        mon.cmd("fpga Connect")
        mon.cmd("start")

        bridge_proc = subprocess.Popen(
            [
                sys.executable,
                os.path.abspath(args.bridge),
                "--sock", sock_path,
                "--uart-host", "127.0.0.1",
                "--uart-port", str(uart_port),
                "--ramp-step", "0x00000C00",
                "--uart-timeout", "0.8",
            ],
            stdout=bridge_f,
            stderr=subprocess.STDOUT,
        )

        # Wait for bridge socket to appear
        for _ in range(40):
            if os.path.exists(sock_path):
                break
            time.sleep(0.1)
        if not os.path.exists(sock_path):
            raise RuntimeError("control_bridge.py did not create control socket")

        # Initial ping + health check via unmodified src/ipc/demod_control.c
        time.sleep(0.4)
        rc, ping_out = run_ctl(args.ctl_cli, sock_path, ["raw", '{"v":1,"id":"p0","op":"ping"}'])
        events_log.append({"step": "ping_init", "rc": rc, "reply": ping_out})
        if rc != 0:
            raise RuntimeError(f"Initial ping failed: rc={rc} out={ping_out}")

        rc, h0 = get_health(args.ctl_cli, sock_path)
        events_log.append({"step": "health_init", "rc": rc, "reply": h0})
        if rc != 0 or not h0.get("ok"):
            raise RuntimeError(f"Initial get_health failed: {h0}")

        report: Dict[str, Any] = {
            "mode": args.mode,
            "label": "measured in sim",
            "events": events_log,
        }

        if args.mode == "phase5":
            # 1) Set initial gain = 0.25 via demod_control_set_param(0, 0, 0.25)
            rc, out = run_ctl(args.ctl_cli, sock_path, ["set_param", "0", "0", "0.25"])
            events_log.append({"step": "set_param_0.25", "rc": rc, "reply": out})
            if rc != 0:
                raise RuntimeError(f"set_param 0.25 failed: {out}")

            wait_for_samples(trace_log, 2500, timeout=20.0)

            # 2) Ramp gain 0.25 -> 1.0 via demod_control_set_param(0, 0, 1.0)
            rc, out = run_ctl(args.ctl_cli, sock_path, ["set_param", "0", "0", "1.0"])
            events_log.append({"step": "set_param_1.0", "rc": rc, "reply": out})
            if rc != 0:
                raise RuntimeError(f"set_param 1.0 failed: {out}")

            wait_for_samples(trace_log, 6500, timeout=25.0)

            # 3) Ramp gain 1.0 -> 0.5 via demod_control_set_param(0, 0, 0.5)
            rc, out = run_ctl(args.ctl_cli, sock_path, ["set_param", "0", "0", "0.5"])
            events_log.append({"step": "set_param_0.5", "rc": rc, "reply": out})
            if rc != 0:
                raise RuntimeError(f"set_param 0.5 failed: {out}")

            wait_for_samples(trace_log, 9600, timeout=25.0)

            rc, h_end = get_health(args.ctl_cli, sock_path)
            events_log.append({"step": "health_end", "rc": rc, "reply": h_end})

        elif args.mode == "phase6":
            # 1) Pre-stall: set gain = 0.5
            rc, out = run_ctl(args.ctl_cli, sock_path, ["set_param", "0", "0", "0.5"])
            events_log.append({"step": "pre_stall_set_0.5", "rc": rc, "reply": out})
            if rc != 0:
                raise RuntimeError(f"pre-stall set_param 0.5 failed: {out}")

            wait_for_samples(trace_log, 2500, timeout=20.0)
            rc, h_pre = get_health(args.ctl_cli, sock_path)
            events_log.append({"step": "health_pre_stall", "rc": rc, "reply": h_pre})
            sc_before = int(h_pre["data"]["fpga"]["sample_count"])

            # 2) STALL: halt e51 RISC-V hart while emulation + FPGA clock continue
            mon.cmd("e51 IsHalted true")
            halted_check = mon.cmd("e51 IsHalted")
            events_log.append({"step": "cpu_halted", "monitor": halted_check.strip()})

            # Confirm control path is unresponsive while CPU is stalled
            rc_stalled, out_stalled = run_ctl(
                args.ctl_cli, sock_path, ["raw", '{"v":1,"id":"p_stall","op":"ping"}'], timeout=3.0
            )
            events_log.append({"step": "ping_while_stalled", "rc": rc_stalled, "reply": out_stalled})

            # Let FPGA stream >= 5500 samples (~115 ms at 48 kHz) while CPU is completely halted
            target_during_stall = sc_before + 5500
            reached_stall = wait_for_samples(trace_log, target_during_stall, timeout=35.0)
            events_log.append({"step": "stall_span_reached", "target": target_during_stall, "reached": reached_stall})

            # 3) RESUME: unhalt e51
            mon.cmd("e51 IsHalted false")
            resumed_check = mon.cmd("e51 IsHalted")
            events_log.append({"step": "cpu_resumed", "monitor": resumed_check.strip()})

            time.sleep(0.4)
            rc, h_post = get_health(args.ctl_cli, sock_path)
            events_log.append({"step": "health_post_resume", "rc": rc, "reply": h_post})
            if rc != 0 or not h_post.get("ok"):
                raise RuntimeError(f"post-resume get_health failed: {h_post}")
            sc_after = int(h_post["data"]["fpga"]["sample_count"])

            # 4) Apply new knob change post-resume: 0.5 -> 1.0
            rc, out = run_ctl(args.ctl_cli, sock_path, ["set_param", "0", "0", "1.0"])
            events_log.append({"step": "post_resume_set_1.0", "rc": rc, "reply": out})
            if rc != 0:
                raise RuntimeError(f"post-resume set_param 1.0 failed: {out}")

            wait_for_samples(trace_log, sc_after + 3000, timeout=25.0)
            rc, h_end = get_health(args.ctl_cli, sock_path)
            events_log.append({"step": "health_end", "rc": rc, "reply": h_end})
            if rc != 0 or h_end["data"]["fpga"]["active_gain_q20"] != GAIN_UNITY:
                raise RuntimeError(f"post-resume gain did not settle to 1.0: {h_end}")

            report["stall_metrics"] = {
                "sc_before_halt": sc_before,
                "sc_after_resume": sc_after,
                "samples_processed_during_stall": sc_after - sc_before,
                "stall_duration_ms": round((sc_after - sc_before) * 1000.0 / SR, 2),
                "ping_while_stalled_rc": rc_stalled,
            }

        # Clean shutdown so Verilator flushes OUTPUT_HEX and TRACE_LOG
        mon.cmd("pause")
        mon.cmd("quit")
        hdl_proc.wait(timeout=10.0)
        renode_proc.wait(timeout=10.0)

    finally:
        if mon is not None:
            mon.close()
        for proc in (bridge_proc, hdl_proc, renode_proc):
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
        for f in (renode_f, hdl_f, bridge_f):
            f.close()
        if os.path.exists(sock_path):
            try:
                os.unlink(sock_path)
            except OSError:
                pass

    # Verify output WAV against bit-exact fixed-point model & frozen TOLERANCE.md
    in_loop = read_hex_q23(args.input_hex)
    out_rtl = read_hex_q23(out_hex)
    commits, controls = parse_trace(trace_log)
    write_wav_24bit(out_wav, out_rtl, SR)

    out_fx, out_dbl = run_multi_event_fx_model(in_loop, len(out_rtl), commits)
    max_lsb_diff = max((abs(a - b) for a, b in zip(out_rtl, out_fx)), default=0)

    abs_errs = [abs((r / Q23_SCALE) - d) for r, d in zip(out_rtl, out_dbl)]
    max_abs_err = max(abs_errs) if abs_errs else 0.0
    sig_pow = sum(d * d for d in out_dbl)
    err_pow = sum(((r / Q23_SCALE) - d) ** 2 for r, d in zip(out_rtl, out_dbl))
    snr_db = 10.0 * math.log10(sig_pow / err_pow) if err_pow > 0 else float("inf")

    # Click-free ramp check around every COMMIT window
    ramp_checks = []
    for c in commits:
        s0 = max(1, c["sample"] - 1)
        s1 = min(len(out_rtl) - 1, c["sample"] + 300)
        max_step = max(abs(out_rtl[i] - out_rtl[i - 1]) / Q23_SCALE for i in range(s0, s1 + 1)) if s1 >= s0 else 0.0
        ramp_checks.append({
            "commit_sample": c["sample"],
            "gain_q20": f"0x{c['gain']:06x}",
            "ramp_q20": f"0x{c['ramp']:06x}",
            "max_step_fs": round(max_step, 6),
            "click_free_pass": max_step <= MAX_RAMP_STEP_FS,
        })

    passed = (
        len(out_rtl) >= 9000
        and len(commits) >= (3 if args.mode == "phase5" else 2)
        and max_lsb_diff == 0
        and max_abs_err <= MAX_ERR_BOUND
        and snr_db >= MIN_SNR_DB
        and all(r["click_free_pass"] for r in ramp_checks)
    )

    if args.mode == "phase6":
        sm = report["stall_metrics"]
        s_lo = max(1, sm["sc_before_halt"])
        s_hi = min(len(out_rtl) - 1, sm["sc_after_resume"])
        stall_lsb = max((abs(out_rtl[i] - out_fx[i]) for i in range(s_lo, s_hi + 1)), default=0)
        stall_max_step = max((abs(out_rtl[i] - out_rtl[i - 1]) / Q23_SCALE for i in range(s_lo, s_hi + 1)), default=0.0)
        sm["stall_window_lsb_diff"] = stall_lsb
        sm["stall_window_max_step_fs"] = round(stall_max_step, 6)
        passed = (
            passed
            and sm["samples_processed_during_stall"] >= 4800
            and sm["ping_while_stalled_rc"] != 0
            and stall_lsb == 0
            and stall_max_step <= 0.040  # gain=0.5 on 0.5 FS 1 kHz sine -> theoretical max step 0.03273 FS
        )

    report.update({
        "samples": len(out_rtl),
        "duration_s": round(len(out_rtl) / float(SR), 4),
        "commits": commits,
        "controls": controls,
        "max_lsb_diff_vs_fx": max_lsb_diff,
        "max_abs_err_vs_double": max_abs_err,
        "snr_db_vs_double": round(snr_db, 2),
        "ramp_checks": ramp_checks,
        "wav_path": out_wav,
        "pass": passed,
    })

    report_path = os.path.join(args.out_dir, f"{args.mode}_report.json")
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    print(json.dumps(report, indent=2))
    if not passed:
        sys.exit(1)
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description="Run Phase 5 / Phase 6 Renode + Verilator co-simulation")
    ap.add_argument("--mode", choices=["phase5", "phase6"], required=True)
    ap.add_argument("--repl", required=True)
    ap.add_argument("--firmware", required=True)
    ap.add_argument("--verilator-bin", required=True)
    ap.add_argument("--bridge", required=True)
    ap.add_argument("--ctl-cli", required=True)
    ap.add_argument("--input-hex", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--tmp-dir", default=None)
    args = ap.parse_args()
    run_session(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
