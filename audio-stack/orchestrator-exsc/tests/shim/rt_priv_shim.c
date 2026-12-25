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
 * On small CI runners (< 5 vCPUs), the default --rt-core 4 also fails
 * sched_setaffinity with EINVAL. We forward sched_setaffinity to the real
 * syscall first; only if it returns EINVAL do we emulate the requested mask
 * across exec via DEMOD_SHIM_AFFINITY_CORE so 05-defaults-and-slots can run.
 *
 * Never install or preload this outside tests: it silently disables real-time
 * scheduling and memory locking for every process that loads it.
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif

#include <dlfcn.h>
#include <errno.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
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

int sched_setaffinity(pid_t pid, size_t cpusetsize, const cpu_set_t *mask) {
    typedef int (*fn_t)(pid_t, size_t, const cpu_set_t *);
    fn_t real_fn = (fn_t)dlsym(RTLD_NEXT, "sched_setaffinity");
    if (real_fn) {
        int rc = real_fn(pid, cpusetsize, mask);
        if (rc == 0) {
            unsetenv("DEMOD_SHIM_AFFINITY_CORE");
            return 0;
        }
        if (errno != EINVAL) return rc;
    }
    if (mask) {
        for (int c = 0; c < CPU_SETSIZE && (size_t)(c / 8) < cpusetsize; c++) {
            if (CPU_ISSET(c, mask)) {
                char buf[32];
                snprintf(buf, sizeof(buf), "%d", c);
                setenv("DEMOD_SHIM_AFFINITY_CORE", buf, 1);
                return 0;
            }
        }
    }
    return 0;
}

int sched_getaffinity(pid_t pid, size_t cpusetsize, cpu_set_t *mask) {
    const char *env = getenv("DEMOD_SHIM_AFFINITY_CORE");
    if (env && mask) {
        int c = atoi(env);
        if (c >= 0 && c < CPU_SETSIZE && (size_t)(c / 8) < cpusetsize) {
            CPU_ZERO_S(cpusetsize, mask);
            CPU_SET_S((size_t)c, cpusetsize, mask);
            return 0;
        }
    }
    typedef int (*fn_t)(pid_t, size_t, cpu_set_t *);
    fn_t real_fn = (fn_t)dlsym(RTLD_NEXT, "sched_getaffinity");
    if (real_fn) return real_fn(pid, cpusetsize, mask);
    errno = ENOSYS;
    return -1;
}
