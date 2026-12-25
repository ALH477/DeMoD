/* SPDX-FileCopyrightText: 2025-2026 DeMoD LLC */
/* SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial */
/*
 * Bare-metal PolarFire SoC (e51) control firmware for the DeMoD FPGA spike.
 *
 * Soft real-time role:
 *   - Logs human-readable diagnostics on MMUART0 (0x2000_0000).
 *   - Receives compact ASCII parameter commands from the x86 host bridge
 *     over MMUART1 (0x2010_0000).
 *   - Writes APB3 shadow registers + COMMIT on demod_gain_apb mapped at
 *     0x4000_0000 (PolarFire SoC MSS FIC3 APB3 fabric window; exact board
 *     gateware offset assumed until verified on BeagleV-Fire hardware).
 *   - Never touches audio samples: the FPGA fabric clocks and processes
 *     audio autonomously even if this RISC-V hart stalls.
 */

#include <stdint.h>

#define MMUART0_BASE 0x20000000UL
#define MMUART1_BASE 0x20100000UL
/* PolarFire SoC MSS FIC3 APB3 window (0x4000_0000..0x4FFF_FFFF) */
#define FPGA_BASE    0x40000000UL

#define UART_RBR_THR 0
#define UART_LSR     5
#define LSR_DR       0x01u
#define LSR_THRE     0x20u

/* demod_gain_apb register word offsets (see REGMAP.md) */
#define REG_ID               (0x00u / 4u)
#define REG_CONTROL          (0x04u / 4u)
#define REG_GAIN_SHADOW      (0x08u / 4u)
#define REG_RAMP_STEP_SHADOW (0x0Cu / 4u)
#define REG_COMMIT           (0x10u / 4u)
#define REG_STATUS           (0x14u / 4u)
#define REG_SAMPLE_COUNT     (0x18u / 4u)
#define REG_ACTIVE_GAIN      (0x1Cu / 4u)
#define REG_TARGET_GAIN      (0x20u / 4u)
#define REG_SAT_COUNT        (0x24u / 4u)

static volatile uint32_t *const UART0 = (volatile uint32_t *)MMUART0_BASE;
static volatile uint32_t *const UART1 = (volatile uint32_t *)MMUART1_BASE;
static volatile uint32_t *const FPGA  = (volatile uint32_t *)FPGA_BASE;

static void uart_putc(volatile uint32_t *u, char c) {
    while ((u[UART_LSR] & LSR_THRE) == 0u) {
    }
    u[UART_RBR_THR] = (uint32_t)(uint8_t)c;
}

static void uart_puts(volatile uint32_t *u, const char *s) {
    while (*s) {
        uart_putc(u, *s++);
    }
}

static void uart_puthex32(volatile uint32_t *u, uint32_t v) {
    static const char hex[] = "0123456789abcdef";
    for (int shift = 28; shift >= 0; shift -= 4) {
        uart_putc(u, hex[(v >> shift) & 0xFu]);
    }
}

static int parse_hex(const char **p, uint32_t *out) {
    const char *s = *p;
    while (*s == ' ' || *s == '\t') s++;
    if (s[0] == '0' && (s[1] == 'x' || s[1] == 'X')) s += 2;
    uint32_t val = 0;
    int digits = 0;
    for (;;) {
        char c = *s;
        uint32_t d;
        if (c >= '0' && c <= '9') d = (uint32_t)(c - '0');
        else if (c >= 'a' && c <= 'f') d = (uint32_t)(c - 'a' + 10);
        else if (c >= 'A' && c <= 'F') d = (uint32_t)(c - 'A' + 10);
        else break;
        val = (val << 4) | d;
        digits++;
        s++;
    }
    if (digits == 0) return 0;
    *p = s;
    *out = val;
    return 1;
}

