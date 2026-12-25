/*
 * hospes_orchestrator.c -- portable C11/POSIX host for the Exsecutor
 * demod-orchestrator core (json.exsc + control.exsc + argv.exsc +
 * supervisor.exsc + orchestrator_bridge.exsc).
 *
 * Copyright (C) 2025-2026 DeMoD LLC
 * SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
 *
 * Design:
 *   - No policy in C: all JSON parsing/encoding, control-op dispatch,
 *     slot/router shadow state, child argv construction, and supervision
 *     state transitions live in pure Exsecutor.
 *   - This host supplies only POSIX/Linux syscall plumbing:
 *       1. CLI parsing (matching DeMoD.CLI flags and defaults).
 *       2. Shared memory IPC creation/cleanup (audio-stack/ipc/include/demod_shm.h).
 *       3. Control Unix domain socket (AF_UNIX stream, 0660, multi-client).
 *       4. Child fork/exec with pre-exec affinity/SCHED_FIFO/RLIMIT_MEMLOCK/
 *          mlockall and an O_CLOEXEC pipe for exec confirmation.
 *       5. Signals (SIGTERM/SIGINT/SIGCHLD via self-pipe) and a single poll() loop.
 */

#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif

#include <arpa/inet.h>
#include <dirent.h>
#include <errno.h>
#include <netdb.h>
#include <netinet/in.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <sched.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "../../ipc/include/demod_shm.h"

/* ---- Exsecutor C-backend constants (matching *.exsc) ------------------- */

#define CTL_REPLY_READY      0u
#define CTL_NEED_HOST_PATH   1u
#define CTL_MAX_SLOTS        16u
#define CTL_PATH_CAP         256u
#define JSON_MAX_INP         16384u

#define SUP_STATE_STARTING   0u
#define SUP_STATE_RUNNING    1u
#define SUP_STATE_RESTARTING 2u
#define SUP_STATE_FAILED     3u
#define SUP_STATE_STOPPED    4u

#define SUP_REASON_NONE        0u
#define SUP_REASON_SHUTDOWN    1u
#define SUP_REASON_HEARTBEAT   2u
#define SUP_REASON_RECONFIGURE 3u

#define SUP_SIG_TERM 15u
#define SUP_SIG_KILL  9u

#define SUP_ACT_NONE            0u
#define SUP_ACT_SPAWN           1u
#define SUP_ACT_KILL            2u
#define SUP_ACT_SCHEDULE_WAKEUP 3u

#define SUP_FAIL_AFFINITY      200u
#define SUP_FAIL_SCHED_FIFO    201u
#define SUP_FAIL_MEMLOCK_LIMIT 202u
#define SUP_FAIL_MLOCKALL      203u
#define SUP_FAIL_EXEC          204u

#define ARGV_MAX_ARGS 64u
#define ARGV_BUF_CAP  12288u

#define NT_EVT_NOTE_ON  1u
#define NT_EVT_NOTE_OFF 2u

#define MKT_SHM_SIZE        65536u
#define MKT_PAYLOAD_MAX     (MKT_SHM_SIZE - 64u)
#define MKT_PHASE_IDLE          0u
#define MKT_PHASE_MINT_CODE     6u
#define MKT_PHASE_QRENCODE      7u
#define MKT_ACT_NONE            0u
#define MKT_ACT_HTTP_GET        1u
#define MKT_ACT_PUBLISH         2u
#define MKT_ACT_RUN_PAIRING     3u
#define MKT_ACT_RUN_QRENCODE    4u

#ifdef DEMOD_BT_MIDI
extern int  demod_bt_midi_start(const char *device_name);
extern int  demod_bt_midi_send(const uint8_t *bytes, unsigned len);
extern void demod_bt_midi_stop(void);
#endif

/* ---- Exsecutor C-backend exported functions ---------------------------- */

/* Core module functions */
extern uint64_t exs_control_dispatch(unsigned char *st, unsigned char *host,
                                     unsigned char *a, unsigned char *out);
extern uint64_t exs_control_finish_load(unsigned char *st, unsigned char *host,
                                        unsigned char *a, unsigned char *out,
                                        uint64_t path_exists);

extern uint64_t exs_argv_spec_init(unsigned char *spec, uint64_t rt_core);
extern uint64_t exs_argv_spec_bin_clear(unsigned char *spec);
extern uint64_t exs_argv_spec_bin_push(unsigned char *spec, uint64_t b);

extern uint64_t exs_sup_init_rt_defaults(unsigned char *st);
extern uint64_t exs_sup_set_rt_params(unsigned char *st, uint64_t rt_core,
                                      uint64_t prio, uint64_t mlock,
                                      uint64_t hb_ms);
extern uint64_t exs_sup_start(unsigned char *st, unsigned char *acts,
                              uint64_t now_us);
extern uint64_t exs_sup_on_launched(unsigned char *st, unsigned char *acts,
                                    uint64_t pid, uint64_t now_us);
extern uint64_t exs_sup_on_launch_failed(unsigned char *st, unsigned char *acts,
                                         uint64_t code, uint64_t now_us);
extern uint64_t exs_sup_on_heartbeat(unsigned char *st, uint64_t ts_us);
extern uint64_t exs_sup_on_tick(unsigned char *st, unsigned char *acts,
                                uint64_t now_us);
extern uint64_t exs_sup_on_child_exited(unsigned char *st, unsigned char *acts,
                                        uint64_t pid, uint64_t exit_code,
                                        uint64_t term_sig, uint64_t now_us);
extern uint64_t exs_sup_on_reconfigure(unsigned char *st, unsigned char *acts,
                                       uint64_t old_shutdown_ms,
                                       uint64_t now_us);
extern uint64_t exs_sup_on_shutdown(unsigned char *st, unsigned char *acts,
                                    uint64_t now_us);

/* Bridge functions (src/orchestrator_bridge.exsc) */
extern uint64_t exs_orch_ctl_init(unsigned char *st, uint64_t has_setup_marker);
extern uint64_t exs_orch_host_init(unsigned char *host);
extern uint64_t exs_orch_init_slot_begin(unsigned char *st, uint64_t slot);
extern uint64_t exs_orch_init_slot_byte(unsigned char *st, uint64_t slot, uint64_t b);
extern uint64_t exs_orch_build_argv(unsigned char *st, unsigned char *sup,
                                    unsigned char *spec, unsigned char *out);
extern uint64_t exs_orch_argv_argc(unsigned char *out);
extern uint64_t exs_orch_argv_off(unsigned char *out, uint64_t idx);
extern uint64_t exs_orch_argv_buf_len(unsigned char *out);
extern uint64_t exs_orch_argv_buf_byte(unsigned char *out, uint64_t pos);
extern uint64_t exs_orch_argv_overflow(unsigned char *out);
extern uint64_t exs_orch_host_set_hb(unsigned char *host, uint64_t alive,
                                     uint64_t callbacks, uint64_t xruns,
                                     float cpu_load, uint64_t hb_ts_us);
extern uint64_t exs_orch_host_sync_sup(unsigned char *host, unsigned char *sup,
                                       uint64_t now_us, uint64_t setup_complete,
                                       uint64_t cmd_ring_full);
extern uint64_t exs_orch_arena_inp_reset(unsigned char *a);
extern uint64_t exs_orch_arena_inp_push(unsigned char *a, uint64_t b);
extern uint64_t exs_orch_arena_out_len(unsigned char *a);
extern uint64_t exs_orch_arena_out_byte(unsigned char *a, uint64_t idx);
extern uint64_t exs_orch_ctl_pending_len(unsigned char *st);
extern uint64_t exs_orch_ctl_pending_byte(unsigned char *st, uint64_t idx);
extern uint64_t exs_orch_out_status(unsigned char *out);
extern uint64_t exs_orch_out_cmd_len(unsigned char *out);
extern float    exs_orch_out_cmd_float(unsigned char *out, uint64_t idx);
extern uint64_t exs_orch_out_reconfigure_rt(unsigned char *out);
extern uint64_t exs_orch_snap_is_dirty(unsigned char *st);
extern uint64_t exs_orch_snap_clear_dirty(unsigned char *st);
extern float    exs_orch_snap_pitch_hz(unsigned char *st);
extern float    exs_orch_snap_pitch_conf(unsigned char *st);
extern uint64_t exs_orch_snap_midi_note(unsigned char *st);
extern float    exs_orch_snap_bpm(unsigned char *st);
extern uint64_t exs_orch_snap_beat_count(unsigned char *st);
extern uint64_t exs_orch_snap_fx_bypass_mask(unsigned char *st);
extern float    exs_orch_snap_fx_param(unsigned char *st, uint64_t idx);
extern uint64_t exs_orch_snap_synth_mix_mode(unsigned char *st);
extern float    exs_orch_snap_synth_gain(unsigned char *st);
extern uint64_t exs_orch_act_count(unsigned char *acts);
extern uint64_t exs_orch_act_kind(unsigned char *acts, uint64_t idx);
extern uint64_t exs_orch_act_pid(unsigned char *acts, uint64_t idx);
extern uint64_t exs_orch_act_sig(unsigned char *acts, uint64_t idx);
extern uint64_t exs_orch_act_rt_core(unsigned char *acts, uint64_t idx);
extern uint64_t exs_orch_act_prio(unsigned char *acts, uint64_t idx);
extern uint64_t exs_orch_act_mlock(unsigned char *acts, uint64_t idx);
extern uint64_t exs_orch_sup_state(unsigned char *sup);
extern uint64_t exs_orch_sup_restarts(unsigned char *sup);
extern uint64_t exs_orch_sup_backoff_ms(unsigned char *sup);
extern uint64_t exs_orch_sup_kill_reason(unsigned char *sup);
extern uint64_t exs_orch_sup_next_wakeup_us(unsigned char *sup);
extern uint64_t exs_orch_sup_has_affinity(unsigned char *sup);
extern uint64_t exs_orch_sup_has_sched_fifo(unsigned char *sup);
extern uint64_t exs_orch_sup_shutdown_ms(unsigned char *sup);

/* Ulation & NoteTracker bridge functions */
extern uint64_t exs_orch_ul_init(unsigned char *ul);
extern uint64_t exs_orch_nt_init(unsigned char *nt, uint64_t enabled);
extern uint64_t exs_orch_ul_drain_max_floats(void);
extern uint64_t exs_orch_ul_drain_max_hops(void);
extern uint64_t exs_orch_ul_drain_budget_us(void);
extern uint64_t exs_orch_ul_yin_defer_max_us(void);
extern uint64_t exs_orch_ul_next_yin_delay_us(uint64_t yin_elapsed_us);
extern uint64_t exs_orch_ul_hop_ready(unsigned char *ul);
extern uint64_t exs_orch_ul_skipped_hops(unsigned char *ul);
extern uint64_t exs_orch_ul_feed_float(unsigned char *ul, float sample);
extern uint64_t exs_orch_ul_step_and_route(unsigned char *ul, unsigned char *ctl,
                                           unsigned char *nt, uint64_t now_us,
                                           uint64_t cmd_avail,
                                           unsigned char *nt_out);
extern uint64_t exs_orch_ul_detections(unsigned char *ul);
extern double   exs_orch_ul_last_freq(unsigned char *ul);
extern double   exs_orch_ul_last_conf(unsigned char *ul);
extern uint64_t exs_orch_ul_last_midi(unsigned char *ul);
extern uint64_t exs_orch_ul_last_freq_round(unsigned char *ul);
extern uint64_t exs_orch_ul_last_conf_pct_round(unsigned char *ul);
extern uint64_t exs_orch_ul_note_name_len(uint64_t midi);
extern uint64_t exs_orch_ul_note_name_byte(uint64_t midi, uint64_t idx);
extern uint64_t exs_orch_ul_evt_pongs(unsigned char *ul);
extern uint64_t exs_orch_ul_evt_xruns(unsigned char *ul);
extern uint64_t exs_orch_ul_evt_fx_loaded(unsigned char *ul);
extern uint64_t exs_orch_ul_evt_fx_errors(unsigned char *ul);
extern uint64_t exs_orch_ul_evt_unknown(unsigned char *ul);
extern uint64_t exs_orch_nt_out_count(unsigned char *out);
extern uint64_t exs_orch_nt_out_dropped(unsigned char *out);
extern uint64_t exs_orch_nt_out_type(unsigned char *out, uint64_t idx);
extern uint64_t exs_orch_nt_out_slot(unsigned char *out, uint64_t idx);
extern uint64_t exs_orch_nt_out_note(unsigned char *out, uint64_t idx);
extern uint64_t exs_orch_nt_out_vel(unsigned char *out, uint64_t idx);

/* Marketplace bridge functions */
extern uint64_t exs_orch_mkt_init(unsigned char *st, uint64_t poll_ms,
                                  uint64_t offline_ms, uint64_t ttl_sec,
                                  uint64_t pairing_enabled);
