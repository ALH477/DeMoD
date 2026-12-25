// SPDX-FileCopyrightText: 2025-2026 DeMoD LLC
// SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
//
// Plain linear gain reference for the DeMoD RISC-V + FPGA feasibility spike.
// Zero Faust library imports (no STK/MIT/LGPL code).
// Explicitly no internal smoothing: the C reference driver applies either
// steady-state gain, an unsmoothed step (for click contrast), or the exact
// 256-sample linear ramp matching the fabric's RAMP_STEP state machine.

declare name "DeMoD FPGA Spike Plain Gain";
declare version "1.0.0";
declare author "DeMoD LLC";
declare license "GPL-3.0-only OR LicenseRef-DeMoD-Commercial";

gain = hslider("gain", 1.0, 0.0, 4.0, 0.001);

process = *(gain) : max(-1.0) : min(1.0);
