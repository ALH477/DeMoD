#!/usr/bin/env python3
# audio-stack/orchestrator-exsc/tests/run-control-tests.py
# Golden replay and edge-case test suite for src/control.exsc.
#
# Copyright (C) 2025-2026 DeMoD LLC
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial

import argparse
import glob
import json
import math
import os
import shlex
import struct
import subprocess
import sys


STATUS_MAP = {
    "starting": 0,
    "running": 1,
    "stopped": 2,
    "failed": 3,
    "restarting": 4,
}


def f32_round(x: float) -> float:
    return struct.unpack("<f", struct.pack("<f", float(x)))[0]


def json_equal_strict(a, b) -> bool:
    if type(a) is bool or type(b) is bool:
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        if math.isnan(a) and math.isnan(b):
            return True
        return float(a) == float(b)
    if type(a) is not type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(json_equal_strict(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return set(a.keys()) == set(b.keys()) and all(
            json_equal_strict(a[k], b[k]) for k in a
        )
    return a == b


class Driver:
    def __init__(self, cmd):
        self.cmd = cmd
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.transcript = []

    def _send(self, line_bytes: bytes):
        self.proc.stdin.write(line_bytes + b"\n")
        self.proc.stdin.flush()

    def _readline(self) -> str:
        line = self.proc.stdout.readline()
        if not line:
            err = self.proc.stderr.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"driver {self.cmd} exited early; stderr={err!r}")
        s = line.decode("utf-8", errors="replace").rstrip("\n")
        self.transcript.append(s)
        return s

    def simple(self, cmd_str: str):
        self._send(cmd_str.encode("utf-8"))
        out = self._readline()
        if out != "OK":
            raise RuntimeError(f"expected OK for {cmd_str!r}, got {out!r}")

    def dump_snapshot(self):
        self._send(b"D")
        out = self._readline()
        if not out.startswith("DUMP "):
            raise RuntimeError(f"expected DUMP, got {out!r}")
        return json.loads(out[5:])

    def dispatch(self, raw_bytes: bytes, existing_paths=None):
        existing_paths = existing_paths or set()
        self._send(b"R " + raw_bytes)
        first = self._readline()
        if first.startswith("NEED "):
            parts = first.split(" ", 3)
            raw_path = parts[3] if len(parts) > 3 else ""
            if raw_path in existing_paths:
                self._send(f"L 1 {raw_path}".encode("utf-8"))
            else:
                self._send(b"L 0 ")
            first = self._readline()

        reply_line = None
        cmd_record = None
        reconf = False
        snap = False
        line = first
        while line != "END":
            if line.startswith("REPLY "):
                reply_line = line[6:]
            elif line.startswith("CMD "):
                cmd_record = json.loads(line[4:])
            elif line == "RECONF":
                reconf = True
            elif line == "SNAP":
                snap = True
            else:
                raise RuntimeError(f"unexpected driver line: {line!r}")
            line = self._readline()
        return reply_line, cmd_record, reconf, snap

    def close(self):
        try:
            self.proc.stdin.close()
        except Exception:
            pass
        rc = self.proc.wait(timeout=10)
        err = self.proc.stderr.read().decode("utf-8", errors="replace")
        if rc != 0:
            raise RuntimeError(f"driver {self.cmd} exited {rc}: {err}")
        return self.transcript


def parse_golden(path: str):
    with open(path, "r", encoding="utf-8") as f:
        lines = [l.rstrip("\n") for l in f]

    info = {
        "name": os.path.basename(path).replace(".golden", ""),
        "start_args": [],
        "events": [],
        "rt_cmds": [],
    }

    pending_sends = []
    i = 0
    while i < len(lines):
        l = lines[i]
        if l.startswith("start: "):
            info["start_args"] = shlex.split(l[len("start: "):])
            i += 1
        elif l.startswith("send  "):
            raw_json = json.loads(l[len("send  "):])
            pending_sends.append(raw_json.encode("utf-8"))
            i += 1
        elif l.startswith("send-noreply "):
            raw_json = json.loads(l[len("send-noreply "):])
            pending_sends.append(raw_json.encode("utf-8"))
            i += 1
        elif l.startswith("send-raw-hex "):
            raw_bytes = bytes.fromhex(l[len("send-raw-hex "):].strip())
            pending_sends.append(raw_bytes)
            i += 1
        elif l.startswith("reply "):
            reply_line = l[len("reply "):]
            if not pending_sends:
                raise RuntimeError(f"unmatched reply in {path}: {l}")
            raw_bytes = pending_sends.pop(0)
            info["events"].append(("send", raw_bytes, reply_line))
            i += 1
        elif l.startswith("dump ") and "snapshot" in l:
            snap = {}
            j = i + 1
            in_snap = False
            while j < len(lines) and lines[j].startswith("  "):
                sl = lines[j].strip()
                if sl.startswith("snapshot:"):
                    in_snap = True
                    for tok in sl.split():
                        if tok.startswith("dirty="):
                            snap["dirty"] = int(tok.split("=", 1)[1])
                elif in_snap:
                    if sl.startswith("regions:") or sl.startswith("heartbeat:") or sl.startswith("cmd_ring:"):
                        in_snap = False
                    else:
                        for tok in sl.split():
                            if "=" not in tok:
                                continue
                            k, v = tok.split("=", 1)
                            if k == "midi_note":
                                snap["midi_note"] = int(v)
                            elif k == "bpm":
                                snap["bpm"] = float(v)
                            elif k == "fx_bypass_mask":
                                snap["bypass_mask"] = int(v, 16)
                            elif k == "fx_params":
                                snap["fx_params"] = [float(x) for x in v.split(",")]
                            elif k == "synth_mix_mode":
                                snap["synth_mix_mode"] = int(v)
                            elif k == "synth_gain":
                                snap["synth_gain"] = float(v)
                j += 1
            if snap:
                info["events"].append(("snapshot", snap, None))
            i = j
        elif l == "rt-cmds:":
            j = i + 1
            cmds_block = []
            while j < len(lines) and lines[j].startswith("  cmd "):
                vals = [float(x) for x in lines[j].strip().split()[1:]]
                cmds_block.append(vals)
                j += 1
            info["events"].append(("rt_cmds", cmds_block, None))
            i = j
        else:
            i += 1
    return info


def run_suite(driver: Driver, golden_dir: str):
    golden_paths = sorted(glob.glob(os.path.join(golden_dir, "*.golden")))
    if not golden_paths:
        raise RuntimeError(f"no golden files in {golden_dir}")

    report = []
    total_reqs = 0
    total_exact = 0
    total_cmds = 0
    total_snaps = 0
    failures = []

    existing_paths = {
        "<WORK>/fx/a.so",
        "<WORK>/fx/b.so",
    }

    for gp in golden_paths:
        g = parse_golden(gp)
        name = g["name"]
        driver.simple("Z")

        args = g["start_args"]
        faust_libs = []
        has_setup_marker = False
        rt_missing = False
        idx = 0
        while idx < len(args):
            if args[idx] == "--setup-marker":
                has_setup_marker = True
                idx += 2
            elif args[idx] == "--faust-lib" and idx + 1 < len(args):
                faust_libs.append(args[idx + 1])
                idx += 2
            elif args[idx] == "--rt-binary" and idx + 1 < len(args):
                if "no-such-demod-rt" in args[idx + 1]:
                    rt_missing = True
                idx += 2
            else:
                idx += 1

        if has_setup_marker:
            driver.simple("M 1 1")
        for slot_i, lib_path in enumerate(faust_libs):
            driver.simple(f"S {slot_i} {lib_path}")
        if rt_missing:
            driver.simple("H 0 0 0 0 1000 1000 3 0 50000 0")

        req_count = 0
        req_exact = 0
        cmd_count = 0
        snap_count = 0
        emitted_cmds = []
        seen_any_send = False

        for kind, payload, expected_reply in g["events"]:
            if kind == "send":
                seen_any_send = True
                req_count += 1
                total_reqs += 1
                exp_obj = json.loads(expected_reply)

                try:
                    req_obj = json.loads(payload.decode("utf-8"))
                except Exception:
                    req_obj = None

                if isinstance(req_obj, dict) and req_obj.get("op") == "get_health":
                    d = exp_obj["data"]
                    alive = 1 if d["alive"] else 0
                    cbs = 42 if d["callbacks"] == "<COUNT>" else int(d["callbacks"])
                    xruns = int(d["xruns"])
                    cpu_milli = int(round(float(d["cpu_load"]) * 1000))
                    hb_us = 1000
                    now_us = 1000
                    c0 = d["children"][0]
                    st_code = STATUS_MAP[c0["status"]]
                    restarts = int(c0["restarts"])
                    uptime = 50000 if c0["uptime_us"] == "<UPTIME>" else int(c0["uptime_us"])
                    rt_run = 1 if c0["status"] in ("running", "starting", "restarting") else 0
                    driver.simple(
                        f"H {alive} {cbs} {xruns} {cpu_milli} {hb_us} {now_us} {st_code} {restarts} {uptime} {rt_run}"
                    )
                    exp_obj = json.loads(expected_reply)
                    exp_obj["data"]["hb_us"] = hb_us
                    exp_obj["data"]["now_us"] = now_us
                    if exp_obj["data"]["callbacks"] == "<COUNT>":
                        exp_obj["data"]["callbacks"] = cbs
                    if exp_obj["data"]["children"][0]["uptime_us"] == "<UPTIME>":
                        exp_obj["data"]["children"][0]["uptime_us"] = uptime
                    expected_reply_norm = json.dumps(exp_obj, separators=(",", ":"), sort_keys=True)
                else:
                    expected_reply_norm = expected_reply

                actual_reply, cmd_rec, _reconf, _snap = driver.dispatch(payload, existing_paths)
                if cmd_rec is not None:
                    emitted_cmds.append(cmd_rec)

                actual_obj = json.loads(actual_reply)
                if not json_equal_strict(actual_obj, exp_obj):
                    failures.append(
                        f"{name} req #{req_count}: mismatch\n"
                        f"  req: {payload!r}\n"
                        f"  exp: {exp_obj}\n"
                        f"  got: {actual_obj}"
                    )
                if actual_reply == expected_reply_norm:
                    req_exact += 1
                    total_exact += 1

            elif kind == "rt_cmds" and req_count > 0:
                cmd_count += len(payload)
                total_cmds += len(payload)
                if len(emitted_cmds) != len(payload):
                    failures.append(
                        f"{name} rt-cmds count mismatch: exp={len(payload)} got={len(emitted_cmds)}"
                    )
                else:
                    for ci, (exp_c, got_c) in enumerate(zip(payload, emitted_cmds)):
                        if len(exp_c) != len(got_c) or any(
                            f32_round(a) != f32_round(b) for a, b in zip(exp_c, got_c)
                        ):
                            failures.append(f"{name} rt-cmd #{ci}: exp={exp_c} got={got_c}")

            elif kind == "snapshot":
                if not seen_any_send:
                    continue
                snap_count += 1
                total_snaps += 1
                got = driver.dump_snapshot()
                for k in ("dirty", "midi_note", "bypass_mask", "synth_mix_mode"):
                    if k in payload and got[k] != payload[k]:
                        failures.append(f"{name} snapshot {k}: exp={payload[k]} got={got[k]}")
                for k in ("bpm", "synth_gain"):
                    if k in payload and f32_round(got[k]) != f32_round(payload[k]):
                        failures.append(f"{name} snapshot {k}: exp={payload[k]} got={got[k]}")
                if "fx_params" in payload:
                    for pi in range(16):
                        if f32_round(got["fx_params"][pi]) != f32_round(payload["fx_params"][pi]):
                            failures.append(
                                f"{name} snapshot fx_params[{pi}]: exp={payload['fx_params'][pi]} got={got['fx_params'][pi]}"
                            )

        # rt_cmds already checked inline at dump point

        report.append((name, req_count, req_exact, cmd_count, snap_count))

    extra_count = 0

    def check_extra(desc, raw, exp_obj, exp_cmd=None, exp_reconf=False, existing=None):
        nonlocal extra_count
        extra_count += 1
        rep, cmd, reconf, _ = driver.dispatch(raw.encode("utf-8"), existing or set())
        got = json.loads(rep)
        if not json_equal_strict(got, exp_obj):
            failures.append(f"extra[{desc}]: exp={exp_obj} got={got}")
        if exp_cmd is not None:
            if cmd is None or len(cmd) != len(exp_cmd) or any(
                f32_round(a) != f32_round(b) for a, b in zip(exp_cmd, cmd)
            ):
                failures.append(f"extra[{desc}] cmd: exp={exp_cmd} got={cmd}")
        if reconf != exp_reconf:
            failures.append(f"extra[{desc}] reconf: exp={exp_reconf} got={reconf}")

    driver.simple("Z")
    driver.simple("F 1")
    for op_req, eid in [
        ('{"id":"rf1","op":"ping"}', "rf1"),
        ('{"id":"rf2","op":"bypass_fx","slot":0,"on":true}', "rf2"),
        ('{"id":"rf3","op":"set_param","slot":0,"idx":0,"value":0.5}', "rf3"),
        ('{"id":"rf4","op":"set_bpm","bpm":120}', "rf4"),
        ('{"id":"rf5","op":"set_gain","gain":0.5}', "rf5"),
        ('{"id":"rf6","op":"synth.mode","mode":"sum"}', "rf6"),
        ('{"id":"rf7","op":"synth.note_on","slot":0,"note":60,"velocity":100}', "rf7"),
        ('{"id":"rf8","op":"synth.note_off","slot":0,"note":60}', "rf8"),
        ('{"id":"rf9","op":"synth.all_notes_off","slot":0}', "rf9"),
        ('{"id":"rf10","op":"set_slot_gain","slot":0,"gain":1.0}', "rf10"),
        ('{"id":"rf11","op":"set_slot_pan","slot":0,"pan":0.0}', "rf11"),
        ('{"id":"rf12","op":"set_slot_mute","slot":0,"on":true}', "rf12"),
        ('{"id":"rf13","op":"set_slot_solo","slot":0,"on":true}', "rf13"),
    ]:
        check_extra(eid, op_req, {"v": 1, "id": eid, "ok": False, "err": "cmd ring full"})

    check_extra(
        "synth.gain-ignores-ring-full",
        '{"id":"sgok","op":"synth.gain","value":0.25}',
        {"v": 1, "id": "sgok", "ok": True, "data": {"value": 0.25}},
    )
    driver.simple("F 0")

    driver.simple("Z")
    check_extra(
        "round-0.5-even",
        '{"id":"r1","op":"synth.all_notes_off","slot":0.5}',
        {"v": 1, "id": "r1", "ok": True, "data": {"slot": 0}},
        exp_cmd=[22.0, 0.0],
    )
    check_extra(
        "round-1.5-even",
        '{"id":"r2","op":"synth.all_notes_off","slot":1.5}',
        {"v": 1, "id": "r2", "ok": True, "data": {"slot": 2}},
        exp_cmd=[22.0, 2.0],
    )
    check_extra(
        "round-2.5-even",
        '{"id":"r3","op":"synth.all_notes_off","slot":2.5}',
        {"v": 1, "id": "r3", "ok": True, "data": {"slot": 2}},
        exp_cmd=[22.0, 2.0],
    )
    check_extra(
        "round-neg-0.5-even",
        '{"id":"r4","op":"synth.all_notes_off","slot":-0.5}',
        {"v": 1, "id": "r4", "ok": True, "data": {"slot": 0}},
        exp_cmd=[22.0, 0.0],
    )
    check_extra(
        "round-neg-0.6-oob",
        '{"id":"r5","op":"synth.all_notes_off","slot":-0.6}',
        {"v": 1, "id": "r5", "ok": False, "err": "slot out of range (0-15)"},
    )

    check_extra(
        "synth-load-already-prefixed",
        '{"id":"slp","op":"synth.load","args":{"slot":3,"path":"instrument:/tmp/p.so"}}',
        {"v": 1, "id": "slp", "ok": True, "data": {"slot": 3, "path": "instrument:/tmp/p.so", "restart_rt": True}},
        exp_reconf=True,
        existing={"instrument:/tmp/p.so"},
    )
    rep, _, _, _ = driver.dispatch(b'{"id":"ls","op":"list_slots"}')
    ls_obj = json.loads(rep)
    if ls_obj["data"]["slots"][3]["path"] != "instrument:/tmp/p.so":
        failures.append(f"extra[no-double-prefix]: got {ls_obj['data']['slots'][3]['path']!r}")
    extra_count += 1

    driver.simple("H 0 0 0 0 1000 1000 3 0 0 0")
    check_extra(
        "unload-not-running",
        '{"id":"unr","op":"unload_fx","slot":3}',
        {"v": 1, "id": "unr", "ok": False, "err": "demod-rt is not currently running"},
    )
    check_extra(
        "synth-unload-not-running",
        '{"id":"sunr","op":"synth.unload","args":{"slot":3}}',
        {"v": 1, "id": "sunr", "ok": False, "err": "demod-rt is not currently running"},
    )

    driver.simple("Z")
    check_extra(
        "op-nonstring-blocks-verb",
        '{"id":"ov","op":5,"verb":"ping"}',
        {"v": 1, "id": "ov", "ok": False, "err": "missing op"},
    )
    check_extra(
        "verb-fallback",
        '{"id":"vf","verb":"ping"}',
        {"v": 1, "id": "vf", "ok": True, "data": {"pong": True, "queued": True}},
        exp_cmd=[90.0],
    )
    check_extra(
        "bypass-set",
        '{"id":"b1","op":"bypass_fx","slot":5,"on":true}',
        {"v": 1, "id": "b1", "ok": True, "data": {"slot": 5, "on": True}},
        exp_cmd=[3.0, 5.0, 1.0],
    )
    check_extra(
        "bypass-clear",
        '{"id":"b2","op":"bypass_fx","slot":5,"on":false}',
        {"v": 1, "id": "b2", "ok": True, "data": {"slot": 5, "on": False}},
        exp_cmd=[3.0, 5.0, 0.0],
    )
    snap = driver.dump_snapshot()
    if snap["bypass_mask"] != 0:
        failures.append(f"extra[bypass-clear-mask]: exp=0 got={snap['bypass_mask']}")
    extra_count += 1

    driver.simple("M 1 0")
    for st_name, st_code in STATUS_MAP.items():
        driver.simple(f"H 1 10 2 125 2000 3000 {st_code} 4 9999 1")
        check_extra(
            f"health-{st_name}",
            '{"id":"hs","op":"get_health"}',
            {
                "v": 1,
                "id": "hs",
                "ok": True,
                "data": {
                    "alive": True,
                    "callbacks": 10,
                    "xruns": 2,
                    "cpu_load": 0.125,
                    "hb_us": 2000,
                    "now_us": 3000,
                    "setup_complete": False,
                    "children": [
                        {"name": "demod-rt", "status": st_name, "restarts": 4, "uptime_us": 9999}
                    ],
                },
            },
        )

    return report, total_reqs, total_exact, total_cmds, total_snaps, extra_count, failures


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", required=True, help="C11 x86-64 control-test binary")
    ap.add_argument("--ref", help="fasmg x86-64 reference binary")
    ap.add_argument("--riscv", help="riscv64 static binary (run via qemu-riscv64)")
    ap.add_argument("--golden-dir", default="tests/golden")
    args = ap.parse_args()

    drv_c = Driver([args.bin])
    report, total_reqs, total_exact, total_cmds, total_snaps, extra_count, failures = run_suite(
        drv_c, args.golden_dir
    )
    tr_c = drv_c.close()

    print("Per-session golden coverage:")
    for name, reqs, exact, cmds, snaps in report:
        note = (
            "no control requests (non-socket session)"
            if reqs == 0
            else f"reqs={reqs} (byte-exact={exact}), rt-cmds={cmds}, snapshots={snaps}"
        )
        print(f"  {name:32s} {note}")
    print(
        f"Totals: {total_reqs} golden requests ({total_exact} byte-exact), "
        f"{total_cmds} rt-cmds, {total_snaps} snapshots, {extra_count} extra edge-case checks"
    )

    if failures:
        print(f"FAIL ({len(failures)} failures):", file=sys.stderr)
        for f in failures[:30]:
            print("  " + f, file=sys.stderr)
        sys.exit(1)

    if args.ref:
        drv_ref = Driver([args.ref])
        _, _, _, _, _, _, ref_fail = run_suite(drv_ref, args.golden_dir)
        tr_ref = drv_ref.close()
        if ref_fail:
            print(f"FAIL (fasmg ref had {len(ref_fail)} failures)", file=sys.stderr)
            sys.exit(1)
        if tr_ref != tr_c:
            print("FAIL: fasmg ref output differs from C11 x86-64!", file=sys.stderr)
            sys.exit(1)
        print(f"Parity (C11 x86-64 vs fasmg ref): PASS ({len(tr_c)} output lines byte-identical)")

    if args.riscv:
        drv_rv = Driver(["qemu-riscv64", args.riscv])
        _, _, _, _, _, _, rv_fail = run_suite(drv_rv, args.golden_dir)
        tr_rv = drv_rv.close()
        if rv_fail:
            print(f"FAIL (riscv64 had {len(rv_fail)} failures)", file=sys.stderr)
            sys.exit(1)
        if tr_rv != tr_c:
            print("FAIL: riscv64 output differs from C11 x86-64!", file=sys.stderr)
            sys.exit(1)
        print(f"Parity (C11 x86-64 vs riscv64 qemu): PASS ({len(tr_c)} output lines byte-identical)")

    print("ALL CONTROL DISPATCH TESTS PASSED")


if __name__ == "__main__":
    main()
