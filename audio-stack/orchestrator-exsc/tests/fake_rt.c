/*
 * fake_rt.c -- test-only stand-in for demod-rt, used by the golden capture
 * harness of the orchestrator. It is never installed.
 *
 * Copyright (C) 2025-2026 DeMoD LLC
 * SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
 *
 * On every launch it appends one line to $FAKE_RT_LOG:
 *   launch argv=[...] affinity=<cpus> sched=<policy>/<prio> hb=<mode> tone=<hz>
 * then opens the orchestrator's IPC regions and behaves like demod-rt:
 *   - heartbeat: writes rt_timestamp_us every 20 ms, sets rt_alive=1, and
 *     counts callbacks ($FAKE_RT_CALLBACKS=count makes rt_callback_count the
 *     number of heartbeat ticks; default leaves it 0, like an idle engine);
 *   - drains the command ring and appends every command to $FAKE_RT_CMD_LOG
 *     as "cmd <floats...>", answering PING with a PONG event;
 *   - optional tone: $FAKE_RT_TONE_HZ=<hz> pushes a 0.5 amplitude sine at
 *     48 kHz into the event ring in 64-sample blocks every 10 ms, the way
 *     demod-rt pushes its mono tap, so the Ulation pitch engine has input;
 *   - $FAKE_RT_EVENTS pushes one of each event frame shortly after start:
 *     PONG, XRUN(3), FX_LOADED(2), FX_ERROR(5) and an unknown code (77).
 *   - $FAKE_RT_EXIT_AFTER_MS=<ms> exits with $FAKE_RT_EXIT_CODE (default 3);
 *   - $FAKE_RT_HB_STOP_AFTER_MS=<ms> stops updating the heartbeat but keeps
 *     running, to trigger the supervisor's heartbeat timeout;
 *   - $FAKE_RT_IGNORE_SIGTERM=1 ignores SIGTERM, to exercise SIGKILL.
 *   - $FAKE_RT_COUNT_FILE makes the behaviour apply only to the Nth launch.
 * Per-launch overrides: $FAKE_RT_SCRIPT_<n> (n = 1, 2, ...) holds
 * comma-separated key=value pairs for that launch only, e.g.
 * FAKE_RT_SCRIPT_2=exit_after_ms=300,exit_code=3.
 */
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <sched.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

#include "../../orchestrator/cbits/demod_shm.h"
#include "../../ipc/include/demod_commands.h"

static volatile sig_atomic_t g_run = 1;
static volatile sig_atomic_t g_ignore_term = 0;

static void on_term(int sig) {
    (void)sig;
    if (!g_ignore_term) g_run = 0;
}

static uint64_t now_us(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC_RAW, &ts);
    return (uint64_t)ts.tv_sec * 1000000ULL + (uint64_t)ts.tv_nsec / 1000ULL;
}

static uint64_t now_ms(void) { return now_us() / 1000ULL; }

struct cfg {
    long exit_after_ms;   /* 0 = never */
    int exit_code;
    long hb_stop_after_ms; /* 0 = never */
    int ignore_sigterm;
    int no_heartbeat;
    int count_callbacks;
    double tone_hz;       /* 0 = none */
    long tone_rate;       /* samples/sec; 0 = legacy 64 samples / 10 ms */
    int events;
};

static void apply_kv(struct cfg *c, const char *k, const char *v) {
    if (!strcmp(k, "exit_after_ms")) c->exit_after_ms = atol(v);
    else if (!strcmp(k, "exit_code")) c->exit_code = atoi(v);
    else if (!strcmp(k, "hb_stop_after_ms")) c->hb_stop_after_ms = atol(v);
    else if (!strcmp(k, "ignore_sigterm")) c->ignore_sigterm = atoi(v);
    else if (!strcmp(k, "no_heartbeat")) c->no_heartbeat = atoi(v);
    else if (!strcmp(k, "callbacks")) c->count_callbacks = !strcmp(v, "count");
    else if (!strcmp(k, "tone_hz")) c->tone_hz = atof(v);
    else if (!strcmp(k, "tone_rate")) c->tone_rate = atol(v);
    else if (!strcmp(k, "events")) c->events = atoi(v);
}

static const char *env(const char *k) {
    const char *v = getenv(k);
    return (v && *v) ? v : NULL;
}

static int launch_index(void) {
    const char *path = env("FAKE_RT_COUNT_FILE");
    if (!path) return 1;
    int n = 0;
    FILE *f = fopen(path, "r");
    if (f) { if (fscanf(f, "%d", &n) != 1) n = 0; fclose(f); }
    n++;
    f = fopen(path, "w");
    if (f) { fprintf(f, "%d\n", n); fclose(f); }
    return n;
}

