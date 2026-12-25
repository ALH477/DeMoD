`timescale 1ns/1ps
// SPDX-FileCopyrightText: 2025-2026 DeMoD LLC
// SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
//
// Synthesizable APB3 plain-gain DSP block for the DeMoD RISC-V + FPGA spike.
// Audio format: signed Q1.23 (24-bit two's complement).
// Gain format:  unsigned Q4.20 (24-bit, bits [23:0] of 32-bit APB registers).
// Rounding:     round-half-up (+2^19 before >> 20).
// Saturation:   clamped to [-8388608, +8388607] with sticky SAT_SEEN & SAT_COUNT.
// Atomicity:    GAIN_SHADOW and RAMP_STEP_SHADOW latch on COMMIT + sample_valid.

module demod_gain_apb (
    input  wire        pclk,
    input  wire        presetn,

    // APB3 Completer interface
    input  wire [7:0]  paddr,
    input  wire        pwrite,
    input  wire        psel,
    input  wire        penable,
    input  wire [31:0] pwdata,
    output reg  [31:0] prdata,
    output wire        pready,
    output wire        pslverr,

    // Audio streaming interface (synchronous to pclk)
    input  wire        sample_valid,
    input  wire [23:0] in_sample,
    output reg         out_valid,
    output reg  [23:0] out_sample
);

    localparam [31:0] REG_ID_VAL            = 32'h444D_0100; // "DM" v1.0
    localparam [23:0] GAIN_UNITY_Q4_20      = 24'h10_0000;   // 1.0 in Q4.20
    localparam [23:0] DEFAULT_RAMP_STEP     = 24'h00_1000;   // 1.0 / 256

    localparam [7:0] ADDR_ID                = 8'h00;
    localparam [7:0] ADDR_CONTROL           = 8'h04;
    localparam [7:0] ADDR_GAIN_SHADOW       = 8'h08;
    localparam [7:0] ADDR_RAMP_STEP_SHADOW  = 8'h0C;
    localparam [7:0] ADDR_COMMIT            = 8'h10;
    localparam [7:0] ADDR_STATUS            = 8'h14;
    localparam [7:0] ADDR_SAMPLE_COUNT      = 8'h18;
    localparam [7:0] ADDR_ACTIVE_GAIN       = 8'h1C;
    localparam [7:0] ADDR_TARGET_GAIN       = 8'h20;
    localparam [7:0] ADDR_SAT_COUNT         = 8'h24;

    assign pready  = 1'b1;
    assign pslverr = 1'b0;

    wire apb_write = psel && penable && pwrite;
    wire soft_reset_req = apb_write && (paddr == ADDR_CONTROL) && pwdata[2];

    // Control and shadow registers
    reg        ctrl_enable;
    reg        ctrl_bypass;
    reg [23:0] gain_shadow;
    reg [23:0] ramp_step_shadow;

    // Active DSP state
    reg        commit_pending;
    reg        committed_once;
    reg [23:0] target_gain;
    reg [23:0] active_ramp_step;
    reg [23:0] active_gain;
    reg        sat_seen;
    reg [31:0] sample_count;
    reg [31:0] sat_count;

    // Combinational next-sample gain ramp calculation
    wire [23:0] eff_target_gain = commit_pending ? gain_shadow      : target_gain;
    wire [23:0] eff_ramp_step   = commit_pending ? ramp_step_shadow : active_ramp_step;

    reg  [23:0] next_active_gain;
    always @(*) begin
        if (eff_ramp_step == 24'd0) begin
            next_active_gain = eff_target_gain;
        end else if (active_gain < eff_target_gain) begin
            if ((eff_target_gain - active_gain) <= eff_ramp_step)
                next_active_gain = eff_target_gain;
            else
                next_active_gain = active_gain + eff_ramp_step;
        end else if (active_gain > eff_target_gain) begin
            if ((active_gain - eff_target_gain) <= eff_ramp_step)
                next_active_gain = eff_target_gain;
            else
                next_active_gain = active_gain - eff_ramp_step;
        end else begin
            next_active_gain = active_gain;
        end
    end

    // Multiply (signed Q1.23 * unsigned Q4.20 -> signed Q5.43), round-half-up, saturate
    wire signed [23:0] in_s     = in_sample;
    wire signed [24:0] gain_s   = {1'b0, next_active_gain};
    wire signed [48:0] prod     = in_s * gain_s;
    wire signed [48:0] prod_rnd = prod + 49'sd524288; // + 2^19
    wire signed [28:0] shifted  = prod_rnd[48:20];    // arithmetic >> 20

    /* verilator lint_off UNUSEDSIGNAL */
    wire _unused_ok = &{1'b0, pwdata[31:24], prod_rnd[19:0]};
    /* verilator lint_on UNUSEDSIGNAL */

    reg signed [23:0] sat_sample;
    reg               sat_hit;
    always @(*) begin
        if (shifted > 29'sd8388607) begin
            sat_sample = 24'sd8388607;
            sat_hit    = 1'b1;
        end else if (shifted < -29'sd8388608) begin
            sat_sample = -24'sd8388608;
            sat_hit    = 1'b1;
        end else begin
            sat_sample = shifted[23:0];
            sat_hit    = 1'b0;
        end
    end

    wire ramping = (active_gain != target_gain);

    // APB read mux
    always @(*) begin
        case (paddr)
            ADDR_ID:               prdata = REG_ID_VAL;
            ADDR_CONTROL:          prdata = {30'd0, ctrl_bypass, ctrl_enable};
            ADDR_GAIN_SHADOW:      prdata = {8'd0, gain_shadow};
            ADDR_RAMP_STEP_SHADOW: prdata = {8'd0, ramp_step_shadow};
            ADDR_COMMIT:           prdata = 32'd0;
            ADDR_STATUS:           prdata = {28'd0, committed_once, sat_seen, ramping, commit_pending};
            ADDR_SAMPLE_COUNT:     prdata = sample_count;
            ADDR_ACTIVE_GAIN:      prdata = {8'd0, active_gain};
            ADDR_TARGET_GAIN:      prdata = {8'd0, target_gain};
            ADDR_SAT_COUNT:        prdata = sat_count;
            default:               prdata = 32'd0;
        endcase
    end

    // Sequential state
    always @(posedge pclk or negedge presetn) begin
        if (!presetn) begin
            ctrl_enable      <= 1'b1;
            ctrl_bypass      <= 1'b0;
            gain_shadow      <= GAIN_UNITY_Q4_20;
            ramp_step_shadow <= DEFAULT_RAMP_STEP;
            commit_pending   <= 1'b0;
            committed_once   <= 1'b0;
            target_gain      <= GAIN_UNITY_Q4_20;
            active_ramp_step <= DEFAULT_RAMP_STEP;
            active_gain      <= GAIN_UNITY_Q4_20;
            sat_seen         <= 1'b0;
            sample_count     <= 32'd0;
            sat_count        <= 32'd0;
            out_valid        <= 1'b0;
            out_sample       <= 24'd0;
        end else if (soft_reset_req) begin
            ctrl_enable      <= pwdata[0];
            ctrl_bypass      <= pwdata[1];
            gain_shadow      <= GAIN_UNITY_Q4_20;
            ramp_step_shadow <= DEFAULT_RAMP_STEP;
            commit_pending   <= 1'b0;
            committed_once   <= 1'b0;
            target_gain      <= GAIN_UNITY_Q4_20;
            active_ramp_step <= DEFAULT_RAMP_STEP;
            active_gain      <= GAIN_UNITY_Q4_20;
            sat_seen         <= 1'b0;
            sample_count     <= 32'd0;
            sat_count        <= 32'd0;
            out_valid        <= 1'b0;
            out_sample       <= 24'd0;
        end else begin
            out_valid <= 1'b0;

            // APB writes
            if (apb_write) begin
                case (paddr)
                    ADDR_CONTROL: begin
                        ctrl_enable <= pwdata[0];
                        ctrl_bypass <= pwdata[1];
                    end
                    ADDR_GAIN_SHADOW: begin
                        gain_shadow <= pwdata[23:0];
                    end
                    ADDR_RAMP_STEP_SHADOW: begin
                        ramp_step_shadow <= pwdata[23:0];
                    end
                    ADDR_COMMIT: begin
                        if (pwdata[0])
                            commit_pending <= 1'b1;
                    end
                    ADDR_STATUS: begin
                        if (pwdata[2])
                            sat_seen <= 1'b0;
                    end
                    default: begin
                    end
                endcase
            end

            // Sample strobe (audio processing)
            if (sample_valid) begin
                if (commit_pending) begin
                    target_gain      <= gain_shadow;
                    active_ramp_step <= ramp_step_shadow;
                    commit_pending   <= 1'b0;
                    committed_once   <= 1'b1;
                end

                active_gain  <= next_active_gain;
                sample_count <= sample_count + 32'd1;
                out_valid    <= 1'b1;

                if (!ctrl_enable) begin
                    out_sample <= 24'd0;
                end else if (ctrl_bypass) begin
                    out_sample <= in_sample;
                end else begin
                    out_sample <= sat_sample;
                    if (sat_hit) begin
                        sat_seen  <= 1'b1;
                        sat_count <= sat_count + 32'd1;
                    end
                end
            end
        end
    end

endmodule
