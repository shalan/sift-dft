// Private MBIST data register, shifted LSB first. A command is accepted
// only after a full-width shift. Reads shift in zeros (no side effects).
module sift_mbist_dr #(
    parameter DEPTH=16, WIDTH=8, READ_LATENCY=1,
    parameter AW=(DEPTH>1)?$clog2(DEPTH):1
) (
    input wire tck, trst_n, selected, capture, shift, update, tdi,
    output wire tdo, en, wr,
    output wire [AW-1:0] addr,
    output wire [WIDTH-1:0] din,
    input wire [WIDTH-1:0] dout
);
    localparam BITS = 4 + AW + WIDTH*2 + 32;
    reg [BITS-1:0] dr;
    reg [$clog2(BITS+2)-1:0] count;
    wire busy, done, failed, aborted;
    wire [AW-1:0] bad;
    wire [WIDTH-1:0] expected, observed;
    wire [31:0] cycles;
    wire command = selected && update && count == BITS;
    wire start = command && dr == 8'ha5;
    wire cancel = !selected || (command && dr == 8'h5a);
    always @(posedge tck or negedge trst_n)
        if (!trst_n) begin
            dr <= 0;
            count <= 0;
        end else if (selected && capture) begin
            dr <= {cycles, observed, expected, bad, aborted, failed, done, busy};
            count <= 0;
        end else if (selected && shift) begin
            dr <= {tdi, dr[BITS-1:1]};
            if (count <= BITS) count <= count + 1'b1;
        end else if (update || !selected)
            count <= 0;
    assign tdo = dr[0];
    sift_march #(.DEPTH(DEPTH), .WIDTH(WIDTH), .READ_LATENCY(READ_LATENCY)) engine (
        .clk(tck), .rst_n(trst_n), .start(start), .abort(cancel),
        .busy(busy), .done(done), .failed(failed), .aborted(aborted),
        .fail_addr(bad), .expected(expected), .observed(observed), .cycles(cycles),
        .mem_en(en), .mem_write(wr), .mem_addr(addr), .mem_wdata(din), .mem_rdata(dout));
endmodule
