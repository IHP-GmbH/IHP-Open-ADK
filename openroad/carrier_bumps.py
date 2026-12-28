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

``read_3dbx`` runs the net check itself, before there is a rule, so the script
prints each of its warnings twice. A pillar the exporter moved off its pad to
keep a spacing is reported as one without a counterpart.

An interposer bump is on the net the design gives the pad it was made for. The
check therefore sees a die or a pad in the wrong place. It does not see a wrong
or an open wire on the interposer; assembly LVS does.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Sequence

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


def distinct(names: Sequence[str]) -> List[str]:
    """The names in order, a repeated one with the next free ``_<n>``."""
    taken: set = set()
    result = []
    for base in names:
        candidate, count = base, 1
        while candidate in taken:
            count += 1
            candidate = "%s_%d" % (base, count)
        taken.add(candidate)
        result.append(candidate)
    return result


def identifiers(names: Sequence[str]) -> List[str]:
    """One Verilog identifier per name, all different, in the given order."""
    bases = []
    for name in names:
        base = re.sub(r"[^A-Za-z0-9_]", "_", name)
        if not re.match(r"[A-Za-z_]", base) or base in _VERILOG_WORDS:
            base = "_" + base
        bases.append(base)
    return distinct(bases)


def with_netlist(assembly: Dict[str, Any], design: Dict[str, Any],
                 path: Any) -> Dict[str, Any]:
    """The assembly with the ``netlist:`` block of the design it was made
    from, read from ``path``. The finished .chiplet of a KiCad export carries
    none."""
    if assembly.get("netlist"):
        raise ExportError("the assembly has a netlist of its own; leave "
                          "--netlist out")
    if not (design.get("netlist") or {}).get("nets"):
        raise ExportError("%s, given with --netlist, has no netlist" % path)

    def dies(doc):
        return {str(c.get("id")): c.get("top_cell")
                for c in doc.get("components") or [] if c.get("type") == "die"}

    if dies(assembly) != dies(design):
        raise ExportError(
            "%s, given with --netlist, describes another assembly: its dies "
            "are %s, the assembly's are %s" % ((path,) + tuple(
                ", ".join("%s (%s)" % die for die in sorted(dies(doc).items()))
                for doc in (design, assembly))))
    return dict(assembly, netlist=design["netlist"])


def _check_die(die: Dict[str, Any], methods: set, pillar_pins: set,
               pins: Any, nets: Dict[str, str]) -> None:
    """Refuse a die the check would pass over: OpenROAD says nothing about a
    pad or a pillar it was given no counterpart, no net or no rule for."""
    ref, connection = str(die["id"]), str(die.get("connection"))
    if not methods:
        raise ExportError(
            "the pillar manifest has no pillars of %s; it belongs to another "
            "assembly, or was written before this die was added" % ref)
    if pins is None:
        raise ExportError(
            "no pin list for %s, which the pillar manifest has pillars of; "
            "add --pins %s=PINS_JSON" % (ref, ref))
    if methods != {connection}:
        raise ExportError(
            "%s is mounted with %s, but the pillar manifest gives it pillars of "
            "%s" % (ref, connection, ", ".join(sorted(methods))))
    pads = {pin["name"] for pin in pins}
    for names, source in ((pillar_pins, "pillar manifest"), (set(nets), "netlist")):
        unknown = sorted(names - pads)
        if unknown:
            raise ExportError(
                "the %s names %d pad(s) of %s that its pin list does not have: "
                "%s" % (source, len(unknown), ref, ", ".join(
                    repr(name) for name in unknown[:5])))


