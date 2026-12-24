# orchestrator-exsc: Exsecutor implementation of demod-orchestrator

<!--
Copyright (C) 2025-2026 DeMoD LLC
SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
-->

This directory will hold a second implementation of `demod-orchestrator`
(`audio-stack/orchestrator/`, Haskell), written as a pure Exsecutor core
(protocol, state machine, supervision policy) plus a small portable C11 host
(control socket, shared memory, fork/exec supervision of `demod-rt`, one poll
loop). The layout follows `monarchy-handbook`: `exsc --emitte c` emits C that
cross-compiles, including to riscv64.

**Status: PR 1.** Only the golden capture harness in `tests/` exists so
far. The Haskell orchestrator is unchanged and remains the reference.

## Transports

What the Haskell orchestrator actually speaks, and therefore what the port
must reproduce:

- **Control socket:** JSON-lines (one JSON object per line, one reply line
  per request) over an `AF_UNIX` stream socket. It is off unless
  `--control-socket PATH` is given; `$XDG_RUNTIME_DIR/demod/control.sock` is
  the path Monarchy's start script passes, not a default in the orchestrator.
- **Shared memory:** the orchestrator creates and owns `/demod-params` (the
  params triple buffer, single writer: the orchestrator), `/demod-audio-cmd`
  (commands to `demod-rt`), `/demod-audio-evt` (events and the mono tap from
  `demod-rt`), `/demod-heartbeat`, and, with `--marketplace`,
  `/demod-mkt-shm`.
- **Child process:** `demod-rt` is started with fork/exec and supervised;
  its argv always includes `--core N` from `--rt-core`.
- **Marketplace bridge:** with `--marketplace`, HTTP requests to the local
  bridge, whose answers are published into `/demod-mkt-shm`.
- **BT-MIDI:** with `--bt-midi` on a build with the bt-midi flag, outbound
  BLE-MIDI to a paired host.
- **No OSC on the wire.** Despite its name, the "OSC Router"
  (`OSCRouter.hs`) is an in-process aggregator: it merges the pitch, tempo,
  FX and synth state and writes the params triple buffer. Its module header
  lists "External OSC (UDP port 9000, future)", which is not implemented, and
  the snapshot field `osc_route_version` is never written. There are no OSC
  addresses or packets to reproduce. Earlier descriptions of the port that
  listed "OSC" as a transport meant this router.

## Scope and decisions

- The port covers the full Haskell orchestrator: control socket, supervision,
  the OSC Router (an in-process aggregator that writes the params triple
  buffer; there is no OSC on the wire), Ulation pitch detection, the
  marketplace shm publisher and BT-MIDI.
- Once parity is proven, the last PR makes the Exsecutor orchestrator the
  default, with the Haskell one kept as a fallback for a release.
- The wire format stays byte-exact, including aeson's parse-error text.
  Behavioural bugs found in the Haskell version are recorded as-is in the
  goldens, but will be fixed deliberately in the Exsecutor version and tracked
  as documented divergences (see "Known Haskell quirks" below).
- The control socket keeps Haskell's behaviour: off unless
  `--control-socket PATH` is given. `--core` is always passed explicitly to
  `demod-rt`, from `--rt-core` (default 4). CLI flags the Haskell code
  ignores (`--restart-delay-ms`, `--max-restart-ms`,
  `--shutdown-timeout-ms`, `--data-dir`) stay no-ops.
- Licence of new files: `GPL-3.0-only OR LicenseRef-DeMoD-Commercial`, like
  the rest of `audio-stack/`.

## Plan

The port lands as an MVP first, so that riscv64 (MonarchyOS on the JH7110)
gets a usable orchestrator without waiting for the long tail. Full scope
(marketplace, BT-MIDI, Ulation) remains the goal and follows core parity.

**MVP (PRs 2-6):** a riscv64-usable binary with the control socket,
router/slots, supervisor and child argv.

1. **Golden capture harness** (this PR): record the Haskell orchestrator's
   behaviour into `tests/golden/`.
2. Exsecutor JSON codec: parser plus an encoder that matches aeson byte for
   byte, tested against the goldens (14-floats-unrounded is the exact target
   for number formatting).
