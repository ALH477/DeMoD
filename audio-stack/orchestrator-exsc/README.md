# orchestrator-exsc: Exsecutor implementation of demod-orchestrator

<!--
Copyright (C) 2025-2026 DeMoD LLC
SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
-->

This directory holds the **default** implementation of `demod-orchestrator`,
written as a pure Exsecutor core (protocol, state machine, supervision policy,
Ulation YIN pitch detection + `--synth` note tracker, Marketplace bridge, and
BLE-MIDI) plus a small portable C11 host (control socket, shared memory,
fork/exec supervision of `demod-rt`, non-blocking HTTP & helper subprocesses,
single `poll()` loop). The layout follows `monarchy-handbook`: `exsc --emitte c`
emits portable C11 that cross-compiles cleanly to `riscv64`.

**Status: Default (`packages.<system>.demod-orchestrator`).** Full parity with
the Haskell orchestrator (`audio-stack/orchestrator/`) is proven across all 16
recorded differential golden sessions, 6 pure-Exsecutor unit suites (byte-identical
across x86-64 C11, freestanding `fasmg`, and `riscv64` under `qemu-riscv64`),
and host integration tests for Marketplace pairing-code/QR helpers and BT-MIDI.
The Haskell orchestrator remains intact as a fallback at
`packages.<system>.demod-orchestrator-haskell`.

### Migration & fallback

- **CLI & wire protocol:** Identical flags, defaults (`--rt-core 4`, control
  socket off unless `--control-socket PATH` is passed), JSON-lines control ops,
  and shared-memory layouts. No caller changes are required.
- **Falling back to Haskell:** Build or run `nix build .#demod-orchestrator-haskell`
  (which installs `bin/demod-orchestrator`), or build directly from
  `audio-stack/orchestrator/` with `cabal build`. Note that the Haskell fallback
  is unavailable on `riscv64-linux` (GHC cannot bootstrap there); `riscv64`
  always uses the Exsecutor build.
