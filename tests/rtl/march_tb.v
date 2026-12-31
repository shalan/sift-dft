module march_tb;
    parameter N=7, W=8, L=1, A=N-1;
    localparam AW=(N>1)?$clog2(N):1;
    reg clk=0, rst_n=1, start=0, abort=0;
    reg [2:0] fault;
    wire busy, done, failed, aborted, en, wr;
    wire [AW-1:0] addr, bad;
    wire [W-1:0] din, dout, want, got;
    wire [31:0] cycles;
    always #5 clk=!clk;
    sift_march #(N,W,L) dut(clk,rst_n,start,abort,busy,done,failed,aborted,
                            bad,want,got,cycles,en,wr,addr,din,dout);
    march_ram #(N,W,L,AW,A) ram(clk,en,wr,addr,din,dout,fault);
    always @(posedge clk) begin
        if (en) $display("OP %0d %0d %0d %0d", cycles,addr,wr,wr?din:0);
        if ((!busy || abort || !rst_n) && (en || wr)) $fatal(1,"port not released");
    end
    task launch;
        begin
            @(negedge clk); start=1;
            @(negedge clk); start=0;
            if ({busy,done,failed,aborted}!==4'b1000) $fatal(1,"start");
        end
    endtask
    integer mode;
    initial begin
        if (!$value$plusargs("mode=%d",mode)) mode=0;
        fault=mode<=4 ? mode : mode==7 ? 5 : 0;
        #1 rst_n=0; #8 rst_n=1;
        launch;
        if (mode==5 || mode==6) begin
            wait(en && !wr); @(negedge clk);
            if (mode==5) abort=1; else rst_n=0;
            @(negedge clk);
            if (busy || done || aborted !== (mode==5)) $fatal(1,"cancellation");
            abort=0; rst_n=1;
            $display("RESTART");
            launch;
        end
        start=1; @(negedge clk); start=0; // ignored when busy
        wait(!busy); repeat (3) @(negedge clk);
        if ({done,aborted}!==2'b10) $fatal(1,"completion");
        $display("RESULT %0d %0d %0d %0d %0d",cycles,failed,bad,want,got);
        fault=0; launch;
        wait(!busy); @(negedge clk);
        if ({done,failed,aborted}!==3'b100) $fatal(1,"retry");
        $finish;
    end
    initial #(100*N*(L+2)*10) $fatal(1,"timeout");
endmodule
