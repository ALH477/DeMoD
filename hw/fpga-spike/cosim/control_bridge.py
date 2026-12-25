#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2025-2026 DeMoD LLC
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
"""
Host AF_UNIX JSON-lines control bridge for the DeMoD RISC-V + FPGA spike.

Speaks the unmodified DeMoD Control.hs JSON-lines wire protocol on an AF_UNIX
stream socket (so existing clients like src/ipc/demod_control.c work unchanged
via DEMOD_CONTROL_SOCK) and forwards parameter updates over TCP to Renode's
MMUART1 terminal, where bare-metal PolarFire SoC (e51) firmware writes the
APB3 shadow registers and COMMIT on demod_gain_apb.
"""

import argparse
import json
import os
import signal
import socket
import sys
import threading
import time
from typing import Any, Dict, Optional, Tuple

Q20_ONE = 1 << 20
GAIN_MAX = 4.0  # Matches faust/demod_gain.dsp hslider("gain", 1.0, 0.0, 4.0, 0.001)


class UartClient:
    def __init__(self, host: str, port: int, timeout: float = 1.5) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.sock: Optional[socket.socket] = None
        self.buf = b""
        self.lock = threading.Lock()

    def connect(self, retries: int = 40, delay: float = 0.25) -> None:
        last_err: Optional[Exception] = None
        for _ in range(retries):
            try:
                s = socket.create_connection((self.host, self.port), timeout=self.timeout)
                s.settimeout(self.timeout)
                self.sock = s
                return
            except OSError as exc:
                last_err = exc
                time.sleep(delay)
        raise RuntimeError(f"Failed to connect to Renode UART {self.host}:{self.port}: {last_err}")

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None

    def send_cmd(self, cmd: str, timeout: Optional[float] = None) -> Tuple[bool, str]:
        with self.lock:
            if self.sock is None:
                return False, "uart not connected"
            old_to = self.sock.gettimeout()
            if timeout is not None:
                self.sock.settimeout(timeout)
            try:
                # Drain any stale buffered/in-flight replies (e.g. after a CPU stall)
                self.buf = b""
                self.sock.setblocking(False)
                try:
                    while self.sock.recv(4096):
                        pass
                except (BlockingIOError, OSError):
                    pass
                finally:
                    self.sock.setblocking(True)
                    self.sock.settimeout(timeout if timeout is not None else self.timeout)

                self.sock.sendall((cmd.strip() + "\n").encode("ascii"))
                deadline = time.monotonic() + (timeout if timeout is not None else self.timeout)
                while b"\n" not in self.buf:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        return False, "firmware timeout (cpu stalled)"
                    self.sock.settimeout(rem)
                    chunk = self.sock.recv(4096)
                    if not chunk:
                        return False, "uart eof"
                    self.buf += chunk
                line, self.buf = self.buf.split(b"\n", 1)
                text = line.decode("ascii", errors="replace").strip()
                if text.startswith("OK"):
                    return True, text
                return False, text
            except socket.timeout:
                return False, "firmware timeout (cpu stalled)"
            except OSError as exc:
                return False, f"uart error: {exc}"
            finally:
                try:
                    self.sock.settimeout(old_to)
                except OSError:
                    pass


def parse_kv_reply(reply: str) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for tok in reply.split()[2:]:
        if "=" in tok:
            k, v = tok.split("=", 1)
            try:
                out[k] = int(v, 16)
            except ValueError:
                pass
    return out