extern uint64_t exs_orch_mkt_url_clear(unsigned char *st);
extern uint64_t exs_orch_mkt_url_push(unsigned char *st, uint64_t b);
extern uint64_t exs_orch_mkt_url_finalize(unsigned char *st);
extern uint64_t exs_orch_mkt_host_len(unsigned char *st);
extern uint64_t exs_orch_mkt_host_byte(unsigned char *st, uint64_t idx);
extern uint64_t exs_orch_mkt_port_len(unsigned char *st);
extern uint64_t exs_orch_mkt_port_byte(unsigned char *st, uint64_t idx);
extern uint64_t exs_orch_mkt_req_len(unsigned char *st);
extern uint64_t exs_orch_mkt_req_byte(unsigned char *st, uint64_t idx);
extern uint64_t exs_orch_mkt_phase(unsigned char *st);
extern uint64_t exs_orch_mkt_payload_type(unsigned char *st);
extern uint64_t exs_orch_mkt_next_poll_us(unsigned char *st);
extern uint64_t exs_orch_mkt_req_deadline_us(unsigned char *st);
extern uint64_t exs_orch_mkt_cycle_init(unsigned char *st, unsigned char *a);
extern uint64_t exs_orch_mkt_add_library_effect(unsigned char *st, unsigned char *a);
extern uint64_t exs_orch_mkt_set_local_manifest(unsigned char *st, unsigned char *a,
                                                uint64_t exists);
extern uint64_t exs_orch_mkt_set_catalog(unsigned char *st, unsigned char *a,
                                         uint64_t exists);
extern uint64_t exs_orch_mkt_cycle_start_http(unsigned char *st, unsigned char *a,
                                              uint64_t now_us);
extern uint64_t exs_orch_mkt_set_qrencode_enabled(unsigned char *st, uint64_t enabled);
extern uint64_t exs_orch_mkt_uri_len(unsigned char *st);
extern uint64_t exs_orch_mkt_uri_byte(unsigned char *st, uint64_t idx);
extern uint64_t exs_orch_mkt_on_http_response(unsigned char *st, unsigned char *a,
                                              uint64_t ok, uint64_t now_us);
extern uint64_t exs_orch_mkt_on_pairing_code_result(unsigned char *st, unsigned char *a,
                                                    uint64_t ok, uint64_t now_us);
extern uint64_t exs_orch_mkt_on_qrencode_result(unsigned char *st, unsigned char *a,
                                                uint64_t ok, uint64_t now_us);

/* BT-MIDI bridge functions */
extern uint64_t exs_orch_bt_init(unsigned char *st);
extern uint64_t exs_orch_bt_step_from_ctl(unsigned char *st, unsigned char *ctl,
                                          unsigned char *out);
extern uint64_t exs_orch_bt_out_count(unsigned char *out);
extern uint64_t exs_orch_bt_out_len(unsigned char *out, uint64_t idx);
extern uint64_t exs_orch_bt_out_byte(unsigned char *out, uint64_t idx, uint64_t bidx);

/* ---- Exsecutor abort hook ---------------------------------------------- */

int exsrt_abortus(unsigned kind);
int exsrt_abortus(unsigned kind)
{
    fprintf(stderr, "exsecutor: abortus %u\n", kind);
    fflush(stderr);
    abort();
    return 0;
}

/* ---- Opaque buffers for Exsecutor structs (generously sized) ----------- */

static _Alignas(16) unsigned char g_ctl[16384];
static _Alignas(16) unsigned char g_host[4096];
static _Alignas(16) unsigned char g_ctl_out[256];
static _Alignas(16) unsigned char g_sup[4096];
static _Alignas(16) unsigned char g_acts[4096];
static _Alignas(16) unsigned char g_argv_spec[16384];
static _Alignas(16) unsigned char g_argv_out[16384];
static _Alignas(16) unsigned char g_arena[262144];
static _Alignas(16) unsigned char g_ul[65536];
static _Alignas(16) unsigned char g_nt[1024];
static _Alignas(16) unsigned char g_nt_out[1024];
static _Alignas(16) unsigned char g_mkt[16384];
static _Alignas(16) unsigned char g_mkt_arena[262144];
#ifdef DEMOD_BT_MIDI
static _Alignas(16) unsigned char g_bt[1024];
static _Alignas(16) unsigned char g_bt_out[1024];
#endif

/* ---- CLI configuration ------------------------------------------------- */

typedef struct {
    const char *rt_binary;
    int64_t     rt_core;
    int64_t     rt_priority;
    const char *faust_libs[CTL_MAX_SLOTS];
    size_t      faust_count;
    int64_t     heartbeat_ms;
    int64_t     restart_delay_ms;    /* parsed-but-unused (Haskell parity) */
    int64_t     max_restart_ms;      /* parsed-but-unused (Haskell parity) */
    int64_t     shutdown_timeout_ms; /* parsed-but-unused (Haskell parity) */
    const char *control_socket;
    const char *data_dir;            /* parsed-but-unused (Haskell parity) */
    const char *setup_marker;
    bool        synth_enable;
    bool        bt_midi_enable;
    const char *bt_midi_name;
    bool        marketplace_enable;
    const char *mkt_bridge_url;
    const char *mkt_shm_name;
    int64_t     mkt_poll_ms;
    int64_t     mkt_offline_ms;
    const char *mkt_library_dir;
    const char *mkt_manifest_path;
    const char *mkt_catalog_file;
    const char *mkt_pairing_code_bin;
    const char *mkt_pairing_code_file;
    int64_t     mkt_pairing_ttl_sec;
    const char *mkt_qrencode_bin;
} CliConfig;

static void print_usage(void)
{
    static const char *const lines[] = {
        "",
        "Usage: demod-orchestrator [OPTIONS]",
        "",
        "  --rt-binary PATH          demod-rt binary (default: demod-rt)",
        "  --rt-core N               isolated core (default: 4)",
        "  --rt-priority N           SCHED_FIFO priority (default: 80)",
        "  --faust-lib PATH          Faust .so plugin (repeatable)",
        "  --heartbeat-ms N          heartbeat timeout (default: 500)",
        "  --restart-delay-ms N      base restart delay (default: 100)",
        "  --max-restart-ms N        max backoff cap (default: 30000)",
        "  --shutdown-timeout-ms N   SIGTERM->SIGKILL timeout (default: 5000)",
        "  --control-socket PATH     UDS for external clients (disabled by default)",
        "  --data-dir PATH           persistent DeMoD data root (default: /var/lib/demod)",
        "  --setup-marker PATH       first-boot completion marker path",
        "  --synth                   drive Faust instruments from detected pitch",
        "  --bt-midi                 enable BLE-MIDI bridge (requires BT_MIDI=1 build)",
        "  --bt-midi-name NAME       BLE-MIDI advertised local name",
        "  --marketplace             enable marketplace bridge snapshot publisher",
        "  --help                    show this help",
        ""
    };
    for (size_t i = 0; i < sizeof(lines) / sizeof(lines[0]); i++) {
        puts(lines[i]);
    }
}

static bool parse_int_arg(const char *flag, const char *raw, int64_t *out)
{
    if (!raw || raw[0] == '\0') {
        fprintf(stderr, "invalid integer for %s: %s\n", flag, raw ? raw : "");
        return false;
    }
    errno = 0;
    char *end = NULL;
    long long v = strtoll(raw, &end, 10);
    if (errno != 0 || end == raw || *end != '\0') {
        fprintf(stderr, "invalid integer for %s: %s\n", flag, raw);
        return false;
    }
    *out = (int64_t)v;
    return true;
}

static int parse_cli(int argc, char **argv, CliConfig *cfg)
{
    memset(cfg, 0, sizeof(*cfg));
    cfg->rt_binary = "demod-rt";
    cfg->rt_core = 4;
    cfg->rt_priority = 80;
    cfg->heartbeat_ms = 500;
    cfg->restart_delay_ms = 100;
    cfg->max_restart_ms = 30000;
    cfg->shutdown_timeout_ms = 5000;
    cfg->data_dir = "/var/lib/demod";
    cfg->bt_midi_name = "DeMoD Guitar";
    cfg->mkt_bridge_url = "http://127.0.0.1:7635";
    cfg->mkt_shm_name = "/demod-mkt-shm";
    cfg->mkt_poll_ms = 1000;
    cfg->mkt_offline_ms = 5000;
    cfg->mkt_library_dir = "/var/lib/demod/library";
    cfg->mkt_manifest_path = "/var/lib/demod/market/install-manifest.json";
    cfg->mkt_catalog_file = NULL;
    cfg->mkt_pairing_code_bin = "demod-pairing-code";
    cfg->mkt_pairing_code_file = "/var/lib/demod/market/pairing-code.json";
    cfg->mkt_pairing_ttl_sec = 600;
    cfg->mkt_qrencode_bin = NULL;

    for (int i = 1; i < argc; i++) {
        const char *a = argv[i];
        if (strcmp(a, "--help") == 0) {
            print_usage();
            return 2; /* help */
        } else if (strcmp(a, "--synth") == 0) {
            cfg->synth_enable = true;
        } else if (strcmp(a, "--bt-midi") == 0) {
            cfg->bt_midi_enable = true;
        } else if (strcmp(a, "--marketplace") == 0) {
            cfg->marketplace_enable = true;
        } else if (strcmp(a, "--rt-binary") == 0 ||
                   strcmp(a, "--rt-core") == 0 ||
                   strcmp(a, "--rt-priority") == 0 ||
                   strcmp(a, "--faust-lib") == 0 ||
                   strcmp(a, "--heartbeat-ms") == 0 ||
                   strcmp(a, "--restart-delay-ms") == 0 ||
                   strcmp(a, "--max-restart-ms") == 0 ||
                   strcmp(a, "--shutdown-timeout-ms") == 0 ||
                   strcmp(a, "--control-socket") == 0 ||
                   strcmp(a, "--data-dir") == 0 ||
                   strcmp(a, "--setup-marker") == 0 ||
                   strcmp(a, "--bt-midi-name") == 0 ||
                   strcmp(a, "--marketplace-bridge-url") == 0 ||
                   strcmp(a, "--marketplace-shm-name") == 0 ||
                   strcmp(a, "--marketplace-poll-ms") == 0 ||
                   strcmp(a, "--marketplace-offline-ms") == 0 ||
                   strcmp(a, "--marketplace-library-dir") == 0 ||
                   strcmp(a, "--marketplace-manifest") == 0 ||
                   strcmp(a, "--marketplace-catalog-file") == 0 ||
                   strcmp(a, "--marketplace-pairing-code-bin") == 0 ||
                   strcmp(a, "--marketplace-pairing-code-file") == 0 ||
                   strcmp(a, "--marketplace-pairing-ttl-sec") == 0 ||
                   strcmp(a, "--marketplace-qrencode-bin") == 0) {
            if (i + 1 >= argc) {
                fprintf(stderr, "missing value for option: %s\n", a);
                return -1;
            }
            const char *v = argv[++i];
            /* parse option value */
            if (strcmp(a, "--rt-binary") == 0) {
                cfg->rt_binary = v;
            } else if (strcmp(a, "--rt-core") == 0) {
                if (!parse_int_arg(a, v, &cfg->rt_core)) return -1;
            } else if (strcmp(a, "--rt-priority") == 0) {
                if (!parse_int_arg(a, v, &cfg->rt_priority)) return -1;
            } else if (strcmp(a, "--faust-lib") == 0) {
                if (cfg->faust_count < CTL_MAX_SLOTS) {
                    cfg->faust_libs[cfg->faust_count++] = v;
                }
            } else if (strcmp(a, "--heartbeat-ms") == 0) {
                if (!parse_int_arg(a, v, &cfg->heartbeat_ms)) return -1;
            } else if (strcmp(a, "--restart-delay-ms") == 0) {
                if (!parse_int_arg(a, v, &cfg->restart_delay_ms)) return -1;
            } else if (strcmp(a, "--max-restart-ms") == 0) {
                if (!parse_int_arg(a, v, &cfg->max_restart_ms)) return -1;
            } else if (strcmp(a, "--shutdown-timeout-ms") == 0) {
                if (!parse_int_arg(a, v, &cfg->shutdown_timeout_ms)) return -1;
            } else if (strcmp(a, "--control-socket") == 0) {
                cfg->control_socket = v;
            } else if (strcmp(a, "--data-dir") == 0) {
                cfg->data_dir = v;
            } else if (strcmp(a, "--setup-marker") == 0) {
                cfg->setup_marker = v;
            } else if (strcmp(a, "--bt-midi-name") == 0) {
                cfg->bt_midi_name = v;
            } else if (strcmp(a, "--marketplace-bridge-url") == 0) {
                cfg->mkt_bridge_url = v;
            } else if (strcmp(a, "--marketplace-shm-name") == 0) {
                cfg->mkt_shm_name = v;
            } else if (strcmp(a, "--marketplace-poll-ms") == 0) {
                if (!parse_int_arg(a, v, &cfg->mkt_poll_ms)) return -1;
            } else if (strcmp(a, "--marketplace-offline-ms") == 0) {
                if (!parse_int_arg(a, v, &cfg->mkt_offline_ms)) return -1;
            } else if (strcmp(a, "--marketplace-library-dir") == 0) {
                cfg->mkt_library_dir = v;
            } else if (strcmp(a, "--marketplace-manifest") == 0) {
                cfg->mkt_manifest_path = v;
            } else if (strcmp(a, "--marketplace-catalog-file") == 0) {
                cfg->mkt_catalog_file = v;
            } else if (strcmp(a, "--marketplace-pairing-code-bin") == 0) {
                cfg->mkt_pairing_code_bin = v;
            } else if (strcmp(a, "--marketplace-pairing-code-file") == 0) {
                cfg->mkt_pairing_code_file = v;
            } else if (strcmp(a, "--marketplace-pairing-ttl-sec") == 0) {
                if (!parse_int_arg(a, v, &cfg->mkt_pairing_ttl_sec)) return -1;
            } else if (strcmp(a, "--marketplace-qrencode-bin") == 0) {
                cfg->mkt_qrencode_bin = v;
            }
        } else {
            fprintf(stderr, "unknown option: %s\n", a);
            return -1;
        }
    }
    return 0;
}

