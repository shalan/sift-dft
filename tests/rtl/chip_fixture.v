// Small CI fixture. Faults live outside the unchanged wrapper.
`timescale 1ns/1ps
module caravel_openframe(
  inout vddio, vddio_2, vssio, vssio_2, vdda, vssa, vccd, vssd,
        vdda1, vdda1_2, vdda2, vssa1, vssa1_2, vssa2, vccd1, vccd2, vssd1, vssd2,
  inout [43:0] gpio, input resetb);
  wire tdo, en;
  wire tck = gpio[9], tms = gpio[10], tdi = gpio[11];
  assign gpio[13] = en ? tdo : 1'bz;
  core_wrapper wrapper(gpio[0], resetb, gpio[4:1], gpio[8:5], tck, tms, tdi, gpio[12], tdo, en);
endmodule

module core_wrapper(input clk, rst_n, input [3:0] din, output [3:0] dout,
                    input tck, tms, tdi, trst_n, output tdo, en);
  wire shift, capture, update, mode_out, mode_in, capture_in, scan, se, sc;
  wire [8:0] bsr;
  wire [3:0] data;
  reg [7:0] state;
  assign bsr[0] = tdi;
  sift_tap #(.HAS_SCAN(1)) tap(
    .tck(tck), .tms(tms), .tdi(tdi), .trst_n(trst_n), .tdo(tdo), .tdo_en(en),
    .bsr_shift(shift), .bsr_capture(capture), .bsr_update(update), .mode_out(mode_out),
    .mode_in(mode_in), .bsr_capture_in(capture_in), .bsr_tdo(bsr[8]),
    .scan_sel(scan), .scan_se(se), .scan_clk(sc), .scan_tdo(state[7]));
  genvar i;
  generate for (i = 0; i < 4; i = i+1) begin
    sift_bsr_cell a(tck,trst_n,shift,capture_in,update,mode_in,scan,bsr[i],din[i],bsr[i+1],data[i]);
    sift_bsr_cell b(tck,trst_n,shift,capture,update,mode_out,1'b0,bsr[i+4],state[i+4],bsr[i+5],dout[i]);
  end endgenerate
  wire c = scan ? sc : clk;
  integer k;
  always @(posedge c or negedge rst_n)
    if (!rst_n) state <= 0;
    else if (scan && se) state <= {state[6:0],bsr[8]};
    else begin
      state[3:0] <= data;
      for (k=0; k<4; k=k+1) state[k+4] <= state[k+4] ^ ^(state[3:0] >> k);
    end
endmodule
