// Public test fixture. Synchronous full-word port, poisoned idle response.
// fault: 1/2 stick bit zero low/high at FAULT_ADDR, 3 aliases the high
// address to zero, 4 returns unknown data, 5 loses the fifth write to
// FAULT_ADDR (the last element's w0), which only the final read sees. No reset or array initialization.
module march_ram #(parameter DEPTH=8, WIDTH=8, LATENCY=1, AW=3, FAULT_ADDR=0) (
    input wire clk, en, wr,
    input wire [AW-1:0] addr,
    input wire [WIDTH-1:0] din,
    output wire [WIDTH-1:0] dout,
    input wire [2:0] fault
);
    reg [WIDTH-1:0] words [0:DEPTH-1], pipe [0:LATENCY-1];
    wire [AW-1:0] physical = (fault == 3 && addr == DEPTH-1) ? 0 : addr;
    integer k, writes = 0;
    always @(posedge clk) begin
        if (en && addr >= DEPTH) $fatal(1, "out of range");
        if (en && wr && addr == FAULT_ADDR) writes <= writes + 1;
        if (en && wr && !(fault == 5 && addr == FAULT_ADDR && writes == 4)) words[physical] <= din;
        pipe[0] <= {WIDTH{1'bx}};
        if (en && !wr) begin
            pipe[0] <= words[physical];
            if (addr == FAULT_ADDR) begin
                if (fault == 1) pipe[0][0] <= 0;
                if (fault == 2) pipe[0][0] <= 1;
                if (fault == 4) pipe[0] <= {WIDTH{1'bx}};
            end
        end
        for (k=1; k<LATENCY; k=k+1) pipe[k] <= pipe[k-1];
    end
    assign dout = pipe[LATENCY-1];
endmodule
