#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2025-2026 DeMoD LLC
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
"""capture.py -- golden capture driver for the Haskell demod-orchestrator.

Runs every session in sessions/*.session against the Haskell orchestrator,
with the test-only fake_rt standing in for demod-rt, and writes one
normalized transcript per session to golden/<name>.golden.

  capture.py --orchestrator PATH [--update | --check] [--session NAME]...
             [--runs N] [--keep-work]
  capture.py --lint

--update  write golden files (default)
--check   regenerate into a temporary directory and compare with golden/;
          exit 1 on any difference
--runs N  capture every session N times and fail if the normalized
          transcripts differ between runs (determinism check)
--lint    check that sessions/*.session and golden/*.golden are well-formed
          without running the orchestrator (used by CI)

Session directives (first word of a line; '#' starts a comment):
  arg WORD...          extra orchestrator arguments ({WORK} and {FAKE_RT}
                       are substituted)
  env KEY=VALUE        environment for the orchestrator and fake_rt
  no-control-socket    do not pass --control-socket (it is off by default)
  setup-marker present|absent
  faust NAME           create {WORK}/fx/NAME (a placeholder .so file)
  marketplace off|online|offline   start a canned local bridge (online) or
                       point at a closed port (offline)
  bridge PATH JSON     canned bridge response for PATH (online)
  normalize-snapshot-sequence
                       replace the snapshot's publish "sequence" with
                       <SEQ> (only for sessions where it is timing-inherent)
  wait-running [MS]    wait until fake_rt has logged a launch and the
                       heartbeat is alive (default timeout 10000 ms)
  wait-launches N [MS] wait until fake_rt has been launched N times
  wait-log REGEX [MS]  wait until the orchestrator log matches REGEX
  sleep MS
  connect [NAME]       open a control connection (default name: c)
  close [NAME]         close it
  send [NAME] LINE     send LINE (may be empty), read one reply line
  send-noreply [NAME] LINE   send LINE without reading a reply
  send-raw-hex [NAME] HEX    send raw bytes (e.g. a line without newline)
  shutdown-write [NAME]      shut down the writing half of the connection
  read-eof [NAME]      read until EOF, recording replies and whether EOF came
  stat-socket          record the control socket's type and mode
  connect-expect-fail  try to connect and record the errno name
  dump SECTION...      record shm_dump output (regions cmd cmd-raw snapshot
                       heartbeat evt mkt)
  signal TERM|INT      send a signal to the orchestrator
  wait-exit [MS]       wait for the orchestrator to exit, record exit status
  rt-log               record fake_rt's launch log (argv, affinity, ...)
  rt-cmds              record the commands fake_rt drained from the cmd ring
  log                  record the normalized orchestrator log so far
  bridge-requests      record the bridge paths requested so far

Normalization (applied to every recorded line; see README.md):
  * {WORK}, the fake_rt path and the orchestrator path become <WORK>,
    <FAKE_RT> and <ORCHESTRATOR>
  * "now_us", "hb_us" JSON fields and *_us=<n> heartbeat timestamps in dumps
    become <TIME>; marketplace "generation" becomes <GEN>
  * pids: pid=<n>, SIGTERM → <n> and SIGKILL → <n> become <PID>
  * "heartbeat stale by <n>ms" becomes "heartbeat stale by <MS>ms"
  * with the session directive normalize-snapshot-sequence, or
    normalize-timing-counters, the snapshot "sequence" (number of router
    publishes, which depends on how the router's 10 ms ticks line up with
    the requests) becomes <SEQ>; elsewhere it is recorded as it is
  * "exited after <n>s" becomes "exited after <SEC>s"; nonzero
    "uptime_us" becomes "<UPTIME>"; "ChildHeartbeatTimeout <n>" becomes
    "ChildHeartbeatTimeout <US>"; ephemeral bridge ports become <PORT>
  * the status reporter's "detections=<n>" becomes detections=<COUNT>
  * with the session directive normalize-timing-counters, callback counts,
    ring indices, and the pending event-ring samples become placeholders
  * log lines: the 5 s "RT status" lines are dropped; consecutive repeats
    of the supervisor's "N running, M failed" and of identical "evt ring"
    / "pitch" lines are collapsed; startup lines from different threads
    that interleave are sorted into a fixed order; the child loop's
    "exited after <SEC>s" line during shutdown (sometimes lost when the
    worker thread is cancelled) is dropped
  * in the marketplace offline "reason", only the fd number in
    "<socket: N>" becomes <FD>; the rest of the OS error text is kept
  * log-line rules (dropping, collapsing, reordering) apply only to the
    "log:" and "final-log:" sections, never to replies, dumps or rt-log
"""
import argparse
import difflib
import errno
import filecmp
import json
import os
import re
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
SESSIONS = HERE / "sessions"
GOLDEN = HERE / "golden"


def log(*a):
    print(*a, file=sys.stderr, flush=True)


class Bridge(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, routes):
        super().__init__(("127.0.0.1", 0), BridgeHandler)
        self.routes = routes
        self.requests = []


class BridgeHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        srv = self.server
        srv.requests.append(self.path)
        body = srv.routes.get(self.path)
        if body is None:
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b'{"ok":false}')
            return
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


