// A flat core before DFT. Its public RAM model is in demo_ram.v.
module bank(clk, ce_n, we_n, addr, data, mask_n, result);
  input clk, ce_n, we_n;
  input [3:0] addr;
  input [7:0] data;
  input [1:0] mask_n;
  output [7:0] result;
  demo_ram ram (.CLK(clk), .CEN(ce_n), .WEN(we_n), .A(addr), .D(data), .Q(result), .MASKN(mask_n));
endmodule
