/*
 * SPDX-FileCopyrightText: 2025-2026 DeMoD LLC
 * SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
 *
 * Phase 1 CPU reference renderer for DeMoD FPGA Spike Plain Gain.
 * Invokes Faust-generated C (double precision) on Q1.23 test inputs and writes
 * both 24-bit PCM WAVs and raw float64 reference arrays.
 */

#include <errno.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

#define FAUSTFLOAT double

typedef struct {
    void *metaInterface;
    void (*declare)(void *metaInterface, const char *key, const char *value);
} MetaGlue;

typedef struct {
    void *uiInterface;
    void (*openTabBox)(void *, const char *);
    void (*openHorizontalBox)(void *, const char *);
    void (*openVerticalBox)(void *, const char *);
    void (*closeBox)(void *);
    void (*addButton)(void *, const char *, FAUSTFLOAT *);
    void (*addCheckButton)(void *, const char *, FAUSTFLOAT *);
    void (*addVerticalSlider)(void *, const char *, FAUSTFLOAT *, FAUSTFLOAT, FAUSTFLOAT, FAUSTFLOAT, FAUSTFLOAT);
    void (*addHorizontalSlider)(void *, const char *, FAUSTFLOAT *, FAUSTFLOAT, FAUSTFLOAT, FAUSTFLOAT, FAUSTFLOAT);
    void (*addNumEntry)(void *, const char *, FAUSTFLOAT *, FAUSTFLOAT, FAUSTFLOAT, FAUSTFLOAT, FAUSTFLOAT);
    void (*addHorizontalBargraph)(void *, const char *, FAUSTFLOAT *, FAUSTFLOAT, FAUSTFLOAT);
    void (*addVerticalBargraph)(void *, const char *, FAUSTFLOAT *, FAUSTFLOAT, FAUSTFLOAT);
    void (*addSoundfile)(void *, const char *, const char *, void **);
    void (*declare)(void *, FAUSTFLOAT *, const char *, const char *);
} UIGlue;

#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wunused-parameter"
#include "demod_gain_faust.h"
#pragma GCC diagnostic pop

#define SAMPLE_RATE 48000
#define MAX_SAMPLES 65536
#define Q23_SCALE   8388608.0
#define Q23_MIN     (-8388608)
#define Q23_MAX     8388607

static size_t read_hex_q23(const char *path, double *out, size_t max_n) {
    FILE *f = fopen(path, "r");
    if (!f) {
        fprintf(stderr, "error: cannot open %s: %s\n", path, strerror(errno));
        exit(1);
    }
    size_t n = 0;
    unsigned int val = 0;
    while (n < max_n && fscanf(f, "%x", &val) == 1) {
        int32_t s = (val & 0x800000u) ? (int32_t)(val | 0xFF000000u) : (int32_t)(val & 0x7FFFFFu);
        out[n++] = (double)s / Q23_SCALE;
    }
    fclose(f);
    return n;
}

static void write_u16_le(FILE *f, uint16_t v) {
    uint8_t b[2] = { (uint8_t)(v & 0xFFu), (uint8_t)((v >> 8) & 0xFFu) };
    fwrite(b, 1, 2, f);
}

static void write_u32_le(FILE *f, uint32_t v) {
    uint8_t b[4] = {
        (uint8_t)(v & 0xFFu),
        (uint8_t)((v >> 8) & 0xFFu),
        (uint8_t)((v >> 16) & 0xFFu),
        (uint8_t)((v >> 24) & 0xFFu)
    };
    fwrite(b, 1, 4, f);
}

static void write_wav_24bit(const char *path, const double *samples, size_t n) {
    FILE *f = fopen(path, "wb");
    if (!f) {
        fprintf(stderr, "error: cannot create %s: %s\n", path, strerror(errno));
        exit(1);
    }
    uint32_t data_size = (uint32_t)(n * 3u);
    fwrite("RIFF", 1, 4, f);
    write_u32_le(f, 36u + data_size);
    fwrite("WAVE", 1, 4, f);
    fwrite("fmt ", 1, 4, f);
    write_u32_le(f, 16u);
    write_u16_le(f, 1u);               /* PCM */
    write_u16_le(f, 1u);               /* mono */
    write_u32_le(f, SAMPLE_RATE);
    write_u32_le(f, SAMPLE_RATE * 3u); /* byte rate */
    write_u16_le(f, 3u);               /* block align */
    write_u16_le(f, 24u);              /* bits per sample */
    fwrite("data", 1, 4, f);
    write_u32_le(f, data_size);

    for (size_t i = 0; i < n; i++) {
        long long q = llround(samples[i] * Q23_SCALE);
        if (q > Q23_MAX) q = Q23_MAX;
        if (q < Q23_MIN) q = Q23_MIN;
        uint32_t u = (uint32_t)(int32_t)q;
        uint8_t b[3] = {
            (uint8_t)(u & 0xFFu),
            (uint8_t)((u >> 8) & 0xFFu),
            (uint8_t)((u >> 16) & 0xFFu)
        };
        fwrite(b, 1, 3, f);
    }
    fclose(f);
}

