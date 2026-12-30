// Synchronous 16x8 example with active-low controls and two write lanes.
// The fault input is a simulation option, never a package pin.
module demo_ram(input CLK,CEN,WEN, input [3:0] A, input [7:0] D,
                input [1:0] MASKN, output reg [7:0] Q);
  reg [7:0] words [0:15];
  integer fault;
  initial if (!$value$plusargs("fault=%d",fault)) fault=0;
  wire [3:0] index = fault==3 && A==15 ? 0 : A;
  always @(posedge CLK)
    if (!CEN) begin
      if (!WEN) begin
        if (!MASKN[0]) words[index][3:0] <= D[3:0];
        if (!MASKN[1]) words[index][7:4] <= D[7:4];
      end else begin
        Q <= words[index];
        if (A==7 && fault==1) Q[0] <= 0;
        if (A==7 && fault==2) Q[0] <= 1;
      end
    end
endmodule
