#!/usr/bin/env python3
# audio-stack/orchestrator-exsc/tests/run-bt-midi-host-test.py
# End-to-end integration test for BT_MIDI=1 C11 host linked against stub_demod_bt.c.
#
# Copyright (C) 2025-2026 DeMoD LLC
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial

import argparse
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def wait_for_socket(path, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.connect(str(path))
                return s
            except OSError:
                s.close()
        time.sleep(0.02)
    raise RuntimeError(f"timed out waiting for control socket {path}")


def send_cmd(sock, line):
    sock.sendall((line + "\n").encode())
    buf = b""
    while b"\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf += chunk
    return buf.decode().strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--orchestrator", required=True)
    ap.add_argument("--fake-rt", required=True)
    ap.add_argument("--shim", required=True)
    opts = ap.parse_args()

    with tempfile.TemporaryDirectory(prefix="demod-bt-test-") as td:
        work = Path(td)
        sock_path = work / "control.sock"
        bt_log = work / "bt.log"
        env = dict(os.environ)
        env["LD_PRELOAD"] = str(Path(opts.shim).resolve())
        env["DEMOD_FAKE_RT_LOG"] = str(work / "rt.log")
        env["DEMOD_FAKE_RT_CMDS"] = str(work / "rt-cmds.log")
        env["DEMOD_BT_STUB_LOG"] = str(bt_log)

        proc = subprocess.Popen(
            [
                str(Path(opts.orchestrator).resolve()),
                "--rt-binary", str(Path(opts.fake_rt).resolve()),
                "--control-socket", str(sock_path),
                "--rt-core", "2",
                "--bt-midi",
                "--bt-midi-name", "TestGuitar",
            ],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            sock = wait_for_socket(sock_path)
            send_cmd(sock, '{"id":"1","op":"set_bpm","bpm":96.0}')
            send_cmd(sock, '{"id":"2","op":"set_param","slot":0,"idx":0,"value":0.5}')
            send_cmd(sock, '{"id":"3","op":"bypass_fx","slot":0,"on":true}')
            # Allow at least a couple of 10 ms router/BT-MIDI ticks
            time.sleep(0.15)
            sock.close()
        finally:
            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=5)

        if not bt_log.exists():
            print("FAIL: stub bt log was not created")
            return 1
        lines = bt_log.read_text().splitlines()
        if not lines or lines[0] != "start TestGuitar":
            print(f"FAIL: expected 'start TestGuitar', got {lines[:3]}")
            return 1
        if lines[-1] != "stop":
            print(f"FAIL: expected 'stop' at end, got {lines[-3:]}")
            return 1

        required = [
            "send 2 c0 60",    # Tempo 96 BPM -> PC ch 0 = 0x60
            "send 3 b0 00 40", # Slot 0 param 0.5 -> CC #0 ch 0 = 64 (0x40)
            "send 3 b0 7f 7f", # Slot 0 bypassed -> CC #127 ch 0 = 127 (0x7f)
            "send 3 b1 7f 00", # Slot 1 active -> CC #127 ch 1 = 0 (0x00)
        ]
        for req in required:
            if req not in lines:
                print(f"FAIL: missing {req!r} in bt log:\n" + "\n".join(lines))
                return 1

        print(f"bt-midi-host-test: PASS ({len(lines)} stub events: start, MIDI wire msgs, stop)")
        return 0


if __name__ == "__main__":
    sys.exit(main())
