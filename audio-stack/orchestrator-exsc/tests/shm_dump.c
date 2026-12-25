/*
 * shm_dump.c -- read-only observer of the orchestrator's POSIX shared memory,
 * used by the golden capture harness.
 *
 * Copyright (C) 2025-2026 DeMoD LLC
 * SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
 *
 * Usage: shm_dump [--mkt NAME] WHAT...
 *   regions    name, size and mode of each IPC region that exists
 *   cmd        command ring indices and every float between read and write
 *              index, decoded into commands (does not consume)
 *   cmd-raw    the same floats as %.9g values
 *   snapshot   the latest published parameter snapshot (triple buffer),
 *              read WITHOUT consuming it, plus state word and sequence
 *   heartbeat  heartbeat region (rt_timestamp_us printed as <TIME>)
 *   evt        event ring indices and pending floats (does not consume)
 *   mkt        marketplace region header and JSON payload
 */
#include <fcntl.h>
#include <inttypes.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#include "../../orchestrator/cbits/demod_shm.h"
#include "../../orchestrator/cbits/demod_marketplace_shm.h"

static void *map_ro(const char *name, size_t *size_out, struct stat *st_out) {
    int fd = shm_open(name, O_RDONLY, 0);
    if (fd < 0) return NULL;
    struct stat st;
    if (fstat(fd, &st) < 0) { close(fd); return NULL; }
    void *p = mmap(NULL, (size_t)st.st_size, PROT_READ, MAP_SHARED, fd, 0);
    close(fd);
    if (p == MAP_FAILED) return NULL;
    if (size_out) *size_out = (size_t)st.st_size;
    if (st_out) *st_out = st;
    return p;
}

static void f9(float v) {
    /* %.9g round-trips a float; print -0 as 0 and non-finite values by name */
    if (v != v) { printf("nan"); return; }
    if (v == 0.0f) { printf("0"); return; }
    printf("%.9g", (double)v);
}