static void send_status_reply(volatile uint32_t *u, const char *tag) {
    uint32_t id  = FPGA[REG_ID];
    uint32_t ctl = FPGA[REG_CONTROL];
    uint32_t st  = FPGA[REG_STATUS];
    uint32_t sc  = FPGA[REG_SAMPLE_COUNT];
    uint32_t ag  = FPGA[REG_ACTIVE_GAIN];
    uint32_t tg  = FPGA[REG_TARGET_GAIN];
    uint32_t sat = FPGA[REG_SAT_COUNT];

    uart_puts(u, "OK ");
    uart_puts(u, tag);
    uart_puts(u, " id=");  uart_puthex32(u, id);
    uart_puts(u, " ctl="); uart_puthex32(u, ctl);
    uart_puts(u, " st=");  uart_puthex32(u, st);
    uart_puts(u, " sc=");  uart_puthex32(u, sc);
    uart_puts(u, " ag=");  uart_puthex32(u, ag);
    uart_puts(u, " tg=");  uart_puthex32(u, tg);
    uart_puts(u, " sat="); uart_puthex32(u, sat);
    uart_puts(u, "\n");
}

static void handle_line(const char *line) {
    const char *p = line;
    while (*p == ' ' || *p == '\t') p++;
    if (*p == '\0') return;

    char cmd = *p++;
    if (cmd == 'P') {
        send_status_reply(UART1, "pong");
        return;
    }
    if (cmd == 'S') {
        send_status_reply(UART1, "stat");
        return;
    }
    if (cmd == 'G') {
        uint32_t gain = 0, ramp = 0;
        if (!parse_hex(&p, &gain) || !parse_hex(&p, &ramp)) {
            uart_puts(UART1, "ERR bad_args\n");
            return;
        }
        /* Shadow writes first, COMMIT last (see REGMAP.md section 4) */
        FPGA[REG_GAIN_SHADOW]      = gain & 0x00FFFFFFu;
        FPGA[REG_RAMP_STEP_SHADOW] = ramp & 0x00FFFFFFu;
        FPGA[REG_COMMIT]           = 1u;

        uart_puts(UART0, "[fw] G gain=0x");
        uart_puthex32(UART0, gain & 0x00FFFFFFu);
        uart_puts(UART0, " ramp=0x");
        uart_puthex32(UART0, ramp & 0x00FFFFFFu);
        uart_puts(UART0, " sc=0x");
        uart_puthex32(UART0, FPGA[REG_SAMPLE_COUNT]);
        uart_puts(UART0, "\n");

        send_status_reply(UART1, "gain");
        return;
    }
    if (cmd == 'B') {
        uint32_t on = 0;
        if (!parse_hex(&p, &on)) {
            uart_puts(UART1, "ERR bad_args\n");
            return;
        }
        uint32_t ctl = FPGA[REG_CONTROL];
        if (on) ctl |= 0x2u;
        else    ctl &= ~0x2u;
        FPGA[REG_CONTROL] = ctl;
        send_status_reply(UART1, "bypass");
        return;
    }
    if (cmd == 'E') {
        uint32_t on = 0;
        if (!parse_hex(&p, &on)) {
            uart_puts(UART1, "ERR bad_args\n");
            return;
        }
        uint32_t ctl = FPGA[REG_CONTROL];
        if (on) ctl |= 0x1u;
        else    ctl &= ~0x1u;
        FPGA[REG_CONTROL] = ctl;
        send_status_reply(UART1, "enable");
        return;
    }

    uart_puts(UART1, "ERR unknown_cmd\n");
}

int main(void) {
    uint32_t id = FPGA[REG_ID];
    uint32_t sc = FPGA[REG_SAMPLE_COUNT];

    uart_puts(UART0, "[fw] demod_gain_apb firmware boot id=0x");
    uart_puthex32(UART0, id);
    uart_puts(UART0, " sc=0x");
    uart_puthex32(UART0, sc);
    uart_puts(UART0, "\n");

    char buf[128];
    unsigned int idx = 0;

    for (;;) {
        if ((UART1[UART_LSR] & LSR_DR) != 0u) {
            char c = (char)(UART1[UART_RBR_THR] & 0xFFu);
            if (c == '\r') continue;
            if (c == '\n') {
                buf[idx] = '\0';
                handle_line(buf);
                idx = 0;
            } else if (idx + 1u < sizeof(buf)) {
                buf[idx++] = c;
            }
        }
    }
}