3. Control dispatch in Exsecutor: all ops, validation, exact error strings.
4. Router and slot state: shadow state, `list_slots`, snapshot fields,
   command-ring records, slot table and child argv with explicit `--core`.
5. Supervisor state machine: states, backoff, heartbeat timeout, reconfigure
   restarts, launch-failure codes, shutdown. Time is an input, so tests are
   deterministic.
6. C11 host: socket, shm (reusing `audio-stack/ipc/include`), fork/exec with
   pre-exec setup, signals, single poll loop, same CLI as Haskell. The host
   owns only syscall plumbing: no policy in C, so the protocol, state and
   supervision logic stay auditable in Exsecutor. In the MVP,
   `--marketplace`, `--bt-midi` and Ulation pitch detection are clearly
   refused or stubbed (for example a logged "not implemented in the MVP"
   message), never silently half-working.

**After the MVP:**

7. Differential tests of the MVP: run Haskell and Exsecutor on the same
   sessions with `fake_rt` and diff responses, shm and child argv; also point
   `tests/ctl_wire.sh` at the new binary.
8. riscv64 and Nix: `emit-c` on x86-64, `pkgsCross.riscv64` build from the
   emitted C, differential tests under qemu-riscv64. The MVP can ship on
   riscv64 from here.
9. Port the rest: Ulation pitch detection, the marketplace shm publisher and
   BT-MIDI, each with its own goldens and differential tests.
10. Switch the default to the Exsecutor orchestrator once parity is proven,
    keeping Haskell as a fallback for a release.

## Golden capture harness

`tests/capture.py` starts the Haskell orchestrator with `tests/fake_rt`
(a stand-in for `demod-rt`), replays each `tests/sessions/*.session`, and
writes one normalized transcript per session to `tests/golden/*.golden`.

| File | Purpose |
|---|---|
| `tests/fake_rt.c` | stub `demod-rt`: logs argv, CPU affinity, scheduler policy and a marker environment variable per launch; drives the heartbeat; drains the command ring into a log and answers PING with PONG; can push a tone and event frames into the event ring; can exit, stall its heartbeat, skip heartbeats or ignore SIGTERM, per launch |
| `tests/shm_dump.c` | read-only observer of `/demod-params` (latest snapshot, without consuming it), `/demod-audio-cmd`, `/demod-audio-evt`, `/demod-heartbeat` and `/demod-mkt-shm` |
| `tests/shim/rt_priv_shim.c` | **test-only** `LD_PRELOAD` library, see below |
| `tests/capture.py` | capture driver, normalizer and checker |
| `tests/sessions/*.session` | scripted sessions |
| `tests/golden/*.golden` | committed normalized transcripts |
| `tests/Makefile` | builds the helpers; `update`, `check`, `determinism` |

### Regenerating and checking

```sh
nix build .#demod-orchestrator          # from the repository root
cd audio-stack/orchestrator-exsc/tests
make check       ORCHESTRATOR=$PWD/../../../result/bin/demod-orchestrator
make determinism ORCHESTRATOR=$PWD/../../../result/bin/demod-orchestrator RUNS=3
make update      ORCHESTRATOR=$PWD/../../../result/bin/demod-orchestrator
```

`check` exits non-zero on any difference and prints a unified diff.
`make lint` (or `./capture.py --lint`) checks without an orchestrator that
every session has a golden and vice versa, that session directives, their
arguments and connection names are valid, and that goldens have the expected
header and trailer and no recorded timeouts or un-normalized paths.
`determinism` captures every session RUNS times and fails if the normalized
transcripts differ. Add `--session NAME` to run one session. Requirements:
Python 3, a C compiler, and no other running orchestrator, because the shm
names are global (the driver refuses to start if they exist).

### Running without real-time privileges

Before exec, the supervisor puts the child in `SCHED_FIFO`, raises
`RLIMIT_MEMLOCK` to unlimited and calls `mlockall`. Unprivileged containers
and CI runners usually deny these, and the child then exits 201, 202 or 203
and is marked Failed without a restart. The driver therefore preloads
`build/rt_priv_shim.so`, which makes `sched_setscheduler`, `setrlimit` and
`mlockall` return success without doing anything. **The shim is test-only:**
never install it or preload it outside this harness, because it silently
disables real-time scheduling and memory locking. As a result, the child's
logged scheduler policy is `other`, not `fifo`.