DEFAULT_ROUTES = {
    "/v1/pairing/status": '{"pairing":{"active":true}}',
    "/v1/capabilities": '{"effects":true,"install":true}',
    "/v1/slots": '{"slots":[]}',
    "/v1/events?limit=24": '{"events":[]}',
    "/v1/effects/manifest": '{"installed":[]}',
}


class Session:
    def __init__(self, path, orchestrator, fake_rt, shm_dump, shim, work):
        self.path = path
        self.name = path.name[: -len(".session")]
        self.orch = orchestrator
        self.fake_rt = fake_rt
        self.shm_dump = shm_dump
        self.shim = shim
        self.work = work
        self.sock = work / "run" / "demod" / "control.sock"
        self.out = []
        self.conns = {}
        self.bufs = {}
        self.timing_counters = False
        self.snapshot_sequence = False
        self.proc = None
        self.bridge = None
        self.log_seen = 0

    # ── recording ────────────────────────────────────────────────
    def rec(self, line):
        self.out.append(line)

    def orch_log(self):
        p = self.work / "orch.log"
        return p.read_text(errors="replace") if p.exists() else ""

    def rt_launches(self):
        p = self.work / "rt-launch.log"
        if not p.exists():
            return 0
        return sum(1 for l in p.read_text().splitlines() if l.startswith("launch"))

    # ── lifecycle ────────────────────────────────────────────────
    def parse(self):
        steps = []
        for raw in self.path.read_text().splitlines():
            if not raw.strip() or raw.lstrip().startswith("#"):
                continue
            steps.append(raw)
        return steps

    def start(self, steps):
        args = []
        env_extra = {}
        control = True
        marker = None
        mkt = "off"
        routes = dict(DEFAULT_ROUTES)
        for s in steps:
            w = s.split()
            if w[0] == "arg":
                args += w[1:]
            elif w[0] == "env":
                for kv in w[1:]:
                    k, _, v = kv.partition("=")
                    env_extra[k] = v
            elif w[0] == "no-control-socket":
                control = False
            elif w[0] == "setup-marker":
                marker = w[1]
            elif w[0] == "faust":
                d = self.work / "fx"
                d.mkdir(exist_ok=True)
                (d / w[1]).write_bytes(b"\0fake")
            elif w[0] == "marketplace":
                mkt = w[1]
            elif w[0] == "normalize-timing-counters":
                self.timing_counters = True
            elif w[0] == "normalize-snapshot-sequence":
                self.snapshot_sequence = True
            elif w[0] == "bridge":
                routes[w[1]] = s.split(None, 2)[2]
        sock = self.work / "run" / "demod" / "control.sock"
        self.sock = sock
        cmd = [str(self.orch)]
        if not any(a == "--rt-binary" for a in args):
            cmd += ["--rt-binary", str(self.fake_rt)]
        if control:
            cmd += ["--control-socket", str(sock)]
        if marker is not None:
            m = self.work / "setup-marker"
            if marker == "present":
                m.write_text("")
            cmd += ["--setup-marker", str(m)]
        if mkt != "off":
            cmd += ["--marketplace", "--marketplace-poll-ms", "200",
                    "--marketplace-library-dir", str(self.work / "library"),
                    "--marketplace-manifest", str(self.work / "manifest.json"),
                    "--marketplace-pairing-code-bin", "",
                    "--marketplace-pairing-code-file", ""]
            if mkt == "online":
                self.bridge = Bridge(routes)
                threading.Thread(target=self.bridge.serve_forever, daemon=True).start()
                url = "http://127.0.0.1:%d" % self.bridge.server_address[1]
            else:
                # bind and close a socket to get a port nobody listens on
                s = socket.socket()
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
                s.close()
                url = "http://127.0.0.1:%d" % port
            cmd += ["--marketplace-bridge-url", url]
        subst = lambda a: a.replace("{WORK}", str(self.work)).replace("{FAKE_RT}", str(self.fake_rt))
        cmd += [subst(a) for a in args]
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "LC_ALL": "C.UTF-8",
            "LANG": "C.UTF-8",
            "HOME": str(self.work),
            "LD_PRELOAD": str(self.shim),
            "FAKE_RT_LOG": str(self.work / "rt-launch.log"),
            "FAKE_RT_CMD_LOG": str(self.work / "rt-cmd.log"),
            "FAKE_RT_COUNT_FILE": str(self.work / "rt-count"),
            "DEMOD_GOLDEN_MARK": "golden",
        }
        for k, v in env_extra.items():
            env[k] = subst(v)
        self.cmd = cmd
        self.rec("# session " + self.name)
        shown = [subst(a) for a in cmd]
        self.rec("start: " + " ".join(shown))
        for k in sorted(env_extra):
            self.rec("env: %s=%s" % (k, env_extra[k]))
        logf = open(self.work / "orch.log", "wb")
        self.proc = subprocess.Popen(cmd, env=env, stdout=logf, stderr=subprocess.STDOUT,
                                     stdin=subprocess.DEVNULL, start_new_session=True)
        if control:
            deadline = time.time() + 10
            while time.time() < deadline and not sock.exists():
                if self.proc.poll() is not None:
                    break
                time.sleep(0.02)
            if sock.exists():
                self.rec("control socket: created")
            else:
                self.rec("control socket: NOT created")
        else:
            time.sleep(1.0)
            self.rec("control socket: " + ("created" if sock.exists() else "absent (no --control-socket)"))

    def stop(self):
        for c in self.conns.values():
            try:
                c.close()
            except OSError:
                pass
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
                self.rec("teardown: orchestrator killed (did not exit on SIGTERM)")
        if self.bridge:
            self.bridge.shutdown()

    # ── helpers ──────────────────────────────────────────────────
    def conn(self, name):
        c = self.conns.get(name)
        if c is None:
            raise RuntimeError("no connection named " + name)
        return c

    def wait_until(self, pred, ms):
        deadline = time.time() + ms / 1000.0
        while time.time() < deadline:
            if pred():
                return True
            time.sleep(0.02)
        return pred()

    def hb_alive(self):
        r = subprocess.run([str(self.shm_dump), "heartbeat"], capture_output=True, text=True)
        return "rt_alive=1" in r.stdout

    # ── steps ────────────────────────────────────────────────────
    def run_steps(self, steps):
        for s in steps:
            w = s.split()
            op = w[0]
            if op in ("arg", "env", "no-control-socket", "setup-marker", "faust",
                      "marketplace", "bridge", "normalize-timing-counters",
                      "normalize-snapshot-sequence"):
                continue
            if op == "sleep":
                time.sleep(int(w[1]) / 1000.0)
            elif op == "wait-running":
                ms = int(w[1]) if len(w) > 1 else 30000
                ok = self.wait_until(lambda: self.rt_launches() >= 1 and self.hb_alive(), ms)
                self.rec("wait-running: " + ("ok" if ok else "TIMEOUT"))
            elif op == "wait-launches":
                n = int(w[1])
                ms = int(w[2]) if len(w) > 2 else 60000
                ok = self.wait_until(lambda: self.rt_launches() >= n, ms)
                self.rec("wait-launches %d: " % n + ("ok" if ok else "TIMEOUT"))
            elif op == "wait-log":
                rest = s.split(None, 1)[1].strip()
                ms = 10000
                m = re.match(r'^(.*?)\s+(\d+)$', rest)
                if m:
                    rest, ms = m.group(1), int(m.group(2))
                rx = re.compile(rest)
                w = [w[0], rest]
                ok = self.wait_until(lambda: rx.search(self.orch_log()) is not None, ms)
                self.rec("wait-log %s: " % w[1] + ("ok" if ok else "TIMEOUT"))
            elif op == "connect":
                name = w[1] if len(w) > 1 else "c"
                c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                c.settimeout(60)
                c.connect(str(self.sock))
                self.conns[name] = c
                self.rec("connect %s" % name)
            elif op == "close":
                name = w[1] if len(w) > 1 else "c"
                self.conn(name).close()
                del self.conns[name]
                self.rec("close %s" % name)
            elif op in ("send", "send-noreply"):
                # "send NAME LINE": LINE is the raw rest of the line (may be
                # empty or start with spaces); NAME must be an open connection.
                m = re.match(r"^\S+\s+(\S+)(?: (.*))?$", s)
                name = m.group(1)
                line = m.group(2) if m.group(2) is not None else ""
                if name not in self.conns:
                    raise RuntimeError("send: no open connection named %r in: %s" % (name, s))
                c = self.conn(name)
                line = line.replace("{WORK}", str(self.work)).replace("{FAKE_RT}", str(self.fake_rt))
                c.sendall(line.encode("utf-8") + b"\n")
                if op == "send":
                    reply = self.readline(c)
                    self.rec("send  " + json.dumps(line, ensure_ascii=False))
                    self.rec("reply " + reply)
                else:
                    self.rec("send-noreply " + json.dumps(line, ensure_ascii=False))
            elif op == "send-raw-hex":
                name = w[1] if len(w) > 2 else "c"
                hx = w[-1]
                self.conn(name).sendall(bytes.fromhex(hx))
                self.rec("send-raw-hex " + hx)
            elif op == "shutdown-write":
                name = w[1] if len(w) > 1 else "c"
                self.conn(name).shutdown(socket.SHUT_WR)
                self.rec("shutdown-write %s" % name)
            elif op == "read-eof":
                name = w[1] if len(w) > 1 else "c"
                c = self.conn(name)
                c.settimeout(10)
                data = b""
                eof = False
                try:
                    while True:
                        chunk = c.recv(65536)
                        if not chunk:
                            eof = True
                            break
                        data += chunk
                except socket.timeout:
                    pass
                for l in data.decode("utf-8", "replace").splitlines():
                    self.rec("reply " + l)
                self.rec("read-eof %s: %s" % (name, "eof" if eof else "still open"))
            elif op == "stat-socket":
                st = os.stat(self.sock)
                kind = "socket" if stat.S_ISSOCK(st.st_mode) else "other"
                self.rec("stat-socket: %s mode=%04o" % (kind, stat.S_IMODE(st.st_mode)))
                d = os.stat(self.sock.parent)
                self.rec("stat-socket-dir: mode=%04o" % stat.S_IMODE(d.st_mode))
            elif op == "connect-expect-fail":
                c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                try:
                    c.connect(str(self.sock))
                    self.rec("connect-expect-fail: CONNECTED")
                except OSError as e:
                    self.rec("connect-expect-fail: " + errno.errorcode.get(e.errno, str(e.errno)))
                finally:
                    c.close()
            elif op == "dump":
                mkt_args = []
                r = subprocess.run([str(self.shm_dump)] + mkt_args + w[1:], capture_output=True, text=True)
                self.rec("dump " + " ".join(w[1:]) + ":")
                for l in r.stdout.splitlines():
                    self.rec("  " + l)
                if r.returncode != 0:
                    self.rec("  shm_dump exit %d: %s" % (r.returncode, r.stderr.strip()))
            elif op == "signal":
                self.proc.send_signal({"TERM": signal.SIGTERM, "INT": signal.SIGINT}[w[1]])
                self.rec("signal SIG" + w[1])
            elif op == "wait-exit":
                ms = int(w[1]) if len(w) > 1 else 15000
                try:
                    rc = self.proc.wait(ms / 1000.0)
                    self.rec("exit: " + (("status %d" % rc) if rc >= 0 else "signal %d" % -rc))
                except subprocess.TimeoutExpired:
                    self.rec("exit: TIMEOUT")
            elif op == "rt-log":
                p = self.work / "rt-launch.log"
                self.rec("rt-log:")
                for l in (p.read_text().splitlines() if p.exists() else []):
                    self.rec("  " + l)
            elif op == "rt-cmds":
                # let fake_rt drain what is pending
                time.sleep(0.1)
                p = self.work / "rt-cmd.log"
                self.rec("rt-cmds:")
                for l in (p.read_text().splitlines() if p.exists() else []):
                    self.rec("  " + l)
            elif op == "log":
                time.sleep(0.1)
                lines = self.orch_log().splitlines()
                self.rec("log:")
                for l in lines[self.log_seen:]:
                    if not self.periodic(l):
                        self.rec("  " + l)
                self.log_seen = len(lines)
            elif op == "bridge-requests":
                self.rec("bridge-requests: " + " ".join(sorted(set(self.bridge.requests))) if self.bridge else "bridge-requests: none")
            else:
                raise RuntimeError("unknown directive: " + s)

    def readline(self, c):
        buf = self.bufs.get(c, b"")
        while b"\n" not in buf:
            chunk = c.recv(65536)
            if not chunk:
                self.bufs[c] = buf
                return "<EOF>"
            buf += chunk
        line, _, rest = buf.partition(b"\n")
        self.bufs[c] = rest
        return line.decode("utf-8", "replace")

    @staticmethod
    def periodic(line):
        # the status reporter logs every 5 s; how many times depends on timing
        return line.startswith("[orchestrator] RT status:")

    def normalize(self, text):
        reps = [
            (str(self.work), "<WORK>"),
            (str(self.fake_rt), "<FAKE_RT>"),
            (str(self.orch), "<ORCHESTRATOR>"),
        ]
        for a, b in reps:
            text = text.replace(a, b)
        text = re.sub(r'"(now_us|hb_us)":\d+', r'"\1":"<TIME>"', text)
        text = re.sub(r"rt_timestamp_us=\d+", "rt_timestamp_us=<TIME>", text)
        text = re.sub(r"generation=\d+", "generation=<GEN>", text)
        text = re.sub(r"pid=\d+", "pid=<PID>", text)
        text = re.sub(r"(SIGTERM|SIGKILL) → \d+", r"\1 → <PID>", text)
        text = re.sub(r"heartbeat stale by \d+ms", "heartbeat stale by <MS>ms", text)
        text = re.sub(r"<socket: \d+>", "<socket: <FD>>", text)
        text = re.sub(r"http://127\.0\.0\.1:\d+", "http://127.0.0.1:<PORT>", text)
        if self.timing_counters or self.snapshot_sequence:
            text = re.sub(r"\bsnapshot: sequence=\d+", "snapshot: sequence=<SEQ>", text)
        text = re.sub(r"detections=\d+", "detections=<COUNT>", text)
        if self.timing_counters:
            text = re.sub(r"\bevt_ring: (capacity=\d+ write_idx=\S+ read_idx=\S+) pending=\d+\n    floats:[^\n]*",
                          r"evt_ring: \1 pending=<PENDING>\n    floats: <SAMPLES>", text)
            text = re.sub(r"\bpitch_hz=(\S+) pitch_confidence=(\S+)", self.round_pitch, text)
            text = re.sub(r"\brt_callback_count=\d+", "rt_callback_count=<COUNT>", text)
            text = re.sub(r'"callbacks":\d+', '"callbacks":"<COUNT>"', text)
            text = re.sub(r"\b(write_idx|read_idx)=\d+", r"\1=<IDX>", text)
        text = re.sub(r'"uptime_us":([1-9]\d*)', '"uptime_us":"<UPTIME>"', text)
        return self.normalize_log_sections(text)

    def normalize_log_sections(self, text):
        """Apply the log-only rules to the "log:" and "final-log:" sections.

        A log section starts at a "log:" or "final-log:" line and runs
        through the indented lines that follow it. Everything else (control
        replies, shm dumps, rt-log, rt-cmds) is left untouched by these rules.
        """
        lines = text.split("\n")
        out = []
        i = 0
        while i < len(lines):
            if lines[i] not in ("log:", "final-log:"):
                out.append(lines[i])
                i += 1
                continue
            j = i + 1
            while j < len(lines) and lines[j].startswith("  "):
                j += 1
            block = "\n".join(lines[i + 1:j])
            out.append(lines[i])
            out.extend(self.normalize_log_block(block).split("\n"))
            i = j
        return "\n".join(out)

    def normalize_log_block(self, text):
        text = re.sub(r"^(\s*\[supervisor\] \d+ running, \d+ failed\n)(?:\1)+",
                      r"\1", text, flags=re.M)
        text = re.sub(r"exited after \d+s:", "exited after <SEC>s:", text)
        text = re.sub(r"ChildHeartbeatTimeout \d+", "ChildHeartbeatTimeout <US>", text)
        text = re.sub(r"^(\s*\[orchestrator\] (?:evt ring|pitch):.*\n)(?:\1)+", r"\1", text, flags=re.M)
        text = self.drop_shutdown_exit_lines(text)
        return self.canonical_log_order(text)

    @staticmethod
    def round_pitch(m):
        hz = float(m.group(1))
        conf = float(m.group(2))
        return "pitch_hz=%s pitch_confidence=%s" % (
            "%.1f" % hz if hz else m.group(1),
            "%.4f" % conf if conf else m.group(2))

    @staticmethod
    def drop_shutdown_exit_lines(text):
        """During shutdownAll the supervisor cancels the child worker thread,
        which sometimes wins the race to log "exited after <SEC>s: ..." and
        sometimes does not. Drop that line once shutdown has started."""
        out = []
        stopping = False
        for line in text.split("\n"):
            if line.strip() == "[supervisor] shutting down all children":
                stopping = True
            if stopping and re.match(r"^\s*\[[^\]]+\] exited after <SEC>s: ", line):
                continue
            out.append(line)
        return "\n".join(out)

    @staticmethod
    def canonical_log_order(text):
        """Undo benign interleavings of lines written by different threads.

        The supervisor thread logs "[demod-rt] launching" / "pid=" while the
        main thread logs "RT audio child spec registered"; the control thread
        logs "listening" while the supervisor logs "supervisor active" and the
        child's "pid=". Within a run of consecutive lines from that startup
        group, the lines are sorted into a fixed order. Later restarts only
        involve the supervisor thread and are left as they are.
        """
        rank = {
            "[demod-rt] launching": 0,
            "[orchestrator] RT audio child spec registered": 1,
            "[supervisor] supervisor active": 3,
        }

        def key(line):
            body = line.strip()
            if body in rank:
                return rank[body]
            if re.fullmatch(r"\[demod-rt\] pid=<PID>", body):
                return 2
            if body.startswith("[control] listening on "):
                return 4
            if body.startswith("[marketplace] Marketplace publisher enabled at "):
                return 5
            if "] launch failed: " in body and not body.endswith("before startup completed"):
                return 6
            return None

        lines = text.split("\n")
        i = 0
        while i < len(lines):
            if key(lines[i]) is None:
                i += 1
                continue
            j = i
            while j < len(lines) and key(lines[j]) is not None:
                j += 1
            lines[i:j] = sorted(lines[i:j], key=key)
            i = j
        # killGracefully logs "exited after SIGTERM" while the child loop logs
        # "exited after <SEC>s: ..."; the two threads race. Put the child
        # loop's line first, and move it ahead of the "restart #" line.
        res = []
        k = 0
        while k < len(lines):
            res.append(lines[k])
            k += 1
        lines = res
        changed = True
        while changed:
            changed = False
            for k in range(len(lines) - 1):
                a, b = lines[k].strip(), lines[k + 1].strip()
                if a.endswith("exited after SIGTERM") and re.search(r"exited after <SEC>s: ", b):
                    lines[k], lines[k + 1] = lines[k + 1], lines[k]
                    changed = True
                elif re.search(r"\] restart #\d+ in \d+ms$", a) and b.endswith("exited after SIGTERM"):
                    lines[k], lines[k + 1] = lines[k + 1], lines[k]
                    changed = True
        return "\n".join(lines)

    def transcript(self):
        return self.normalize("\n".join(self.out) + "\n")


