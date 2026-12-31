"""Tiny, synthetic timing library and RC tree. No foundry data or qualification claims."""
from pathlib import Path


def arc(pin, kind="combinational", delay=0.25, sense="positive_unate", when=None):
    rise, fall = delay if isinstance(delay, tuple) else (delay, delay)
    condition = f'when : "{when}"; sdf_cond : "{when}";' if when else ""
    return f"""timing () {{ {condition}
    related_pin : "{pin}";
    timing_type : {kind};
    timing_sense : {sense};
    cell_rise (scalar) {{ values("{rise}"); }}
    cell_fall (scalar) {{ values("{fall}"); }}
    rise_transition (scalar) {{ values("0.05"); }}
    fall_transition (scalar) {{ values("0.05"); }}
  }}"""


def cell(name, inputs, out, function):
    args = "".join(f"pin({p}) {{ direction : input; capacitance : 0.003; }}\n" for p in inputs)
    return f"""cell({name}) {{
    {args}
    pin({out}) {{ direction : output; function : "{function}";
      {" ".join(arc(p) for p in inputs)}
    }}
  }}
"""


def flop(name, scan):
    data = ""
    for pin in ["D", "SCD"] if scan else ["D"]:
        data += "pin(" + pin + ") { direction : input; capacitance : 0.003;\n"
        for check, value in [("setup", "0.4"), ("hold", "0.04")]:
            data += f"""timing () {{
      related_pin : "CLK"; timing_type : {check}_rising;
      rise_constraint (scalar) {{ values("{value}"); }}
      fall_constraint (scalar) {{ values("{value}"); }}
    }}
"""
        data += "}\n"
    return f"""cell ({name}) {{
    ff (IQ, IQN) {{ clocked_on : "CLK"; next_state : "{'(SCE * SCD) + (!SCE * D)' if scan else 'D'}"; }}
    pin(CLK) {{ direction : input; clock : true; capacitance : 0.003; }}
    {data}
    {'pin(SCE) { direction : input; capacitance : 0.003; }' if scan else ''}
    pin(Q) {{ direction : output; function : "IQ"; {arc('CLK', 'rising_edge', 1.1)} }}
  }}
"""


def library(enable=0.25, release=0.25, bidirectional=False, when_arcs=("SLOW", "!SLOW")):
    """``bidirectional``: an inout pad with an arc per slew mode, as the sky130 GPIO pad has."""
    edges = ""
    for when in when_arcs if bidirectional else (None,):
        if enable is not None:
            edges += arc("OE_N", "three_state_enable", enable, "negative_unate", when)
        if release is not None:
            edges += arc("OE_N", "three_state_disable", release, when=when)
    tx = f"""cell(TX) {{
    pin(OUT) {{ direction : input; capacitance : 0.003; }}
    pin(OE_N) {{ direction : input; capacitance : 0.003; }}
    pin(SLOW) {{ direction : input; capacitance : 0.003; }}
    pin(PAD) {{ direction : {"inout" if bidirectional else "output"}; function : "OUT"; three_state : "OE_N";
      {arc("OUT")}
      {edges}
    }}
  }}
"""
    fanout = "  default_fanout_load : 0.0;\n" if bidirectional else ""
    return "library (demo) {\n" + fanout + """  time_unit : "1ns";
  delay_model : table_lookup;
  voltage_unit : "1V";
  current_unit : "1mA";
  capacitive_load_unit (1,pf);
  input_threshold_pct_rise : 50;
  input_threshold_pct_fall : 50;
  output_threshold_pct_rise : 50;
  output_threshold_pct_fall : 50;
  slew_lower_threshold_pct_rise : 20;
  slew_lower_threshold_pct_fall : 20;
  slew_upper_threshold_pct_rise : 80;
  slew_upper_threshold_pct_fall : 80;
""" + cell("RX", ["PAD"], "IN", "PAD") + tx + "}"


def standard():
    return (library().split("cell(RX)")[0].replace("library (demo)", "library (std)")
            + cell("GATE", ["A", "B"], "X", "A * B") + cell("MUX", ["A1", "S"], "X", "A1 * S")
            + flop("REG", False)
            + flop("FALL", False).replace('clocked_on : "CLK"', 'clocked_on : "!CLK"').replace("rising", "falling")
            + flop("SCAN", True) + "}")


