// Destructive, word-oriented March C- for a synchronous single-port RAM.
// DEPTH, WIDTH and READ_LATENCY must be positive. A read issued on edge k
// is compared on edge k + READ_LATENCY. Only one read can be outstanding.
// The caller grants exclusive access before pulsing start and keeps it
// through completion. A new start clears status only when idle.
module sift_march #(
    parameter integer DEPTH = 16,
    parameter integer WIDTH = 8,
    parameter integer READ_LATENCY = 1,
    parameter integer AW = (DEPTH > 1) ? $clog2(DEPTH) : 1
) (
    input wire clk, rst_n, start, abort,
    output reg busy, done, failed, aborted,
    output reg [AW-1:0] fail_addr,
    output reg [WIDTH-1:0] expected, observed,
    output reg [31:0] cycles,
    output wire mem_en, mem_write,
    output reg [AW-1:0] mem_addr,
    output wire [WIDTH-1:0] mem_wdata,
    input wire [WIDTH-1:0] mem_rdata
);
    // up(w0), up(r0,w1), up(r1,w0), down(r0,w1), down(r1,w0), up(r0).
    localparam integer CW = $clog2(READ_LATENCY + 1);
    localparam [AW-1:0] LAST = DEPTH - 1;
    reg [2:0] phase;
    reg [CW-1:0] pending;
    wire down = (phase == 3) || (phase == 4);
    wire [WIDTH-1:0] want = {WIDTH{(phase == 2) || (phase == 4)}};
    wire compare = pending == 1;
    wire write_back = compare && phase != 5;
    assign mem_en = rst_n && busy && !abort && (pending == 0 || write_back);
    assign mem_write = mem_en && (phase == 0 || write_back);
    assign mem_wdata = {WIDTH{(phase == 1) || (phase == 3)}};

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            busy <= 0;
            done <= 0;
            failed <= 0;
            aborted <= 0;
            fail_addr <= 0;
            expected <= 0;
            observed <= 0;
            cycles <= 0;
            phase <= 0;
            pending <= 0;
            mem_addr <= 0;
        end else if (abort) begin
            if (busy) begin
                busy <= 0;
                aborted <= 1;
                done <= 0;
                pending <= 0;
            end
        end else if (!busy) begin
            if (start) begin
                busy <= 1;
                done <= 0;
                failed <= 0;
                aborted <= 0;
                fail_addr <= 0;
                expected <= 0;
                observed <= 0;
                cycles <= 0;
                phase <= 0;
                pending <= 0;
                mem_addr <= 0;
            end
        end else begin
            cycles <= cycles + 1;
            if (compare && !failed) begin
                // A simulation X must not look like a passing comparison.
                if (mem_rdata == want) begin
                    failed <= 0;
                end else begin
                    failed <= 1;
                    fail_addr <= mem_addr;
                    expected <= want;
                    observed <= mem_rdata;
                end
            end
            if (phase != 0 && pending == 0)
                pending <= READ_LATENCY;
            else if (pending > 1)
                pending <= pending - 1'b1;
            else begin
                pending <= 0;
                if (mem_addr != (down ? 0 : LAST))
                    mem_addr <= down ? mem_addr - 1'b1 : mem_addr + 1'b1;
                else if (phase == 5) begin
                    busy <= 0;
                    done <= 1;
                end else begin
                    phase <= phase + 1'b1;
                    mem_addr <= (phase == 2 || phase == 3) ? LAST : 0;
                end
            end
        end
    end
endmodule