### Session language

One directive per line, `#` starts a comment. Configuration: `arg`,
`env KEY=VALUE`, `no-control-socket`, `setup-marker present|absent`,
`faust NAME`, `marketplace online|offline`, `bridge PATH JSON`,
`normalize-timing-counters`, `normalize-snapshot-sequence`. Steps:
`wait-running`, `wait-launches N`, `wait-log REGEX [MS]`, `sleep MS`, `connect`/`close`, `send NAME LINE`,
`send-noreply`, `send-raw-hex`, `shutdown-write`, `read-eof`,
`stat-socket`, `connect-expect-fail`, `dump SECTION...`, `signal TERM|INT`,
`wait-exit`, `rt-log`, `rt-cmds`, `log`, `bridge-requests`. `{WORK}` is
the session's temporary directory. Details are in the `capture.py` docstring.

### Normalization

**Rule:** wire data (control replies, shm payloads and dumps, child argv and
affinity in `rt-log`, command-ring records in `rt-cmds`) is normalized only
for paths, process ids and clocks, plus the documented time-derived fields
and exceptions listed below. Floats, counters and other values on the wire are otherwise
compared byte for byte. Log-line dropping, collapsing and reordering apply
only to the `log:` and `final-log:` sections, never to wire data. The
differential tests (PR 7) must keep this rule, so that normalization cannot
hide a real difference between the Haskell and Exsecutor orchestrators.
Every exception is listed here and tied to the sessions that use it.

Wire data, all sessions:

| Field | Replacement | Why |
|---|---|---|
| session work dir, fake_rt path, orchestrator path | `<WORK>`, `<FAKE_RT>`, `<ORCHESTRATOR>` | paths: checkout and temp dir |
| `now_us`, `hb_us`, snapshot `timestamp_us`, heartbeat `rt_timestamp_us` | `<TIME>` | clocks |
| `uptime_us` in `get_health` when nonzero | `"<UPTIME>"` | clock: accumulated real run time |
| marketplace bridge port in URLs | `<PORT>` | ephemeral port, like a path |
| marketplace `generation` | `<GEN>` | written by `shm_dump`, not `capture.py`: counts publisher polls, so it depends on timing |
| fd number in the marketplace offline `reason` (`<socket: N>`) | `<socket: <FD>>` | exception: the fd number varies between runs; the rest of the OS error text is kept |

Wire data, documented exceptions limited to specific sessions:

| Field | Replacement | Sessions | Why |
|---|---|---|---|
| snapshot `sequence` | `<SEQ>` | every session that dumps the snapshot: `normalize-snapshot-sequence` (01, 02, 03, 04, 14) or `normalize-timing-counters` (10) | exception: the number of router publishes depends on how its 10 ms ticks line up with the updates. Under load, 01, 02 and 14 showed 2 where they usually show 1; in 10 pitch detections keep publishing. No other session dumps the snapshot |
| `pitch_hz` (1 decimal), `pitch_confidence` (4 decimals) | rounded | `normalize-timing-counters` (10) | exception: detected pitch jitters by about 0.002 Hz between runs, so it cannot be an exact target |
| callback counts (`rt_callback_count`, `get_health` `callbacks`), ring `write_idx`/`read_idx`, pending event-ring samples and their floats | placeholders | `normalize-timing-counters` (10) | exception: fake_rt pushes tone samples continuously, so these count elapsed time |

Logs only (`log:` and `final-log:` sections): `pid=`, `SIGTERM → ` and
`SIGKILL → ` become `<PID>`; `exited after Ns` becomes `exited after <SEC>s`;
`heartbeat stale by Nms` and `ChildHeartbeatTimeout N` become `<MS>` and
`<US>`; `detections=N` becomes `<COUNT>`. The 5 s `RT status` lines are
dropped when recorded. Consecutive repeats of `N running, M failed` and of
identical `evt ring`/`pitch` lines are collapsed. Startup lines written by
different threads (`launching`, `RT audio child spec registered`, `pid=`,
`supervisor active`, `listening`, marketplace enabled, early
`launch failed`) are sorted into a fixed order when adjacent. In a
reconfigure, `exited after SIGTERM` (logged by the killer) races with
`exited after <SEC>s` and `restart #` (logged by the child loop); the order
is canonicalized to exit, SIGTERM-exit, restart. During shutdown the child
loop's `exited after <SEC>s` line is dropped, because the worker thread is
cancelled and the line is sometimes missing.

