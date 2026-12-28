/*
 * hospes_json_test.c -- minimal portable C11 host for the Exsecutor JSON codec
 * test binary (stdin/stdout only).
 *
 * Copyright (C) 2025-2026 DeMoD LLC
 * SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
 */

#define _POSIX_C_SOURCE 200809L

#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

typedef struct {
    int64_t in;
    int64_t out;
    int64_t err;
    uint64_t argc;
    char **argv;
    char **envp;
} ExsAmbitus;

typedef struct {
    unsigned char *a;
    int64_t descriptor;
    int64_t pad;
} ExsStream;

typedef struct {
    const unsigned char *ptr;
    uint64_t len;
} ExsTextus;

extern uint64_t exs_initium(unsigned char *m);

static unsigned char g_in_buf[4096];
static size_t g_in_pos = 0;
static size_t g_in_n = 0;

static unsigned char g_out_buf[8192];
static size_t g_out_n = 0;
static int g_out_fd = STDOUT_FILENO;

static int jt_write_all(int fd, const unsigned char *p, size_t n)
{
    while (n > 0) {
        ssize_t w = write(fd, p, n);
        if (w < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        p += (size_t)w;
        n -= (size_t)w;
    }
    return 0;
}

static int jt_flush(void)
{
    if (g_out_n == 0) return 0;
    int rc = jt_write_all(g_out_fd, g_out_buf, g_out_n);
    g_out_n = 0;
    return rc;
}

_Noreturn void exsrt_abortus(unsigned kind);
_Noreturn void exsrt_abortus(unsigned kind)
{
    (void)jt_flush();
    char buf[64];
    int n = snprintf(buf, sizeof buf, "exsecutor: abortus %u\n", kind);
    if (n > 0) (void)jt_write_all(STDERR_FILENO, (const unsigned char *)buf, (size_t)n);
    __builtin_trap();
}

static ExsAmbitus g_ambitus;
static char *g_argv[1] = { NULL };
static char *g_envp[1] = { NULL };

unsigned char *exsrt_christus_ambitus(unsigned char *m);
unsigned char *exsrt_christus_ambitus(unsigned char *m)
{
    (void)m;
    g_ambitus.in = STDIN_FILENO;
    g_ambitus.out = STDOUT_FILENO;
    g_ambitus.err = STDERR_FILENO;
    g_ambitus.argc = 0;
    g_ambitus.argv = g_argv;
    g_ambitus.envp = g_envp;
    return (unsigned char *)&g_ambitus;
}

void exsrt_scriptor_ad_exitum(unsigned char *ret, unsigned char *a);
void exsrt_scriptor_ad_exitum(unsigned char *ret, unsigned char *a)
{
    ExsStream s;
    s.a = a;
    s.descriptor = ((ExsAmbitus *)a)->out;
    s.pad = 0;
    g_out_fd = (int)s.descriptor;
    memcpy(ret, &s, sizeof s);
}

void exsrt_lector_ab_introitu(unsigned char *ret, unsigned char *a);
void exsrt_lector_ab_introitu(unsigned char *ret, unsigned char *a)
{
    ExsStream l;
    l.a = a;
    l.descriptor = ((ExsAmbitus *)a)->in;
    l.pad = 0;
    memcpy(ret, &l, sizeof l);
}

uint64_t exsrt_scriptor_scribe_octetos(unsigned char *sp, const unsigned char *b, uint64_t n);
uint64_t exsrt_scriptor_scribe_octetos(unsigned char *sp, const unsigned char *b, uint64_t n)
{
    (void)sp;
    uint64_t done = 0;
    while (done < n) {
        size_t room = sizeof g_out_buf - g_out_n;
        size_t take = (n - done) < room ? (size_t)(n - done) : room;
        memcpy(g_out_buf + g_out_n, b + done, take);
        g_out_n += take;
        done += take;
        if (g_out_n == sizeof g_out_buf) {
            if (jt_flush() != 0) return done;
        }
    }
    return done;
}

uint64_t exsrt_scriptor_scribe(unsigned char *sp, unsigned char *tp);
uint64_t exsrt_scriptor_scribe(unsigned char *sp, unsigned char *tp)
{
    ExsTextus t;
    memcpy(&t, tp, sizeof t);
    return exsrt_scriptor_scribe_octetos(sp, t.ptr, t.len);
}

uint64_t exsrt_scriptor_scribe_octeto(unsigned char *sp, uint64_t b);
uint64_t exsrt_scriptor_scribe_octeto(unsigned char *sp, uint64_t b)
{
    (void)sp;
    g_out_buf[g_out_n++] = (unsigned char)(b & 0xFFu);
    if (g_out_n == sizeof g_out_buf) {
        if (jt_flush() != 0) return 0;
    }
    return 1;
}

uint64_t exsrt_lector_lege_octeto(unsigned char *lp);
uint64_t exsrt_lector_lege_octeto(unsigned char *lp)
{
    ExsStream l;
    memcpy(&l, lp, sizeof l);
    if (g_in_pos == g_in_n) {
        (void)jt_flush();
        for (;;) {
            ssize_t r = read((int)l.descriptor, g_in_buf, sizeof g_in_buf);
            if (r > 0) {
                g_in_pos = 0;
                g_in_n = (size_t)r;
                break;
            }
            if (r < 0 && errno == EINTR) continue;
            return 256;
        }
    }
    return g_in_buf[g_in_pos++];
}

uint64_t exsrt_lector_lege_octetos(unsigned char *lp, unsigned char *b, uint64_t n);
uint64_t exsrt_lector_lege_octetos(unsigned char *lp, unsigned char *b, uint64_t n)
{
    uint64_t done = 0;
    while (done < n) {
        uint64_t ch = exsrt_lector_lege_octeto(lp);
        if (ch >= 256) break;
        b[done++] = (unsigned char)ch;
    }
    return done;
}

int main(void)
{
    unsigned char mundus[16];
    memset(mundus, 0, sizeof mundus);
    uint64_t rc = exs_initium(mundus);
    if (jt_flush() != 0) return 1;
    return (int)rc;
}
