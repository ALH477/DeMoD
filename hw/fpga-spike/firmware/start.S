/* SPDX-FileCopyrightText: 2025-2026 DeMoD LLC */
/* SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial */

.section .text.start
.globl _start
_start:
    la sp, _stack_top
    /* Zero .bss */
    la t0, __bss_start
    la t1, __bss_end
1:
    bgeu t0, t1, 2f
    sb zero, 0(t0)
    addi t0, t0, 1
    j 1b
2:
    call main
3:
    j 3b

.section .bss.stack
.align 16
    .space 8192
_stack_top:
