/*
 * rt_priv_shim.c -- TEST ONLY LD_PRELOAD shim for the golden capture harness.
 *
 * Copyright (C) 2025-2026 DeMoD LLC
 * SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
 *
 * The supervisor's pre-exec setup for demod-rt requires SCHED_FIFO, raising
 * RLIMIT_MEMLOCK to unlimited and mlockall. Unprivileged containers and CI
 * runners usually deny all three, and the child then exits 201/202/203 and is
 * marked Failed without a restart. Preloading this library into the
 * orchestrator (it is inherited by the forked child) makes those three calls
 * succeed without doing anything, so the child reaches exec.
 *
 * Never install or preload this outside tests: it silently disables real-time
 * scheduling and memory locking for every process that loads it.
 */
#include <sched.h>
#include <sys/mman.h>
#include <sys/resource.h>

int sched_setscheduler(pid_t pid, int policy, const struct sched_param *param) {
    (void)pid; (void)policy; (void)param;
    return 0;
}

int setrlimit(__rlimit_resource_t resource, const struct rlimit *rl) {
    (void)resource; (void)rl;
    return 0;
}

int mlockall(int flags) {
    (void)flags;
    return 0;
}