- **Known divergences from Haskell:** See [Ported subsystems & documented divergences](#ported-subsystems--documented-divergences) below (3 intentional supervision bug fixes plus POSIX `strerror(errno)` wording for offline Marketplace reasons).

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
- **Parity rule:** small logic or formatting differences from Haskell are
  acceptable when they are not quality issues. The differential tests (PR 7)
  compare control replies as parsed JSON values rather than raw bytes (so
  harmless formatting differences like `440` vs `440.0` or key order are
  allowed), while values, fields, error codes/messages, states, shm payloads
  and child argv must match and doubles must round-trip exactly. The JSON codec
  still aims for byte-identical `aeson` output where practical, including
  `aeson`'s parse-error text. Behavioural bugs found in the Haskell version
  are recorded as-is in the goldens, but will be fixed deliberately in the
  Exsecutor version and tracked as documented divergences (see "Known Haskell
  quirks" below).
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

1. **Golden capture harness** (#7): record the Haskell orchestrator's
   behaviour into `tests/golden/`.
2. **Exsecutor JSON codec** (this PR): parser plus an encoder that matches
   aeson byte for byte, tested against the goldens (including
   `14-floats-unrounded`) and aeson 2.2.3.0 vectors.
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

## JSON codec (PR 2)

`src/json.exsc` is a pure-Exsecutor RFC 8259 JSON parser and `aeson`-compatible
encoder using a caller-owned fixed-capacity `JsonArena` (zero heap allocation,
zero syscalls, every function <= 6 parameters so both `--emitte c` and the
freestanding x86-64 `fasmg` reference backend compile it).

| File | Purpose |
|---|---|
| `src/json.exsc` | JSON parser, AST/builder (`JsonArena`), and `aeson` 2.2.3.0-compatible encoder |
| `src/json_test_main.exsc` | host-less stdin/stdout test driver (uses only `ambitus`: `read`/`write`/`exit_group`) |
| `src/hospes_json_test.c` | minimal portable C11 host for `json-test` |
| `Makefile` | `all`, `emit-c`, `build-from-c CC=...`, `ref`, `check`, `clean` |
| `tests/gen_aeson_vectors.hs` | Haskell/`aeson` 2.2.3.0 reference vector generator |
| `tests/aeson_vectors.tsv` | committed reference vectors generated by `gen_aeson_vectors.hs` |
| `tests/run-json-tests.py` | host-less test runner over stdin/stdout (goldens + aeson vectors + C11-vs-fasmg parity) |

### Building and testing

```sh
cd audio-stack/orchestrator-exsc
make emit-c                                             # emit build/json-test.gen.c
make                                                    # build build/json-test (gcc)
make ref                                                # build build/json-test.ref (freestanding fasmg)
make check                                              # run tests + C11-vs-fasmg parity

# Cross-compile for riscv64 and test under qemu-riscv64:
CC='riscv64-linux-gnu-gcc -static' make build-from-c BIN=build/json-test-riscv64
python3 tests/run-json-tests.py --bin 'qemu-riscv64 build/json-test-riscv64' --ref build/json-test.ref
```

### Aeson 2.2.3.0 compatibility rules

- **Objects:** keys are stored and emitted in sorted UTF-8 byte order (identical
  to Unicode code-point order, matching `aeson`'s ordered `KeyMap`), with no
  spaces and **first-wins** duplicate-key semantics (`{"a":1,"a":2}` → `{"a":1}`).
- **Strings:** decodes all RFC 8259 escapes including `\uXXXX` and UTF-16
  surrogate pairs (`\uD800..�` + `\uDC00..�` → 4-byte UTF-8),
  rejecting lone/mismatched surrogates and unescaped control bytes `< 0x20`.
  Encodes `\"`, `\`, `\n`, `\r`, `\t`, and all other bytes `< 0x20` as
  lowercase `\u00xx` (including `0x08` → `\u0008` and `0x0c` → `\u000c`); `/`
  and non-ASCII UTF-8 pass through verbatim.
- **Numbers:** parsed numbers are stored as exact decimal `Scientific` values
  `(sign, digits, exp10)` without float conversion. Encoding matches
  `Data.Aeson.Encoding.Internal.scientific` + `scientificBuilder Generic`:
  - `0 <= exp10 <= 1024`: exact integer digits with no `.0` (e.g. `0`, `1000`, `1e20`).
  - `exp10 < 0 || exp10 > 1024`: strip trailing zeros, let `k = digits_len + exp10`.
    For `k < 0 || k > 7` (`|x| < 0.1` or `|x| >= 1e7`), emit scientific notation
    `d.ddd...e<k-1>` (`.0` if single digit, e.g. `1.0e-7`, `1.23456785e7`);
    for `0 <= k <= 7`, emit fixed-point (`0.65`, `-0.5`, `132.5`).
  - `-0` normalizes to `0`, `-0.0` normalizes to `0.0`.
  - `json_new_f64` implements an exact shortest round-trip IEEE-754 `f64`
    formatter (pure-Exsecutor Steele & White Dragon4 using 42-limb base-`2^30`
    fixed bignums, matching `GHC.Float.floatToDigits 10` /
    `Data.Scientific.fromFloatDigits`), plus `NaN` → `null`, `+Inf` →
    `"+inf"`, `-Inf` → `"-inf"`, and `±0.0` → `0`.
- **Parse errors:** `json_parse` emits `aeson` 2.2.3.0's `Data.Aeson.Decoding`
  messages (prefixed with `"parse: "` by the control layer), matching every
  golden parse error byte for byte (`Unexpected end-of-input, expecting JSON value`,
  `Unexpected "not json", expecting record key literal or }`, `Trailing garbage`,
  `Unexpected end-of-input while parsing string literal`) plus standard object,
  array, number, control-character (`"Unespected..."`) and invalid-escape/UTF-8
  messages.

### Known aeson-compatibility gaps

- **Fixed bounds:** nesting depth is capped at `JSON_MAX_DEPTH = 64`
  (`Maximum nesting depth exceeded`) and arena capacities are fixed (16 KiB
  input, 32 KiB string/output buffers, 2048 nodes/elements/members), whereas
  `aeson` allocates dynamically with no fixed depth limit.
- **Unmatched parse-error edge cases:** non-ASCII raw bytes in `Unexpected "..."`
  snippets are copied verbatim rather than Haskell `ByteString` `Show` decimal
  escapes (`\NNN`), and rare internal `aeson` errors (e.g. raw invalid UTF-8
  outside strings or exponents exceeding `i64`) are not individually emulated.

## Control-op dispatch (PR 3)

`src/control.exsc` implements the full `DeMoD.Control` JSON-lines protocol and
the router/slot shadow state it reports, in pure Exsecutor (zero syscalls, zero
heap allocation, every function `<= 6` parameters).

| File | Purpose |
|---|---|
| `src/control.exsc` | Envelope parsing, all 20 control ops, router & slot shadow state, `json_new_f32` Dragon4, pure `ControlOut` events |
| `src/control_test_main.exsc` | Host-less stdin/stdout test driver (derives only `ambitus`: `read`/`write`/`exit_group`) |
| `tests/run-control-tests.py` | Golden replay (all 15 sessions), `rt-cmds` & snapshot verification, edge-case suite, 3-target parity |

### Scope and design

- **Envelope:** accepts `"op"` or `"verb"` (`"op"` takes precedence, matching
  Haskell's `lookupKey "op" obj <|> lookupKey "verb" obj`), echoes `"id"` only
  when it is a JSON string (else `""`), emits `"v": 1`, supports `"args"`
  nesting for all `synth.*` ops, uses round-half-to-even (`asInt`) for integer
  parameters, and preserves exact `aeson` parse errors (`"parse: ..."`) and
  validation error strings.
- **All 20 `DeMoD.Control` ops:** `ping`, `get_health`, `list_slots`,
  `load_fx`, `unload_fx`, `bypass_fx`, `set_param`, `set_bpm`, `set_gain`,
  `synth.load`, `synth.unload`, `synth.mode`, `synth.gain`,
  `synth.note_on`, `synth.note_off`, `synth.all_notes_off`,
  `set_slot_gain`, `set_slot_pan`, `set_slot_mute`, `set_slot_solo`.
  Ulation, Marketplace and BT-MIDI have no control-socket ops in `DeMoD.Control`
  (they are background subsystems), so no MVP control-op stubs were needed.
- **Pure side-effect boundary:** `control_dispatch` never performs syscalls.
  Command-ring records (`cmd_floats[0..4]`), snapshot dirty notifications
  (`snapshot_updated`), and `demod-rt` restart requests (`reconfigure_rt`) are
  returned in `ControlOut` for the C11 host (PR 6) to execute. For `load_fx`
  and `synth.load`, after argument validation the core returns
  `CTL_NEED_HOST_PATH` so the host performs `stat`/`realpath` and calls
  `control_finish_load` — keeping JSON parsing, `"instrument:"` prefixing,
  and error formatting 100% in Exsecutor.
- **`Float` parity in `list_slots`:** `json_new_f32` runs Steele & White
  Dragon4 over binary32 mantissa/exponent using `json.exsc`'s `JsonD4` bignums,
  matching `aeson`'s `ToJSON Float` byte for byte on all 16 `fx_params`.

### Divergences from Haskell and fixed bounds

- **Wire behaviour:** zero divergences on the 126 golden control requests (all
  126 match byte for byte), 66 `rt-cmds` records, and 5 post-control snapshot
  dumps.
- **Fixed capacities:** slot paths and request `id`s saved across the two-phase
  `load_fx`/`synth.load` boundary are capped at 256 bytes, and `HostInput`
  holds up to 4 supervised children (64-byte names).

### Exsecutor limitations hit in PR 3

- `%` and bitwise operators (`|`, `&`, `^`, `<<`, `>>`) are not surface
  symbol tokens (e.g. `<` and `>` are reserved for generic delimiters); parity
  checks and `fx_bypass_mask` bit manipulation use integer division and powers
  of two instead.
- String literals passed to `Scriptor.scribe` do not interpret `\n` escapes;
  the test driver emits newlines explicitly via `s.scribe_octeto(10)`.
- `EXS-E0310` (aliased `&mutabilis` reads), `EXS-E0308` (large integer
  literals), and the 6-parameter `fasmg` limit were respected throughout.

## Supervisor state machine and child argv (PR 5)

`src/supervisor.exsc` and `src/argv.exsc` implement the `demod-rt` supervision
state machine and child-argv builder in pure Exsecutor (zero syscalls, zero
heap allocation, every function <= 6 parameters for `fasmg` compatibility).
Time (`now_us`, monotonic microseconds) is an explicit input event so tests are
100% deterministic without sleeps or processes.

| File | Purpose |
|---|---|
| `src/argv.exsc` | Child-argv builder: always emits `--core <rt_core>` (default 4), then `--faust-slot <i> <path>` for loaded slots `0..15` with `instrument:` prefix for synth slots (idempotent); NUL-terminated entries in `ArgvOut.buf` |
| `src/supervisor.exsc` | Pure supervision state machine (`Starting`, `Running(pid)`, `Restarting(n)`, `Failed(code)`, `Stopped`), backoff, heartbeat timeout, graceful kill (`SIGTERM` → 5000 ms → `SIGKILL` → reap), reconfigure, shutdown, health query |
| `src/supervisor_test_main.exsc` | Host-less stdin/stdout test driver (uses only `ambitus`: `read`/`write`/`exit_group`) |
| `tests/run-supervisor-tests.py` | Deterministic test suite replaying timelines derived from goldens 01, 05, 06, 07, 08, 09, 15 plus unit tests and C11-vs-fasmg parity |

### Building and testing

```sh
cd audio-stack/orchestrator-exsc
make supervisor ref-supervisor check-supervisor

# Cross-compile for riscv64 and verify parity under qemu-riscv64:
CC='riscv64-linux-gnu-gcc -static' make build-from-c-supervisor SUP_BIN=build/supervisor-test-riscv64
python3 tests/run-supervisor-tests.py --bin 'qemu-riscv64 build/supervisor-test-riscv64' --ref build/supervisor-test.ref
```

### Host contract (for PR 6 C11 host)

The C11 host owns syscall plumbing only (fork/exec, `O_CLOEXEC` exec-confirmation
pipe, `kill`, `waitpid`, monotonic clock, poll timer) and drives the state
machine via these events and actions:

- **Input events into Exsecutor:**
  - `sup_start(st, acts, now_us)` — initial launch request.
  - `sup_on_launched(st, acts, pid, now_us)` — called **only** after the child's
    `exec` succeeds (host reads EOF on an `O_CLOEXEC` pipe from the child).
  - `sup_on_launch_failed(st, acts, code, now_us)` — called when `fork` fails or
    the `O_CLOEXEC` pipe / early exit reports a terminal pre-exec/exec code
    (`200` affinity, `201` SCHED_FIFO, `202` RLIMIT_MEMLOCK, `203` mlockall,
    `204` exec failure).
  - `sup_on_heartbeat(st, ts_us)` — latest `rt_timestamp_us` sampled from
    `/demod-heartbeat`.
  - `sup_on_tick(st, acts, now_us)` — called on the scheduled wakeup deadline
    (50 ms monitor cadence while running, `SIGTERM → SIGKILL` deadline, or
    backoff restart deadline).
  - `sup_on_child_exited(st, acts, pid, exit_code, term_sig, now_us)` — called
    after `waitpid` reaps the child.
  - `sup_on_reconfigure(st, acts, old_shutdown_ms, now_us)` — after checking
    `sup_can_reconfigure(st)` and updating spec/slots; returns `1` if accepted,
    `0` if refused (`"demod-rt is not currently running"`).
  - `sup_on_shutdown(st, acts, now_us)` — on `SIGTERM`/`SIGINT` to the
    orchestrator.
- **Output actions emitted in `SupActions`:**
  - `SUP_ACT_SPAWN(rt_core, sched_fifo_prio, mlock_all, spec_gen)` — host builds
    argv via `argv_build(aspec, aout)`, creates an `O_CLOEXEC` pipe, forks,
    applies CPU affinity / `SCHED_FIFO` / `RLIMIT_MEMLOCK` / `mlockall` in the
    child (exiting `200..203` on failure), and calls `execvp` (exiting `204` on
    failure).
  - `SUP_ACT_KILL(pid, SIGTERM | SIGKILL)` — host sends signal to `pid`.
  - `SUP_ACT_SCHEDULE_WAKEUP(wakeup_us)` — host arms (or disarms if `0`) its
    poll-loop timer for `wakeup_us`.

### Documented divergences from Haskell

1. **Backoff resets on reconfigure:** `sup_on_reconfigure` resets both
   `restarts = 0` and `backoff_ms = restart_base_ms` (100 ms), so repeated
   `load_fx`/`unload_fx`/`synth.load`/`synth.unload` restarts always use the
   initial 200 ms delay instead of Haskell's doubling 200 / 400 / 800 / 1600 ms
   while logging `restart #1`.
2. **Launch-failure race fixed:** Haskell transitions to `Running pid`
   immediately after `forkProcess` before `exec` completes, briefly reporting
   `"running"` and accepting `load_fx` when the RT binary is missing. The
   Exsecutor supervisor stays in `Starting` (`"starting"`) until the host
   confirms `exec` via `sup_on_launched` (using an `O_CLOEXEC` pipe); pre-exec
   or exec failures (`200..204`) transition directly to `Failed`.
3. **Live `uptime_us` while running:** `sup_get_uptime_us(st, now_us)` returns
   `total_up_us + (now_us - start_us)` while `Running`, rather than staying `0`
   until the first child exits.

## C11 Host & Working Binary (PR 6)

`src/orchestrator_bridge.exsc` and `src/hospes_orchestrator.c` assemble the
pure-Exsecutor modules (`json.exsc`, `control.exsc`, `argv.exsc`,
`supervisor.exsc`) into a standalone `demod-orchestrator-exsc` binary with
zero policy in C.

| File | Purpose |
|---|---|
| `src/orchestrator_bridge.exsc` | Pure-Exsecutor flat ABI bridge (`exs_orch_*`) so C never assumes struct offsets |
| `src/hospes_orchestrator.c` | Portable C11/POSIX host: CLI, SHM IPC, AF_UNIX control socket, fork/exec + O_CLOEXEC exec pipe, self-pipe signals, single `poll()` loop |
| `generated/*.gen.c` | Pre-emitted C11 from Exsecutor `517e1ab` (`exsc --emitte c`) for CI and cross-builds without `exsc`/`fasmg` |

### Building, testing, and cross-compiling

```sh
cd audio-stack/orchestrator-exsc

# Build from committed generated/*.gen.c (no exsc or GHC needed):
make build-from-generated CC=gcc
python3 tests/run-json-tests.py --bin build/json-test
python3 tests/run-control-tests.py --bin build/control-test
python3 tests/run-supervisor-tests.py --bin build/supervisor-test
python3 tests/run-ulation-tests.py --bin build/ulation-test

python3 tests/run-marketplace-tests.py --bin build/marketplace-test
python3 tests/run-bt-midi-tests.py --bin build/bt-midi-test

# Run golden harness in differential mode (all 16 sessions):
make check-differential

# Optional: build with BLE-MIDI enabled (links -ldemod_bt; off by default):
make build-from-generated CC=gcc BT_MIDI=1

# Regenerate & verify generated/*.gen.c on an x86-64 host with exsc:
make sync-generated
make check-generated

# Cross-compile for riscv64 (MonarchyOS / Framework 13 FML13V01):
make build-from-generated CC='riscv64-linux-gnu-gcc -static'
```

### Ported subsystems & documented divergences

- **All Haskell orchestrator subsystems are now ported:**
  - JSON codec (`src/json.exsc`), control-op dispatch & router/slot shadow state (`src/control.exsc`), child argv builder (`src/argv.exsc`), supervisor (`src/supervisor.exsc`), Ulation YIN pitch detection & `--synth` note tracker (`src/ulation.exsc`), Marketplace bridge publisher (`src/marketplace.exsc`), and BLE-MIDI bridge (`src/bt_midi.exsc`, compiled behind `BT_MIDI=1`, off by default to match Haskell's Nix build).
- **Documented divergences from Haskell:**
  1. (`supervisor.exsc`) Reconfigure resets `backoff_ms` to `restart_base_ms` alongside `restarts=0` (repeated reconfigures stay at 200 ms instead of doubling 400/800/1600 ms).
  2. (`supervisor.exsc`) Launch failure (exit 200–204) never enters `Running`, so `uptime_us` stays `0`.
  3. (`supervisor.exsc`) `get_health` reports live `uptime_us` while `Running` instead of `0`.
  4. (`marketplace.exsc` / C host) Offline `offline.reason` uses POSIX `strerror(errno)` (e.g. `"connect failed: Connection refused"`) rather than Haskell's `Network.Socket.connect` exception text.
  5. *(Closed)* External subprocess helpers (`demod-pairing-code` and `qrencode`) are now wired in the C11 host as non-blocking `poll()`-driven subprocesses with pipe draining and 5 s timeout, with TTL caching, URI encoding, and `matrix-v1` ASCII QR normalization in pure Exsecutor (`marketplace.exsc`). Verified by `tests/run-marketplace-tests.py` (9/9) and `tests/run-marketplace-pairing-host-test.py` (4/4).
- **Differential mode (`capture.py --differential`):** runs all 16 sessions; compares control replies as parsed JSON values (normalizing `children[*].uptime_us`), normalizes `offline.reason` to `<REASON>` (requiring a non-empty string) and `payload_len` on `payload_type=6` offline payloads, ignores `log:`/`final-log:` wording, and compares all other wire artifacts (`rt-log`, `rt-cmds`, SHM dumps, online marketplace payload byte-for-byte, socket mode, exit status, after-exit cleanup) strictly.

## Nix packaging & MonarchyOS `.txz`

The root `flake.nix` packages the Exsecutor orchestrator as the default
`demod-orchestrator` from the committed `generated/*.gen.c` files using only
the `stdenv` C11 compiler — no GHC, no `exsc`, and no `fasmg` are required.
The legacy Haskell orchestrator is kept as `demod-orchestrator-haskell`, and
the flake `default` package (`demod-ui`) is unchanged.

### Flake attributes

- `packages.<system>.demod-orchestrator` — **default** (Exsecutor + C11),
  installing `bin/demod-orchestrator` and a `bin/demod-orchestrator-exsc`
  symlink. Builds natively on `x86_64-linux`, `aarch64-linux`, and
  `riscv64-linux`.
- `packages.<system>.demod-orchestrator-exsc` — alias for `demod-orchestrator`
  (retains the `.compat` output for backwards compatibility).
- `packages.<system>.demod-orchestrator-exsc-riscv64` — `riscv64-linux` cross
  build via `pkgsCross.riscv64` (aliases `demod-orchestrator` on
  `riscv64-linux`).
- `packages.<system>.demod-orchestrator-haskell` — legacy Haskell fallback
  installing `bin/demod-orchestrator` (non-`riscv64` Linux only).
- `checks.<system>.demod-orchestrator-exsc` — runs all 6 pure-Exsecutor unit
  suites, `capture.py --lint`, all 16 differential golden sessions, and
  `run-marketplace-pairing-host-test.py` against the packaged
  `demod-orchestrator` binary inside the Nix build sandbox.

```sh
# Default orchestrator (Exsecutor + C11)
nix build .#demod-orchestrator

# Legacy Haskell fallback
nix build .#demod-orchestrator-haskell

# Cross-compile for riscv64 (Framework 13 FML13V01 / StarFive JH7110)
nix build .#demod-orchestrator-exsc-riscv64

# Run the sandboxed Nix check (all 6 unit suites + lint + 16 differential sessions + pairing/QR host test)
nix build -L --no-link .#checks.x86_64-linux.demod-orchestrator-exsc
```

### Packaging for MonarchyOS (`scripts/monarchy-nix2txz.sh`)

Export the `riscv64` runtime closure (only `glibc`, `libgcc`, and
`demod-orchestrator-exsc`) and convert it to a `/nix/store`-free Slackware
`.txz` with Monarchy's converter:

```sh
OUT=$(nix build --no-link --print-out-paths .#demod-orchestrator-exsc-riscv64) && \
  tar -cf demod-orchestrator-exsc-riscv64-closure.tar -C / $(nix-store -qR "$OUT" | sed 's|^/||') && \
  /path/to/Monarchy/scripts/monarchy-nix2txz.sh \
    --input demod-orchestrator-exsc-riscv64-closure.tar \
    --name demod-orchestrator-exsc --version 0.1.0 --arch riscv64 \
    --prefix /opt/demod/demod-orchestrator-exsc \
    --summary "DeMoD audio orchestrator (Exsecutor/C11)"
```

## Ulation pitch detection and `--synth` note tracker

`src/ulation.exsc` ports `DeMoD.Ulation.YIN`, `DeMoD.Ulation.Engine`,
`DeMoD.Note.Pitch`, and `DeMoD.Note.Tracker` in pure Exsecutor (zero
syscalls, zero heap allocation, <= 6 parameters per function):

| File | Purpose |
|---|---|
| `src/ulation.exsc` | Pure-Exsecutor YIN (2048-sample circular window, 64-sample hop, 48 kHz, threshold 0.15, 75–1400 Hz, parabolic interpolation), NaN-framed `evt_ring` decoder (`PONG=90`, `XRUN=1`, `FX_LOADED=101`, `FX_ERROR=102`, unknown), pure `f64` `log2` / semitone table / round-half-to-even, and hysteretic `NoteTracker` (`on=0.70`, `off=0.30`, `stable=2`, `<= 5 cents`, `vel=100`, atomic cmd-ring space check) |
| `src/ulation_test_main.exsc` | Host-less stdin/stdout test driver (uses only `ambitus`: `read`/`write`/`exit_group`) |
| `tests/run-ulation-tests.py` | 401-case unit suite (math, evt-ring framing, YIN across guitar range + out-of-range, NoteTracker hysteresis, end-to-end audio -> YIN -> NoteTracker, bounded hop-skip & adaptive pacing policy) with C11 / `fasmg` / `riscv64` parity |
| `tests/run-control-latency-test.py` | Control-socket round-trip latency regression harness under continuous 48 kHz `evt_ring` load (`make check-latency`) |
| `tests/sessions/16-synth-note-tracker.session` | Golden session captured from Haskell `demod-orchestrator --synth` verifying `NoteOn 69` (`cmd 20 0 69 100`) and snapshot pitch |

- **C11 host boundary & bounded poll work:** `hospes_orchestrator.c` services
  ready control-socket accepts and client fds first each `poll()` iteration,
  then pops raw `f32` batches from `/demod-audio-evt` bounded by Exsecutor
  policy (`UL_DRAIN_MAX_FLOATS = 1024`, `UL_DRAIN_BUDGET_US = 2000`,
  `UL_DRAIN_MAX_HOPS = 1`, adaptive YIN cooldown `ul_next_yin_delay_us`, and
  one-iteration YIN deferral when control clients were just serviced). It avoids
  draining twice when the 5 ms Ulation and 10 ms router ticks coincide, pushes
  any emitted `NoteOn`/`NoteOff` command records to `/demod-audio-cmd`, and
  formats the 5 s status reporter's `pitch:` and `evt ring:` lines from
  Exsecutor getters.
- **Documented divergence under sustained >1-hop/tick load:** Haskell's
  `DeMoD.Ulation.Engine` runs in a separate green thread, reads up to 256
  samples per batch, runs one YIN detection, and subtracts a single `hopSize`
  (64) from `usSinceHop` without dropping backlog. In the single-`poll()`
  Exsecutor host, `ul_step_hop_bounded` runs at most one YIN detection per
  iteration on the newest 2048-sample window and skips any stale intermediate
  hops accumulated during the drain (recorded in `UlationState.skipped_hops`)
  so YIN cannot fall unboundedly behind or starve control clients on slow cores
  (e.g. JH7110 / QEMU TCG). Under <= 1 hop per drain (including all 16 recorded
  Haskell sessions), observable output is byte-identical.
- **Numerics:** YIN operates in `f64` over `f32`-quantized samples promoted via
  `sicut f64`, with identical difference-function and left-fold CMNDF order as
  Haskell; `ul_log2_f64` (10-term Horner `atanh` after exact power-of-2
  centering) and `ul_midi_to_freq` (12-entry 17-digit semitone table built via
  `ul_f64_16` to stay within Exsecutor's `EXS-E0308` literal digit limit) match
  IEEE-754 double reference values across all 362 test cases and match Haskell
  goldens `10-ulation-pitch` and `16-synth-note-tracker` byte-for-byte.


## Marketplace bridge & BT-MIDI

- **Marketplace (`src/marketplace.exsc` + C11 host plumbing):**
  - Pure Exsecutor owns bridge URL parsing (`http://<host>[:<port>][<basePath>]`), HTTP/1.1 GET request formatting, header/body splitting, the 5-endpoint polling state machine (`/v1/pairing/status`, `/v1/capabilities`, `/v1/slots`, `/v1/events?limit=24`, `/v1/effects/manifest`), offline grace-window transitions (`"degraded"` vs `"offline"`), pairing URI percent-encoding, and sorted-key JSON snapshot encoding for payload types `4` (online) and `6` (offline) via `json.exsc`.
  - `hospes_orchestrator.c` supplies only syscall plumbing: `/demod-mkt-shm` (65536 bytes, mode `0660`, atomic seqlock generation writes matching `demod_marketplace_shm.h`), a non-blocking TCP HTTP/1.1 client integrated into the single `poll()` loop (with `SO_ERROR` connect checks and 2 s per-request timeout), and local library/manifest/catalog file reads.
  - Passes `11-marketplace-online` (byte-exact payload) and `12-marketplace-offline` in `capture.py --differential`, 9/9 host-less unit tests (`tests/run-marketplace-tests.py`) across x86-64 C, freestanding `fasmg` (syscall audit clean), and `riscv64` under `qemu-riscv64`, plus 4/4 end-to-end helper subprocess tests (`tests/run-marketplace-pairing-host-test.py`).
- **BLE-MIDI (`src/bt_midi.exsc` + optional `BT_MIDI=1` host wiring):**
  - Pure Exsecutor mirrors `DeMoD.BT.Bridge`: 100 Hz router state diffing and MIDI wire encoding for 14-bit pitch wheel (ch 16, ±2 semitones), FX param CC #0 (ch 1..16), FX bypass CC #127 (ch 1..16), and tempo Program Change (ch 1, clamped 0..127).
  - Default builds (`BT_MIDI=0`) match Haskell's Nix build and pass `13-bt-midi-disabled` verbatim (`--bt-midi requested but built without bt-midi flag; ignoring`).
  - `make BT_MIDI=1` compiles with `-DDEMOD_BT_MIDI` and links `-ldemod_bt` (calling `demod_bt_midi_start`, `demod_bt_midi_send`, `demod_bt_midi_stop`). Verified end-to-end with `tests/stub_demod_bt.c` and `tests/run-bt-midi-host-test.py`, plus 29/29 host-less unit tests (`tests/run-bt-midi-tests.py`) across x86-64 C, freestanding `fasmg` (syscall audit clean), and `riscv64` under `qemu-riscv64`.
