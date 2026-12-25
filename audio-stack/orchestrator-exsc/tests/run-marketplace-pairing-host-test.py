#!/usr/bin/env python3
# audio-stack/orchestrator-exsc/tests/run-marketplace-pairing-host-test.py
# End-to-end C11 host test for Marketplace pairing-code & qrencode helpers.
#
# Copyright (C) 2025-2026 DeMoD LLC
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial

import argparse
import http.server
import json
import os
import signal
import socketserver
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path


class StubBridgeHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        routes = {
            "/v1/pairing/status": {"pairing": {"active": False}},
            "/v1/capabilities": {"effects": True},
            "/v1/slots": {"slots": []},
            "/v1/events?limit=24": {"events": []},
            "/v1/effects/manifest": {"installed": []},
        }
        body = json.dumps(routes.get(self.path, {})).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def read_mkt_shm(shm_name):
    p = Path("/dev/shm") / shm_name.lstrip("/")
    if not p.exists():
        return None
    raw = p.read_bytes()
    if len(raw) < 16:
        return None
    gen, ptype, plen, _res = struct.unpack_from("<IIII", raw, 0)
    if gen == 0 or (gen & 1) != 0 or plen == 0 or 16 + plen > len(raw):
        return None
    seq = gen // 2
    return seq, ptype, json.loads(raw[16:16 + plen].decode("utf-8"))


