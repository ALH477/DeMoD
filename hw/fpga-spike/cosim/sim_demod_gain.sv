// SPDX-FileCopyrightText: 2025-2026 DeMoD LLC
// SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-DeMoD-Commercial
//
// Renode DPI APB3 co-simulation harness wrapping rtl/demod_gain_apb.v.
// Clocking: pclk = 3.072 MHz (64 * 48 kHz I2S BCLK, half-period 162.760 ns).
// Audio stream runs autonomously on pclk, independent of the RISC-V CPU.

`timescale 1ns / 1ps

import renode_pkg::renode_runtime;

module sim_demod_gain;
  // 3.072 MHz = 64 * 48 kHz (standard 64*fs I2S BCLK)
  parameter real HalfPeriodNs = 162.760;
  parameter int  CyclesPerSample = 64;
  parameter int  RenodeToCosimCount = 1;
  parameter int  CosimToRenodeCount = 0;
  parameter int unsigned APB3BusAddressWidth = 12;
  parameter int unsigned APB3BusDataWidth = 32;
  parameter int  MaxInputSamples = 65536;

  logic clk = 1'b1;

  renode_runtime runtime = new(RenodeToCosimCount, CosimToRenodeCount);
  renode #(
      .RenodeToCosimCount(RenodeToCosimCount)
  ) renode (
      .runtime(runtime),
      .clk(clk),
      .renode_inputs('0),
      .renode_outputs()
  );

  renode_apb3_if #(
      .AddressWidth(APB3BusAddressWidth),
      .DataWidth(APB3BusDataWidth)
  ) apb3 (clk);

  renode_apb3_requester renode_apb3_requester (
      .runtime(runtime),
      .bus(apb3)
  );

  // Audio streaming signals
  logic        sample_valid = 1'b0;
  logic [23:0] in_sample    = 24'd0;
  wire         out_valid;
  wire  [23:0] out_sample;

  // Instantiate unmodified Phase 3 RTL
  demod_gain_apb dut (
      .pclk        (clk),
      .presetn     (apb3.presetn),
      .paddr       (apb3.paddr[7:0]),
      .pwrite      (apb3.pwrite),
      .psel        (apb3.pselx),
      .penable     (apb3.penable),
      .pwdata      (apb3.pwdata),
      .prdata      (apb3.prdata),
      .pready      (apb3.pready),
      .pslverr     (apb3.pslverr),
      .sample_valid(sample_valid),
      .in_sample   (in_sample),
      .out_valid   (out_valid),
      .out_sample  (out_sample)
  );

  // Input buffer & file handles
  reg [23:0] input_mem [0:MaxInputSamples-1];
  int        input_len = 0;
  int        out_fd    = 0;
  int        trace_fd  = 0;
  string     input_path  = "";
  string     output_path = "";
  string     trace_path  = "";

  int        div_cnt      = 0;
  int        in_idx       = 0;
  longint unsigned sample_emitted = 0;

  // Shadow/commit tracking for bit-exact verification trace
  logic [23:0] shadow_gain_mon = 24'h10_0000;
  logic [23:0] shadow_ramp_mon = 24'h00_1000;
  logic        commit_armed_mon = 1'b0;

  initial begin
    if (!$value$plusargs("INPUT_HEX=%s", input_path)) begin
      $display("ERROR: missing +INPUT_HEX=<path>");
      $finish;
    end
    if (!$value$plusargs("OUTPUT_HEX=%s", output_path)) begin
      $display("ERROR: missing +OUTPUT_HEX=<path>");
      $finish;
    end
    if (!$value$plusargs("TRACE_LOG=%s", trace_path)) begin
      $display("ERROR: missing +TRACE_LOG=<path>");
      $finish;
    end

    // Load Q1.23 hex samples
    begin
      int fd_in, code;
      reg [23:0] val;
      fd_in = $fopen(input_path, "r");
      if (fd_in == 0) begin
        $display("ERROR: cannot open INPUT_HEX: %s", input_path);
        $finish;
      end
      while (!$feof(fd_in) && input_len < MaxInputSamples) begin
        code = $fscanf(fd_in, "%h\n", val);
        if (code == 1) begin
          input_mem[input_len] = val;
          input_len = input_len + 1;
        end
      end
      $fclose(fd_in);
    end

    out_fd   = $fopen(output_path, "w");
    trace_fd = $fopen(trace_path, "w");
    if (out_fd == 0 || trace_fd == 0) begin
      $display("ERROR: cannot open output/trace files");
      $finish;
    end
    $fwrite(trace_fd, "INIT input_len=%0d cycles_per_sample=%0d\n", input_len, CyclesPerSample);
    $fflush(trace_fd);

    runtime.connect_plus_args();
    renode.reset();
  end

  always @(posedge clk) begin
    renode.receive_and_handle_message();
    if (!runtime.is_connected()) begin
      $fwrite(trace_fd, "DONE samples=%0d time_ns=%0t\n", sample_emitted, $time);
      $fflush(trace_fd);
      $fflush(out_fd);
      $fclose(out_fd);
      $fclose(trace_fd);
      $finish;
    end
  end

  always #(HalfPeriodNs) clk = ~clk;

  // Track APB writes and sample-synchronous commits
  always @(posedge clk) begin
    if (!apb3.presetn) begin
      div_cnt          <= 0;
      in_idx           <= 0;
      sample_valid     <= 1'b0;
      in_sample        <= 24'd0;
      shadow_gain_mon  <= 24'h10_0000;
      shadow_ramp_mon  <= 24'h00_1000;
      commit_armed_mon <= 1'b0;
    end else begin
      // Observe APB3 writes
      if (apb3.pselx && apb3.penable && apb3.pwrite) begin
        case (apb3.paddr[7:2])
          6'h01: begin // CONTROL
            $fwrite(trace_fd, "CONTROL sample=%0d val=%08x time_ns=%0t\n",
                    sample_emitted, apb3.pwdata, $time);
            $fflush(trace_fd);
          end
          6'h02: shadow_gain_mon <= apb3.pwdata[23:0];
          6'h03: shadow_ramp_mon <= apb3.pwdata[23:0];
          6'h04: begin // COMMIT
            if (apb3.pwdata[0]) commit_armed_mon <= 1'b1;
          end
          default: ;
        endcase
      end

      // Autonomous 48 kHz sample clock divider
      if (div_cnt == CyclesPerSample - 1) begin
        div_cnt      <= 0;
        sample_valid <= 1'b1;
        in_sample    <= input_mem[in_idx];
        in_idx       <= (in_idx + 1 >= input_len) ? 0 : (in_idx + 1);
      end else begin
        div_cnt      <= div_cnt + 1;
        sample_valid <= 1'b0;
      end

      // Log exact sample index where commit_pending latches in DUT
      if (sample_valid && commit_armed_mon) begin
        $fwrite(trace_fd, "COMMIT sample=%0d gain=%06x ramp=%06x time_ns=%0t\n",
                sample_emitted, shadow_gain_mon, shadow_ramp_mon, $time);
        $fflush(trace_fd);
        commit_armed_mon <= 1'b0;
      end

      // Capture registered DUT output sample
      if (out_valid) begin
        $fwrite(out_fd, "%06x\n", out_sample);
        sample_emitted <= sample_emitted + 1;
        if ((sample_emitted % 1000) == 0) begin
          $fflush(out_fd);
          $fwrite(trace_fd, "PROGRESS sample=%0d time_ns=%0t\n", sample_emitted, $time);
          $fflush(trace_fd);
        end
      end
    end
  end

endmodule
