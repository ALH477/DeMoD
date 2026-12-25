#!/usr/bin/env python3
# audio-stack/orchestrator-exsc/tests/run-json-tests.py
# Host-less stdin/stdout test suite for the Exsecutor JSON codec.
#
# Copyright (C) 2025-2026 DeMoD LLC
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial

import argparse
import glob
import json
import os
import shlex
import subprocess
import sys


def first_wins_pairs(pairs):
    out = {}
    for k, v in pairs:
        if k not in out:
            out[k] = v
    return out


def run_batch(cmd, lines):
    payload = ("\n".join(lines) + "\n").encode("utf-8")
    proc = subprocess.run(cmd, input=payload, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        raise RuntimeError(
            f"command {cmd} exited {proc.returncode}\nstderr: {proc.stderr.decode('utf-8', 'replace')}"
        )
    out = proc.stdout.decode("utf-8")
    got = out[:-1].split("\n") if out.endswith("\n") else out.split("\n")
    if len(got) != len(lines):
        raise RuntimeError(f"expected {len(lines)} output lines, got {len(got)}")
    return out, got


def load_golden_cases(golden_dir):
    cases = []  # (label, cmd_line, expected_or_none, kind)
    for path in sorted(glob.glob(os.path.join(golden_dir, "*.golden"))):
        name = os.path.basename(path)
        last_send = None
        with open(path, "r", encoding="utf-8") as fh:
            for lineno, raw in enumerate(fh, 1):
                line = raw.rstrip("\n")
                if line.startswith("send  "):
                    # In .golden files, send lines are JSON-quoted strings (e.g. send  "{not json").
                    last_send = json.loads(line[6:])
                elif line.startswith("reply "):
                    reply_str = line[6:]
                    # 1. Every golden reply must parse and re-encode byte-identically.
                    cases.append((
                        f"{name}:{lineno} reply",
                        f"R {reply_str}",
                        f"OK {reply_str}",
                        "golden-reply",
                    ))
                    # 2. If this reply is a parse error, the preceding send must
                    #    produce the EXACT "parse: ..." error text.
                    reply_obj = json.loads(reply_str)
                    if last_send is not None:
                        if not reply_obj.get("ok", True) and str(reply_obj.get("err", "")).startswith("parse: "):
                            cases.append((
                                f"{name}:{lineno} send-parse-err",
                                f"R {last_send}",
                                f"ERR {reply_obj['err']}",
                                "golden-parse-err",
                            ))
                        else:
                            # Valid request JSON: must parse and re-encode without error,
                            # and re-parsed Python JSON must equal original.
                            cases.append((
                                f"{name}:{lineno} send-valid",
                                f"R {last_send}",
                                None,
                                "golden-send",
                            ))
                        last_send = None
    return cases


def load_aeson_vectors(tsv_path):
    cases = []
    with open(tsv_path, "r", encoding="utf-8") as fh:
        for lineno, raw in enumerate(fh, 1):
            line = raw.rstrip("\n")
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) != 3:
                raise RuntimeError(f"{tsv_path}:{lineno}: expected 3 TSV fields, got {len(parts)}")
            op, inp, expected = parts
            if op == "R":
                raw_in = json.loads(inp)
                cases.append((f"aeson:{lineno} R {raw_in!r}", f"R {raw_in}", expected, "aeson-rt"))
            elif op == "F":
                cases.append((f"aeson:{lineno} F (f64 table)", "F", expected, "aeson-f64"))
            else:
                raise RuntimeError(f"{tsv_path}:{lineno}: unknown op {op!r}")
    return cases


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", required=True, help="Primary binary (or quoted wrapper command, e.g. 'qemu-riscv64 build/json-test-riscv64')")
    ap.add_argument("--ref", default="", help="Optional reference binary for byte-identical parity (e.g. fasmg build)")
    args = ap.parse_args()

    here = os.path.dirname(os.path.abspath(__file__))
    golden_dir = os.path.join(here, "golden")
    tsv_path = os.path.join(here, "aeson_vectors.tsv")

    cases = []
    cases.extend(load_golden_cases(golden_dir))
    cases.extend(load_aeson_vectors(tsv_path))

    # Builder test (key sorting + first-wins duplicate key + lookup).
    cases.append((
        "builder: sorted keys + first-wins + lookup",
        "B",
        'OK {"data":132.5,"id":null,"ok":true,"v":1}',
        "builder",
    ))
    # Nesting depth limit tests (JSON_MAX_DEPTH = 64).
    cases.append((
        "depth: 64 accepted",
        "D 64",
        "OK " + ("[" * 64) + ("]" * 64),
        "depth",
    ))
    cases.append((
        "depth: 65 rejected",
        "D 65",
        "ERR parse: Maximum nesting depth exceeded",
        "depth",
    ))

    cmd_lines = [c[1] for c in cases]
    primary_cmd = shlex.split(args.bin)
    raw_out, got_lines = run_batch(primary_cmd, cmd_lines)

    passed = 0
    failed = 0
    counts = {}

    for (label, cmd_line, expected, kind), got in zip(cases, got_lines):
        counts[kind] = counts.get(kind, 0) + 1
        if expected is not None:
            if got == expected:
                passed += 1
            else:
                failed += 1
                print(f"FAIL [{label}]:\n  expected: {expected!r}\n  got:      {got!r}", file=sys.stderr)
        else:
            # golden-send: must return OK <valid-json> semantically equal to input.
            if not got.startswith("OK "):
                failed += 1
                print(f"FAIL [{label}]: expected OK, got {got!r}", file=sys.stderr)
            else:
                orig_json = cmd_line[2:]
                try:
                    if json.loads(got[3:], object_pairs_hook=first_wins_pairs) == json.loads(orig_json, object_pairs_hook=first_wins_pairs):
                        passed += 1
                    else:
                        failed += 1
                        print(f"FAIL [{label}]: semantic mismatch\n  orig: {orig_json}\n  got:  {got[3:]}", file=sys.stderr)
                except Exception as exc:
                    failed += 1
                    print(f"FAIL [{label}]: invalid output JSON ({exc}): {got!r}", file=sys.stderr)

    parity_msg = ""
    if args.ref:
        ref_cmd = shlex.split(args.ref)
        ref_out, _ = run_batch(ref_cmd, cmd_lines)
        if ref_out == raw_out:
            passed += 1
            parity_msg = f" + C11-vs-ref parity OK ({len(raw_out)} bytes identical)"
        else:
            failed += 1
            print("FAIL [C11-vs-ref parity]: stdout differs!", file=sys.stderr)

    summary = ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))
    print(f"json-tests [{args.bin}]: {passed} passed, {failed} failed ({summary}){parity_msg}")
    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()