### Sessions and coverage

| Session | Covers |
|---|---|
| 01-control-basic | socket and shm modes, health, ping, tempo, params, bypass, synth, notes, slot mixer, `list_slots`, `load_fx`/`synth.load`/`unload_fx`/`synth.unload` with child argv, command ring drained by fake_rt, snapshot, reconfigure restarts |
| 02-control-errors | exact aeson parse errors, non-object requests, legacy `cmd`, id echoing, validation and range errors, number formatting, duplicate keys, half-close |
| 03-connections | two concurrent clients, pipelined requests |
| 04-no-control-socket | socket off by default; ignored flags accepted |
| 05-defaults-and-slots | default `--core 4`, affinity 4, initial `--faust-lib` slots |
| 06-supervision-restart | child exits (code 3, then 0), restart counter and backoff |
| 07-supervision-heartbeat | heartbeat timeout and restart; a child that never heartbeats is not timed out |
| 08-supervision-sigkill | SIGINT shutdown, child ignoring SIGTERM gets SIGKILL |
| 09-launch-failure | missing RT binary, exit 204, Failed, no restart, `load_fx` refused |
| 10-ulation-pitch | tone into the event ring, detected pitch in the snapshot, event frames counted in the log |
| 11-marketplace-online | marketplace shm status payload from a canned local bridge |
| 12-marketplace-offline | marketplace shm offline payload |
| 13-bt-midi-disabled | `--bt-midi` on a build without the bt-midi flag |
| 14-floats-unrounded | fixed floats recorded unrounded: aeson number formatting in replies and `list_slots` (440, 440.0, 440.5, 0.1, 1e-7, 123456789.125, negatives, -0.0, large and long decimals), and the float32 values in the snapshot and command ring |
| 15-rt-core-2-argv-affinity | `--rt-core 2` gives child argv `--core 2` and affinity 2, on the first launch, after a `load_fx` restart and after a crash restart |

TODO for later PRs:

- BT-MIDI output: the Nix build disables the bt-midi flag. Capturing BLE-MIDI
  messages needs a bt-midi build linked against a stub `libdemod_bt` that logs
  `demod_bt_midi_send`.
- `--synth` note tracking driven by detected pitch (command ring notes).
- Marketplace pairing-code minting and QR output, library directory listing,
  degraded mode after the bridge goes away.
- Ulation pitch: exact unrounded float values. Detected pitch is computed
  from the tone and jitters between runs, so 10-ulation-pitch rounds it;
  14-floats-unrounded covers exact float formatting with control-set values
  instead. Also pitch going back to "none" after silence.
- Command-ring-full behaviour, and concurrent clients pushing to the
  single-producer ring at the same time.
- Differential mode: run the Exsecutor binary through the same sessions
  (PR 7).
- CI job that builds the Haskell orchestrator and runs `make check`. Not added
  here because CI does not build the orchestrator today and a GHC build is
  costly; planned together with the Exsecutor build jobs. CI does already run
  the `orchestrator-exsc harness` job, which builds the helpers with
  `-Wall -Wextra -Werror` and runs `capture.py --lint`.

### Known Haskell quirks recorded in the goldens

These are recorded as Haskell behaves. The wire format stays byte-exact in
the port, but these behavioural quirks are candidates to fix deliberately in
the Exsecutor version, each tracked as a documented divergence:

- Reconfigure backoff: `load_fx`/`unload_fx`/`synth.load`/`synth.unload`
  reset the restart counter, so the log always says `restart #1`, but the
  backoff delay keeps doubling across reconfigures: 200, 400, 800, 1600 ms
  (01-control-basic).
- During shutdown the child loop's `exited after <SEC>s` line is sometimes
  missing (dropped by normalization).
- `list_slots` reports `slots[i].value` from the parameter indexed by slot,
  while `set_param` writes the parameter indexed by `idx`.
- `uptime_us` in `get_health` is accumulated completed uptime, so it is 0
  while the child is running.