def capture_one(path, opts, work_root):
    work = Path(tempfile.mkdtemp(prefix=path.stem + "-", dir=work_root))
    s = Session(path, opts.orchestrator, opts.fake_rt, opts.shm_dump, opts.shim, work)
    steps = s.parse()
    try:
        s.start(steps)
        s.run_steps(steps)
    finally:
        s.stop()
        # final log
        time.sleep(0.05)
        lines = s.orch_log().splitlines()
        s.rec("final-log:")
        for l in lines[s.log_seen:]:
            if not s.periodic(l):
                s.rec("  " + l)
        # regions must be gone after shutdown
        r = subprocess.run([str(opts.shm_dump), "regions"], capture_output=True, text=True)
        s.rec("after-exit:")
        for l in r.stdout.splitlines():
            s.rec("  " + l)
        s.rec("after-exit: control socket " + ("still present" if s.sock.exists() else "removed"))
        if not opts.keep_work:
            shutil.rmtree(work, ignore_errors=True)
    return s.transcript()


CONFIG_DIRECTIVES = {
    "arg", "env", "no-control-socket", "setup-marker", "faust", "marketplace",
    "bridge", "normalize-timing-counters", "normalize-snapshot-sequence",
}
STEP_DIRECTIVES = {
    "wait-running", "wait-launches", "wait-log", "sleep", "connect", "close",
    "send", "send-noreply", "send-raw-hex", "shutdown-write", "read-eof",
    "stat-socket", "connect-expect-fail", "dump", "signal", "wait-exit",
    "rt-log", "rt-cmds", "log", "bridge-requests",
}
DUMP_SECTIONS = {"regions", "cmd", "cmd-raw", "snapshot", "heartbeat", "evt", "mkt"}
# Expected header of each session, built from parts so that this file does not
# contain a second licence tag of its own.
SPDX_SESSION = [
    "# " + "SPDX-FileCopyrightText" + ": 2025-2026 DeMoD LLC",
    "# " + "SPDX-License-Identifier" + ": GPL-3.0-only OR LicenseRef-DeMoD-Commercial",
]
NAME_RE = re.compile(r"^\d\d-[a-z0-9-]+$")


