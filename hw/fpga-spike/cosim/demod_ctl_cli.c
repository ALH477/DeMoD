/* SPDX-FileCopyrightText: 2025-2026 DeMoD LLC */
/* SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial */
/*
 * Minimal CLI exercising the repo's unmodified src/ipc/demod_control.c
 * client against $DEMOD_CONTROL_SOCK.
 */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "demod/ipc.h"

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: %s set_param <slot> <idx> <val> | bypass <slot> <0|1> | raw <json>\n", argv[0]);
        return 2;
    }
    if (strcmp(argv[1], "set_param") == 0 && argc == 5) {
        int slot = atoi(argv[2]);
        int idx  = atoi(argv[3]);
        float val = (float)atof(argv[4]);
        int rc = demod_control_set_param(slot, idx, val);
        printf("rc=%d\n", rc);
        return rc == 0 ? 0 : 1;
    }
    if (strcmp(argv[1], "bypass") == 0 && argc == 4) {
        int slot = atoi(argv[2]);
        int on   = atoi(argv[3]);
        int rc = demod_control_bypass(slot, on);
        printf("rc=%d\n", rc);
        return rc == 0 ? 0 : 1;
    }
    if (strcmp(argv[1], "raw") == 0 && argc == 3) {
        char reply[4096];
        int rc = demod_control_request(argv[2], reply, sizeof(reply));
        printf("%s\n", reply);
        return rc == 0 ? 0 : 1;
    }
    fprintf(stderr, "invalid arguments\n");
    return 2;
}
