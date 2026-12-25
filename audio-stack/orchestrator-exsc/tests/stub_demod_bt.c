/*
 * stub_demod_bt.c -- test-only stub for libdemod_bt BLE-MIDI FFI.
 *
 * Copyright (C) 2025-2026 DeMoD LLC
 * SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
 */

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

static FILE *g_bt_log = NULL;

static void open_log_if_needed(void)
{
    if (g_bt_log) return;
    const char *path = getenv("DEMOD_BT_STUB_LOG");
    if (path && path[0]) {
        g_bt_log = fopen(path, "a");
    }
}

int demod_bt_midi_start(const char *device_name)
{
    open_log_if_needed();
    if (g_bt_log) {
        fprintf(g_bt_log, "start %s\n", device_name ? device_name : "");
        fflush(g_bt_log);
    }
    return 0;
}

int demod_bt_midi_send(const uint8_t *bytes, unsigned len)
{
    open_log_if_needed();
    if (g_bt_log) {
        fprintf(g_bt_log, "send %u", len);
        for (unsigned i = 0; i < len; i++) {
            fprintf(g_bt_log, " %02x", bytes[i]);
        }
        fprintf(g_bt_log, "\n");
        fflush(g_bt_log);
    }
    return 0;
}

void demod_bt_midi_stop(void)
{
    if (g_bt_log) {
        fprintf(g_bt_log, "stop\n");
        fflush(g_bt_log);
        fclose(g_bt_log);
        g_bt_log = NULL;
    }
}