/* ---- Time & fd helpers ------------------------------------------------- */

static uint64_t clock_now_us(void)
{
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC_RAW, &ts) != 0) {
        clock_gettime(CLOCK_MONOTONIC, &ts);
    }
    return (uint64_t)ts.tv_sec * 1000000ULL + (uint64_t)ts.tv_nsec / 1000ULL;
}

static int set_fd_flags(int fd, bool nonblock, bool cloexec)
{
    if (cloexec) {
        int fl = fcntl(fd, F_GETFD);
        if (fl < 0 || fcntl(fd, F_SETFD, fl | FD_CLOEXEC) < 0) return -1;
    }
    if (nonblock) {
        int fl = fcntl(fd, F_GETFL);
        if (fl < 0 || fcntl(fd, F_SETFL, fl | O_NONBLOCK) < 0) return -1;
    }
    return 0;
}

static int mkdir_p_parent(const char *path)
{
    char buf[PATH_MAX];
    size_t len = strlen(path);
    if (len == 0 || len >= sizeof(buf)) return -1;
    memcpy(buf, path, len + 1);

    char *slash = strrchr(buf, '/');
    if (!slash || slash == buf) return 0;
    *slash = '\0';

    for (char *p = buf + 1; *p; p++) {
        if (*p == '/') {
            *p = '\0';
            if (mkdir(buf, 0755) < 0 && errno != EEXIST) return -1;
            *p = '/';
        }
    }
    if (mkdir(buf, 0755) < 0 && errno != EEXIST) return -1;
    return 0;
}

/* ---- Self-pipe signal handling ----------------------------------------- */

static int g_sig_pipe[2] = { -1, -1 };

static void sig_handler(int signo)
{
    int saved = errno;
    unsigned char b = (unsigned char)signo;
    ssize_t r = write(g_sig_pipe[1], &b, 1);
    (void)r;
    errno = saved;
}

static int install_signals(void)
{
    if (pipe(g_sig_pipe) < 0) return -1;
    if (set_fd_flags(g_sig_pipe[0], true, true) < 0) return -1;
    if (set_fd_flags(g_sig_pipe[1], true, true) < 0) return -1;

    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = sig_handler;
    sigemptyset(&sa.sa_mask);
    sa.sa_flags = SA_RESTART;

    if (sigaction(SIGTERM, &sa, NULL) < 0) return -1;
    if (sigaction(SIGINT, &sa, NULL) < 0) return -1;
    if (sigaction(SIGCHLD, &sa, NULL) < 0) return -1;

    signal(SIGPIPE, SIG_IGN);
    return 0;
}

/* ---- Host runtime state ------------------------------------------------ */

#define MAX_CLIENTS     32
#define CLIENT_IN_CAP   (JSON_MAX_INP + 1024u)
#define CLIENT_OUT_CAP  65536u

typedef struct {
    int           fd;
    unsigned char in_buf[CLIENT_IN_CAP];
    size_t        in_len;
    unsigned char out_buf[CLIENT_OUT_CAP];
    size_t        out_pos;
    size_t        out_len;
    bool          eof_read;
} Client;

static CliConfig g_cfg;
static DemodIpc  g_ipc;
static bool      g_ipc_created = false;
static int       g_listen_fd = -1;
static Client    g_clients[MAX_CLIENTS];
static int       g_exec_pipe_fd = -1;
static pid_t     g_pending_pid = -1;
static bool      g_shutting_down = false;
static uint64_t  g_last_seen_hb_ts = 0;

/* ---- IPC snapshot & heartbeat helpers ---------------------------------- */

static void read_heartbeat_into_host(bool feed_supervisor)
{
    if (!g_ipc_created || !g_ipc.heartbeat) return;
    DemodHeartbeat *hb = g_ipc.heartbeat;
    uint64_t ts = atomic_load_explicit(&hb->rt_timestamp_us, memory_order_acquire);
    uint64_t cb = atomic_load_explicit(&hb->rt_callback_count, memory_order_relaxed);
    uint64_t xr = atomic_load_explicit(&hb->rt_xrun_count, memory_order_relaxed);
    uint32_t al = atomic_load_explicit(&hb->rt_alive, memory_order_acquire);
    float    cl = hb->rt_cpu_load;

    exs_orch_host_set_hb(g_host, al ? 1u : 0u, cb, xr, cl, ts);
    if (feed_supervisor && al != 0 && ts != 0 && ts != g_last_seen_hb_ts) {
        g_last_seen_hb_ts = ts;
        exs_sup_on_heartbeat(g_sup, ts);
    }
}

static void publish_snapshot_if_dirty(uint64_t now_us)
{
    if (!g_ipc_created || !g_ipc.params) return;
    if (exs_orch_snap_is_dirty(g_ctl) == 0) return;

    DemodParamSnapshot *s = demod_triple_buf_begin_write(g_ipc.params);
    memset(s, 0, sizeof(*s));
    s->detected_pitch_hz   = exs_orch_snap_pitch_hz(g_ctl);
    s->pitch_confidence    = exs_orch_snap_pitch_conf(g_ctl);
    s->midi_note           = (int32_t)(int64_t)exs_orch_snap_midi_note(g_ctl);
    s->bpm                 = exs_orch_snap_bpm(g_ctl);
    s->beat_count          = (uint32_t)exs_orch_snap_beat_count(g_ctl);
    s->fx_bypass_mask      = (uint32_t)exs_orch_snap_fx_bypass_mask(g_ctl);
    for (uint64_t i = 0; i < 16; i++) {
        s->fx_params[i] = exs_orch_snap_fx_param(g_ctl, i);
    }
    s->synth_mix_mode      = (uint32_t)exs_orch_snap_synth_mix_mode(g_ctl);
    s->synth_gain          = exs_orch_snap_synth_gain(g_ctl);
    s->osc_route_version   = 0;
    s->bt_codec_id         = 0;
    s->bt_connected        = 0;
    s->sdr_center_freq_mhz = 0.0f;
    s->sdr_bandwidth_khz   = 0.0f;
    s->timestamp_us        = now_us;

    demod_triple_buf_publish(g_ipc.params);
    exs_orch_snap_clear_dirty(g_ctl);
}

static void drain_evt_ring(uint64_t now_us, bool allow_yin, uint64_t *next_yin_us)
{
    if (!g_ipc_created || !g_ipc.evt_ring) return;

    const uint64_t max_floats = exs_orch_ul_drain_max_floats();
    const uint64_t max_hops   = exs_orch_ul_drain_max_hops();
    const uint64_t budget_us  = exs_orch_ul_drain_budget_us();
    const uint64_t start_us   = clock_now_us();

    float buf[256];
    uint64_t drained = 0;
    while (drained < max_floats) {
        size_t want = 256;
        if (max_floats - drained < (uint64_t)want) {
            want = (size_t)(max_floats - drained);
        }
        size_t n = demod_spsc_pop(g_ipc.evt_ring, buf, want);
        if (n == 0) break;

        for (size_t i = 0; i < n; i++) {
            (void)exs_orch_ul_feed_float(g_ul, buf[i]);
        }
        drained += (uint64_t)n;

        if (clock_now_us() - start_us >= budget_us) {
            break;
        }
    }

    if (!allow_yin || max_hops == 0 || exs_orch_ul_hop_ready(g_ul) == 0) {
        return;
    }
    if (clock_now_us() - start_us >= budget_us) {
        return;
    }

    uint64_t cmd_avail = 0;
    if (g_ipc.cmd_ring) {
        cmd_avail = (uint64_t)demod_spsc_available_write(g_ipc.cmd_ring);
    }

    uint64_t yin_t0 = clock_now_us();
    uint64_t stepped = exs_orch_ul_step_and_route(g_ul, g_ctl, g_nt, now_us, cmd_avail, g_nt_out);
    uint64_t yin_t1 = clock_now_us();

    if (stepped != 0) {
        uint64_t yin_dt = (yin_t1 >= yin_t0) ? (yin_t1 - yin_t0) : 0ULL;
        if (next_yin_us) {
            *next_yin_us = yin_t1 + exs_orch_ul_next_yin_delay_us(yin_dt);
        }

        if (exs_orch_nt_out_dropped(g_nt_out) != 0) {
            fprintf(stderr, "[tracker] command ring full; dropping note transition\n");
        } else {
            uint64_t cnt = exs_orch_nt_out_count(g_nt_out);
            for (uint64_t k = 0; k < cnt; k++) {
                uint64_t etype = exs_orch_nt_out_type(g_nt_out, k);
                int64_t  slot  = (int64_t)exs_orch_nt_out_slot(g_nt_out, k);
                int64_t  note  = (int64_t)exs_orch_nt_out_note(g_nt_out, k);
                int64_t  vel   = (int64_t)exs_orch_nt_out_vel(g_nt_out, k);
                if (etype == NT_EVT_NOTE_ON && g_ipc.cmd_ring) {
                    float payload[4] = { 20.0f, (float)slot, (float)note, (float)vel };
                    (void)demod_spsc_push(g_ipc.cmd_ring, payload, 4);
                    fprintf(stderr, "[tracker] NoteOn %lld\n", (long long)note);
                } else if (etype == NT_EVT_NOTE_OFF && g_ipc.cmd_ring) {
                    float payload[3] = { 21.0f, (float)slot, (float)note };
                    (void)demod_spsc_push(g_ipc.cmd_ring, payload, 3);
                    fprintf(stderr, "[tracker] NoteOff %lld\n", (long long)note);
                }
            }
        }
    }
}


/* ---- Child spawn & supervisor action execution ------------------------- */

static void execute_sup_actions(void);

static void log_launch_failure(uint64_t code)
{
    switch (code) {
    case SUP_FAIL_AFFINITY:
        printf("[demod-rt] launch failed: sched_setaffinity failed (exit 200)\n");
        break;
    case SUP_FAIL_SCHED_FIFO:
        printf("[demod-rt] launch failed: sched_setscheduler(SCHED_FIFO) failed (exit 201)\n");
        break;
    case SUP_FAIL_MEMLOCK_LIMIT:
        printf("[demod-rt] launch failed: setrlimit(RLIMIT_MEMLOCK) failed (exit 202)\n");
        break;
    case SUP_FAIL_MLOCKALL:
        printf("[demod-rt] launch failed: mlockall failed (exit 203)\n");
        break;
    case SUP_FAIL_EXEC:
    default:
        printf("[demod-rt] launch failed: child exec failed before startup completed\n");
        break;
    }
}