static void *open_region(const char *name, size_t size) {
    int fd = shm_open(name, O_RDWR, 0600);
    if (fd < 0) return NULL;
    void *p = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    return p == MAP_FAILED ? NULL : p;
}

static void log_launch(int argc, char **argv, int idx, const struct cfg *c) {
    const char *path = env("FAKE_RT_LOG");
    if (!path) return;
    FILE *f = fopen(path, "a");
    if (!f) return;
    fprintf(f, "launch #%d argv=[", idx);
    for (int i = 0; i < argc; i++) fprintf(f, "%s%s", i ? ", " : "", argv[i]);
    cpu_set_t set;
    CPU_ZERO(&set);
    fprintf(f, "] affinity=");
    if (sched_getaffinity(0, sizeof set, &set) == 0) {
        int first = 1;
        for (int i = 0; i < CPU_SETSIZE; i++) {
            if (CPU_ISSET(i, &set)) { fprintf(f, "%s%d", first ? "" : ",", i); first = 0; }
        }
    } else {
        fprintf(f, "?");
    }
    int pol = sched_getscheduler(0);
    struct sched_param sp;
    memset(&sp, 0, sizeof sp);
    sched_getparam(0, &sp);
    const char *pn = pol == SCHED_OTHER ? "other" : pol == SCHED_FIFO ? "fifo"
                   : pol == SCHED_RR ? "rr" : "?";
    fprintf(f, " sched=%s/%d heartbeat=%s", pn, sp.sched_priority,
            c->no_heartbeat ? "off" : "on");
    if (c->tone_hz > 0) fprintf(f, " tone_hz=%g", c->tone_hz);
    if (env("DEMOD_GOLDEN_MARK")) fprintf(f, " mark=%s", env("DEMOD_GOLDEN_MARK"));
    fprintf(f, "\n");
    fclose(f);
}

static void log_cmd(const char *s) {
    const char *path = env("FAKE_RT_CMD_LOG");
    if (!path) return;
    FILE *f = fopen(path, "a");
    if (!f) return;
    fprintf(f, "%s\n", s);
    fclose(f);
}

static int cmd_size(float code) {
    switch ((int)code) {
    case 1: return 3;
    case 2: return 2;
    case 3: return 3;
    case 4: return 4;
    case 10: case 11: return 2;
    case 12: case 13: case 14: case 15: return 3;
    case 20: return 4;
    case 21: return 3;
    case 22: case 23: return 2;
    case 90: case 99: return 1;
    default: return 0;
    }
}

static float sentinel(void) {
    union { uint32_t u; float f; } b = { .u = DEMOD_EVT_SENTINEL };
    return b.f;
}

static void push_event(DemodSpsc *evt, const float *fr, uint64_t n) {
    if (evt) demod_spsc_push(evt, fr, n);
}

static void drain_cmds(DemodSpsc *cmd, DemodSpsc *evt) {
    float frame[8];
    while (cmd && demod_spsc_available_read(cmd) > 0) {
        float code;
        uint64_t r = atomic_load_explicit(&cmd->read_idx, memory_order_relaxed);
        code = cmd->data[r & cmd->mask];
        int n = cmd_size(code);
        if (n == 0) {
            char buf[64];
            snprintf(buf, sizeof buf, "cmd unknown %.9g", (double)code);
            log_cmd(buf);
            demod_spsc_pop(cmd, frame, 1);
            continue;
        }
        if (demod_spsc_available_read(cmd) < (uint64_t)n) break;
        demod_spsc_pop(cmd, frame, (uint64_t)n);
        char buf[256];
        int off = snprintf(buf, sizeof buf, "cmd");
        for (int i = 0; i < n; i++)
            off += snprintf(buf + off, sizeof buf - (size_t)off, " %.9g", (double)frame[i]);
        log_cmd(buf);
        if ((int)code == 90) {
            float ev[2] = { sentinel(), DEMOD_EVT_PONG };
            push_event(evt, ev, 2);
        }
    }
}

