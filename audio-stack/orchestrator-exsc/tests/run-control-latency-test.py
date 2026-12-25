#!/usr/bin/env python3
# Copyright (C) 2025-2026 DeMoD LLC
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
"""Control-socket round-trip latency harness under continuous 48 kHz evt-ring load.

Spawns demod-orchestrator-exsc with fake_rt pushing continuous 48 kHz audio
(and framed events) into /demod-audio-evt, then measures JSON-lines control
round-trip latency (min / p50 / p95 / p99 / max) for alternating ping and
get_health requests, and verifies Ulation still detects the 440 Hz tone.
"""

import argparse
import json
import os
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import time


def pct(sorted_vals, p):
    if not sorted_vals:
        return 0.0
    idx = int(round((p / 100.0) * (len(sorted_vals) - 1)))
    idx = max(0, min(len(sorted_vals) - 1, idx))
    return sorted_vals[idx]


def send_req(sock, buf, obj, timeout_s):
    sock.settimeout(timeout_s)
    t0 = time.monotonic()
    sock.sendall((json.dumps(obj, separators=(",", ":")) + "\n").encode("utf-8"))
    while b"\n" not in buf[0]:
        chunk = sock.recv(4096)
        if not chunk:
            raise RuntimeError("control socket closed unexpectedly")
        buf[0] += chunk
    line, buf[0] = buf[0].split(b"\n", 1)
    dt_ms = (time.monotonic() - t0) * 1000.0
    return dt_ms, json.loads(line.decode("utf-8"))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--orchestrator", required=True,
                    help="Orchestrator command (may include wrapper, e.g. 'qemu-riscv64 build/demod-orchestrator-exsc.riscv64')")
    ap.add_argument("--fake-rt", required=True, help="Path to fake_rt binary")
    ap.add_argument("--shim", default="", help="Optional LD_PRELOAD rt_priv_shim.so (host x86-64 only)")
    ap.add_argument("--rt-core", type=int, default=0, help="--rt-core passed to orchestrator")
    ap.add_argument("--rt-priority", type=int, default=-1, help="--rt-priority passed to orchestrator (-1 = omit)")
    ap.add_argument("--shm-dump", default="", help="Path to shm_dump binary for --check-pitch")
    ap.add_argument("--tone-rate", type=int, default=48000, help="fake_rt audio sample rate (samples/s)")
    ap.add_argument("--tone-hz", type=float, default=440.0, help="fake_rt sine frequency (Hz)")
    ap.add_argument("--requests", type=int, default=40, help="Number of control requests to time")
    ap.add_argument("--interval-ms", type=float, default=20.0, help="Delay between requests (ms)")
    ap.add_argument("--warmup-ms", type=float, default=400.0, help="Warmup time under load before timing (ms)")
    ap.add_argument("--timeout-s", type=float, default=15.0, help="Per-request socket timeout (s)")
    ap.add_argument("--max-p99-ms", type=float, default=0.0, help="Fail if p99 exceeds this (ms); 0 disables")
    ap.add_argument("--max-max-ms", type=float, default=0.0, help="Fail if max exceeds this (ms); 0 disables")
    ap.add_argument("--check-pitch", action="store_true", help="Verify get_state reports ~440 Hz pitch detection")
    args = ap.parse_args()

    work = tempfile.mkdtemp(prefix="demod-lat-")
    sock_path = os.path.join(work, "control.sock")
    log_path = os.path.join(work, "orch.log")
    rt_log = os.path.join(work, "rt.log")
    cmd_log = os.path.join(work, "cmd.log")

    env = os.environ.copy()
    env["FAKE_RT_LOG"] = rt_log
    env["FAKE_RT_CMD_LOG"] = cmd_log
    env["FAKE_RT_CALLBACKS"] = "count"
    env["FAKE_RT_TONE_HZ"] = str(args.tone_hz)
    env["FAKE_RT_TONE_RATE"] = str(args.tone_rate)
    env["FAKE_RT_EVENTS"] = "1"
    if args.shim:
        env["LD_PRELOAD"] = args.shim

    cmd = shlex.split(args.orchestrator) + [
        "--rt-binary", args.fake_rt,
        "--control-socket", sock_path,
        "--rt-core", str(args.rt_core),
    ]
    if args.rt_priority >= 0:
        cmd += ["--rt-priority", str(args.rt_priority)]

    log_f = open(log_path, "wb")
    proc = subprocess.Popen(cmd, stdout=log_f, stderr=subprocess.STDOUT, env=env)
    sock = None
    try:
        # Wait for control socket
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"orchestrator exited early with rc={proc.returncode}")
            if os.path.exists(sock_path):
                try:
                    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    s.connect(sock_path)
                    sock = s
                    break
                except OSError:
                    s.close()
            time.sleep(0.02)
        if sock is None:
            raise RuntimeError("timed out waiting for control socket")

        buf = [b""]
        # Wait for demod-rt to be running
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            _, rep = send_req(sock, buf, {"id": "w", "op": "get_health"}, args.timeout_s)
            if rep.get("ok") and rep.get("data", {}).get("alive"):
                break
            time.sleep(0.05)

        # Warm up so evt_ring is continuously fed and YIN is active
        time.sleep(args.warmup_ms / 1000.0)

        latencies = []
        for i in range(args.requests):
            op = "ping" if (i % 2 == 0) else "get_health"
            dt_ms, rep = send_req(sock, buf, {"id": f"r{i}", "op": op}, args.timeout_s)
            if not rep.get("ok"):
                raise RuntimeError(f"request {i} ({op}) failed: {rep}")
            latencies.append(dt_ms)
            if args.interval_ms > 0 and i + 1 < args.requests:
                time.sleep(args.interval_ms / 1000.0)

        pitch_hz = 0.0
        pitch_conf = 0.0
        midi_note = -1
        if args.check_pitch:
            if not args.shm_dump:
                raise RuntimeError("--check-pitch requires --shm-dump")
            out = subprocess.check_output([args.shm_dump, "snapshot"], text=True)
            for tok in out.split():
                if tok.startswith("pitch_hz="):
                    pitch_hz = float(tok.split("=", 1)[1])
                elif tok.startswith("pitch_confidence="):
                    pitch_conf = float(tok.split("=", 1)[1])
                elif tok.startswith("midi_note="):
                    midi_note = int(tok.split("=", 1)[1])

        s_lat = sorted(latencies)
        mn = s_lat[0]
        p50 = pct(s_lat, 50)
        p95 = pct(s_lat, 95)
        p99 = pct(s_lat, 99)
        mx = s_lat[-1]
        print(
            f"control-latency n={len(s_lat)} tone_rate={args.tone_rate}Hz: "
            f"min={mn:.2f}ms p50={p50:.2f}ms p95={p95:.2f}ms p99={p99:.2f}ms max={mx:.2f}ms"
        )
        if args.check_pitch:
            print(f"pitch-check: pitch_hz={pitch_hz:.2f} conf={pitch_conf:.4f} midi={midi_note}")
            if not (abs(pitch_hz - args.tone_hz) < 5.0 and pitch_conf > 0.8 and midi_note == 69):
                print("FAIL: pitch detection did not lock onto 440 Hz!", file=sys.stderr)
                return 1

        failed = False
        if args.max_p99_ms > 0 and p99 > args.max_p99_ms:
            print(f"FAIL: p99 {p99:.2f}ms > limit {args.max_p99_ms:.2f}ms", file=sys.stderr)
            failed = True
        if args.max_max_ms > 0 and mx > args.max_max_ms:
            print(f"FAIL: max {mx:.2f}ms > limit {args.max_max_ms:.2f}ms", file=sys.stderr)
            failed = True
        return 1 if failed else 0
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        if proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2.0)
        log_f.close()
        if proc.returncode not in (0, None):
            try:
                sys.stderr.write(open(log_path, "r", errors="replace").read())
            except OSError:
                pass
        for p in (sock_path, log_path, rt_log, cmd_log):
            try:
                os.unlink(p)
            except OSError:
                pass
        try:
            os.rmdir(work)
        except OSError:
            pass


if __name__ == "__main__":
    sys.exit(main())
