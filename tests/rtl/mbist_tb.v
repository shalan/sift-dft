`timescale 1ns/1ps
module BUF(input A, output X); assign X=A; endmodule
module MUX(input A,B,S,output X); assign X=S?B:A; endmodule
module tb;
    reg clk=0, ce_n=1, we_n=1, tck=0, trst_n=1, tdi=0, tms=1;
    reg [3:0] addr=0;
    reg [7:0] data=0;
    reg [1:0] mask_n=0;
    wire [7:0] result;
    wire tdo;
    bank dut(.*);
    task tick(input m,input d);
        begin tms=m; tdi=d; #50 tck=1; #50 tck=0; #50; end
    endtask
    task ir(input [3:0] op);
        integer i;
        begin
            tick(1,0); tick(1,0); tick(0,0); tick(0,0);
            for (i=0;i<4;i=i+1) tick(i==3,op[i]);
            tick(1,0); tick(0,0);
        end
    endtask
    reg [55:0] dr;
    task transfer(input [55:0] cmd, input integer length);
        integer j;
        begin
            tick(1,0); tick(0,0); tick(0,0);
            for (j=0;j<length;j=j+1) begin
                dr[j]=tdo;
                tick(j==length-1,cmd[j]);
            end
            tick(1,0); tick(0,0);
        end
    endtask
    task reset;
        begin
            #20 trst_n=0; #100 trst_n=1;
            repeat(6) tick(1,0);
            tick(0,0);
        end
    endtask
    task functional;
        begin
            ce_n=0; we_n=0; addr=3; data=8'hfa; mask_n=0;
            #100 clk=1; #100 clk=0;
            data=8'h05; mask_n=2'b10;
            #100 clk=1; #100 clk=0;
            we_n=1; #100 clk=1; #100 clk=0;
            if(result!==8'hf5) $fatal(1,"functional port");
            ce_n=1;
        end
    endtask
`ifdef MBIST_STIMULUS
    initial begin
        reset;
        `include "stimulus.vh"
        $display("MBIST_SUCCESS");
        $finish;
    end
`else
    integer fault;
    initial begin
        if (!$value$plusargs("fault=%d",fault)) fault=0;
        reset; functional;
        ir(6);
        transfer(8'ha5,8); transfer(0,56);
        if (dr[3:0]!==0) $fatal(1,"partial command");
        transfer(8'ha5,56); transfer(8'h5a,56);
        if (dr[3:0]!==1) $fatal(1,"busy");
        transfer(0,56);
        if ({dr[3],dr[1:0]}!==3'b100) $fatal(1,"abort");
        transfer(8'ha5,56); repeat(19) tick(0,0); reset;
        ir(6); transfer(0,56);
        if (dr!==0) $fatal(1,"reset result");
        transfer(8'ha5,56); repeat(176) tick(0,0);
        transfer(0,56);
        if (dr[55:24]!==176 || dr[3:0] !== (fault?6:2)) $fatal(1,"status %h",dr);
        case(fault)
            1: if(dr[23:4]!==20'hfeff7) $fatal(1,"low %h",dr);
            2: if(dr[23:4]!==20'h01007) $fatal(1,"high %h",dr);
            3: if(dr[23:4]!==20'hff00f) $fatal(1,"alias %h",dr);
        endcase
        ir(15); functional;
        // Under SCAN the boundary cells drive the core. All zeros ask for a write of 0 to word 0.
        ce_n=0; we_n=0; addr=0; data=8'h77; mask_n=0; #100 clk=1; #100 clk=0;
        ir(4); transfer(0,56); transfer(0,56); ir(15);
        we_n=1; #100 clk=1; #100 clk=0;
        if (result!==8'h77) $fatal(1,"scan wrote RAM");
        $display("MBIST_SUCCESS %d",fault);
        $finish;
    end
`endif
endmodule