def wait_for_shm_seq(shm_name, min_seq=1, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        res = read_mkt_shm(shm_name)
        if res is not None and res[0] >= min_seq:
            return res
        time.sleep(0.03)
    raise RuntimeError(f"timed out waiting for {shm_name} seq >= {min_seq}")


def write_script(path, body):
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def run_case(opts, work, bridge_url, shm_name, pair_bin, qr_bin, min_seq=1):
    env = dict(os.environ)
    env["LD_PRELOAD"] = str(Path(opts.shim).resolve())
    env["DEMOD_FAKE_RT_LOG"] = str(work / "rt.log")
    env["DEMOD_FAKE_RT_CMDS"] = str(work / "rt-cmds.log")

    cmd = [
        str(Path(opts.orchestrator).resolve()),
        "--rt-binary", str(Path(opts.fake_rt).resolve()),
        "--control-socket", str(work / "control.sock"),
        "--rt-core", "2",
        "--marketplace",
        "--marketplace-bridge-url", bridge_url,
        "--marketplace-shm-name", shm_name,
        "--marketplace-poll-ms", "150",
        "--marketplace-pairing-code-bin", str(pair_bin),
        "--marketplace-pairing-code-file", str(work / "pairing-code.json"),
        "--marketplace-pairing-ttl-sec", "120",
    ]
    if qr_bin is not None:
        cmd += ["--marketplace-qrencode-bin", str(qr_bin)]

    proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        seq, ptype, payload = wait_for_shm_seq(shm_name, min_seq=min_seq)
    finally:
        proc.send_signal(signal.SIGTERM)
        try:
            out, err = proc.communicate(timeout=5.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, err = proc.communicate()
    return seq, ptype, payload, err.decode("utf-8", errors="replace")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--orchestrator", required=True)
    ap.add_argument("--fake-rt", required=True)
    ap.add_argument("--shim", required=True)
    opts = ap.parse_args()

    srv = socketserver.TCPServer(("127.0.0.1", 0), StubBridgeHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    bridge_url = f"http://127.0.0.1:{port}"
    pid = os.getpid()

    try:
        # Case 1: Successful pairing-code + qrencode + caching across 2 poll cycles
        with tempfile.TemporaryDirectory(prefix="demod-mkt-pair-") as td:
            work = Path(td)
            pair_log = work / "pair.args"
            qr_log = work / "qr.args"
            pair_bin = work / "stub-pairing-code"
            qr_bin = work / "stub-qrencode"
            write_script(pair_bin, f"""#!/bin/sh
printf '%s\n' "$*" >> "{pair_log}"
echo "654321"
""")
            write_script(qr_bin, f"""#!/bin/sh
printf '%s\n' "$*" >> "{qr_log}"
printf '  ####  \n##    ##\n  ####  \n'
""")
            shm = f"/demod-mkt-pair-ok-{pid}"
            seq, ptype, pay, err = run_case(opts, work, bridge_url, shm, pair_bin, qr_bin, min_seq=2)
            assert ptype == 4, f"expected payload type 4, got {ptype}"
            assert pay["mode"] == "online", f"expected online, got {pay}"
            exp_uri = f"demod://pair?bridge=http%3A%2F%2F127.0.0.1%3A{port}&code=654321"
            assert pay["pairing"]["code"] == "654321", pay["pairing"]
            assert pay["pairing"]["uri"] == exp_uri, pay["pairing"]
            assert pay["pairing"]["qr"] == {
                "format": "matrix-v1",
                "modules": ["0110", "1001", "0110"],
            }, pay["pairing"]
            pair_calls = pair_log.read_text().splitlines()
            qr_calls = qr_log.read_text().splitlines()
            assert len(pair_calls) == 1, f"expected cached pairing code (1 call), got {pair_calls}"
            assert pair_calls[0] == f"--code-file {work / 'pairing-code.json'} --ttl-seconds 120 --digits 6", pair_calls
            assert len(qr_calls) == 1, f"expected 1 qrencode call, got {qr_calls}"
            assert qr_calls[0] == f"-t ASCII -m 1 {exp_uri}", qr_calls

        # Case 2: pairing-code exits non-zero -> logs error, still publishes online with null code
        with tempfile.TemporaryDirectory(prefix="demod-mkt-pair-err-") as td:
            work = Path(td)
            pair_bin = work / "stub-pairing-fail"
            write_script(pair_bin, """#!/bin/sh
echo "boom detail" >&2
exit 7
""")
            shm = f"/demod-mkt-pair-err-{pid}"
            seq, ptype, pay, err = run_case(opts, work, bridge_url, shm, pair_bin, None, min_seq=1)
            assert ptype == 4 and pay["mode"] == "online", pay
            assert pay["pairing"]["code"] is None and pay["pairing"]["uri"] is None, pay["pairing"]
            assert "qr" not in pay["pairing"], pay["pairing"]
            assert "[marketplace] pairing-code exited 7: boom detail" in err, err

        # Case 3: qrencode exits non-zero -> keeps code+uri, omits qr, logs error
        with tempfile.TemporaryDirectory(prefix="demod-mkt-qr-err-") as td:
            work = Path(td)
            pair_bin = work / "stub-pairing-ok"
            qr_bin = work / "stub-qr-fail"
            write_script(pair_bin, "#!/bin/sh\necho 112233\n")
            write_script(qr_bin, "#!/bin/sh\necho qr-err >&2\nexit 3\n")
            shm = f"/demod-mkt-qr-err-{pid}"
            seq, ptype, pay, err = run_case(opts, work, bridge_url, shm, pair_bin, qr_bin, min_seq=1)
            assert ptype == 4 and pay["pairing"]["code"] == "112233", pay
            assert "qr" not in pay["pairing"], pay["pairing"]
            assert "[marketplace] qrencode exited 3: qr-err" in err, err

        # Case 4: missing pairing-code binary -> logs ENOENT, still publishes online
        with tempfile.TemporaryDirectory(prefix="demod-mkt-enoent-") as td:
            work = Path(td)
            shm = f"/demod-mkt-enoent-{pid}"
            seq, ptype, pay, err = run_case(opts, work, bridge_url, shm, work / "no-such-bin", None, min_seq=1)
            assert ptype == 4 and pay["mode"] == "online", pay
            assert pay["pairing"]["code"] is None, pay["pairing"]
            assert "[marketplace] pairing-code mint failed:" in err, err

        print("marketplace-pairing-host-test: 4/4 cases PASS")
    finally:
        srv.shutdown()
        srv.server_close()

    return 0


if __name__ == "__main__":
    sys.exit(main())