def netlist(scans=1):
    links = [f"q{i}" for i in range(scans - 1)]
    signals = ["mode", *links, "tdo"]
    chain = ["wire " + ", ".join(links) + ";"] if links else []
    for i in range(scans):
        chain.append(f"SCAN s{i} (.CLK(clock),.D(mode),.SCD({signals[i]}),.SCE(enable),.Q({signals[i+1]}));")
    scan_rows = "\n  ".join(chain)
    return rf"""module pads(gpio,tck,tms,tdi,tdo,oe);
  inout [13:0] gpio;
  output tck,tms,tdi;
  input tdo,oe;
  RX \area1_gpio_pad[9]  (.PAD(gpio[9]),.IN(tck));
  RX \area1_gpio_pad[10]  (.PAD(gpio[10]),.IN(tms));
  RX \area1_gpio_pad[11]  (.PAD(gpio[11]),.IN(tdi));
  TX \area1_gpio_pad[13]  (.OUT(tdo),.OE_N(oe),.SLOW(1'b0),.PAD(gpio[13]));
endmodule
module wrapper(tck,tms,tdi,tdo,oe);
  input tck,tms,tdi;
  output tdo,oe;
  wire gated,clock,mode,enable;
  REG sift_jtag_tms (.CLK(tck),.D(tms),.Q(oe));
  REG sift_jtag_tdi (.CLK(tck),.D(tdi),.Q(mode));
  FALL sift_jtag_en (.CLK(tck),.D(mode),.Q(enable));
  GATE sift_jtag_41 (.A(tck),.B(enable),.X(gated));
  MUX sift_jtag_scan_clkmux_0 (.A1(gated),.S(enable),.X(clock));
  {scan_rows}
endmodule
module caravel_openframe(gpio,resetb);
  inout [13:0] gpio;
  input resetb;
  wire tck,tms,tdi,tdo,oe;
  pads padframe (.gpio(gpio),.tck(tck),.tms(tms),.tdi(tdi),.tdo(tdo),.oe(oe));
  wrapper user_project (.tck(tck),.tms(tms),.tdi(tdi),.tdo(tdo),.oe(oe));
endmodule
"""


def spef(scans=1):
    text = """*SPEF "IEEE 1481-1998"
*DESIGN "caravel_openframe"
*DATE "test"
*VENDOR "test"
*PROGRAM "test"
*VERSION "1"
*DESIGN_FLOW "PIN_CAP NONE"
*DIVIDER /
*DELIMITER :
*BUS_DELIMITER [ ]
*T_UNIT 1 NS
*C_UNIT 1 PF
*R_UNIT 1 OHM
*L_UNIT 1 HENRY
"""
    u, p = "user_project/", "padframe/area1_gpio_pad"
    connections = {
        "gpio[9]": ["gpio[9]", p+"[9]:PAD"], "gpio[10]": ["gpio[10]", p+"[10]:PAD"],
        "gpio[11]": ["gpio[11]", p+"[11]:PAD"], "gpio[13]": [p+"[13]:PAD", "gpio[13]"],
        "tck": [p+"[9]:IN", u+"sift_jtag_tms:CLK", u+"sift_jtag_tdi:CLK", u+"sift_jtag_en:CLK", u+"sift_jtag_41:A"],
        "tdi": [p+"[11]:IN", u+"sift_jtag_tdi:D"], "tms": [p+"[10]:IN", u+"sift_jtag_tms:D"],
        "oe": [u+"sift_jtag_tms:Q", p+"[13]:OE_N"], "tdo": [u+f"s{scans-1}:Q", p+"[13]:OUT"],
        u+"mode": [u+"sift_jtag_tdi:Q", u+"sift_jtag_en:D", u+"s0:D", u+"s0:SCD"],
        u+"enable": [u+"sift_jtag_en:Q", u+"sift_jtag_41:B", u+"sift_jtag_scan_clkmux_0:S", u+"s0:SCE"],
        u+"gated": [u+"sift_jtag_41:X", u+"sift_jtag_scan_clkmux_0:A1"],
        u+"clock": [u+"sift_jtag_scan_clkmux_0:X", u+"s0:CLK"],
    }
    for i in range(1, scans):
        for net, pin in (("mode", "D"), ("enable", "SCE"), ("clock", "CLK")):
            connections[u+net].append(u+f"s{i}:{pin}")
        connections[u+f"q{i-1}"] = [u+f"s{i-1}:Q", u+f"s{i}:SCD"]
    for net, pins in connections.items():
        text += f"*D_NET {net} {0.01*len(pins):g}\n*CONN\n"
        for i, pin in enumerate(pins):
            text += (f"*I {pin} {'I' if i else 'O'}\n" if ":" in pin else f"*P {pin} B\n")
        text += "*CAP\n" + "".join(f"{i} {pin} 0.01\n" for i, pin in enumerate(pins, 1))
        text += "*RES\n" + "".join(f"{i} {pins[0]} {pin} 15\n" for i, pin in enumerate(pins[1:], 1))
        text += "*END\n"
    return text


def write(root):
    for name, content in [("demo.lib", library()), ("std.lib", standard()), ("chip.v", netlist()),
                          ("chip.spef", spef())]:
        (Path(root) / name).write_text(content)