def carrier_rows(assembly: Dict[str, Any], pillars: Sequence[Dict[str, Any]],
                 instances: Sequence[Dict[str, Any]], die_pins: Dict[str, Any],
                 die_nets: Dict[str, Dict[str, str]]) -> List[Dict[str, Any]]:
    """The interposer's bump rows, relative to its lower-left corner.

    ``pillars`` are the entries of a pillar manifest, ``instances`` the
    model's, the interposer first, and ``die_nets`` maps each die's pin names
    to nets. Every flipped die takes part, and every other die that has
    pillars or a pin list."""
    if not (assembly.get("netlist") or {}).get("nets"):
        raise ExportError(
            "the assembly has no netlist, so no bump would be on a net; give "
            "the design it was made from with --netlist")
    if not pillars:
        raise ExportError("the list of pillars is empty")
    dies = {str(c["id"]): c for c in assembly["components"]
            if str(c.get("id")) in die_nets}
    refs = {pillar["device_ref"] for pillar in pillars}
    unknown = refs - set(dies)
    if unknown:
        raise ExportError(
            "the pillar manifest has pillars of %s, which the assembly does "
            "not have; it belongs to another assembly"
            % ", ".join(sorted(unknown)))
    flipped = {i["name"] for i in instances if i["orient"].startswith("MZ")}
    for ref in sorted(refs | flipped | set(die_pins)):
        own = [pillar for pillar in pillars if pillar["device_ref"] == ref]
        _check_die(dies[ref], {p["method"] for p in own},
                   {p["pin_name"] for p in own}, die_pins.get(ref), die_nets[ref])
    corner = instances[0]["loc"]
    names = identifiers(["%s_%s" % (p["device_ref"], p["pin_name"])
                         for p in pillars])
    return [{
        "name": name,
        "method": pillar["method"],
        "x": pillar["x_um"] - corner[0],
        "y": pillar["y_um"] - corner[1],
        "net": die_nets[pillar["device_ref"]].get(pillar["pin_name"], "-"),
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


def _points(model: Dict[str, Any], inst: Dict[str, Any]) -> List[tuple]:
    """Where the target puts an instance's bumps, in database units. A flip
    leaves x and y as they are in the bump map."""
    entry, dbu = model["defs"][inst["reference"]], model["precision"]
    width, height = entry["width"], entry["height"]
    turn = {"0": lambda x, y: (x, y), "90": lambda x, y: (height - y, x),
            "180": lambda x, y: (width - x, height - y),
            "270": lambda x, y: (y, width - x)}
    quarter = re.search(r"R(\d+)$", inst["orient"])
    turned = turn[quarter.group(1) if quarter else "0"]
    return [tuple(round(corner * dbu) + round(offset * dbu) for corner, offset
                  in zip(inst["loc"], turned(row["x"], row["y"])))
            for row in (entry.get("bump") or {}).get("rows", [])]


def render_check_tcl(model: Dict[str, Any], dbx_filename: str) -> str:
    """The commands that read the export and check it, bumps included."""
    carrier, *dies = model["instances"]
    own = model["defs"][carrier["reference"]]["bump"]["macros"]
    pairs = sorted({(cell, own[method][1]) for die in dies
                    for method, (_, cell) in (model["defs"][die["reference"]].get(
                        "bump") or {"macros": {}})["macros"].items()})
    pillars = set(_points(model, carrier))
    pads = [point for die in dies for point in _points(model, die)]
    lines = ["# Run in this directory: openroad -exit <this file>",
             "read_3dbx {%s}" % dbx_filename,
             "# Every die bump needs an interposer bump at its place, and the "
             "other way round.",
             "# Uses OpenROAD's alignment-marker rule, set here for bumps. Its "
             "own net check compares",
             "# only bumps that stand on the same point."]
    lines += ["add_3dblox_alignment_marker_rule -master_a %s -master_b %s "
              "-tolerance %s" % (die, bump, MARKER_TOLERANCE_UM)
              for die, bump in pairs]
    lines += ["check_3dblox",
              'puts "Nets compared at %d of %d die bumps: those with an '
              'interposer bump on the same point."'
              % (sum(point in pillars for point in pads), len(pads))]
    return "\n".join(lines) + "\n"