class ControlBridge:
    def __init__(self, sock_path: str, uart: UartClient, default_ramp_q20: int, uart_timeout: float) -> None:
        self.sock_path = sock_path
        self.uart = uart
        self.ramp_step_q20 = default_ramp_q20 & 0xFFFFFF
        self.uart_timeout = uart_timeout
        self.stop_event = threading.Event()
        self.server_sock: Optional[socket.socket] = None

    def ok_resp(self, req_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        return {"v": 1, "id": req_id, "ok": True, "data": data}

    def err_resp(self, req_id: str, msg: str) -> Dict[str, Any]:
        return {"v": 1, "id": req_id, "ok": False, "err": msg}

    def handle_request(self, raw: str) -> Dict[str, Any]:
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError as exc:
            return self.err_resp("", f"invalid json: {exc}")
        if not isinstance(obj, dict):
            return self.err_resp("", "request must be a JSON object")

        req_id = obj.get("id", "")
        if not isinstance(req_id, str):
            req_id = ""
        op = obj.get("op") if "op" in obj else obj.get("verb")
        if not isinstance(op, str) or not op:
            return self.err_resp(req_id, "missing op")

        if op == "ping":
            ok, rep = self.uart.send_cmd("P", timeout=self.uart_timeout)
            if not ok:
                return self.err_resp(req_id, rep)
            return self.ok_resp(req_id, {"pong": True, "queued": True})

        if op == "get_health":
            ok, rep = self.uart.send_cmd("S", timeout=self.uart_timeout)
            if not ok:
                return self.err_resp(req_id, rep)
            kv = parse_kv_reply(rep)
            return self.ok_resp(req_id, {
                "alive": kv.get("id") == 0x444D0100,
                "callbacks": kv.get("sc", 0),
                "xruns": 0,
                "cpu_load": 0.0,
                "hb_us": 0,
                "now_us": 0,
                "children": [
                    {
                        "name": "demod-gain-fpga",
                        "status": "running",
                        "restarts": 0,
                        "uptime_us": 0,
                    }
                ],
                "fpga": {
                    "id": f"0x{kv.get('id', 0):08x}",
                    "control": kv.get("ctl", 0),
                    "status": kv.get("st", 0),
                    "sample_count": kv.get("sc", 0),
                    "active_gain_q20": kv.get("ag", 0),
                    "target_gain_q20": kv.get("tg", 0),
                    "sat_count": kv.get("sat", 0),
                },
            })

        if op == "set_param":
            slot = obj.get("slot")
            idx = obj.get("idx")
            val = obj.get("value")
            if not (isinstance(slot, int) and not isinstance(slot, bool)
                    and isinstance(idx, int) and not isinstance(idx, bool)
                    and isinstance(val, (int, float)) and not isinstance(val, bool)):
                return self.err_resp(req_id, "set_param requires slot(int), idx(int), value(number)")
            if slot < 0 or slot >= 16:
                return self.err_resp(req_id, "slot out of range (0-15)")
            if idx < 0 or idx >= 16:
                return self.err_resp(req_id, "idx out of range (0-15)")
            if slot != 0:
                return self.err_resp(req_id, "fpga spike only implements slot 0")
            if idx == 1:
                step_q20 = max(0, min(0xFFFFFF, int(round(float(val) * Q20_ONE))))
                self.ramp_step_q20 = step_q20
                return self.ok_resp(req_id, {"slot": slot, "idx": idx, "value": val})
            if idx != 0:
                return self.err_resp(req_id, "fpga spike only implements idx 0 (gain) and idx 1 (ramp_step)")
            if val < 0.0 or val > GAIN_MAX:
                return self.err_resp(req_id, f"gain out of range (0.0-{GAIN_MAX})")
            gain_q20 = max(0, min(0xFFFFFF, int(round(float(val) * Q20_ONE))))
            ok, rep = self.uart.send_cmd(f"G {gain_q20:06x} {self.ramp_step_q20:06x}", timeout=self.uart_timeout)
            if not ok:
                return self.err_resp(req_id, rep)
            return self.ok_resp(req_id, {"slot": slot, "idx": idx, "value": val})

        if op == "set_gain":
            gain = obj.get("gain")
            if not (isinstance(gain, (int, float)) and not isinstance(gain, bool)) or gain < 0.0 or gain > GAIN_MAX:
                return self.err_resp(req_id, f"set_gain requires gain(number 0..{GAIN_MAX})")
            gain_q20 = max(0, min(0xFFFFFF, int(round(float(gain) * Q20_ONE))))
            ok, rep = self.uart.send_cmd(f"G {gain_q20:06x} {self.ramp_step_q20:06x}", timeout=self.uart_timeout)
            if not ok:
                return self.err_resp(req_id, rep)
            return self.ok_resp(req_id, {"gain": gain})

        if op == "bypass_fx":
            slot = obj.get("slot")
            on = obj.get("on")
            if not (isinstance(slot, int) and not isinstance(slot, bool) and isinstance(on, bool)):
                return self.err_resp(req_id, "bypass_fx requires slot(int) and on(bool)")
            if slot < 0 or slot >= 16:
                return self.err_resp(req_id, "slot out of range (0-15)")
            ok, rep = self.uart.send_cmd(f"B {1 if on else 0}", timeout=self.uart_timeout)
            if not ok:
                return self.err_resp(req_id, rep)
            return self.ok_resp(req_id, {"slot": slot, "on": on})

        return self.err_resp(req_id, f"unknown op: {op}")

    def _serve_client(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(5.0)
            buf = b""
            while True:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    text = line.decode("utf-8", errors="replace").strip()
                    if not text:
                        continue
                    resp = self.handle_request(text)
                    conn.sendall((json.dumps(resp, separators=(",", ":")) + "\n").encode("utf-8"))
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def serve_forever(self) -> None:
        if os.path.exists(self.sock_path):
            os.unlink(self.sock_path)
        os.makedirs(os.path.dirname(os.path.abspath(self.sock_path)), exist_ok=True)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(self.sock_path)
        os.chmod(self.sock_path, 0o660)
        srv.listen(8)
        srv.settimeout(0.25)
        self.server_sock = srv
        print(f"[bridge] listening on {self.sock_path}", flush=True)
        try:
            while not self.stop_event.is_set():
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                t = threading.Thread(target=self._serve_client, args=(conn,), daemon=True)
                t.start()
        finally:
            srv.close()
            if os.path.exists(self.sock_path):
                try:
                    os.unlink(self.sock_path)
                except OSError:
                    pass


def main() -> int:
    ap = argparse.ArgumentParser(description="DeMoD AF_UNIX control-socket bridge to Renode PolarFire SoC UART")
    ap.add_argument("--sock", default=os.environ.get("DEMOD_CONTROL_SOCK", "/tmp/demod-fpga-control.sock"))
    ap.add_argument("--uart-host", default="127.0.0.1")
    ap.add_argument("--uart-port", type=int, required=True)
    ap.add_argument("--ramp-step", type=lambda s: int(s, 0), default=0x00000C00,
                    help="Default Q4.20 ramp step per sample (default 0x00000C00 = 0.75/256)")
    ap.add_argument("--uart-timeout", type=float, default=1.5)
    args = ap.parse_args()

    uart = UartClient(args.uart_host, args.uart_port, timeout=args.uart_timeout)
    uart.connect()
    bridge = ControlBridge(args.sock, uart, args.ramp_step, args.uart_timeout)

    def _sig(_signum: int, _frame: Any) -> None:
        bridge.stop_event.set()

    signal.signal(signal.SIGTERM, _sig)
    signal.signal(signal.SIGINT, _sig)

    try:
        bridge.serve_forever()
    finally:
        uart.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
