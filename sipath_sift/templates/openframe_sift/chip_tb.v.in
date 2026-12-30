// Fixed tester pinout of the OpenFrame 4x4 starter, independent of the DUT.
`timescale 1ns/1ps
module chip_tb;
  localparam real HALF = @HALF@;
  localparam W = 32;
  supply1 vdd;
  supply0 vss;
  tri [43:0] gpio;
  reg tck = 0, tms = 1, tdi = 0, trst_n = 1, clk = 0, rst = 1;
  reg [3:0] din = 0;
  wire resetb = rst;
  wire tdo = gpio[13];
  assign gpio[0] = clk;
  assign gpio[4:1] = din;
  assign gpio[12:9] = {trst_n,tdi,tms,tck};
  caravel_openframe chip(
    .vddio(vdd), .vddio_2(vdd), .vssio(vss), .vssio_2(vss),
    .vdda(vdd), .vssa(vss), .vccd(vdd), .vssd(vss),
    .vdda1(vdd), .vdda1_2(vdd), .vdda2(vdd), .vssa1(vss), .vssa1_2(vss), .vssa2(vss),
    .vccd1(vdd), .vccd2(vdd), .vssd1(vss), .vssd2(vss), .gpio(gpio), .resetb(resetb));

  integer vector_id = -1, position = -1, compared = 0, replayed = 0, clocks = 0;
  task fail(input string what);
    begin
      $display("CHIP_FAIL check=%0s vector=%0d bit=%0d completed=%0d clocks=%0d gpio=%b",
               what,vector_id,position,replayed,clocks,gpio[13:0]);
      $finish;
    end
  endtask

  // Sample on the tester side of the pad, just before the rising edge.
  task tick(input mode, data, shifting, care, expected);
    begin
      tms = mode; tdi = data; #(HALF);
      if (!shifting && tdo !== 1'bz) fail("gpio[13]-release");
      if (shifting && tdo === 1'bz) fail("gpio[13]-drive");
      if (care && tdo !== expected) fail("gpio[13]-data");
      tck = 1; #(HALF); tck = 0; clocks = clocks + 1;
    end
  endtask
  task step_tap(input mode);
    tick(mode,0,0,0,0);
  endtask
  task shift(input ir, input integer n, input [W-1:0] data, want, mask);
    begin
      step_tap(1);
      if (ir) step_tap(1);
      step_tap(0); step_tap(0);
      for (position = 0; position < n; position = position + 1) begin
        tick(position == n-1, data[position], 1, mask[position], want[position]);
        if (vector_id >= 0 && mask[position]) compared = compared + 1;
      end
      position = -1;
      step_tap(1); step_tap(0);
      if (vector_id >= 0) replayed = replayed + 1;
    end
  endtask
  task instruction(input [3:0] op);
    shift(1,4,op,1,15);
  endtask

  initial begin
    #1000; rst = 0; trst_n = 0; #1000;
    rst = 1; trst_n = 1; #1000;
    repeat (5) step_tap(1);
    step_tap(0);
    shift(0,32,0,1,32'hffffffff);
    instruction(15);
    shift(0,17,16'h9683,{16'h9683,1'b0},17'h1ffff);
    // TRST must independently restore IDCODE from BYPASS.
    trst_n = 0; #500; trst_n = 1; #500; step_tap(0);
    shift(0,32,0,1,32'hffffffff);
    din = 4'b1011;
    instruction(1); // SAMPLE and PRELOAD, cell 7 leaves first
    shift(0,8,8'h0b,8'hd0,8'hff);
    instruction(0); // EXTEST
    #200; if (gpio[8:5] !== 4'hd) fail("gpio[8:5]-extest");
    shift(0,8,8'h04,0,0);
    #200; if (gpio[8:5] !== 4'h2) fail("gpio[8:5]-update");
    trst_n = 0; #500; trst_n = 1; #500;
    repeat (5) step_tap(1);
    step_tap(0);
    instruction(4); // SCAN, functional clock parked low
@VECTORS@
    vector_id = -1;
    repeat (5) step_tap(1);
    step_tap(0);
    // Return to functional operation using only the external reset and clock.
    rst = 0; #1000; rst = 1; din = 1; #500;
    if (gpio[8:5] !== 0) fail("gpio[8:5]-reset");
    repeat (2) begin clk = 1; #200; clk = 0; #200; end
    if (gpio[8:5] !== 1) fail("gpio[8:5]-functional");
    if (tdo !== 1'bz) fail("gpio[13]-idle");
    $display("CHIP_RESULT patterns=%0d bits=%0d clocks=%0d",replayed,compared,clocks);
    $finish;
  end
endmodule