static void spawn_rt_child(int64_t rt_core, int64_t prio, bool mlock_all)
{
    printf("[demod-rt] launching\n");

    exs_orch_build_argv(g_ctl, g_sup, g_argv_spec, g_argv_out);
    if (exs_orch_argv_overflow(g_argv_out) != 0) {
        fprintf(stderr, "[demod-rt] argv overflow\n");
        exs_sup_on_launch_failed(g_sup, g_acts, SUP_FAIL_EXEC, clock_now_us());
        execute_sup_actions();
        return;
    }

    uint64_t argc = exs_orch_argv_argc(g_argv_out);
    uint64_t blen = exs_orch_argv_buf_len(g_argv_out);
    if (argc == 0 || argc >= ARGV_MAX_ARGS || blen > ARGV_BUF_CAP) {
        exs_sup_on_launch_failed(g_sup, g_acts, SUP_FAIL_EXEC, clock_now_us());
        execute_sup_actions();
        return;
    }

    static char argv_buf[ARGV_BUF_CAP + 1];
    char *argv_ptrs[ARGV_MAX_ARGS + 1];
    for (uint64_t i = 0; i < blen; i++) {
        argv_buf[i] = (char)exs_orch_argv_buf_byte(g_argv_out, i);
    }
    argv_buf[blen] = '\0';
    for (uint64_t i = 0; i < argc; i++) {
        uint64_t off = exs_orch_argv_off(g_argv_out, i);
        argv_ptrs[i] = (off < blen) ? (argv_buf + off) : argv_buf;
    }
    argv_ptrs[argc] = NULL;

    int ep[2];
    if (pipe(ep) < 0) {
        fprintf(stderr, "[demod-rt] pipe() failed: %s\n", strerror(errno));
        exs_sup_on_launch_failed(g_sup, g_acts, SUP_FAIL_EXEC, clock_now_us());
        execute_sup_actions();
        return;
    }
    if (set_fd_flags(ep[0], true, true) < 0 || set_fd_flags(ep[1], false, true) < 0) {
        close(ep[0]);
        close(ep[1]);
        exs_sup_on_launch_failed(g_sup, g_acts, SUP_FAIL_EXEC, clock_now_us());
        execute_sup_actions();
        return;
    }

    bool do_aff   = exs_orch_sup_has_affinity(g_sup) != 0;
    bool do_fifo  = exs_orch_sup_has_sched_fifo(g_sup) != 0;

    fflush(stdout);
    fflush(stderr);

    pid_t pid = fork();
    if (pid < 0) {
        close(ep[0]);
        close(ep[1]);
        fprintf(stderr, "[demod-rt] fork() failed: %s\n", strerror(errno));
        exs_sup_on_launch_failed(g_sup, g_acts, SUP_FAIL_EXEC, clock_now_us());
        execute_sup_actions();
        return;
    }

    if (pid == 0) {
        /* Child process: pre-exec RT setup, then execvp. */
        close(ep[0]);
        signal(SIGTERM, SIG_DFL);
        signal(SIGINT,  SIG_DFL);
        signal(SIGCHLD, SIG_DFL);
        signal(SIGPIPE, SIG_DFL);

        if (do_aff && rt_core >= 0 && rt_core < CPU_SETSIZE) {
            cpu_set_t cpuset;
            CPU_ZERO(&cpuset);
            CPU_SET((unsigned)rt_core, &cpuset);
            if (sched_setaffinity(0, sizeof(cpuset), &cpuset) < 0) {
                unsigned char code = (unsigned char)SUP_FAIL_AFFINITY;
                ssize_t r = write(ep[1], &code, 1);
                (void)r;
                _exit((int)code);
            }
        }

        if (do_fifo && prio > 0) {
            struct sched_param sp;
            memset(&sp, 0, sizeof(sp));
            sp.sched_priority = (int)prio;
            if (sched_setscheduler(0, SCHED_FIFO, &sp) < 0) {
                unsigned char code = (unsigned char)SUP_FAIL_SCHED_FIFO;
                ssize_t r = write(ep[1], &code, 1);
                (void)r;
                _exit((int)code);
            }
        }

        if (mlock_all) {
            struct rlimit rl;
            rl.rlim_cur = RLIM_INFINITY;
            rl.rlim_max = RLIM_INFINITY;
            if (setrlimit(RLIMIT_MEMLOCK, &rl) < 0) {
                unsigned char code = (unsigned char)SUP_FAIL_MEMLOCK_LIMIT;
                ssize_t r = write(ep[1], &code, 1);
                (void)r;
                _exit((int)code);
            }
            if (mlockall(MCL_CURRENT | MCL_FUTURE) < 0) {
                unsigned char code = (unsigned char)SUP_FAIL_MLOCKALL;
                ssize_t r = write(ep[1], &code, 1);
                (void)r;
                _exit((int)code);
            }
        }

        execvp(argv_ptrs[0], argv_ptrs);
        unsigned char code = (unsigned char)SUP_FAIL_EXEC;
        ssize_t r = write(ep[1], &code, 1);
        (void)r;
        _exit((int)code);
    }

    /* Parent: wait for exec confirmation asynchronously via poll() on ep[0]. */
    close(ep[1]);
    if (g_exec_pipe_fd >= 0) close(g_exec_pipe_fd);
    g_exec_pipe_fd = ep[0];
    g_pending_pid = pid;
}

static void execute_sup_actions(void)
{
    uint64_t n = exs_orch_act_count(g_acts);
    /* Snapshot actions locally because spawning on failure can overwrite g_acts. */
    uint8_t  kinds[8];
    int64_t  pids[8];
    uint8_t  sigs[8];
    int64_t  cores[8];
    int64_t  prios[8];
    uint8_t  mlocks[8];
    if (n > 8) n = 8;
    for (uint64_t i = 0; i < n; i++) {
        kinds[i]  = (uint8_t)exs_orch_act_kind(g_acts, i);
        pids[i]   = (int64_t)exs_orch_act_pid(g_acts, i);
        sigs[i]   = (uint8_t)exs_orch_act_sig(g_acts, i);
        cores[i]  = (int64_t)exs_orch_act_rt_core(g_acts, i);
        prios[i]  = (int64_t)exs_orch_act_prio(g_acts, i);
        mlocks[i] = (uint8_t)exs_orch_act_mlock(g_acts, i);
    }

    for (uint64_t i = 0; i < n; i++) {
        if (kinds[i] == SUP_ACT_SPAWN) {
            spawn_rt_child(cores[i], prios[i], mlocks[i] != 0);
        } else if (kinds[i] == SUP_ACT_KILL) {
            if (pids[i] > 0) {
                if (sigs[i] == SUP_SIG_TERM) {
                    if (exs_orch_sup_kill_reason(g_sup) == SUP_REASON_HEARTBEAT) {
                        printf("[demod-rt] heartbeat stale by %lldms\n",
                               (long long)g_cfg.heartbeat_ms);
                    }
                    printf("[demod-rt] SIGTERM \xe2\x86\x92 %lld\n", (long long)pids[i]);
                    (void)kill((pid_t)pids[i], SIGTERM);
                } else if (sigs[i] == SUP_SIG_KILL) {
                    printf("[demod-rt] SIGKILL\n");
                    (void)kill((pid_t)pids[i], SIGKILL);
                }
            }
        }
        /* SUP_ACT_SCHEDULE_WAKEUP is already tracked in SupState.next_wakeup_us */
    }
}

static void handle_exec_pipe(void)
{
    if (g_exec_pipe_fd < 0) return;

    unsigned char code = 0;
    ssize_t n = read(g_exec_pipe_fd, &code, 1);
    if (n < 0) {
        if (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR) return;
        n = 0;
    }

    int fd = g_exec_pipe_fd;
    pid_t pid = g_pending_pid;
    g_exec_pipe_fd = -1;
    g_pending_pid = -1;
    close(fd);

    uint64_t now = clock_now_us();
    if (n == 1) {
        int st = 0;
        if (pid > 0) {
            while (waitpid(pid, &st, 0) < 0 && errno == EINTR) {}
        }
        log_launch_failure((uint64_t)code);
        exs_sup_on_launch_failed(g_sup, g_acts, (uint64_t)code, now);
        execute_sup_actions();
    } else {
        /* EOF on O_CLOEXEC pipe: exec succeeded! */
        printf("[demod-rt] pid=%lld\n", (long long)pid);
        exs_sup_on_launched(g_sup, g_acts, (uint64_t)(int64_t)pid, now);
        execute_sup_actions();
    }
}

static pid_t g_mkt_proc_pid = -1;
static bool  g_mkt_proc_exited = false;
static int   g_mkt_proc_status = 0;

static void reap_children(void)
{
    for (;;) {
        int st = 0;
        pid_t pid = waitpid(-1, &st, WNOHANG);
        if (pid <= 0) break;

        if (g_mkt_proc_pid > 0 && pid == g_mkt_proc_pid) {
            g_mkt_proc_exited = true;
            g_mkt_proc_status = st;
            g_mkt_proc_pid = -1;
            continue;
        }

        uint64_t now = clock_now_us();
        int64_t exit_code = -1;
        int64_t term_sig = 0;
        if (WIFEXITED(st)) {
            exit_code = WEXITSTATUS(st);
        } else if (WIFSIGNALED(st)) {
            term_sig = WTERMSIG(st);
        }

        if (pid == g_pending_pid && g_exec_pipe_fd >= 0) {
            unsigned char code = 0;
            ssize_t r = read(g_exec_pipe_fd, &code, 1);
            close(g_exec_pipe_fd);
            g_exec_pipe_fd = -1;
            g_pending_pid = -1;

            if (r == 1) {
                log_launch_failure((uint64_t)code);
                exs_sup_on_launch_failed(g_sup, g_acts, (uint64_t)code, now);
                execute_sup_actions();
                continue;
            }
            if (exit_code >= 200 && exit_code <= 204) {
                log_launch_failure((uint64_t)exit_code);
                exs_sup_on_launch_failed(g_sup, g_acts, (uint64_t)exit_code, now);
                execute_sup_actions();
                continue;
            }
            /* Child exec'd and exited very quickly before we polled the pipe. */
            printf("[demod-rt] pid=%lld\n", (long long)pid);
            exs_sup_on_launched(g_sup, g_acts, (uint64_t)(int64_t)pid, now);
            execute_sup_actions();
        }

        uint64_t prev_reason = exs_orch_sup_kill_reason(g_sup);
        if (term_sig == SIGKILL) {
            printf("[demod-rt] reaped\n");
        } else if (prev_reason != SUP_REASON_NONE) {
            printf("[demod-rt] exited after SIGTERM\n");
        } else if (exit_code >= 0) {
            printf("[demod-rt] exited with code %lld\n", (long long)exit_code);
        } else {
            printf("[demod-rt] exited on signal %lld\n", (long long)term_sig);
        }

        exs_sup_on_child_exited(g_sup, g_acts, (uint64_t)(int64_t)pid,
                                (uint64_t)exit_code, (uint64_t)term_sig, now);
        if (exs_orch_sup_state(g_sup) == SUP_STATE_RESTARTING) {
            printf("[demod-rt] restart #%llu in %llums\n",
                   (unsigned long long)exs_orch_sup_restarts(g_sup),
                   (unsigned long long)exs_orch_sup_backoff_ms(g_sup));
        }
        execute_sup_actions();
    }
}

/* ---- Control socket ---------------------------------------------------- */

static void client_init_all(void)
{
    for (int i = 0; i < MAX_CLIENTS; i++) {
        g_clients[i].fd = -1;
    }
}

static void client_close(Client *c)
{
    if (c->fd >= 0) {
        close(c->fd);
        c->fd = -1;
    }
    c->in_len = 0;
    c->out_pos = 0;
    c->out_len = 0;
    c->eof_read = false;
}

static void close_control_socket(void)
{
    for (int i = 0; i < MAX_CLIENTS; i++) {
        client_close(&g_clients[i]);
    }
    if (g_listen_fd >= 0) {
        close(g_listen_fd);
        g_listen_fd = -1;
        if (g_cfg.control_socket) {
            (void)unlink(g_cfg.control_socket);
        }
        printf("[control] socket closed\n");
    }
}

static int open_control_socket(const char *path)
{
    if (mkdir_p_parent(path) < 0) {
        fprintf(stderr, "[control] mkdir parent for %s failed: %s\n",
                path, strerror(errno));
        return -1;
    }
    (void)unlink(path);

    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) {
        fprintf(stderr, "[control] socket() failed: %s\n", strerror(errno));
        return -1;
    }
    if (set_fd_flags(fd, true, true) < 0) {
        close(fd);
        return -1;
    }

    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    if (strlen(path) >= sizeof(addr.sun_path)) {
        fprintf(stderr, "[control] socket path too long: %s\n", path);
        close(fd);
        return -1;
    }
    memcpy(addr.sun_path, path, strlen(path) + 1);

    if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
        fprintf(stderr, "[control] bind(%s) failed: %s\n", path, strerror(errno));
        close(fd);
        return -1;
    }
    if (chmod(path, 0660) < 0) {
        fprintf(stderr, "[control] chmod(0660, %s) failed: %s\n", path, strerror(errno));
        close(fd);
        (void)unlink(path);
        return -1;
    }
    if (listen(fd, 8) < 0) {
        fprintf(stderr, "[control] listen() failed: %s\n", strerror(errno));
        close(fd);
        (void)unlink(path);
        return -1;
    }

    printf("[control] listening on %s\n", path);
    return fd;
}

static void accept_clients(void)
{
    if (g_listen_fd < 0) return;
    for (;;) {
        int cfd = accept(g_listen_fd, NULL, NULL);
        if (cfd < 0) {
            if (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR) break;
            break;
        }
        if (set_fd_flags(cfd, true, true) < 0) {
            close(cfd);
            continue;
        }
        int slot = -1;
        for (int i = 0; i < MAX_CLIENTS; i++) {
            if (g_clients[i].fd < 0) {
                slot = i;
                break;
            }
        }
        if (slot < 0) {
            close(cfd);
            continue;
        }
        g_clients[slot].fd = cfd;
        g_clients[slot].in_len = 0;
        g_clients[slot].out_pos = 0;
        g_clients[slot].out_len = 0;
        g_clients[slot].eof_read = false;
    }
}

static void client_queue_reply(Client *c)
{
    uint64_t rlen = exs_orch_arena_out_len(g_arena);
    if (c->out_pos > 0 && c->out_pos == c->out_len) {
        c->out_pos = 0;
        c->out_len = 0;
    } else if (c->out_pos > 0) {
        size_t rem = c->out_len - c->out_pos;
        memmove(c->out_buf, c->out_buf + c->out_pos, rem);
        c->out_pos = 0;
        c->out_len = rem;
    }
    if (c->out_len + rlen + 1u > CLIENT_OUT_CAP) {
        client_close(c);
        return;
    }
    for (uint64_t i = 0; i < rlen; i++) {
        c->out_buf[c->out_len++] = (unsigned char)exs_orch_arena_out_byte(g_arena, i);
    }
    c->out_buf[c->out_len++] = '\n';
}