static void write_f64(const char *path, const double *samples, size_t n) {
    FILE *f = fopen(path, "wb");
    if (!f) {
        fprintf(stderr, "error: cannot create %s: %s\n", path, strerror(errno));
        exit(1);
    }
    if (fwrite(samples, sizeof(double), n, f) != n) {
        fprintf(stderr, "error: short write to %s\n", path);
        exit(1);
    }
    fclose(f);
}

typedef enum {
    MODE_CONST = 0,
    MODE_KNOB_RAMP = 1,
    MODE_KNOB_STEP = 2
} GainMode;

typedef struct {
    const char *out_name;
    const char *in_name;
    GainMode mode;
    double gain_init;
    double gain_target;
    size_t change_sample;
    size_t ramp_samples;
} TestCase;

static const TestCase CASES[] = {
    { "impulse",            "impulse",            MODE_CONST,     0.75, 0.75, 0,    0   },
    { "sine_1khz",          "sine_1khz",          MODE_CONST,     0.75, 0.75, 0,    0   },
    { "log_sweep",          "log_sweep",          MODE_CONST,     0.75, 0.75, 0,    0   },
    { "fullscale_nearclip", "fullscale_nearclip", MODE_CONST,     1.00, 1.00, 0,    0   },
    { "fullscale_sat",      "fullscale_sat",      MODE_CONST,     2.00, 2.00, 0,    0   },
    { "knob_change_ramp",   "knob_change_ramp",   MODE_KNOB_RAMP, 0.25, 1.00, 2400, 256 },
    { "knob_change_step",   "knob_change_ramp",   MODE_KNOB_STEP, 0.25, 1.00, 2400, 0   },
};

int main(int argc, char **argv) {
    if (argc != 3) {
        fprintf(stderr, "usage: %s <inputs_dir> <out_dir>\n", argv[0]);
        return 2;
    }
    const char *in_dir = argv[1];
    const char *out_dir = argv[2];
    mkdir(out_dir, 0755);

    double *in_buf = (double *)calloc(MAX_SAMPLES, sizeof(double));
    double *out_buf = (double *)calloc(MAX_SAMPLES, sizeof(double));
    if (!in_buf || !out_buf) {
        fprintf(stderr, "error: out of memory\n");
        return 1;
    }

    DemodGain *dsp = newDemodGain();
    size_t n_cases = sizeof(CASES) / sizeof(CASES[0]);

    for (size_t c = 0; c < n_cases; c++) {
        const TestCase *tc = &CASES[c];
        char in_path[512], wav_path[512], f64_path[512];
        snprintf(in_path, sizeof(in_path), "%s/%s.hex", in_dir, tc->in_name);
        snprintf(wav_path, sizeof(wav_path), "%s/%s.wav", out_dir, tc->out_name);
        snprintf(f64_path, sizeof(f64_path), "%s/%s.f64", out_dir, tc->out_name);

        size_t n = read_hex_q23(in_path, in_buf, MAX_SAMPLES);
        initDemodGain(dsp, SAMPLE_RATE);

        if (tc->mode == MODE_CONST) {
            dsp->fHslider0 = tc->gain_init;
            FAUSTFLOAT *ins[1] = { in_buf };
            FAUSTFLOAT *outs[1] = { out_buf };
            computeDemodGain(dsp, (int)n, ins, outs);
        } else {
            for (size_t i = 0; i < n; i++) {
                double g = tc->gain_init;
                if (i >= tc->change_sample) {
                    if (tc->mode == MODE_KNOB_STEP || tc->ramp_samples == 0) {
                        g = tc->gain_target;
                    } else {
                        size_t step = (i - tc->change_sample) + 1;
                        if (step >= tc->ramp_samples) {
                            g = tc->gain_target;
                        } else {
                            g = tc->gain_init + (tc->gain_target - tc->gain_init) * ((double)step / (double)tc->ramp_samples);
                        }
                    }
                }
                dsp->fHslider0 = g;
                FAUSTFLOAT x = in_buf[i];
                FAUSTFLOAT y = 0.0;
                FAUSTFLOAT *ins[1] = { &x };
                FAUSTFLOAT *outs[1] = { &y };
                computeDemodGain(dsp, 1, ins, outs);
                out_buf[i] = y;
            }
        }

        write_wav_24bit(wav_path, out_buf, n);
        write_f64(f64_path, out_buf, n);
        printf("Rendered %-20s (%zu samples) -> %s\n", tc->out_name, n, wav_path);
    }

    deleteDemodGain(dsp);
    free(in_buf);
    free(out_buf);
    return 0;
}
