/* SPDX-FileCopyrightText: 2025-2026 DeMoD LLC */
/* SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial */

ENTRY(_start)

SECTIONS {
    . = 0x80000000;
    .text : {
        *(.text.start)
        *(.text*)
    }
    .rodata : {
        *(.rodata*)
    }
    .data : {
        *(.data*)
    }
    .bss : {
        __bss_start = .;
        *(.bss*)
        *(COMMON)
        __bss_end = .;
    }
}