static void handle_control_line(Client *c, const unsigned char *line, size_t len)
{
    uint64_t now = clock_now_us();
    read_heartbeat_into_host(false);

    uint64_t setup_complete = 0;
    if (g_cfg.setup_marker) {
        struct stat st;
        if (stat(g_cfg.setup_marker, &st) == 0) {
            setup_complete = 1;
        }
    }

    uint64_t cmd_full = 0;
    if (g_ipc_created && g_ipc.cmd_ring) {
        if (demod_spsc_available_write(g_ipc.cmd_ring) < 4) {
            cmd_full = 1;
        }
    }

    exs_orch_host_sync_sup(g_host, g_sup, now, setup_complete, cmd_full);

    exs_orch_arena_inp_reset(g_arena);
    size_t feed_len = len > JSON_MAX_INP ? JSON_MAX_INP : len;
    for (size_t i = 0; i < feed_len; i++) {
        exs_orch_arena_inp_push(g_arena, line[i]);
    }

    exs_control_dispatch(g_ctl, g_host, g_arena, g_ctl_out);
    uint64_t status = exs_orch_out_status(g_ctl_out);

    if (status == CTL_NEED_HOST_PATH) {
        uint64_t plen = exs_orch_ctl_pending_len(g_ctl);
        char raw[CTL_PATH_CAP + 1];
        if (plen > CTL_PATH_CAP) plen = CTL_PATH_CAP;
        for (uint64_t i = 0; i < plen; i++) {
            raw[i] = (char)exs_orch_ctl_pending_byte(g_ctl, i);
        }
        raw[plen] = '\0';

        struct stat st;
        uint64_t exists = (stat(raw, &st) == 0 && !S_ISDIR(st.st_mode)) ? 1u : 0u;
        char resolved[PATH_MAX];
        const char *canon = raw;
        if (exists) {
            if (realpath(raw, resolved) != NULL) {
                canon = resolved;
            }
        }
        exs_orch_arena_inp_reset(g_arena);
        size_t clen = strlen(canon);
        if (clen > JSON_MAX_INP) clen = JSON_MAX_INP;
        for (size_t i = 0; i < clen; i++) {
            exs_orch_arena_inp_push(g_arena, (unsigned char)canon[i]);
        }
        exs_control_finish_load(g_ctl, g_host, g_arena, g_ctl_out, exists);
    }

    /* Execute pure side effects requested by ControlOut */
    uint64_t cmd_len = exs_orch_out_cmd_len(g_ctl_out);
    if (cmd_len > 0 && g_ipc_created && g_ipc.cmd_ring) {
        float cmd_f[4];
        if (cmd_len > 4) cmd_len = 4;
        for (uint64_t i = 0; i < cmd_len; i++) {
            cmd_f[i] = exs_orch_out_cmd_float(g_ctl_out, i);
        }
        (void)demod_spsc_push(g_ipc.cmd_ring, cmd_f, cmd_len);
    }

    if (exs_orch_out_reconfigure_rt(g_ctl_out) != 0) {
        uint64_t old_sd = exs_orch_sup_shutdown_ms(g_sup);
        exs_sup_on_reconfigure(g_sup, g_acts, old_sd, now);
        execute_sup_actions();
    }

    client_queue_reply(c);
}

static void client_flush_write(Client *c)
{
    while (c->fd >= 0 && c->out_pos < c->out_len) {
        ssize_t w = write(c->fd, c->out_buf + c->out_pos, c->out_len - c->out_pos);
        if (w < 0) {
            if (errno == EINTR) continue;
            if (errno == EAGAIN || errno == EWOULDBLOCK) return;
            client_close(c);
            return;
        }
        c->out_pos += (size_t)w;
    }
    if (c->fd >= 0 && c->out_pos == c->out_len) {
        c->out_pos = 0;
        c->out_len = 0;
        if (c->eof_read) {
            client_close(c);
        }
    }
}

static void client_handle_read(Client *c)
{
    for (;;) {
        if (c->in_len >= CLIENT_IN_CAP) {
            client_close(c);
            return;
        }
        ssize_t n = read(c->fd, c->in_buf + c->in_len, CLIENT_IN_CAP - c->in_len);
        if (n < 0) {
            if (errno == EINTR) continue;
            if (errno == EAGAIN || errno == EWOULDBLOCK) break;
            client_close(c);
            return;
        }
        if (n == 0) {
            c->eof_read = true;
            break;
        }
        c->in_len += (size_t)n;
    }

    /* Extract all complete newline-delimited lines. */
    size_t start = 0;
    while (c->fd >= 0 && start < c->in_len) {
        unsigned char *nl = memchr(c->in_buf + start, '\n', c->in_len - start);
        if (!nl) break;
        size_t line_len = (size_t)(nl - (c->in_buf + start));
        if (line_len > 0 && c->in_buf[start + line_len - 1] == '\r') {
            line_len--;
        }
        handle_control_line(c, c->in_buf + start, line_len);
        start = (size_t)(nl - c->in_buf) + 1u;
    }
    if (c->fd < 0) return;

    if (start > 0) {
        size_t rem = c->in_len - start;
        if (rem > 0) memmove(c->in_buf, c->in_buf + start, rem);
        c->in_len = rem;
    }

    /* If peer closed write side with a trailing partial line, process it. */
    if (c->eof_read && c->in_len > 0) {
        size_t line_len = c->in_len;
        if (line_len > 0 && c->in_buf[line_len - 1] == '\r') {
            line_len--;
        }
        c->in_len = 0;
        handle_control_line(c, c->in_buf, line_len);
    }

    client_flush_write(c);
}

/* ---- Shutdown initiation ----------------------------------------------- */

static void begin_shutdown(void)
{
    if (g_shutting_down) return;
    g_shutting_down = true;
    printf("[orchestrator] shutdown requested\n");
    printf("[supervisor] supervisor exiting\n");
    close_control_socket();
    printf("[orchestrator] shutting down children\n");
    printf("[supervisor] shutting down all children\n");

    exs_sup_on_shutdown(g_sup, g_acts, clock_now_us());
    execute_sup_actions();
}

static void drain_signals(void)
{
    unsigned char buf[64];
    bool need_shutdown = false;
    bool need_reap = false;
    for (;;) {
        ssize_t n = read(g_sig_pipe[0], buf, sizeof(buf));
        if (n <= 0) break;
        for (ssize_t i = 0; i < n; i++) {
            if (buf[i] == SIGTERM || buf[i] == SIGINT) {
                need_shutdown = true;
            } else if (buf[i] == SIGCHLD) {
                need_reap = true;
            }
        }
    }
    if (need_reap) {
        reap_children();
    }
    if (need_shutdown) {
        begin_shutdown();
    }
}

/* ---- Main -------------------------------------------------------------- */


/* ---- Marketplace SHM & non-blocking HTTP/1.1 client -------------------- */

typedef struct {
    _Atomic uint32_t generation;
    uint32_t payload_type;
    uint32_t payload_len;
    uint32_t _reserved;
    uint8_t  payload[MKT_PAYLOAD_MAX];
} MktShmHeader;

typedef enum {
    MKT_SOCK_NONE = 0,
    MKT_SOCK_CONNECTING,
    MKT_SOCK_WRITING,
    MKT_SOCK_READING
} MktSockState;

static int           g_mkt_shm_fd = -1;
static MktShmHeader *g_mkt_shm = NULL;
static char          g_mkt_shm_name[64];
static bool          g_mkt_active = false;

static int           g_mkt_sock_fd = -1;
static MktSockState  g_mkt_sock_state = MKT_SOCK_NONE;
static uint8_t       g_mkt_req[512];
static size_t        g_mkt_req_len = 0;
static size_t        g_mkt_req_pos = 0;
static uint8_t       g_mkt_resp[JSON_MAX_INP];
static size_t        g_mkt_resp_len = 0;

/* Non-blocking marketplace external helper subprocess (pairing-code / qrencode). */
static int           g_mkt_proc_kind = 0; /* 1=pairing-code, 2=qrencode */
static int           g_mkt_proc_out_fd = -1;
static int           g_mkt_proc_err_fd = -1;
static int           g_mkt_proc_exec_fd = -1;
static uint8_t       g_mkt_proc_out[JSON_MAX_INP];
static size_t        g_mkt_proc_out_len = 0;
static uint8_t       g_mkt_proc_err[1024];
static size_t        g_mkt_proc_err_len = 0;
static int           g_mkt_proc_exec_err = 0;