def read_utf8(path, errors):
    data = path.read_bytes()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as e:
        errors.append("%s: not valid UTF-8 (%s)" % (path.name, e))
        return None
    if b"\r" in data:
        errors.append("%s: CR line endings" % path.name)
    if not text.endswith("\n"):
        errors.append("%s: no newline at end of file" % path.name)
    return text


def lint_session(path, errors):
    text = read_utf8(path, errors)
    if text is None:
        return
    lines = text.split("\n")
    if lines[:2] != SPDX_SESSION:
        errors.append("%s: missing SPDX header lines" % path.name)
    conns = set()
    steps = 0
    for n, raw in enumerate(lines, 1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        w = raw.split()
        op = w[0]
        where = "%s:%d" % (path.name, n)
        if op not in CONFIG_DIRECTIVES and op not in STEP_DIRECTIVES:
            errors.append("%s: unknown directive %r" % (where, op))
            continue
        if op not in CONFIG_DIRECTIVES:
            steps += 1
        args = w[1:]
        if op in ("normalize-timing-counters", "normalize-snapshot-sequence",
                  "no-control-socket", "stat-socket", "connect-expect-fail",
                  "rt-log", "rt-cmds", "log", "bridge-requests"):
            if args:
                errors.append("%s: %s takes no arguments" % (where, op))
        elif op == "arg":
            if not args:
                errors.append("%s: arg needs at least one word" % where)
        elif op == "env":
            if not args or not all("=" in a for a in args):
                errors.append("%s: env needs KEY=VALUE" % where)
        elif op == "setup-marker":
            if args not in (["present"], ["absent"]):
                errors.append("%s: setup-marker needs present|absent" % where)
        elif op == "faust":
            if len(args) != 1:
                errors.append("%s: faust needs one NAME" % where)
        elif op == "marketplace":
            if args not in (["off"], ["online"], ["offline"]):
                errors.append("%s: marketplace needs off|online|offline" % where)
        elif op == "bridge":
            if len(args) < 2:
                errors.append("%s: bridge needs PATH JSON" % where)
            else:
                try:
                    json.loads(raw.split(None, 2)[2])
                except ValueError as e:
                    errors.append("%s: bridge JSON does not parse (%s)" % (where, e))
        elif op in ("sleep", "wait-launches"):
            if not args or not all(a.isdigit() for a in args) or (op == "sleep" and len(args) != 1) \
                    or (op == "wait-launches" and len(args) > 2):
                errors.append("%s: %s needs a number" % (where, op))
        elif op in ("wait-running", "wait-exit"):
            if len(args) > 1 or (args and not args[0].isdigit()):
                errors.append("%s: %s takes an optional timeout in ms" % (where, op))
        elif op == "wait-log":
            rest = raw.split(None, 1)[1].strip() if len(w) > 1 else ""
            m = re.match(r"^(.*?)\s+(\d+)$", rest)
            if m:
                rest = m.group(1)
            try:
                re.compile(rest)
            except re.error as e:
                errors.append("%s: bad regex (%s)" % (where, e))
            if not rest:
                errors.append("%s: wait-log needs a regex" % where)
        elif op in ("connect", "close", "shutdown-write", "read-eof"):
            if len(args) > 1:
                errors.append("%s: %s takes an optional connection name" % (where, op))
            name = args[0] if args else "c"
            if op == "connect":
                if name in conns:
                    errors.append("%s: connection %r already open" % (where, name))
                conns.add(name)
            elif name not in conns:
                errors.append("%s: %s on connection %r which is not open" % (where, op, name))
            elif op == "close":
                conns.discard(name)
        elif op in ("send", "send-noreply"):
            m = re.match(r"^\S+\s+(\S+)(?: (.*))?$", raw)
            if not m:
                errors.append("%s: %s needs a connection name" % (where, op))
            elif m.group(1) not in conns:
                errors.append("%s: %s on connection %r which is not open" % (where, op, m.group(1)))
        elif op == "send-raw-hex":
            if not args or len(args) > 2:
                errors.append("%s: send-raw-hex needs [NAME] HEX" % where)
            else:
                try:
                    bytes.fromhex(args[-1])
                except ValueError:
                    errors.append("%s: send-raw-hex argument is not hex" % where)
                name = args[0] if len(args) == 2 else "c"
                if name not in conns:
                    errors.append("%s: send-raw-hex on connection %r which is not open" % (where, name))
        elif op == "dump":
            if not args or any(a not in DUMP_SECTIONS for a in args):
                errors.append("%s: dump needs sections from %s" % (where, sorted(DUMP_SECTIONS)))
        elif op == "signal":
            if args not in (["TERM"], ["INT"]):
                errors.append("%s: signal needs TERM|INT" % where)
    if steps == 0:
        errors.append("%s: no steps" % path.name)


def lint_golden(path, errors):
    text = read_utf8(path, errors)
    if text is None:
        return
    name = path.name[: -len(".golden")]
    lines = text.split("\n")
    if not lines or lines[0] != "# session " + name:
        errors.append("%s: first line must be '# session %s'" % (path.name, name))
    if len(lines) < 2 or not lines[1].startswith("start: <ORCHESTRATOR> "):
        errors.append("%s: second line must be the normalized start: command" % path.name)
    for n, l in enumerate(lines, 1):
        if "TIMEOUT" in l or "NOT created" in l or "Traceback" in l:
            errors.append("%s:%d: recorded failure: %s" % (path.name, n, l.strip()))
        if "/tmp/" in l or "/nix/store/" in l or "/workspace/" in l or "/home/" in l:
            errors.append("%s:%d: un-normalized path: %s" % (path.name, n, l.strip()))
    tail = [l for l in lines if l]
    if not tail or tail[-1] not in ("after-exit: control socket removed",
                                   "after-exit: control socket still present"):
        errors.append("%s: must end with the after-exit control socket line" % path.name)
    if "after-exit:" not in lines:
        errors.append("%s: missing after-exit section" % path.name)


def lint():
    errors = []
    sessions = {p.name[: -len(".session")]: p for p in SESSIONS.glob("*.session")}
    goldens = {p.name[: -len(".golden")]: p for p in GOLDEN.glob("*.golden")}
    for extra in sorted(set(p.name for p in SESSIONS.iterdir()) - set(p.name for p in sessions.values())):
        errors.append("sessions/%s: not a .session file" % extra)
    for extra in sorted(set(p.name for p in GOLDEN.iterdir()) - set(p.name for p in goldens.values())):
        errors.append("golden/%s: not a .golden file" % extra)
    for name in sorted(set(sessions) | set(goldens)):
        if not NAME_RE.match(name):
            errors.append("%s: name must look like NN-lower-case-words" % name)
        if name not in goldens:
            errors.append("%s: session has no golden" % name)
        if name not in sessions:
            errors.append("%s: golden has no session" % name)
    for name in sorted(sessions):
        lint_session(sessions[name], errors)
    for name in sorted(goldens):
        lint_golden(goldens[name], errors)
    for e in errors:
        log("lint: " + e)
    if errors:
        log("lint: %d problem(s)" % len(errors))
        return 1
    log("lint: %d sessions and %d goldens well-formed" % (len(sessions), len(goldens)))
    return 0



MVP_DEFERRED_SESSIONS = set()


def _strip_log_sections(text):
    """Return non-log lines for differential comparison (strict on wire/shm/argv/exit)."""
    out = []
    in_log = False
    for line in text.splitlines():
        if line in ("log:", "final-log:"):
            in_log = True
            continue
        if in_log:
            if line.startswith("  "):
                continue
            in_log = False
        out.append(line)
    return out


def _canon_reply_json(raw):
    """Parse a control reply JSON and normalize documented supervisor divergences."""
    obj = json.loads(raw)
    if isinstance(obj, dict):
        data = obj.get("data")
        if isinstance(data, dict) and isinstance(data.get("children"), list):
            for ch in data["children"]:
                if isinstance(ch, dict) and "uptime_us" in ch:
                    # Documented divergences #2/#3: Exsecutor reports live uptime
                    # while running (Haskell reports 0) and 0 on launch failure
                    # (Haskell's launch race briefly accumulated nonzero uptime).
                    ch["uptime_us"] = "<UPTIME>"
    return obj


def diff_transcripts(golden_text, captured_text):
    """Compare golden vs captured in differential mode.

    - log: and final-log: sections are ignored (log wording / backoff divergence).
    - reply <json> lines are compared as parsed JSON values (allowing formatting
      differences and documented uptime_us divergence).
    - All other lines (dumps, rt-log, rt-cmds, socket mode, exit status, etc.)
      are compared strictly.
    Returns a list of human-readable difference strings (empty on match).
    """
    g_lines = _strip_log_sections(golden_text)
    c_lines = _strip_log_sections(captured_text)
    diffs = []
    n = max(len(g_lines), len(c_lines))
    for i in range(n):
        gl = g_lines[i] if i < len(g_lines) else "<EOF>"
        cl = c_lines[i] if i < len(c_lines) else "<EOF>"
        if gl == cl:
            continue
        if gl.startswith("reply ") and cl.startswith("reply "):
            try:
                gj = _canon_reply_json(gl[6:])
                cj = _canon_reply_json(cl[6:])
                if gj == cj:
                    continue
            except Exception:
                pass
        # Marketplace offline (payload_type=6): OS/runtime-specific reason text
        # differs between Haskell Network.Socket and C strerror(errno), which
        # also changes payload_len. Normalize offline.reason to "<REASON>"
        # (requiring a non-empty string) and allow payload_len to differ only on
        # payload_type=6 headers.
        if ("payload_type=6 payload_len=" in gl and "payload_type=6 payload_len=" in cl):
            g_norm = re.sub(r"payload_len=\d+", "payload_len=<LEN>", gl)
            c_norm = re.sub(r"payload_len=\d+", "payload_len=<LEN>", cl)
            if g_norm == c_norm:
                continue
        if gl.lstrip().startswith("payload=") and cl.lstrip().startswith("payload="):
            try:
                gj = json.loads(gl.lstrip()[len("payload="):])
                cj = json.loads(cl.lstrip()[len("payload="):])
                if (isinstance(gj, dict) and isinstance(cj, dict)
                        and isinstance(gj.get("offline"), dict)
                        and isinstance(cj.get("offline"), dict)
                        and isinstance(gj["offline"].get("reason"), str)
                        and isinstance(cj["offline"].get("reason"), str)
                        and len(cj["offline"]["reason"]) > 0):
                    gj["offline"]["reason"] = "<REASON>"
                    cj["offline"]["reason"] = "<REASON>"
                    if gj == cj:
                        continue
            except Exception:
                pass
        diffs.append("line %d:\n  golden:   %s\n  captured: %s" % (i + 1, gl, cl))
    return diffs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--orchestrator", type=Path)
    ap.add_argument("--lint", action="store_true")
    ap.add_argument("--fake-rt", type=Path, default=HERE / "build" / "fake_rt")
    ap.add_argument("--shm-dump", type=Path, default=HERE / "build" / "shm_dump")
    ap.add_argument("--shim", type=Path, default=HERE / "build" / "rt_priv_shim.so")
    ap.add_argument("--session", action="append")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--differential", action="store_true")
    ap.add_argument("--core-only", action="store_true")
    ap.add_argument("--update", action="store_true")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--keep-work", action="store_true")
    opts = ap.parse_args()
    if opts.lint:
        return lint()
    if opts.orchestrator is None:
        ap.error("--orchestrator is required unless --lint is given")
    opts.orchestrator = opts.orchestrator.resolve()
    opts.fake_rt = opts.fake_rt.resolve()
    sessions = sorted(SESSIONS.glob("*.session"))
    if opts.session:
        sessions = [p for p in sessions if p.name[: -len(".session")] in opts.session]
    if opts.core_only:
        skipped = [p.name[: -len(".session")] for p in sessions if p.name[: -len(".session")] in MVP_DEFERRED_SESSIONS]
        sessions = [p for p in sessions if p.name[: -len(".session")] not in MVP_DEFERRED_SESSIONS]
        if skipped:
            log("core-only: skipping MVP-deferred sessions: " + ", ".join(skipped))
    if not sessions:
        log("no sessions")
        return 2
    if os.geteuid() == 0:
        log("note: running as root; the shim is not needed but is still preloaded")
    # the IPC names are global: refuse to run beside another orchestrator
    busy = [n for n in ("demod-params", "demod-audio-cmd", "demod-audio-evt", "demod-heartbeat")
            if Path("/dev/shm/" + n).exists()]
    if busy:
        log("refusing to start: /dev/shm already has " + ", ".join(busy))
        return 2
    out = opts.out or (Path(tempfile.mkdtemp(prefix="golden-out-")) if (opts.check or opts.differential or opts.runs > 1) else GOLDEN)
    out.mkdir(parents=True, exist_ok=True)
    work_root = Path(tempfile.mkdtemp(prefix="demod-golden-"))
    failures = 0
    first = {}
    for run in range(opts.runs):
        for p in sessions:
            name = p.name[: -len(".session")]
            t = capture_one(p, opts, work_root)
            if run == 0:
                first[name] = t
                (out / (name + ".golden")).write_text(t)
            elif t != first[name]:
                failures += 1
                log("NONDETERMINISTIC: %s (run %d)" % (name, run + 1))
                sys.stderr.writelines(difflib.unified_diff(first[name].splitlines(True), t.splitlines(True), "run1", "run%d" % (run + 1)))
            bad = [l for l in t.splitlines() if "TIMEOUT" in l or "NOT created" in l]
            if bad:
                failures += 1
                log("PROBLEM in %s: %s" % (name, bad))
    if opts.runs > 1 and failures == 0:
        log("determinism: %d sessions identical across %d runs" % (len(sessions), opts.runs))
    if opts.check:
        for p in sessions:
            name = p.name[: -len(".session")]
            g = GOLDEN / (name + ".golden")
            if not g.exists():
                failures += 1
                log("MISSING golden: " + g.name)
            elif g.read_text() != first[name]:
                failures += 1
                log("DIFFERS: " + g.name)
                sys.stderr.writelines(difflib.unified_diff(g.read_text().splitlines(True), first[name].splitlines(True), "golden", "captured"))
        if failures == 0:
            log("check: %d goldens reproduced" % len(sessions))
    if opts.differential:
        for p in sessions:
            name = p.name[: -len(".session")]
            g = GOLDEN / (name + ".golden")
            if not g.exists():
                failures += 1
                log("MISSING golden: " + g.name)
                continue
            d = diff_transcripts(g.read_text(), first[name])
            if d:
                failures += 1
                log("DIFFERS (differential): %s (%d diff(s))" % (g.name, len(d)))
                for item in d[:20]:
                    sys.stderr.write(item + "\n")
            else:
                log("PASS (differential): " + name)
        if failures == 0:
            log("differential: %d/%d sessions passed" % (len(sessions), len(sessions)))
    shutil.rmtree(work_root, ignore_errors=True)
    if (opts.check or opts.differential or opts.runs > 1) and not opts.out:
        log("captured output kept in " + str(out))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