static void dump_regions(const char *mkt) {
    const char *names[] = { DEMOD_SHM_PARAMS, DEMOD_SHM_AUDIO_CMD, DEMOD_SHM_AUDIO_EVT,
                            DEMOD_SHM_HEARTBEAT, mkt };
    printf("regions:\n");
    for (size_t i = 0; i < 5; i++) {
        int fd = shm_open(names[i], O_RDONLY, 0);
        if (fd < 0) { printf("  %s: absent\n", names[i]); continue; }
        struct stat st;
        fstat(fd, &st);
        close(fd);
        printf("  %s: size=%lld mode=%04o\n", names[i], (long long)st.st_size,
               (unsigned)(st.st_mode & 07777));
    }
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

static const char *cmd_name(float code) {
    switch ((int)code) {
    case 1: return "FX_LOAD";
    case 2: return "FX_UNLOAD";
    case 3: return "FX_BYPASS";
    case 4: return "FX_PARAM";
    case 10: return "SET_BPM";
    case 11: return "SET_GAIN";
    case 12: return "SLOT_GAIN";
    case 13: return "SLOT_PAN";
    case 14: return "SLOT_MUTE";
    case 15: return "SLOT_SOLO";
    case 20: return "NOTE_ON";
    case 21: return "NOTE_OFF";
    case 22: return "ALL_NOTES_OFF";
    case 23: return "SET_MIX_MODE";
    case 90: return "PING";
    case 99: return "SHUTDOWN";
    default: return "UNKNOWN";
    }
}

static void dump_ring(const char *name, const char *label, int decode) {
    size_t size = 0;
    DemodSpsc *rb = map_ro(name, &size, NULL);
    if (!rb) { printf("%s: absent\n", label); return; }
    uint64_t w = atomic_load_explicit(&rb->write_idx, memory_order_acquire);
    uint64_t r = atomic_load_explicit(&rb->read_idx, memory_order_acquire);
    uint64_t n = w - r;
    printf("%s: capacity=%" PRIu64 " write_idx=%" PRIu64 " read_idx=%" PRIu64 " pending=%" PRIu64 "\n",
           label, rb->capacity, w, r, n);
    if (n > rb->capacity) n = rb->capacity;
    float *v = calloc(n ? n : 1, sizeof(float));
    for (uint64_t i = 0; i < n; i++) v[i] = rb->data[(r + i) & rb->mask];
    if (!decode) {
        printf("  floats:");
        for (uint64_t i = 0; i < n; i++) { printf(" "); f9(v[i]); }
        printf("\n");
    } else {
        uint64_t i = 0;
        while (i < n) {
            int sz = cmd_size(v[i]);
            if (sz == 0 || i + (uint64_t)sz > n) {
                printf("  [undecoded");
                for (; i < n; i++) { printf(" "); f9(v[i]); }
                printf("]\n");
                break;
            }
            printf("  %s", cmd_name(v[i]));
            for (int k = 1; k < sz; k++) { printf(" "); f9(v[i + (uint64_t)k]); }
            printf("\n");
            i += (uint64_t)sz;
        }
    }
    free(v);
    munmap(rb, size);
}

static void dump_snapshot(void) {
    size_t size = 0;
    DemodTripleBuf *tb = map_ro(DEMOD_SHM_PARAMS, &size, NULL);
    if (!tb) { printf("snapshot: absent\n"); return; }
    uint32_t s = atomic_load_explicit(&tb->state, memory_order_acquire);
    uint64_t seq = atomic_load_explicit(&tb->sequence, memory_order_acquire);
    /* Latest published buffer: the middle slot if dirty, else the reader's. */
    uint32_t idx = tb_dirty(s) ? tb_m(s) : tb_r(s);
    const DemodParamSnapshot *p = &tb->buffers[idx];
    printf("snapshot: sequence=%" PRIu64 " dirty=%d\n", seq, tb_dirty(s) ? 1 : 0);
    printf("  pitch_hz="); f9(p->detected_pitch_hz);
    printf(" pitch_confidence="); f9(p->pitch_confidence);
    printf(" midi_note=%" PRId32 "\n", p->midi_note);
    printf("  bpm="); f9(p->bpm);
    printf(" beat_count=%" PRIu32 " fx_bypass_mask=0x%08" PRIx32 "\n", p->beat_count, p->fx_bypass_mask);
    printf("  fx_params=");
    for (int i = 0; i < 16; i++) { printf(i ? "," : ""); f9(p->fx_params[i]); }
    printf("\n  synth_mix_mode=%" PRIu32 " synth_gain=", p->synth_mix_mode); f9(p->synth_gain);
    printf(" osc_route_version=%" PRIu32 "\n", p->osc_route_version);
    printf("  bt_codec_id=%u bt_connected=%u sdr_center_freq_mhz=", p->bt_codec_id, p->bt_connected);
    f9(p->sdr_center_freq_mhz);
    printf(" sdr_bandwidth_khz="); f9(p->sdr_bandwidth_khz);
    printf("\n  timestamp_us=%s\n", p->timestamp_us ? "<TIME>" : "0");
    int reserved_zero = 1;
    for (size_t i = 0; i < sizeof p->_reserved; i++) if (p->_reserved[i]) reserved_zero = 0;
    printf("  reserved_zero=%d\n", reserved_zero);
    munmap(tb, size);
}

static void dump_heartbeat(void) {
    size_t size = 0;
    DemodHeartbeat *hb = map_ro(DEMOD_SHM_HEARTBEAT, &size, NULL);
    if (!hb) { printf("heartbeat: absent\n"); return; }
    uint64_t ts = atomic_load(&hb->rt_timestamp_us);
    printf("heartbeat: rt_timestamp_us=%s rt_callback_count=%" PRIu64 " rt_xrun_count=%" PRIu64
           " rt_alive=%" PRIu32 " rt_cpu_load=", ts ? "<TIME>" : "0",
           atomic_load(&hb->rt_callback_count), atomic_load(&hb->rt_xrun_count),
           atomic_load(&hb->rt_alive));
    f9(hb->rt_cpu_load);
    printf("\n");
    munmap(hb, size);
}

static void dump_mkt(const char *name) {
    size_t size = 0;
    struct stat st;
    DemodMktShmHeader *h = map_ro(name, &size, &st);
    if (!h) { printf("marketplace %s: absent\n", name); return; }
    uint32_t g1, g2;
    uint32_t type, len;
    char *payload;
    do {
        g1 = atomic_load_explicit(&h->generation, memory_order_acquire);
        type = h->payload_type;
        len = h->payload_len;
        if (len > DEMOD_MKT_PAYLOAD_MAX) len = DEMOD_MKT_PAYLOAD_MAX;
        payload = malloc(len + 1);
        memcpy(payload, h->payload, len);
        payload[len] = 0;
        g2 = atomic_load_explicit(&h->generation, memory_order_acquire);
    } while (g1 != g2 || (g1 & 1u));
    printf("marketplace %s: size=%zu mode=%04o generation=%s payload_type=%" PRIu32 " payload_len=%" PRIu32 "\n",
           name, size, (unsigned)(st.st_mode & 07777), g1 ? "<GEN>" : "0", type, len);
    printf("  payload=%s\n", len ? payload : "");
    free(payload);
    munmap(h, size);
}

int main(int argc, char **argv) {
    const char *mkt = DEMOD_MKT_SHM_NAME;
    int i = 1;
    if (argc > 2 && !strcmp(argv[1], "--mkt")) { mkt = argv[2]; i = 3; }
    for (; i < argc; i++) {
        if (!strcmp(argv[i], "regions")) dump_regions(mkt);
        else if (!strcmp(argv[i], "cmd")) dump_ring(DEMOD_SHM_AUDIO_CMD, "cmd_ring", 1);
        else if (!strcmp(argv[i], "cmd-raw")) dump_ring(DEMOD_SHM_AUDIO_CMD, "cmd_ring", 0);
        else if (!strcmp(argv[i], "evt")) dump_ring(DEMOD_SHM_AUDIO_EVT, "evt_ring", 0);
        else if (!strcmp(argv[i], "snapshot")) dump_snapshot();
        else if (!strcmp(argv[i], "heartbeat")) dump_heartbeat();
        else if (!strcmp(argv[i], "mkt")) dump_mkt(mkt);
        else { fprintf(stderr, "shm_dump: unknown section %s\n", argv[i]); return 2; }
    }
    return 0;
}