static bool mkt_shm_create(const char *name)
{
    const char *shm_name = (name && name[0]) ? name : "/demod-mkt-shm";
    int fd = shm_open(shm_name, O_CREAT | O_RDWR | O_TRUNC, 0660);
    if (fd < 0) return false;
    if (fchmod(fd, 0660) < 0 || ftruncate(fd, (off_t)MKT_SHM_SIZE) < 0) {
        close(fd);
        shm_unlink(shm_name);
        return false;
    }
    void *addr = mmap(NULL, MKT_SHM_SIZE, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (addr == MAP_FAILED) {
        close(fd);
        shm_unlink(shm_name);
        return false;
    }
    (void)mlock(addr, MKT_SHM_SIZE);
    memset(addr, 0, MKT_SHM_SIZE);
    MktShmHeader *hdr = (MktShmHeader *)addr;
    atomic_store_explicit(&hdr->generation, 0u, memory_order_release);

    g_mkt_shm_fd = fd;
    g_mkt_shm = hdr;
    snprintf(g_mkt_shm_name, sizeof(g_mkt_shm_name), "%s", shm_name);
    return true;
}

static void mkt_shm_destroy(void)
{
    if (g_mkt_shm) {
        munmap(g_mkt_shm, MKT_SHM_SIZE);
        g_mkt_shm = NULL;
    }
    if (g_mkt_shm_fd >= 0) {
        close(g_mkt_shm_fd);
        g_mkt_shm_fd = -1;
    }
    if (g_mkt_shm_name[0]) {
        shm_unlink(g_mkt_shm_name);
        g_mkt_shm_name[0] = '\0';
    }
}

static void mkt_shm_write_payload(void)
{
    if (!g_mkt_shm) return;
    uint64_t plen = exs_orch_arena_out_len(g_mkt_arena);
    if (plen >= MKT_PAYLOAD_MAX) {
        fprintf(stderr, "[marketplace] Marketplace shared-memory write failed: payload too large\n");
        return;
    }
    uint32_t ptype = (uint32_t)exs_orch_mkt_payload_type(g_mkt);
    uint32_t gen = atomic_load_explicit(&g_mkt_shm->generation, memory_order_acquire);
    if ((gen & 1u) != 0u) gen++;
    atomic_store_explicit(&g_mkt_shm->generation, gen + 1u, memory_order_release);
    g_mkt_shm->payload_type = ptype;
    g_mkt_shm->payload_len = (uint32_t)plen;
    for (uint64_t i = 0; i < plen; i++) {
        g_mkt_shm->payload[i] = (uint8_t)exs_orch_arena_out_byte(g_mkt_arena, i);
    }
    g_mkt_shm->payload[plen] = 0;
    atomic_store_explicit(&g_mkt_shm->generation, gen + 2u, memory_order_release);
}

static void mkt_close_sock(void)
{
    if (g_mkt_sock_fd >= 0) {
        close(g_mkt_sock_fd);
        g_mkt_sock_fd = -1;
    }
    g_mkt_sock_state = MKT_SOCK_NONE;
    g_mkt_req_len = 0;
    g_mkt_req_pos = 0;
    g_mkt_resp_len = 0;
}

static void mkt_load_local_files(void)
{
    /* 1. Local library directory (.so files) */
    if (g_cfg.mkt_library_dir && g_cfg.mkt_library_dir[0]) {
        DIR *dir = opendir(g_cfg.mkt_library_dir);
        if (dir) {
            struct dirent *de;
            while ((de = readdir(dir)) != NULL) {
                const char *name = de->d_name;
                size_t nlen = strlen(name);
                if (nlen >= 3 && strcmp(name + nlen - 3, ".so") == 0) {
                    char full[PATH_MAX];
                    snprintf(full, sizeof(full), "%s/%s", g_cfg.mkt_library_dir, name);
                    exs_orch_arena_inp_reset(g_mkt_arena);
                    for (size_t i = 0; i < nlen; i++) {
                        exs_orch_arena_inp_push(g_mkt_arena, (unsigned char)name[i]);
                    }
                    exs_orch_arena_inp_push(g_mkt_arena, 0u);
                    for (const char *p = full; *p; p++) {
                        exs_orch_arena_inp_push(g_mkt_arena, (unsigned char)*p);
                    }
                    exs_orch_mkt_add_library_effect(g_mkt, g_mkt_arena);
                }
            }
            closedir(dir);
        }
    }

    /* 2. Local install manifest JSON */
    if (g_cfg.mkt_manifest_path && g_cfg.mkt_manifest_path[0]) {
        FILE *f = fopen(g_cfg.mkt_manifest_path, "rb");
        if (f) {
            uint8_t buf[JSON_MAX_INP];
            size_t n = fread(buf, 1, sizeof(buf), f);
            fclose(f);
            exs_orch_arena_inp_reset(g_mkt_arena);
            for (size_t i = 0; i < n; i++) {
                exs_orch_arena_inp_push(g_mkt_arena, buf[i]);
            }
            exs_orch_mkt_set_local_manifest(g_mkt, g_mkt_arena, 1u);
        } else {
            exs_orch_mkt_set_local_manifest(g_mkt, g_mkt_arena, 0u);
        }
    } else {
        exs_orch_mkt_set_local_manifest(g_mkt, g_mkt_arena, 0u);
    }

    /* 3. Optional catalog JSON file */
    if (g_cfg.mkt_catalog_file && g_cfg.mkt_catalog_file[0]) {
        FILE *f = fopen(g_cfg.mkt_catalog_file, "rb");
        if (f) {
            uint8_t buf[JSON_MAX_INP];
            size_t n = fread(buf, 1, sizeof(buf), f);
            fclose(f);
            exs_orch_arena_inp_reset(g_mkt_arena);
            for (size_t i = 0; i < n; i++) {
                exs_orch_arena_inp_push(g_mkt_arena, buf[i]);
            }
            exs_orch_mkt_set_catalog(g_mkt, g_mkt_arena, 1u);
        } else {
            exs_orch_mkt_set_catalog(g_mkt, g_mkt_arena, 0u);
        }
    } else {
        exs_orch_mkt_set_catalog(g_mkt, g_mkt_arena, 0u);
    }
}

static void mkt_handle_action(uint64_t act, uint64_t now);

static void mkt_fail_request(const char *reason, uint64_t now)
{
    mkt_close_sock();
    exs_orch_arena_inp_reset(g_mkt_arena);
    for (const char *p = reason; p && *p; p++) {
        exs_orch_arena_inp_push(g_mkt_arena, (unsigned char)*p);
    }
    uint64_t next_act = exs_orch_mkt_on_http_response(g_mkt, g_mkt_arena, 0u, now);
    mkt_handle_action(next_act, now);
}

static void mkt_start_http_request(uint64_t now)
{
    mkt_close_sock();

    char host[129];
    uint64_t hlen = exs_orch_mkt_host_len(g_mkt);
    if (hlen >= sizeof(host)) hlen = sizeof(host) - 1;
    for (uint64_t i = 0; i < hlen; i++) host[i] = (char)exs_orch_mkt_host_byte(g_mkt, i);
    host[hlen] = '\0';

    char port[17];
    uint64_t plen = exs_orch_mkt_port_len(g_mkt);
    if (plen >= sizeof(port)) plen = sizeof(port) - 1;
    for (uint64_t i = 0; i < plen; i++) port[i] = (char)exs_orch_mkt_port_byte(g_mkt, i);
    port[plen] = '\0';

    uint64_t rlen = exs_orch_mkt_req_len(g_mkt);
    if (rlen > sizeof(g_mkt_req)) rlen = sizeof(g_mkt_req);
    for (uint64_t i = 0; i < rlen; i++) g_mkt_req[i] = (uint8_t)exs_orch_mkt_req_byte(g_mkt, i);
    g_mkt_req_len = (size_t)rlen;
    g_mkt_req_pos = 0;
    g_mkt_resp_len = 0;

    struct addrinfo hints;
    memset(&hints, 0, sizeof(hints));
    hints.ai_socktype = SOCK_STREAM;
    hints.ai_family = AF_UNSPEC;

    struct addrinfo *res = NULL;
    int gai = getaddrinfo(host, port, &hints, &res);
    if (gai != 0 || !res) {
        char errbuf[200];
        snprintf(errbuf, sizeof(errbuf), "no address for %s:%s (%s)", host, port, gai_strerror(gai));
        mkt_fail_request(errbuf, now);
        return;
    }

    int fd = socket(res->ai_family, res->ai_socktype | SOCK_NONBLOCK | SOCK_CLOEXEC, res->ai_protocol);
    if (fd < 0) {
        int e = errno;
        freeaddrinfo(res);
        char errbuf[200];
        snprintf(errbuf, sizeof(errbuf), "socket failed: %s", strerror(e));
        mkt_fail_request(errbuf, now);
        return;
    }

    int cr = connect(fd, res->ai_addr, res->ai_addrlen);
    int ce = errno;
    freeaddrinfo(res);

    if (cr == 0) {
        g_mkt_sock_fd = fd;
        g_mkt_sock_state = MKT_SOCK_WRITING;
    } else if (ce == EINPROGRESS) {
        g_mkt_sock_fd = fd;
        g_mkt_sock_state = MKT_SOCK_CONNECTING;
    } else {
        close(fd);
        char errbuf[200];
        snprintf(errbuf, sizeof(errbuf), "connect failed: %s", strerror(ce));
        mkt_fail_request(errbuf, now);
    }
}

static void mkt_close_proc_pipes(void)
{
    if (g_mkt_proc_out_fd >= 0) { close(g_mkt_proc_out_fd); g_mkt_proc_out_fd = -1; }
    if (g_mkt_proc_err_fd >= 0) { close(g_mkt_proc_err_fd); g_mkt_proc_err_fd = -1; }
    if (g_mkt_proc_exec_fd >= 0) { close(g_mkt_proc_exec_fd); g_mkt_proc_exec_fd = -1; }
}

static void mkt_abort_proc(void)
{
    mkt_close_proc_pipes();
    if (g_mkt_proc_pid > 0) {
        kill(g_mkt_proc_pid, SIGKILL);
        int st = 0;
        while (waitpid(g_mkt_proc_pid, &st, 0) < 0 && errno == EINTR) {}
        g_mkt_proc_pid = -1;
    }
    g_mkt_proc_kind = 0;
    g_mkt_proc_exited = false;
    g_mkt_proc_status = 0;
    g_mkt_proc_out_len = 0;
    g_mkt_proc_err_len = 0;
    g_mkt_proc_exec_err = 0;
}

static void mkt_first_line(const uint8_t *a, size_t alen,
                           const uint8_t *b, size_t blen,
                           char *dst, size_t dst_cap)
{
    size_t pos = 0;
    for (size_t i = 0; i < alen && pos + 1 < dst_cap; i++) {
        if (a[i] == '\n' || a[i] == '\r') break;
        dst[pos++] = (char)a[i];
    }
    if (pos == 0 && b != NULL) {
        for (size_t i = 0; i < blen && pos + 1 < dst_cap; i++) {
            if (b[i] == '\n' || b[i] == '\r') break;
            dst[pos++] = (char)b[i];
        }
    }
    dst[pos] = '\0';
}

static void mkt_finish_helper(uint64_t now)
{
    int kind = g_mkt_proc_kind;
    int st = g_mkt_proc_status;
    int exec_err = g_mkt_proc_exec_err;
    size_t out_len = g_mkt_proc_out_len;
    size_t err_len = g_mkt_proc_err_len;

    mkt_close_proc_pipes();
    g_mkt_proc_kind = 0;
    g_mkt_proc_exited = false;
    g_mkt_proc_status = 0;
    g_mkt_proc_out_len = 0;
    g_mkt_proc_err_len = 0;
    g_mkt_proc_exec_err = 0;

    uint64_t ok = 0;
    if (exec_err != 0) {
        if (kind == 1) {
            fprintf(stderr, "[marketplace] pairing-code mint failed: %s\n", strerror(exec_err));
        } else {
            fprintf(stderr, "[marketplace] qrencode failed: %s\n", strerror(exec_err));
        }
    } else if (WIFEXITED(st) && WEXITSTATUS(st) == 0) {
        exs_orch_arena_inp_reset(g_mkt_arena);
        for (size_t i = 0; i < out_len; i++) {
            exs_orch_arena_inp_push(g_mkt_arena, g_mkt_proc_out[i]);
        }
        ok = 1;
    } else {
        int code = WIFEXITED(st) ? WEXITSTATUS(st) : (WIFSIGNALED(st) ? -WTERMSIG(st) : -1);
        char line[161];
        if (kind == 1) {
            mkt_first_line(g_mkt_proc_err, err_len, g_mkt_proc_out, out_len, line, sizeof(line));
            fprintf(stderr, "[marketplace] pairing-code exited %d: %s\n", code, line);
        } else {
            mkt_first_line(g_mkt_proc_err, err_len, NULL, 0, line, sizeof(line));
            fprintf(stderr, "[marketplace] qrencode exited %d: %s\n", code, line);
        }
    }

    uint64_t next_act = MKT_ACT_NONE;
    if (kind == 1) {
        next_act = exs_orch_mkt_on_pairing_code_result(g_mkt, g_mkt_arena, ok, now);
    } else if (kind == 2) {
        next_act = exs_orch_mkt_on_qrencode_result(g_mkt, g_mkt_arena, ok, now);
    }
    mkt_handle_action(next_act, now);
}

static void mkt_start_helper(int kind, uint64_t now)
{
    mkt_abort_proc();

    char ttl_buf[32];
    char uri_buf[520];
    char *argv_pair[8];
    char *argv_qr[7];
    char **argv = NULL;

    if (kind == 1) {
        int64_t ttl = g_cfg.mkt_pairing_ttl_sec > 0 ? g_cfg.mkt_pairing_ttl_sec : 600;
        snprintf(ttl_buf, sizeof(ttl_buf), "%lld", (long long)ttl);
        argv_pair[0] = (char *)g_cfg.mkt_pairing_code_bin;
        argv_pair[1] = (char *)"--code-file";
        argv_pair[2] = (char *)g_cfg.mkt_pairing_code_file;
        argv_pair[3] = (char *)"--ttl-seconds";
        argv_pair[4] = ttl_buf;
        argv_pair[5] = (char *)"--digits";
        argv_pair[6] = (char *)"6";
        argv_pair[7] = NULL;
        argv = argv_pair;
    } else {
        uint64_t ulen = exs_orch_mkt_uri_len(g_mkt);
        if (ulen >= sizeof(uri_buf)) ulen = sizeof(uri_buf) - 1;
        for (uint64_t i = 0; i < ulen; i++) {
            uri_buf[i] = (char)exs_orch_mkt_uri_byte(g_mkt, i);
        }
        uri_buf[ulen] = '\0';
        argv_qr[0] = (char *)g_cfg.mkt_qrencode_bin;
        argv_qr[1] = (char *)"-t";
        argv_qr[2] = (char *)"ASCII";
        argv_qr[3] = (char *)"-m";
        argv_qr[4] = (char *)"1";
        argv_qr[5] = uri_buf;
        argv_qr[6] = NULL;
        argv = argv_qr;
    }

    int out_p[2] = { -1, -1 };
    int err_p[2] = { -1, -1 };
    int exc_p[2] = { -1, -1 };
    if (pipe2(out_p, O_CLOEXEC) < 0 || pipe2(err_p, O_CLOEXEC) < 0 || pipe2(exc_p, O_CLOEXEC) < 0) {
        int e = errno;
        if (out_p[0] >= 0) { close(out_p[0]); close(out_p[1]); }
        if (err_p[0] >= 0) { close(err_p[0]); close(err_p[1]); }
        if (exc_p[0] >= 0) { close(exc_p[0]); close(exc_p[1]); }
        fprintf(stderr, "[marketplace] %s failed: %s\n",
                kind == 1 ? "pairing-code mint" : "qrencode", strerror(e));
        uint64_t next_act = (kind == 1)
            ? exs_orch_mkt_on_pairing_code_result(g_mkt, g_mkt_arena, 0u, now)
            : exs_orch_mkt_on_qrencode_result(g_mkt, g_mkt_arena, 0u, now);
        mkt_handle_action(next_act, now);
        return;
    }

    pid_t pid = fork();
    if (pid < 0) {
        int e = errno;
        close(out_p[0]); close(out_p[1]);
        close(err_p[0]); close(err_p[1]);
        close(exc_p[0]); close(exc_p[1]);
        fprintf(stderr, "[marketplace] %s failed: %s\n",
                kind == 1 ? "pairing-code mint" : "qrencode", strerror(e));
        uint64_t next_act = (kind == 1)
            ? exs_orch_mkt_on_pairing_code_result(g_mkt, g_mkt_arena, 0u, now)
            : exs_orch_mkt_on_qrencode_result(g_mkt, g_mkt_arena, 0u, now);
        mkt_handle_action(next_act, now);
        return;
    }

    if (pid == 0) {
        /* Child: restore default signals, wire /dev/null stdin and stdout/stderr pipes. */
        sigset_t empty;
        sigemptyset(&empty);
        sigprocmask(SIG_SETMASK, &empty, NULL);
        signal(SIGINT, SIG_DFL);
        signal(SIGTERM, SIG_DFL);
        signal(SIGCHLD, SIG_DFL);
        signal(SIGPIPE, SIG_DFL);

        int devnull = open("/dev/null", O_RDONLY);
        if (devnull >= 0) {
            dup2(devnull, STDIN_FILENO);
            if (devnull > STDERR_FILENO) close(devnull);
        }
        dup2(out_p[1], STDOUT_FILENO);
        dup2(err_p[1], STDERR_FILENO);
        close(out_p[0]); close(out_p[1]);
        close(err_p[0]); close(err_p[1]);
        close(exc_p[0]);
        /* exc_p[1] has O_CLOEXEC, so it closes automatically on execvp success. */
        execvp(argv[0], argv);
        int e = errno;
        ssize_t _w = write(exc_p[1], &e, sizeof(e));
        (void)_w;
        close(exc_p[1]);
        _exit(127);
    }

    /* Parent */
    close(out_p[1]);
    close(err_p[1]);
    close(exc_p[1]);
    fcntl(out_p[0], F_SETFL, O_NONBLOCK);
    fcntl(err_p[0], F_SETFL, O_NONBLOCK);
    fcntl(exc_p[0], F_SETFL, O_NONBLOCK);

    g_mkt_proc_pid = pid;
    g_mkt_proc_kind = kind;
    g_mkt_proc_out_fd = out_p[0];
    g_mkt_proc_err_fd = err_p[0];
    g_mkt_proc_exec_fd = exc_p[0];
    g_mkt_proc_out_len = 0;
    g_mkt_proc_err_len = 0;
    g_mkt_proc_exec_err = 0;
    g_mkt_proc_exited = false;
    g_mkt_proc_status = 0;
}

static void mkt_drain_proc_fd(int *fdp, uint8_t *buf, size_t *lenp, size_t cap)
{
    if (*fdp < 0) return;
    for (;;) {
        uint8_t discard[256];
        uint8_t *dst = (*lenp < cap) ? (buf + *lenp) : discard;
        size_t want = (*lenp < cap) ? (cap - *lenp) : sizeof(discard);
        ssize_t n = read(*fdp, dst, want);
        if (n > 0) {
            if (*lenp < cap) {
                size_t add = (size_t)n;
                if (*lenp + add > cap) add = cap - *lenp;
                *lenp += add;
            }
        } else if (n == 0) {
            close(*fdp);
            *fdp = -1;
            return;
        } else if (errno == EAGAIN || errno == EWOULDBLOCK) {
            return;
        } else if (errno == EINTR) {
            continue;
        } else {
            close(*fdp);
            *fdp = -1;
            return;
        }
    }
}

static void mkt_drain_exec_fd(void)
{
    if (g_mkt_proc_exec_fd < 0) return;
    int e = 0;
    ssize_t n = read(g_mkt_proc_exec_fd, &e, sizeof(e));
    if (n == (ssize_t)sizeof(e)) {
        g_mkt_proc_exec_err = e;
        close(g_mkt_proc_exec_fd);
        g_mkt_proc_exec_fd = -1;
    } else if (n == 0 || (n < 0 && errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR)) {
        close(g_mkt_proc_exec_fd);
        g_mkt_proc_exec_fd = -1;
    }
}

static void mkt_maybe_finish_helper(uint64_t now)
{
    if (g_mkt_proc_kind == 0) return;
    if (g_mkt_proc_pid > 0 && !g_mkt_proc_exited) {
        int st = 0;
        pid_t r = waitpid(g_mkt_proc_pid, &st, WNOHANG);
        if (r == g_mkt_proc_pid) {
            g_mkt_proc_exited = true;
            g_mkt_proc_status = st;
            g_mkt_proc_pid = -1;
        }
    }
    if (g_mkt_proc_exited &&
        g_mkt_proc_out_fd < 0 &&
        g_mkt_proc_err_fd < 0 &&
        g_mkt_proc_exec_fd < 0) {
        mkt_finish_helper(now);
    }
}

static void mkt_handle_action(uint64_t act, uint64_t now)
{
    if (act == MKT_ACT_PUBLISH) {
        mkt_shm_write_payload();
    } else if (act == MKT_ACT_HTTP_GET) {
        mkt_start_http_request(now);
    } else if (act == MKT_ACT_RUN_PAIRING) {
        mkt_start_helper(1, now);
    } else if (act == MKT_ACT_RUN_QRENCODE) {
        mkt_start_helper(2, now);
    }
}

static void mkt_poll_events(short revents, uint64_t now)
{
    if (g_mkt_sock_fd < 0) return;

    if (g_mkt_sock_state == MKT_SOCK_CONNECTING) {
        int so_err = 0;
        socklen_t slen = sizeof(so_err);
        if (getsockopt(g_mkt_sock_fd, SOL_SOCKET, SO_ERROR, &so_err, &slen) < 0) {
            so_err = errno;
        }
        if (so_err != 0) {
            char errbuf[200];
            snprintf(errbuf, sizeof(errbuf), "connect failed: %s", strerror(so_err));
            mkt_fail_request(errbuf, now);
            return;
        }
        g_mkt_sock_state = MKT_SOCK_WRITING;
    }

    if (g_mkt_sock_state == MKT_SOCK_WRITING && (revents & (POLLOUT | POLLERR | POLLHUP))) {
        while (g_mkt_req_pos < g_mkt_req_len) {
            ssize_t n = send(g_mkt_sock_fd, g_mkt_req + g_mkt_req_pos,
                             g_mkt_req_len - g_mkt_req_pos, MSG_NOSIGNAL);
            if (n > 0) {
                g_mkt_req_pos += (size_t)n;
            } else if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
                return;
            } else if (n < 0 && errno == EINTR) {
                continue;
            } else {
                char errbuf[200];
                snprintf(errbuf, sizeof(errbuf), "send failed: %s", strerror(errno));
                mkt_fail_request(errbuf, now);
                return;
            }
        }
        g_mkt_sock_state = MKT_SOCK_READING;
    }

    if (g_mkt_sock_state == MKT_SOCK_READING && (revents & (POLLIN | POLLHUP | POLLERR))) {
        for (;;) {
            if (g_mkt_resp_len >= sizeof(g_mkt_resp)) {
                /* Buffer full: finish reading and hand to Exsecutor. */
                break;
            }
            ssize_t n = recv(g_mkt_sock_fd, g_mkt_resp + g_mkt_resp_len,
                             sizeof(g_mkt_resp) - g_mkt_resp_len, 0);
            if (n > 0) {
                g_mkt_resp_len += (size_t)n;
            } else if (n == 0) {
                break;
            } else if (errno == EAGAIN || errno == EWOULDBLOCK) {
                return;
            } else if (errno == EINTR) {
                continue;
            } else {
                char errbuf[200];
                snprintf(errbuf, sizeof(errbuf), "recv failed: %s", strerror(errno));
                mkt_fail_request(errbuf, now);
                return;
            }
        }
        size_t total = g_mkt_resp_len;
        uint8_t copy[JSON_MAX_INP];
        if (total > sizeof(copy)) total = sizeof(copy);
        memcpy(copy, g_mkt_resp, total);
        mkt_close_sock();

        exs_orch_arena_inp_reset(g_mkt_arena);
        for (size_t i = 0; i < total; i++) {
            exs_orch_arena_inp_push(g_mkt_arena, copy[i]);
        }
        uint64_t next_act = exs_orch_mkt_on_http_response(g_mkt, g_mkt_arena, 1u, now);
        mkt_handle_action(next_act, now);
    }
}

