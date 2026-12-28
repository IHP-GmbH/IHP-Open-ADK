# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 IHP GmbH
"""carrier_bumps -- the interposer's side of a 3Dblox export.

``chiplet2dbx`` writes the bumps of the dies. OpenROAD's ``check_3dblox``
compares them with something only when the interposer has bumps as well and
every bump is on a net. This module writes that other side from two files:

- the pillar manifest (``<gds-stem>.pillars.json``): where each Cu pillar or
  solder bump was drawn, and for which pad of which die;
- the assembly's ``netlist:`` block: the net of that pad.

Three things come out: the rows of the interposer's bump map, a system top in
Verilog and a Tcl file that runs the check.

What the target does with them, as read in its source:

- Nets are taken from the Verilog only, through one port per bump, so each
  bump gets a port of its own. A pad and a pillar are compared when both have
  the same position to the database unit; a pad without a pillar at its place
  is passed over without a message.
- The alignment-marker check reports every marker without a counterpart
  within a tolerance. It is made for alignment marks and is off until it is
  given a rule. The Tcl file gives one for each connection method, die bump
  against interposer bump, so a pad without a pillar is reported too.

An interposer bump is on the net the design gives the pad it was made for. The
check therefore sees a die or a pad in the wrong place. It does not see a wrong
or an open wire on the interposer; assembly LVS does.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Sequence

#: How far (um) a die bump may lie from its interposer bump: the default
#: tolerance of checks/pads_vs_pillars.py. The target measures it as the sum
#: of the x and the y distance.
MARKER_TOLERANCE_UM = 1.0

#: Words a Verilog reader does not take as a name.
_VERILOG_WORDS = frozenset(
    "always assign begin buf case else end endcase endfunction endmodule "
    "endtask for function if initial inout input integer module negedge not "
    "or and nand nor xor xnor output parameter posedge reg supply0 supply1 "
    "task tri wand while wire wor".split())


class ExportError(ValueError):
    """Raised when the assembly cannot be exported faithfully."""


def identifiers(names: Sequence[str]) -> List[str]:
    """One Verilog identifier per name, all different, in the given order."""
    taken: set = set()
    result = []
    for name in names:
        base = re.sub(r"[^A-Za-z0-9_]", "_", name)
        if not re.match(r"[A-Za-z_]", base) or base in _VERILOG_WORDS:
            base = "_" + base
        candidate, count = base, 1
        while candidate in taken:
            count += 1
            candidate = "%s_%d" % (base, count)
        taken.add(candidate)
        result.append(candidate)
    return result


def with_netlist(assembly: Dict[str, Any], design: Dict[str, Any]
                 ) -> Dict[str, Any]:
    """The assembly with the ``netlist:`` block of the design it was made
    from. The finished .chiplet of a KiCad export carries none."""
    if assembly.get("netlist"):
        raise ExportError("the assembly has a netlist of its own; leave "
                          "--netlist out")
    if not (design.get("netlist") or {}).get("nets"):
        raise ExportError("the file given with --netlist has no netlist")

    def dies(doc):
        return {str(c.get("id")): c.get("top_cell")
                for c in doc.get("components") or [] if c.get("type") == "die"}

    if dies(assembly) != dies(design):
        raise ExportError(
            "the file given with --netlist describes another assembly: its "
            "dies are %s, the assembly's are %s" % tuple(
                ", ".join("%s (%s)" % die for die in sorted(dies(doc).items()))
                for doc in (design, assembly)))
    return dict(assembly, netlist=design["netlist"])


def carrier_rows(pillars: Sequence[Dict[str, Any]], corner: Sequence[float],
                 die_pins: Dict[str, Any], die_ids: Sequence[str],
                 nets_of: Callable[[str], Dict[str, str]]
                 ) -> List[Dict[str, Any]]:
    """The interposer's bump rows, relative to its lower-left ``corner``.

    ``pillars`` are the entries of a pillar manifest, ``nets_of(die)`` maps the
    pin names of a die to nets. Each die with pillars needs its pin list, for
    otherwise its pillars would have nothing to be compared with."""
    if not pillars:
        raise ExportError("the pillar manifest has no pillars")
    refs = {pillar["device_ref"] for pillar in pillars}
    unknown = refs - set(die_ids)
    if unknown:
        raise ExportError(
            "the pillar manifest has pillars of %s, which the assembly does "
            "not have; it belongs to another assembly"
            % ", ".join(sorted(unknown)))
    without = refs - set(die_pins)
    if without:
        raise ExportError(
            "no pin list for %s, which the pillar manifest has pillars of; "
            "add %s" % (", ".join(sorted(without)), " ".join(
                "--pins %s=PINS_JSON" % ref for ref in sorted(without))))
    nets = {ref: nets_of(ref) for ref in refs}
    names = identifiers(["%s_%s" % (p["device_ref"], p["pin_name"])
                         for p in pillars])
    return [{
        "name": name,
        "method": pillar["method"],
        "x": pillar["x_um"] - corner[0],
        "y": pillar["y_um"] - corner[1],
        "net": nets[pillar["device_ref"]].get(pillar["pin_name"], "-"),
    } for name, pillar in zip(names, pillars)]


def give_each_bump_a_port(rows: List[Dict[str, Any]]) -> None:
    """Set the ``port`` of every row: its own when it is on a net, else none."""
    for row, port in zip(rows, identifiers([row["name"] for row in rows])):
        row["port"] = port if row["net"] != "-" else "-"


def render_top_verilog(model: Dict[str, Any]) -> str:
    """The system top: an empty module per ChipletDef and one instance per
    chiplet, each port on the net of its bump."""
    for inst in model["instances"]:
        if identifiers([inst["name"]]) != [inst["name"]]:
            raise ExportError(
                "component id %r cannot be used in the Verilog system top; use "
                "only letters, digits and _, do not start with a digit, and "
                "do not use a Verilog keyword" % inst["name"])
    defs = model["defs"]
    bumps = {name: [row for row in (entry.get("bump") or {}).get("rows", [])
                    if row["net"] != "-"] for name, entry in defs.items()}
    # The top module keeps its name; the others are found by instance.
    modules = dict(zip(defs, identifiers([model["top_module"]] + list(defs))[1:]))
    names = sorted({row["net"] for rows in bumps.values() for row in rows})
    # Wires and instances share one name space.
    instances = [inst["name"] for inst in model["instances"]]
    wires = dict(zip(names, identifiers(instances + names)[len(instances):]))

    lines = ["// System top of %s.chiplet, written by chiplet2dbx (ADK); "
             "regenerate, do not edit." % model["name"]]
    for name in defs:
        ports = [row["port"] for row in bumps[name]]
        lines.append("module %s (%s);" % (modules[name], ", ".join(ports)))
        lines += ["  inout %s;" % port for port in ports]
        lines += ["endmodule", ""]
    lines.append("module %s ();" % model["top_module"])
    lines += ["  wire %s;" % wires[name] for name in names]
    for inst in model["instances"]:
        rows = bumps[inst["reference"]]
        lines.append("  %s %s (" % (modules[inst["reference"]], inst["name"]))
        lines.append(",\n".join("    .%s(%s)" % (row["port"], wires[row["net"]])
                                for row in rows))
        lines.append("  );")
    lines.append("endmodule")
    return "\n".join(lines) + "\n"


def render_check_tcl(model: Dict[str, Any], dbx_filename: str,
                     carrier_def: str) -> str:
    """The commands that read the export and check it, bumps included."""
    carrier = model["defs"][carrier_def]["bump"]["macros"]
    pairs = sorted({(cell, carrier[method][1])
                    for name, entry in model["defs"].items()
                    if name != carrier_def and entry.get("bump")
                    for method, (_, cell) in entry["bump"]["macros"].items()
                    if method in carrier})
    lines = ["# Run in this directory: openroad -exit <this file>",
             "read_3dbx {%s}" % dbx_filename,
             "# Every die bump needs an interposer bump at its place, and the "
             "other way round."]
    lines += ["add_3dblox_alignment_marker_rule -master_a %s -master_b %s "
              "-tolerance %s" % (die, own, MARKER_TOLERANCE_UM)
              for die, own in pairs]
    lines.append("check_3dblox")
    return "\n".join(lines) + "\n"
