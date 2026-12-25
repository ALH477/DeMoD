#!/usr/bin/env python3
# audio-stack/orchestrator-exsc/tests/run-marketplace-tests.py
# Deterministic host-less test suite for pure-Exsecutor Marketplace module.
#
# Copyright (C) 2025-2026 DeMoD LLC
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial

import argparse
import json
import shlex
import subprocess
import sys


def run_bin(cmd, lines):
    inp = "\n".join(lines) + "\n"
    p = subprocess.run(cmd, input=inp.encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
    return p.stdout.decode().splitlines()


def build_cases():
    cases = []

    def add(name, cmds, checks):
        cases.append((name, cmds, checks))

    # 1. URL parsing
    add("url-default-port", [
        "I 200 5000 600 0",
        "U http://127.0.0.1:7635",
        "U http://127.0.0.1",
        "U http://localhost:8080/api/v0/",
        "U https://127.0.0.1:7635",
        "U http://",
        "U http://127.0.0.1:/sub",
    ], [
        "OK",
        "U 1 127.0.0.1 7635 /",
        "U 1 127.0.0.1 80 /",
        "U 1 localhost 8080 /api/v0/",
        "U 0   ",
        "U 0   ",
        "U 1 127.0.0.1 80 /sub",
    ])

    # 2. Full online cycle matching golden 11-marketplace-online byte-for-byte
    hdr = "HTTP/1.1 200 OK\\r\\nContent-Type: application/json\\r\\n\\r\\n"
    add("online-golden-11", [
        "I 200 5000 600 0",
        "U http://127.0.0.1:45123",
        "B",
        "M 0",
        "G 0",
        "S 1000000",
        "R 1 1001000 " + hdr + '{"pairing":{"active":true}}',
        "R 1 1002000 " + hdr + '{"effects":true,"install":true}',
        "R 1 1003000 " + hdr + '{"slots":[]}',
        "R 1 1004000 " + hdr + '{"events":[]}',
        "R 1 1005000 " + hdr + '{"installed":[]}',
    ], [
        "OK",
        "U 1 127.0.0.1 45123 /",
        "OK", "OK", "OK",
        "ACT 1 1 0 0",
        "REQ GET /v1/pairing/status HTTP/1.1\\r\\nHost: 127.0.0.1\\r\\nAccept: application/json\\r\\nConnection: close\\r\\n\\r\\n",
        "ACT 1 2 0 0",
        "REQ GET /v1/capabilities HTTP/1.1\\r\\nHost: 127.0.0.1\\r\\nAccept: application/json\\r\\nConnection: close\\r\\n\\r\\n",
        "ACT 1 3 0 0",
        "REQ GET /v1/slots HTTP/1.1\\r\\nHost: 127.0.0.1\\r\\nAccept: application/json\\r\\nConnection: close\\r\\n\\r\\n",
        "ACT 1 4 0 0",
        "REQ GET /v1/events?limit=24 HTTP/1.1\\r\\nHost: 127.0.0.1\\r\\nAccept: application/json\\r\\nConnection: close\\r\\n\\r\\n",
        "ACT 1 5 0 0",
        "REQ GET /v1/effects/manifest HTTP/1.1\\r\\nHost: 127.0.0.1\\r\\nAccept: application/json\\r\\nConnection: close\\r\\n\\r\\n",
        "ACT 2 0 4 1205000",
        'PAY {"bridgeUrl":"http://127.0.0.1:45123","capabilities":{"effects":true,"install":true},"catalog":[],"events":{"events":[]},"library":{"effects":[]},"manifest":{"installed":[]},"mode":"online","pairing":{"code":null,"status":{"pairing":{"active":true}},"uri":null},"slots":{"slots":[]},"v":1}',
    ])

    # 3. Offline cycle matching golden 12-marketplace-offline shape
    add("offline-golden-12", [
        "I 200 5000 600 0",
        "U http://127.0.0.1:45123",
        "B",
        "M 0",
        "G 0",
        "S 2000000",
        "R 0 2001000 connect failed: Connection refused",
    ], [
        "OK",
        "U 1 127.0.0.1 45123 /",
        "OK", "OK", "OK",
        "ACT 1 1 0 0",
        "REQ GET /v1/pairing/status HTTP/1.1\\r\\nHost: 127.0.0.1\\r\\nAccept: application/json\\r\\nConnection: close\\r\\n\\r\\n",
        "ACT 2 0 6 2201000",
        'PAY {"bridgeUrl":"http://127.0.0.1:45123","catalog":[],"library":{"effects":[]},"manifest":null,"mode":"offline","offline":{"localEffectsOnly":true,"reason":"connect failed: Connection refused"},"v":1}',
    ])

    # 4. Degraded grace window then offline after offline_timeout_ms expires
    add("degraded-then-offline", [
        "I 200 5000 600 0",
        "U http://127.0.0.1:7635",
        # First go online at t=10_000_000
        "B", "M 0", "G 0", "S 10000000",
        "R 1 10001000 " + hdr + '{"pairing":{"active":true}}',
        "R 1 10002000 " + hdr + '{}',
        "R 1 10003000 " + hdr + '{}',
        "R 1 10004000 " + hdr + '{}',
        "R 1 10005000 " + hdr + '{}',
        # Fail at t=13_000_000 (within 5000ms grace -> degraded)
        "B", "M 0", "G 0", "S 13000000",
        "R 0 13001000 bridge request timed out",
        # Fail at t=16_000_000 (>5000ms after last_online=10_001_000 -> offline)
        "B", "M 0", "G 0", "S 16000000",
        "R 0 16001000 connect failed: Connection refused",
    ], None)

    # 5. Sub-endpoint errors, manifest fallback, local library, catalog, pairing code + URI encoding
    add("library-manifest-fallback-pairing", [
        "I 50 5000 600 1",  # poll_ms clamped to 100ms
        "U http://127.0.0.1:7635/base/",
        "C 1000000 123456",
        "B",
        "L fuzz.so /var/lib/demod/library/fuzz.so",
        'M 1 {"local":true}',
        'G 1 [{"id":"rev"}]',
        "S 1000000",
        "R 1 1001000 " + hdr + '{"data":{"pairing":{"active":false}}}',
        "R 0 1002000 caps timeout",
        "R 1 1003000 " + hdr + 'not-json',
        "R 1 1004000 " + hdr + '{"events":[1]}',
        "R 0 1005000 manifest failed",  # falls back to local manifest!
    ], None)

    # 6. Unsupported bridge URL -> immediate offline snapshot
    add("unsupported-url", [
        "I 200 5000 600 0",
        "U https://example.com:443",
        "B", "M 0", "G 0",
        "S 5000000",
    ], [
        "OK",
        "U 0   ",
        "OK", "OK", "OK",
        "ACT 2 0 6 5200000",
        'PAY {"bridgeUrl":"https://example.com:443","catalog":[],"library":{"effects":[]},"manifest":null,"mode":"offline","offline":{"localEffectsOnly":true,"reason":"unsupported bridge URL: https://example.com:443"},"v":1}',
    ])

    # 7. pairing_active checks
    add("pairing-active-paths", [
        'A {"pairing":{"active":true}}',
        'A {"pairing":{"active":false}}',
        'A {"data":{"pairing":{"active":true}}}',
        'A {"data":{"pairing":{"active":false}},"pairing":{"active":true}}',
        'A {}',
    ], [
        "A 1",
        "A 0",
        "A 1",
        "A 0",
        "A 0",
    ])

    # 8. Pairing-code mint + qrencode + cache + expiry + failure preservation
    add("pairing-mint-qr-cache-expiry", [
        "I 200 5000 10 1",
        "Q 1",
        "U http://127.0.0.1:7635",
        # Cycle 1: pairing.active=false -> triggers MKT_ACT_RUN_PAIRING_CODE (3)
        "B", "M 0", "G 0",
        "S 1000000",
        "R 1 1001000 " + hdr + '{"pairing":{"active":false}}',
        # Pairing helper returns code -> triggers MKT_ACT_RUN_QRENCODE (4)
        r"K 1 1002000 482910\n",
        # qrencode returns ASCII matrix -> transitions to CAPS
        r"Z 1 1003000   ##  \n##  ##\n",
        "R 1 1004000 " + hdr + '{}',
        "R 1 1005000 " + hdr + '{}',
        "R 1 1006000 " + hdr + '{}',
        "R 1 1007000 " + hdr + '{}',
        # Cycle 2 at t=5s (< 11.002s expiry): cached, skips minting -> straight to CAPS
        "B", "M 0", "G 0",
        "S 5000000",
        "R 1 5001000 " + hdr + '{"pairing":{"active":false}}',
        "R 1 5002000 " + hdr + '{}',
        "R 1 5003000 " + hdr + '{}',
        "R 1 5004000 " + hdr + '{}',
        "R 1 5005000 " + hdr + '{}',
        # Cycle 3 at t=12s (>= 11.002s expiry): re-mints, mint fails -> preserves cached code & QR
        "B", "M 0", "G 0",
        "S 12000000",
        "R 1 12001000 " + hdr + '{"pairing":{"active":false}}',
        "K 0 12002000",
        "R 1 12003000 " + hdr + '{}',
        "R 1 12004000 " + hdr + '{}',
        "R 1 12005000 " + hdr + '{}',
        "R 1 12006000 " + hdr + '{}',
        # Cycle 4 at t=13s (still expired): re-mints new code 999888, qrencode fails -> new code without qr
        "B", "M 0", "G 0",
        "S 13000000",
        "R 1 13001000 " + hdr + '{"pairing":{"active":false}}',
        r"K 1 13002000 999888\n",
        "Z 0 13003000",
        "R 1 13004000 " + hdr + '{}',
        "R 1 13005000 " + hdr + '{}',
        "R 1 13006000 " + hdr + '{}',
        "R 1 13007000 " + hdr + '{}',
    ], None)

    # 9. Pairing active=true skips minting even when pairing_enabled=1
    add("pairing-active-skips-mint", [
        "I 200 5000 600 1",
        "Q 1",
        "U http://127.0.0.1:7635",
        "B", "M 0", "G 0",
        "S 1000000",
        "R 1 1001000 " + hdr + '{"data":{"pairing":{"active":true}}}',
        "R 1 1002000 " + hdr + '{}',
        "R 1 1003000 " + hdr + '{}',
        "R 1 1004000 " + hdr + '{}',
        "R 1 1005000 " + hdr + '{}',
    ], None)

    return cases


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", required=True)
    ap.add_argument("--ref")
    ap.add_argument("--qemu")
    opts = ap.parse_args()

    cases = build_cases()
    passed = 0
    failed = 0

    for name, cmds, expected in cases:
        out_c = run_bin([opts.bin], cmds)
        ok = True
        if expected is not None:
            if out_c != expected:
                print(f"FAIL [{name}]:\n  expected: {expected}\n  got:      {out_c}")
                ok = False
        elif name == "degraded-then-offline":
            pays = [json.loads(l[4:]) for l in out_c if l.startswith("PAY ")]
            if len(pays) != 3 or pays[0]["mode"] != "online" or pays[1]["mode"] != "degraded" or pays[2]["mode"] != "offline":
                print(f"FAIL [{name}]: modes={[p.get('mode') for p in pays]}")
                ok = False
        elif name == "library-manifest-fallback-pairing":
            c_line = [l for l in out_c if l.startswith("C ")][0]
            expected_uri = "C 1 demod://pair?bridge=http%3A%2F%2F127.0.0.1%3A7635%2Fbase%2F&code=123456"
            req0 = [l for l in out_c if l.startswith("REQ ")][0]
            pay_line = [l for l in out_c if l.startswith("PAY ")][0]
            pay = json.loads(pay_line[4:])
            act_last = [l for l in out_c if l.startswith("ACT ")][-1]
            if c_line != expected_uri:
                print(f"FAIL [{name}]: uri={c_line}")
                ok = False
            elif not req0.startswith("REQ GET /base/v1/pairing/status HTTP/1.1"):
                print(f"FAIL [{name}]: base_path req={req0}")
                ok = False
            elif act_last != "ACT 2 0 4 1105000":  # clamped 50ms -> 100ms
                print(f"FAIL [{name}]: clamped poll act={act_last}")
                ok = False
            elif (pay["manifest"] != {"local": True}
                  or pay["catalog"] != [{"id": "rev"}]
                  or pay["library"] != {"effects": [{"active": False, "name": "fuzz.so", "path": "/var/lib/demod/library/fuzz.so", "source": "local"}]}
                  or pay["capabilities"] != {"err": "caps timeout", "ok": False}
                  or pay["slots"].get("ok") is not False
                  or not str(pay["slots"].get("err", "")).startswith("bridge JSON decode failed: ")
                  or pay["pairing"]["code"] != "123456"
                  or pay["pairing"]["uri"] != "demod://pair?bridge=http%3A%2F%2F127.0.0.1%3A7635%2Fbase%2F&code=123456"):
                print(f"FAIL [{name}]: payload={pay}")
                ok = False

        elif name == "pairing-mint-qr-cache-expiry":
            acts = [l for l in out_c if l.startswith("ACT ")]
            uris = [l for l in out_c if l.startswith("URI ")]
            pays = [json.loads(l[4:]) for l in out_c if l.startswith("PAY ")]
            exp_uri1 = "demod://pair?bridge=http%3A%2F%2F127.0.0.1%3A7635&code=482910"
            exp_uri2 = "demod://pair?bridge=http%3A%2F%2F127.0.0.1%3A7635&code=999888"
            exp_qr = {"format": "matrix-v1", "modules": ["010", "101"]}
            if (len(pays) != 4
                or "ACT 3 6 0 0" not in acts
                or "ACT 4 7 0 0" not in acts
                or uris != [f"URI {exp_uri1}", f"URI {exp_uri2}"]
                or pays[0]["pairing"] != {"code": "482910", "qr": exp_qr, "status": {"pairing": {"active": False}}, "uri": exp_uri1}
                or pays[1]["pairing"] != pays[0]["pairing"]
                or pays[2]["pairing"] != pays[0]["pairing"]
                or pays[3]["pairing"] != {"code": "999888", "status": {"pairing": {"active": False}}, "uri": exp_uri2}
                or "qr" in pays[3]["pairing"]):
                print(f"FAIL [{name}]: acts={acts} uris={uris} pays={pays}")
                ok = False
        elif name == "pairing-active-skips-mint":
            acts = [l for l in out_c if l.startswith("ACT ")]
            pays = [json.loads(l[4:]) for l in out_c if l.startswith("PAY ")]
            if (any(a.startswith("ACT 3 ") or a.startswith("ACT 4 ") for a in acts)
                or len(pays) != 1
                or pays[0]["pairing"]["code"] is not None
                or "qr" in pays[0]["pairing"]):
                print(f"FAIL [{name}]: acts={acts} pays={pays}")
                ok = False

        if ok and opts.ref:
            out_ref = run_bin([opts.ref], cmds)
            if out_ref != out_c:
                print(f"FAIL [{name}]: fasmg ref differs from C")
                ok = False
        if ok and opts.qemu:
            out_q = run_bin(shlex.split(opts.qemu), cmds)
            if out_q != out_c:
                print(f"FAIL [{name}]: qemu riscv64 differs from C")
                ok = False

        if ok:
            passed += 1
        else:
            failed += 1

    print(f"marketplace-tests: {passed}/{passed + failed} passed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