static void mkt_tick(uint64_t now)
{
    if (!g_mkt_active || g_shutting_down) return;

    uint64_t phase = exs_orch_mkt_phase(g_mkt);
    if (phase == MKT_PHASE_IDLE) {
        if (now >= exs_orch_mkt_next_poll_us(g_mkt)) {
            exs_orch_mkt_cycle_init(g_mkt, g_mkt_arena);
            mkt_load_local_files();
            uint64_t act = exs_orch_mkt_cycle_start_http(g_mkt, g_mkt_arena, now);
            mkt_handle_action(act, now);
        }
    } else if (phase == MKT_PHASE_MINT_CODE || phase == MKT_PHASE_QRENCODE) {
        mkt_maybe_finish_helper(now);
        if (g_mkt_proc_kind != 0) {
            uint64_t dl = exs_orch_mkt_req_deadline_us(g_mkt);
            if (dl != 0 && now >= dl) {
                int kind = g_mkt_proc_kind;
                mkt_abort_proc();
                fprintf(stderr, "[marketplace] %s failed: timed out\n",
                        kind == 1 ? "pairing-code mint" : "qrencode");
                uint64_t next_act = (kind == 1)
                    ? exs_orch_mkt_on_pairing_code_result(g_mkt, g_mkt_arena, 0u, now)
                    : exs_orch_mkt_on_qrencode_result(g_mkt, g_mkt_arena, 0u, now);
                mkt_handle_action(next_act, now);
            }
        }
    } else {
        uint64_t dl = exs_orch_mkt_req_deadline_us(g_mkt);
        if (dl != 0 && now >= dl) {
            mkt_fail_request("bridge request timed out", now);
        }
    }
}

#ifdef DEMOD_BT_MIDI
static bool g_bt_midi_active = false;

static void bt_midi_tick(void)
{
    if (!g_bt_midi_active || g_shutting_down) return;
    uint64_t n = exs_orch_bt_step_from_ctl(g_bt, g_ctl, g_bt_out);
    for (uint64_t i = 0; i < n; i++) {
        uint64_t len = exs_orch_bt_out_len(g_bt_out, i);
        uint8_t msg[3];
        for (uint64_t j = 0; j < len && j < 3; j++) {
            msg[j] = (uint8_t)exs_orch_bt_out_byte(g_bt_out, i, j);
        }
        if (demod_bt_midi_send(msg, (unsigned)len) != 0) {
            fprintf(stderr, "[bt-bridge] ERROR: midiSendBytes failed\n");
        }
    }
}
#endif