int main(int argc, char **argv) {
    struct cfg c = { .exit_code = 3 };
    const char *v;
    if ((v = env("FAKE_RT_EXIT_AFTER_MS"))) c.exit_after_ms = atol(v);
    if ((v = env("FAKE_RT_EXIT_CODE"))) c.exit_code = atoi(v);
    if ((v = env("FAKE_RT_HB_STOP_AFTER_MS"))) c.hb_stop_after_ms = atol(v);
    if ((v = env("FAKE_RT_IGNORE_SIGTERM"))) c.ignore_sigterm = atoi(v);
    if ((v = env("FAKE_RT_NO_HEARTBEAT"))) c.no_heartbeat = atoi(v);
    if ((v = env("FAKE_RT_CALLBACKS"))) c.count_callbacks = !strcmp(v, "count");
    if ((v = env("FAKE_RT_TONE_HZ"))) c.tone_hz = atof(v);
    if ((v = env("FAKE_RT_TONE_RATE"))) c.tone_rate = atol(v);
    if ((v = env("FAKE_RT_EVENTS"))) c.events = atoi(v);
    int idx = launch_index();
    char key[32];
    snprintf(key, sizeof key, "FAKE_RT_SCRIPT_%d", idx);
    if ((v = env(key))) {
        char *dup = strdup(v);
        for (char *tok = strtok(dup, ","); tok; tok = strtok(NULL, ",")) {
            char *eq = strchr(tok, '=');
            if (eq) { *eq = 0; apply_kv(&c, tok, eq + 1); }
        }
        free(dup);
    }
    log_launch(argc, argv, idx, &c);

    g_ignore_term = c.ignore_sigterm;
    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_handler = on_term;
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);
    signal(SIGPIPE, SIG_IGN);

    DemodHeartbeat *hb = open_region(DEMOD_SHM_HEARTBEAT, sizeof(DemodHeartbeat));
    DemodSpsc *cmd = open_region(DEMOD_SHM_AUDIO_CMD, demod_spsc_alloc_size(4096));
    DemodSpsc *evt = open_region(DEMOD_SHM_AUDIO_EVT, demod_spsc_alloc_size(4096));

    uint64_t start = now_ms();
    uint64_t start_us = now_us();
    uint64_t ticks = 0, last_hb = 0, last_tone = 0, tone_n = 0, tone_pushed = 0;
    int events_done = 0;
    if (hb && !c.no_heartbeat) {
        atomic_store(&hb->rt_timestamp_us, now_us());
        atomic_store(&hb->rt_alive, 1u);
    }
    while (g_run) {
        uint64_t t = now_ms();
        if (c.exit_after_ms > 0 && t - start >= (uint64_t)c.exit_after_ms) {
            if (hb) atomic_store(&hb->rt_alive, 0u);
            return c.exit_code;
        }
        drain_cmds(cmd, evt);
        if (hb && !c.no_heartbeat && t - last_hb >= 20) {
            int stopped = c.hb_stop_after_ms > 0 && t - start >= (uint64_t)c.hb_stop_after_ms;
            if (!stopped) {
                atomic_store(&hb->rt_timestamp_us, now_us());
                if (c.count_callbacks) atomic_store(&hb->rt_callback_count, ++ticks);
            }
            last_hb = t;
        }
        if (evt && c.events && !events_done && t - start >= 200) {
            float s = sentinel();
            float pong[2] = { s, 90.0f }, xrun[3] = { s, 1.0f, 3.0f };
            float loaded[3] = { s, 101.0f, 2.0f }, error[3] = { s, 102.0f, 5.0f };
            float unk[2] = { s, 77.0f };
            push_event(evt, pong, 2);
            push_event(evt, xrun, 3);
            push_event(evt, loaded, 3);
            push_event(evt, error, 3);
            push_event(evt, unk, 2);
            events_done = 1;
        }
        if (evt && c.tone_hz > 0) {
            if (c.tone_rate > 0) {
                uint64_t elapsed_us = now_us() - start_us;
                uint64_t target = (elapsed_us * (uint64_t)c.tone_rate) / 1000000ULL;
                if (target > tone_pushed + 4096ULL) {
                    tone_pushed = target - 4096ULL;
                }
                while (tone_pushed + 64ULL <= target && demod_spsc_available_write(evt) >= 64ULL) {
                    float block[64];
                    for (int i = 0; i < 64; i++, tone_n++)
                        block[i] = 0.5f * sinf(2.0f * (float)M_PI * (float)c.tone_hz * (float)tone_n / 48000.0f);
                    demod_spsc_push(evt, block, 64);
                    tone_pushed += 64ULL;
                }
            } else if (t - last_tone >= 10) {
                float block[64];
                for (int i = 0; i < 64; i++, tone_n++)
                    block[i] = 0.5f * sinf(2.0f * (float)M_PI * (float)c.tone_hz * (float)tone_n / 48000.0f);
                demod_spsc_push(evt, block, 64);
                last_tone = t;
            }
        }
        usleep(2000);
    }
    if (hb) atomic_store(&hb->rt_alive, 0u);
    return 0;
}
