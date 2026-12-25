// SPDX-FileCopyrightText: 2025-2026 DeMoD LLC
// SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
//
// Simulator-portable testbench (Verilator --binary --timing & Icarus Verilog 13)
// for demod_gain_apb. Streams Q1.23 hex samples, exercises APB3 shadow/commit
// atomicity and mid-stream knob changes, and records output samples + reg trace.

`timescale 1ns/1ps

module tb_demod_gain;
    localparam integer MAX_SAMPLES = 16384;

    reg         pclk;
    reg         presetn = 1'b0;
    reg  [7:0]  paddr = 8'd0;
    reg         pwrite = 1'b0;
    reg         psel = 1'b0;
    reg         penable = 1'b0;
    reg  [31:0] pwdata = 32'd0;
    wire [31:0] prdata;
    wire        pready;
    wire        pslverr;

    reg         sample_valid = 1'b0;
    reg  [23:0] in_sample = 24'd0;
    wire        out_valid;
    wire [23:0] out_sample;

    demod_gain_apb dut (
        .pclk         (pclk),
        .presetn      (presetn),
        .paddr        (paddr),
        .pwrite       (pwrite),
        .psel         (psel),
        .penable      (penable),
        .pwdata       (pwdata),
        .prdata       (prdata),
        .pready       (pready),
        .pslverr      (pslverr),
        .sample_valid (sample_valid),
        .in_sample    (in_sample),
        .out_valid    (out_valid),
        .out_sample   (out_sample)
    );

    initial pclk = 1'b0;
    always #5 pclk = ~pclk; // 100 MHz clock

    reg [23:0] in_mem [0:MAX_SAMPLES-1];

    task apb_write;
        input [7:0]  addr;
        input [31:0] data;
        begin
            @(posedge pclk);
            paddr   <= addr;
            pwdata  <= data;
            pwrite  <= 1'b1;
            psel    <= 1'b1;
            penable <= 1'b0;
            @(posedge pclk);
            penable <= 1'b1;
            #1;
            if (!pready || pslverr) begin $display("ERROR: APB write bad resp"); $finish; end
            @(posedge pclk);
            psel    <= 1'b0;
            penable <= 1'b0;
            pwrite  <= 1'b0;
        end
    endtask

    task apb_read;
        input  [7:0]  addr;
        output [31:0] data;
        begin
            @(posedge pclk);
            paddr   <= addr;
            pwrite  <= 1'b0;
            psel    <= 1'b1;
            penable <= 1'b0;
            @(posedge pclk);
            penable <= 1'b1;
            #1;
            if (!pready || pslverr) begin $display("ERROR: APB read bad resp"); $finish; end
            data = prdata;
            @(posedge pclk);
            psel    <= 1'b0;
            penable <= 1'b0;
        end
    endtask

    reg [8*256-1:0] in_hex_path;
    reg [8*256-1:0] out_hex_path;
    reg [8*256-1:0] trace_path;
    integer         n_samples;
    integer         change_sample;
    reg [31:0]      gain_init;
    reg [31:0]      gain_target;
    reg [31:0]      ramp_step;

    integer         out_fd;
    integer         trace_fd;
    integer         i;
    reg [31:0]      rd_id;
    reg [31:0]      rd_active_pre;
    reg [31:0]      rd_target_pre;
    reg [31:0]      rd_status_end;
    reg [31:0]      rd_count_end;
    reg [31:0]      rd_active_end;
    reg [31:0]      rd_target_end;
    reg [31:0]      rd_sat_end;

    initial begin
        n_samples     = 9600;
        change_sample = -1;
        gain_init     = 32'h0010_0000;
        gain_target   = 32'h0010_0000;
        ramp_step     = 32'h0000_0000;

        if (!$value$plusargs("IN_HEX=%s", in_hex_path)) begin
            $display("ERROR: missing +IN_HEX=<path>");
            $finish;
        end
        if (!$value$plusargs("OUT_HEX=%s", out_hex_path)) begin
            $display("ERROR: missing +OUT_HEX=<path>");
            $finish;
        end
        if (!$value$plusargs("TRACE=%s", trace_path)) begin
            $display("ERROR: missing +TRACE=<path>");
            $finish;
        end
        if ($value$plusargs("NSAMPLES=%d", n_samples)) begin end
        if ($value$plusargs("GAIN_INIT=%h", gain_init)) begin end
        if ($value$plusargs("GAIN_TARGET=%h", gain_target)) begin end
        if ($value$plusargs("CHANGE_SAMPLE=%d", change_sample)) begin end
        if ($value$plusargs("RAMP_STEP=%h", ramp_step)) begin end

        $readmemh(in_hex_path, in_mem);

        out_fd = $fopen(out_hex_path, "w");
        if (out_fd == 0) begin
            $display("ERROR: cannot open %0s", out_hex_path);
            $finish;
        end
        trace_fd = $fopen(trace_path, "w");
        if (trace_fd == 0) begin
            $display("ERROR: cannot open %0s", trace_path);
            $finish;
        end

        // Reset
        presetn = 1'b0;
        repeat (4) @(posedge pclk);
        presetn = 1'b1;
        repeat (2) @(posedge pclk);

        // Read ID
        apb_read(8'h00, rd_id);

        // Program initial gain with RAMP_STEP=0 (immediate jump on first sample)
        apb_write(8'h08, gain_init);
        apb_write(8'h0C, 32'h0000_0000);
        // Atomicity check: before COMMIT, ACTIVE_GAIN and TARGET_GAIN must still be reset value (0x100000)
        apb_read(8'h1C, rd_active_pre);
        apb_read(8'h20, rd_target_pre);
        apb_write(8'h10, 32'h0000_0001);

        // Stream samples
        for (i = 0; i < n_samples; i = i + 1) begin
            if (change_sample >= 0 && i == change_sample) begin
                // Mid-stream knob update via APB3: shadows first, COMMIT last
                apb_write(8'h08, gain_target);
                apb_write(8'h0C, ramp_step);
                apb_write(8'h10, 32'h0000_0001);
            end

            @(posedge pclk);
            sample_valid <= 1'b1;
            in_sample    <= in_mem[i];
            @(posedge pclk);
            sample_valid <= 1'b0;
            // Wait for registered output (1 cycle latency from sample_valid)
            #1;
            if (!out_valid) begin
                $display("ERROR: out_valid not asserted at sample %0d", i);
                $finish;
            end
            $fwrite(out_fd, "%06x\n", out_sample);
        end

        // Read end-of-run registers
        apb_read(8'h14, rd_status_end);
        apb_read(8'h18, rd_count_end);
        apb_read(8'h1C, rd_active_end);
        apb_read(8'h20, rd_target_end);
        apb_read(8'h24, rd_sat_end);

        $fwrite(trace_fd, "id=0x%08x\n", rd_id);
        $fwrite(trace_fd, "active_pre_commit=0x%08x\n", rd_active_pre);
        $fwrite(trace_fd, "target_pre_commit=0x%08x\n", rd_target_pre);
        $fwrite(trace_fd, "status_end=0x%08x\n", rd_status_end);
        $fwrite(trace_fd, "sample_count_end=%0d\n", rd_count_end);
        $fwrite(trace_fd, "active_gain_end=0x%08x\n", rd_active_end);
        $fwrite(trace_fd, "target_gain_end=0x%08x\n", rd_target_end);
        $fwrite(trace_fd, "sat_count_end=%0d\n", rd_sat_end);

        $fclose(out_fd);
        $fclose(trace_fd);
        $finish;
    end
endmodule