int main(int argc, char **argv)
{
    setvbuf(stdout, NULL, _IOLBF, 0);
    setvbuf(stderr, NULL, _IOLBF, 0);

    int cli_rc = parse_cli(argc, argv, &g_cfg);
    if (cli_rc == 2) return 0;
    if (cli_rc < 0) return 1;

    if (install_signals() < 0) {
        fprintf(stderr, "[orchestrator] failed to install signal handlers: %s\n",
                strerror(errno));
        return 1;
    }

    client_init_all();

    printf("[orchestrator] DeMoD Orchestrator starting\n");
    printf("[orchestrator] config: rt=%s core=%lld prio=%lld faust=%zu plugins\n",
           g_cfg.rt_binary, (long long)g_cfg.rt_core, (long long)g_cfg.rt_priority,
           g_cfg.faust_count);

    /* Create IPC shared memory regions before spawning demod-rt. */
    if (demod_ipc_create(&g_ipc, DEMOD_SPSC_DEFAULT_CAPACITY) < 0) {
        fprintf(stderr, "[orchestrator] failed to create IPC regions — aborting\n");
        return 1;
    }
    g_ipc_created = true;
    printf("[orchestrator] IPC regions created\n");

    /* Initialize pure-Exsecutor core state. */
    exs_orch_ctl_init(g_ctl, g_cfg.setup_marker ? 1u : 0u);
    exs_orch_host_init(g_host);
    exs_sup_init_rt_defaults(g_sup);
    exs_sup_set_rt_params(g_sup,
                          (uint64_t)g_cfg.rt_core,
                          (uint64_t)g_cfg.rt_priority,
                          1u,
                          (uint64_t)(g_cfg.heartbeat_ms > 0 ? g_cfg.heartbeat_ms : 500));
    exs_argv_spec_init(g_argv_spec, (uint64_t)g_cfg.rt_core);

    exs_argv_spec_bin_clear(g_argv_spec);
    for (const char *p = g_cfg.rt_binary; *p; p++) {
        exs_argv_spec_bin_push(g_argv_spec, (unsigned char)*p);
    }

    for (size_t s = 0; s < g_cfg.faust_count; s++) {
        exs_orch_init_slot_begin(g_ctl, (uint64_t)s);
        for (const char *p = g_cfg.faust_libs[s]; *p; p++) {
            exs_orch_init_slot_byte(g_ctl, (uint64_t)s, (unsigned char)*p);
        }
    }

    exs_orch_ul_init(g_ul);
    printf("[orchestrator] Ulation Engine initialized\n");
    printf("[orchestrator] OSC Router initialized\n");
    exs_orch_nt_init(g_nt, g_cfg.synth_enable ? 1u : 0u);
    if (g_cfg.synth_enable) {
        printf("[orchestrator] Synth note tracker initialized\n");
    }
    printf("[orchestrator] Supervisor initialized\n");

    /* Start supervision of demod-rt. */
    uint64_t now = clock_now_us();
    printf("[orchestrator] RT audio child spec registered\n");
    exs_sup_start(g_sup, g_acts, now);
    execute_sup_actions();

    if (g_cfg.bt_midi_enable) {
#ifdef DEMOD_BT_MIDI
        exs_orch_bt_init(g_bt);
        if (demod_bt_midi_start(g_cfg.bt_midi_name) == 0) {
            g_bt_midi_active = true;
            fprintf(stderr, "[bt-bridge] BLE-MIDI peripheral up (%s)\n", g_cfg.bt_midi_name);
        } else {
            fprintf(stderr, "[bt-bridge] ERROR: midiStart failed; bridge will idle\n");
        }
#else
        printf("[orchestrator] --bt-midi requested but built without bt-midi flag; ignoring\n");
#endif
    }
    if (g_cfg.marketplace_enable) {
        if (!mkt_shm_create(g_cfg.mkt_shm_name)) {
            fprintf(stderr, "[marketplace] failed to create Marketplace shared memory\n");
        } else {
            uint64_t pen = (g_cfg.mkt_pairing_code_bin && g_cfg.mkt_pairing_code_bin[0] &&
                            g_cfg.mkt_pairing_code_file && g_cfg.mkt_pairing_code_file[0]) ? 1u : 0u;
            uint64_t qren = (g_cfg.mkt_qrencode_bin && g_cfg.mkt_qrencode_bin[0]) ? 1u : 0u;
            exs_orch_mkt_init(g_mkt,
                              (uint64_t)(g_cfg.mkt_poll_ms > 0 ? g_cfg.mkt_poll_ms : 1000),
                              (uint64_t)(g_cfg.mkt_offline_ms >= 0 ? g_cfg.mkt_offline_ms : 5000),
                              (uint64_t)(g_cfg.mkt_pairing_ttl_sec > 0 ? g_cfg.mkt_pairing_ttl_sec : 600),
                              pen);
            exs_orch_mkt_set_qrencode_enabled(g_mkt, qren);
            exs_orch_mkt_url_clear(g_mkt);
            for (const char *p = g_cfg.mkt_bridge_url; p && *p; p++) {
                exs_orch_mkt_url_push(g_mkt, (unsigned char)*p);
            }
            exs_orch_mkt_url_finalize(g_mkt);
            g_mkt_active = true;
            fprintf(stderr, "[marketplace] Marketplace publisher enabled at %s\n",
                    g_cfg.mkt_bridge_url);
            mkt_tick(now);
        }
    }

    printf("[supervisor] supervisor active\n");

    if (g_cfg.control_socket) {
        g_listen_fd = open_control_socket(g_cfg.control_socket);
        if (g_listen_fd < 0) {
            begin_shutdown();
        }
    }

    /* Single poll() event loop. */
    uint64_t next_ulation_us = now + 5000ULL;     /* 5 ms evt_ring drain */
    uint64_t next_yin_us     = now + 5000ULL;     /* adaptive YIN detection cadence */
    uint64_t next_router_us  = now + 10000ULL;    /* 10 ms router tick */
    uint64_t next_monitor_us = now + 50000ULL;    /* 50 ms monitor tick */
    uint64_t next_status_us  = now + 5000000ULL;  /* 5 s status reporter */

    for (;;) {
        if (g_shutting_down) {
            uint64_t st = exs_orch_sup_state(g_sup);
            if ((st == SUP_STATE_STOPPED || st == SUP_STATE_FAILED) &&
                g_pending_pid < 0) {
                break;
            }
        }

        now = clock_now_us();

        /* Compute earliest timer deadline. */
        uint64_t deadline = next_monitor_us;
        if (!g_shutting_down && next_ulation_us < deadline) deadline = next_ulation_us;
        if (!g_shutting_down && exs_orch_ul_hop_ready(g_ul) != 0 && next_yin_us < deadline) {
            deadline = next_yin_us;
        }
        if (!g_shutting_down && next_router_us < deadline) deadline = next_router_us;
        if (!g_shutting_down && next_status_us < deadline) deadline = next_status_us;
        uint64_t sup_wake = exs_orch_sup_next_wakeup_us(g_sup);
        if (sup_wake != 0 && sup_wake < deadline) deadline = sup_wake;
        if (g_mkt_active && !g_shutting_down) {
            uint64_t mphase = exs_orch_mkt_phase(g_mkt);
            uint64_t mwake = (mphase == MKT_PHASE_IDLE)
                ? exs_orch_mkt_next_poll_us(g_mkt)
                : exs_orch_mkt_req_deadline_us(g_mkt);
            if (mwake != 0 && mwake < deadline) deadline = mwake;
        }

        int timeout_ms = 0;
        if (deadline > now) {
            uint64_t diff_ms = (deadline - now + 999ULL) / 1000ULL;
            if (diff_ms > 100ULL) diff_ms = 100ULL;
            timeout_ms = (int)diff_ms;
        }

        /* Build pollfd array: sig_pipe, exec_pipe, listen_fd, mkt_sock, 3 mkt_proc pipes, clients. */
        struct pollfd pfds[7 + MAX_CLIENTS];
        int client_idx[7 + MAX_CLIENTS];
        nfds_t nfds = 0;

        int sig_slot = (int)nfds;
        pfds[nfds].fd = g_sig_pipe[0];
        pfds[nfds].events = POLLIN;
        client_idx[nfds] = -1;
        nfds++;

        int exec_slot = -1;
        if (g_exec_pipe_fd >= 0) {
            exec_slot = (int)nfds;
            pfds[nfds].fd = g_exec_pipe_fd;
            pfds[nfds].events = POLLIN;
            client_idx[nfds] = -1;
            nfds++;
        }

        int listen_slot = -1;
        if (g_listen_fd >= 0 && !g_shutting_down) {
            listen_slot = (int)nfds;
            pfds[nfds].fd = g_listen_fd;
            pfds[nfds].events = POLLIN;
            client_idx[nfds] = -1;
            nfds++;
        }

        int mkt_slot = -1;
        if (g_mkt_sock_fd >= 0 && !g_shutting_down) {
            mkt_slot = (int)nfds;
            pfds[nfds].fd = g_mkt_sock_fd;
            pfds[nfds].events = (g_mkt_sock_state == MKT_SOCK_READING) ? POLLIN : POLLOUT;
            client_idx[nfds] = -1;
            nfds++;
        }

        int mkt_pout_slot = -1, mkt_perr_slot = -1, mkt_pexc_slot = -1;
        if (g_mkt_proc_out_fd >= 0 && !g_shutting_down) {
            mkt_pout_slot = (int)nfds;
            pfds[nfds].fd = g_mkt_proc_out_fd;
            pfds[nfds].events = POLLIN;
            client_idx[nfds] = -1;
            nfds++;
        }
        if (g_mkt_proc_err_fd >= 0 && !g_shutting_down) {
            mkt_perr_slot = (int)nfds;
            pfds[nfds].fd = g_mkt_proc_err_fd;
            pfds[nfds].events = POLLIN;
            client_idx[nfds] = -1;
            nfds++;
        }
        if (g_mkt_proc_exec_fd >= 0 && !g_shutting_down) {
            mkt_pexc_slot = (int)nfds;
            pfds[nfds].fd = g_mkt_proc_exec_fd;
            pfds[nfds].events = POLLIN;
            client_idx[nfds] = -1;
            nfds++;
        }

        for (int i = 0; i < MAX_CLIENTS; i++) {
            if (g_clients[i].fd >= 0) {
                pfds[nfds].fd = g_clients[i].fd;
                pfds[nfds].events = POLLIN;
                if (g_clients[i].out_pos < g_clients[i].out_len) {
                    pfds[nfds].events |= POLLOUT;
                }
                client_idx[nfds] = i;
                nfds++;
            }
        }

        int rc = poll(pfds, nfds, timeout_ms);
        if (rc < 0 && errno != EINTR) {
            fprintf(stderr, "[orchestrator] poll() failed: %s\n", strerror(errno));
            begin_shutdown();
        }

        bool clients_serviced = false;
        if (rc > 0) {
            if (pfds[sig_slot].revents & POLLIN) {
                drain_signals();
            }
            if (exec_slot >= 0 && (pfds[exec_slot].revents & (POLLIN | POLLHUP | POLLERR))) {
                handle_exec_pipe();
            }
            /* Service control socket accepts and ready clients first each iteration. */
            if (listen_slot >= 0 && (pfds[listen_slot].revents & POLLIN)) {
                accept_clients();
                clients_serviced = true;
            }
            for (nfds_t i = 0; i < nfds; i++) {
                int ci = client_idx[i];
                if (ci < 0 || g_clients[ci].fd < 0) continue;
                short rev = pfds[i].revents;
                if (rev & POLLOUT) {
                    client_flush_write(&g_clients[ci]);
                    clients_serviced = true;
                }
                if (g_clients[ci].fd >= 0 && (rev & (POLLIN | POLLHUP | POLLERR))) {
                    client_handle_read(&g_clients[ci]);
                    clients_serviced = true;
                }
            }
            if (mkt_slot >= 0 && pfds[mkt_slot].revents != 0) {
                mkt_poll_events(pfds[mkt_slot].revents, clock_now_us());
            }
            if (mkt_pout_slot >= 0 && (pfds[mkt_pout_slot].revents & (POLLIN | POLLHUP | POLLERR))) {
                mkt_drain_proc_fd(&g_mkt_proc_out_fd, g_mkt_proc_out, &g_mkt_proc_out_len, sizeof(g_mkt_proc_out));
            }
            if (mkt_perr_slot >= 0 && (pfds[mkt_perr_slot].revents & (POLLIN | POLLHUP | POLLERR))) {
                mkt_drain_proc_fd(&g_mkt_proc_err_fd, g_mkt_proc_err, &g_mkt_proc_err_len, sizeof(g_mkt_proc_err));
            }
            if (mkt_pexc_slot >= 0 && (pfds[mkt_pexc_slot].revents & (POLLIN | POLLHUP | POLLERR))) {
                mkt_drain_exec_fd();
            }
            if (g_mkt_proc_kind != 0) {
                mkt_maybe_finish_helper(clock_now_us());
            }
        }

        now = clock_now_us();

        /* Bounded evt_ring drain & at-most-one YIN detection per poll iteration.
         * Defer YIN for one iteration when control clients were just serviced
         * (with an anti-starvation bound) so control bursts never stall on YIN. */
        uint64_t defer_max = exs_orch_ul_yin_defer_max_us();
        bool yin_due = (now >= next_yin_us);
        bool allow_yin = yin_due && (!clients_serviced || (now >= next_yin_us + defer_max));
        bool drained_evt = false;

        if (!g_shutting_down && (now >= next_ulation_us || (allow_yin && exs_orch_ul_hop_ready(g_ul) != 0))) {
            drain_evt_ring(now, allow_yin, &next_yin_us);
            drained_evt = true;
            now = clock_now_us();
            next_ulation_us = now + 5000ULL;
        }

        /* 10 ms router publish tick (also 100 Hz BT-MIDI diff tick) */
        if (!g_shutting_down && now >= next_router_us) {
            if (!drained_evt) {
                drain_evt_ring(now, allow_yin, &next_yin_us);
                now = clock_now_us();
            }
            publish_snapshot_if_dirty(now);
#ifdef DEMOD_BT_MIDI
            bt_midi_tick();
#endif
            next_router_us = now + 10000ULL;
        }

        /* Marketplace poll / HTTP request timeout tick */
        if (g_mkt_active && !g_shutting_down) {
            mkt_tick(now);
        }

        /* 50 ms supervisor monitor tick or explicit supervisor wakeup */
        sup_wake = exs_orch_sup_next_wakeup_us(g_sup);
        if (now >= next_monitor_us || (sup_wake != 0 && now >= sup_wake)) {
            read_heartbeat_into_host(true);
            exs_sup_on_tick(g_sup, g_acts, now);
            execute_sup_actions();
            if (now >= next_monitor_us) {
                next_monitor_us = now + 50000ULL;
            }
        }

        /* 5 s status reporter (matches DeMoD.Orchestrator statusReporter) */
        if (!g_shutting_down && now >= next_status_us) {
            read_heartbeat_into_host(false);
            DemodHeartbeat *hb = g_ipc.heartbeat;
            uint32_t rt_alive = atomic_load_explicit(&hb->rt_alive, memory_order_acquire);
            if (rt_alive == 1u) {
                uint64_t cb = atomic_load_explicit(&hb->rt_callback_count, memory_order_relaxed);
                uint64_t xr = atomic_load_explicit(&hb->rt_xrun_count, memory_order_relaxed);
                double load_pct = (double)hb->rt_cpu_load * 100.0;
                long long load_r = (long long)(load_pct + 0.5);
                printf("[orchestrator] RT status: callbacks=%llu xruns=%llu cpu=%lld%%\n",
                       (unsigned long long)cb, (unsigned long long)xr, load_r);
            }

            uint64_t dets = exs_orch_ul_detections(g_ul);
            if (dets > 0) {
                double freq = exs_orch_ul_last_freq(g_ul);
                if (freq > 0.0) {
                    int64_t freq_r = (int64_t)exs_orch_ul_last_freq_round(g_ul);
                    int64_t conf_r = (int64_t)exs_orch_ul_last_conf_pct_round(g_ul);
                    uint64_t midi_u = exs_orch_ul_last_midi(g_ul);
                    uint64_t nlen = exs_orch_ul_note_name_len(midi_u);
                    char nbuf[9];
                    if (nlen > 8) nlen = 8;
                    for (uint64_t i = 0; i < nlen; i++) {
                        nbuf[i] = (char)exs_orch_ul_note_name_byte(midi_u, i);
                    }
                    nbuf[nlen] = '\0';
                    printf("[orchestrator] pitch: %lldHz %s (conf=%lld%%) detections=%llu\n",
                           (long long)freq_r, nbuf, (long long)conf_r,
                           (unsigned long long)dets);
                } else {
                    printf("[orchestrator] pitch: none (detections=%llu)\n",
                           (unsigned long long)dets);
                }
            }

            uint64_t pongs   = exs_orch_ul_evt_pongs(g_ul);
            uint64_t exruns  = exs_orch_ul_evt_xruns(g_ul);
            uint64_t loaded  = exs_orch_ul_evt_fx_loaded(g_ul);
            uint64_t errors  = exs_orch_ul_evt_fx_errors(g_ul);
            uint64_t unknown = exs_orch_ul_evt_unknown(g_ul);
            if (pongs + exruns + loaded + errors + unknown > 0) {
                printf("[orchestrator] evt ring: pong=%llu xrun=%llu fx_loaded=%llu fx_error=%llu unknown=%llu\n",
                       (unsigned long long)pongs, (unsigned long long)exruns,
                       (unsigned long long)loaded, (unsigned long long)errors,
                       (unsigned long long)unknown);
            }
            next_status_us = now + 5000000ULL;
        }
    }

    close_control_socket();
    mkt_close_sock();
    mkt_abort_proc();
    if (g_mkt_active) {
        mkt_shm_destroy();
        g_mkt_active = false;
    }
#ifdef DEMOD_BT_MIDI
    if (g_bt_midi_active) {
        demod_bt_midi_stop();
        fprintf(stderr, "[bt-bridge] stopped\n");
        g_bt_midi_active = false;
    }
#endif
    if (g_exec_pipe_fd >= 0) close(g_exec_pipe_fd);
    if (g_ipc_created) {
        printf("[orchestrator] destroying IPC regions\n");
        demod_ipc_destroy(&g_ipc);
        g_ipc_created = false;
    }
    if (g_sig_pipe[0] >= 0) close(g_sig_pipe[0]);
    if (g_sig_pipe[1] >= 0) close(g_sig_pipe[1]);

    printf("[orchestrator] shutdown complete\n");
    return 0;
}
