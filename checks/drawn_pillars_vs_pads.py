# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 IHP GmbH
"""drawn_pillars_vs_pads -- compare the drawn pillars of an assembly with its pads.

A die stands on Cu pillars or solder bumps, one on each of its pads. The
assembly GDS holds their drawing, the ``.chiplet`` file says where each die and
so each pad is, and the pillar record written beside the GDS
(``<gds-stem>.pillars.json``) says where the export put them. This check reads
the drawing itself and holds the other two against it. pads_vs_pillars compares
the two records with each other and cannot see what was drawn.

What is read from where:

  - The place of a pad: the die's pad list, put in place by the ``.chiplet`` as
    in pads_vs_pillars, in the frame of dies_vs_placement.
  - The drawn shapes: every layer of the methods registry
    (``interconnect_methods.json``: ``layer_registry`` and ``fab_anchors``), in
    all of the top cell but the recorded dies. A die can draw the same layers
    for its own side of the joint.
  - What one pillar consists of, and its sizes: the method the die names with
    ``connection``, from the same registry.
  - The pillar record gives pin names, and the reason for a pillar that the
    export moved to keep the smallest distance. It is never taken as the place
    where a pillar belongs. A pillar away from every pad goes to the pad the
    record names, or else to one nearer than the method's pitch.

The limit, in x and in y, is half a step of the manufacturing grid, because the
export puts each pillar on that grid, plus one step of the layout's own grid for
the rounding of two centres. ``--grid-um`` gives the manufacturing grid; without
it the layout's own grid counts.

Findings: ``MOVED`` (away from its pad), ``MISSING``, ``EXTRA`` (no pad there, or
a layer the method does not have), ``INCOMPLETE`` (a layer of the method is
missing), ``SIZE``, ``OTHER_PIN`` (the record names another pin there) and
``RECORD`` (the record and the drawing differ).

Exit codes: 0 clean, 1 findings, 2 usage/validation/tooling errors.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, FrozenSet, Iterator, List, Optional, Set, Tuple

CHECKS_DIR = Path(__file__).resolve().parent
if str(CHECKS_DIR) not in sys.path:
    sys.path.insert(0, str(CHECKS_DIR))

# The pad lists, the pad transform and the record's reader are pads_vs_pillars';
# the interposer's corner and the dies' cells are found by dies_vs_placement.
import dies_vs_placement as dvp  # noqa: E402
import pads_vs_pillars as pvp  # noqa: E402

CheckError = pvp.CheckError

#: The newest registry version whose layers and sizes this check has read.
METHODS_SCHEMA_VERSION = "1.2"

PILLAR, SOLDER_BUMP = "pillar", "solder bump"

#: The layer of an anchor that is the opening. Every other one, whatever its
#: name, is as wide as the opening plus twice ``fab_params.<layer>_enclosure_um``.
OPENING = "passiv"
#: The layers that lie on the pad metal. Without a field of their own they take
#: the enclosure of the pad metal, ``tm2_enclosure_um``, which every method has.
ON_THE_PAD_METAL = ("dfpad", "recog")

Layer = Tuple[int, int]


@dataclass(frozen=True)
class Method:
    """One attachment method: its layers with their names and sizes in um."""
    name: str
    kind: str
    bodies: FrozenSet[Layer]
    layers: Dict[Layer, Tuple[str, float]]
    pitch_um: float


@dataclass
class Shape:
    """One merged polygon of a layer; its centre and size in grid steps."""
    layer: Layer
    x: float
    y: float
    width: float
    height: float


@dataclass
class Pad:
    """A die pad where the .chiplet puts it, and the shapes drawn for it.

    Pins of one die at one place are one pad with more than one name. A pad read
    from a layout without labels has none.
    """
    ref: str
    pins: List[str]
    x: float
    y: float
    method: Method
    shapes: Dict[Layer, Shape] = field(default_factory=dict)
    found: bool = False       # it has a finding already

    @property
    def name(self) -> str:
        return ("%s %s" % (self.ref, ", ".join(self.pins))).strip()

    def named_by(self, entry: "Entry") -> bool:
        return entry.ref == self.ref and (entry.pin in self.pins
                                          or not self.pins)


@dataclass
class Entry:
    """One pillar of the record, its place in grid steps."""
    ref: str
    pin: str
    method: str
    x: float
    y: float
    shift: Optional[float]    # how far the export moved it; None: not moved


def _text(layer: Layer) -> str:
    return "%d/%d" % layer


class Registry:
    """The layers and the methods of an interconnect_methods.json."""

    def __init__(self, path):
        self.path = Path(path)
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise CheckError("cannot read the methods registry %s: %s"
                             % (path, exc)) from None
        pvp.cfio.check_contract_version(
            self._get(self.data, "schema_version", None),
            METHODS_SCHEMA_VERSION, name="methods registry")
        self.methods = {name: self._method(name)
                        for name in self._get(self.data, "methods", None)}

    def _get(self, table: Any, key: str, method: Optional[str], where: str = ""):
        if not isinstance(table, dict) or key not in table:
            raise CheckError(
                "the methods registry %s gives no %s%s" % (
                    self.path, where + key,
                    " for the method %s" % method if method else ""))
        return table[key]

    def _size(self, table: Any, key: str, method: str, where: str,
              *, zero: bool = False) -> float:
        value = self._get(table, key, method, where)
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not (value >= 0 if zero else value > 0) or math.isinf(value)):
            raise CheckError(
                "the methods registry %s gives %s%s = %r for the method %s. It "
                "must be %s, in um"
                % (self.path, where, key, value, method,
                   "zero or more" if zero else "a size above zero"))
        return float(value)

    def _enclosure(self, fab: Dict[str, Any], layer: str, method: str,
                   pad_metal: float) -> float:
        """How far a layer of the anchor reaches beyond the opening, in um."""
        if layer == OPENING:
            return 0.0
        key = layer + "_enclosure_um"
        if key in fab:
            return self._size(fab, key, method, "fab_params.", zero=True)
        if layer in ON_THE_PAD_METAL:
            return pad_metal
        raise CheckError(
            "the methods registry %s gives no size for the fab_anchors layer "
            "%s of the method %s. Add fab_params.%s to this method: how far "
            "the layer reaches beyond the opening on each side, in um"
            % (self.path, layer, method, key))

    def _method(self, name: str) -> Method:
        entry = self.data["methods"][name]
        stack = self._get(self._get(entry, "connection_stack", name), "layers",
                          name, "connection_stack.")
        diameters = {self._get(part, "name", name): part for part in stack}
        registry = self._get(self.data, "layer_registry", name)
        bodies = []
        for body in self._get(entry, "layers_3d", name):
            layer = self._get(registry, body, name, "layer_registry.")
            text = "%s/%s" % (self._get(layer, "gds_layer", name, body + "."),
                              self._get(layer, "gds_datatype", name, body + "."))
            bodies.append((self._layer(text, body, name), body, self._size(
                self._get(diameters, body, name, "connection_stack.layers."),
                "diameter", name, body + ".")))
        fab = self._get(entry, "fab_params", name)
        opening = self._size(fab, "passiv_opening_um", name, "fab_params.")
        pad_metal = self._size(fab, "tm2_enclosure_um", name, "fab_params.")
        anchor = self._get(self._get(self.data, "fab_anchors", name),
                           self._get(entry, "fab_anchor", name), name,
                           "fab_anchors.")
        landing = self._get(anchor, "layers", name, "fab_anchors.")
        self._get(landing, OPENING, name, "fab_anchors layer ")     # each has one
        on_the_pad = [
            (self._layer(text, role, name), role,
             opening + 2 * self._enclosure(fab, role, name, pad_metal))
            for role, text in landing.items()]
        layers: Dict[Layer, Tuple[str, float]] = {}
        for layer, role, size in bodies + on_the_pad:
            # What shares a layer is drawn as one shape, the widest.
            if layer not in layers or size > layers[layer][1]:
                layers[layer] = role, size
        copper = any(part.get("material") == "Cu" for part in stack)
        return Method(
            name, PILLAR if copper else SOLDER_BUMP,
            frozenset(layer for layer, *_ in bodies), layers,
            self._size(self._get(entry, "pitch_rules", name), "IXN_pitch", name,
                       "pitch_rules."))

    def _layer(self, text: Any, role: str, method: str) -> Layer:
        try:
            number, datatype = map(int, str(text).split("/"))
        except ValueError:
            raise CheckError(
                "the methods registry %s gives the layer %r for %s of the "
                "method %s. Write it as LAYER/DATATYPE"
                % (self.path, text, role, method)) from None
        return number, datatype

    def of(self, ref: str, name: str) -> Method:
        if name not in self.methods:
            raise CheckError(
                "the method %s of die %s is not in the methods registry %s. It "
                "has: %s" % (name, ref, self.path, ", ".join(sorted(self.methods))))
        return self.methods[name]

    def kind(self, layers: Set[Layer]) -> str:
        """What a drawing on these layers is: a pillar or a solder bump."""
        kinds = {method.kind for method in self.methods.values()
                 if layers & method.layers.keys()}
        return SOLDER_BUMP if kinds == {SOLDER_BUMP} else PILLAR


class Places:
    """Shapes, pads or entries of the record, found by their place."""

    STEP = 1000     # grid steps

    def __init__(self, items=()):
        self.cells: Dict[Tuple[int, int], List[Any]] = {}
        for item in items:
            self.add(item)

    def add(self, item) -> None:
        self.cells.setdefault(self._cell(item.x, item.y), []).append(item)

    def _cell(self, x: float, y: float) -> Tuple[int, int]:
        return math.floor(x / self.STEP), math.floor(y / self.STEP)

    def at(self, x: float, y: float, limit: float) -> Iterator[Any]:
        """The items at most ``limit`` away in x and in y."""
        left, low = self._cell(x - limit, y - limit)
        right, high = self._cell(x + limit, y + limit)
        for i in range(left, right + 1):
            for j in range(low, high + 1):
                for item in self.cells.get((i, j), ()):
                    if abs(item.x - x) <= limit and abs(item.y - y) <= limit:
                        yield item

    def take(self, item) -> None:
        self.cells[self._cell(item.x, item.y)].remove(item)

    def rest(self) -> List[Any]:
        return [item for cell in self.cells.values() for item in cell]


class PillarComparison:
    """The drawn pillars of one assembly GDS against pads and record."""

    def __init__(self, assembly: Dict[str, Any], gds_path, folder,
                 registry: Registry, record: Dict[str, Any],
                 die_pads: Dict[str, List[Dict[str, Any]]],
                 grid_um: Optional[float] = None):
        self.findings: List[Dict[str, Any]] = []
        self.warnings: List[str] = []
        self.registry = registry
        self.drawing = dvp.Comparison(assembly, gds_path, folder)
        self.dbu = self.drawing.layout.dbu
        self.limit = (grid_um or self.dbu) / 2 / self.dbu + 1.0 + 1e-6
        if self.limit >= Places.STEP:
            raise CheckError(
                "--grid-um %g is too coarse for the grid of the assembly GDS, %g "
                "um. Give the manufacturing grid in um, for example 0.005"
                % (grid_um, self.dbu))
        if self.drawing.no_interposer:
            self.warnings.append(
                "the interposer's corner is that of everything drawn beside the "
                "dies, because %s. If every pillar is reported moved by the "
                "same distance, provide this file and run the check again"
                % self.drawing.no_interposer)
        self.record = [
            Entry(e["device_ref"], e["pin_name"], e["method"],
                  e["x_um"] / self.dbu, e["y_um"] / self.dbu,
                  e["auto_resolve_shift_um"] / self.dbu
                  if e.get("moved_by_auto_resolve") is True
                  and e.get("auto_resolve_shift_um") is not None else None)
            for e in record["pillars"]]
        self.recorded = Places(self.record)
        self.pads = self._pads_in_place(assembly.get("components") or [], die_pads)
        self.pad_places = Places(self.pads)
        self.places = self._drawn_shapes()
        self.drawn = 0

    def _pads_in_place(self, components, die_pads) -> List[Pad]:
        dies = {str(c.get("id")): c for c in components if c.get("type") == "die"}
        unknown = sorted(set(die_pads) - set(dies))
        if unknown:
            raise CheckError(
                "a pad list was given for %s, and the .chiplet has no such die. "
                "It has: %s" % (", ".join(unknown), ", ".join(sorted(dies))))
        pads: List[Pad] = []
        for ref, die in dies.items():
            if not die.get("connection"):
                continue
            method = self.registry.of(ref, die["connection"])
            if ref not in die_pads:
                raise CheckError(
                    "die %s has the connection %s and no pad list. Give one with "
                    "--pins %s=FILE, or --gds-pads %s"
                    % (ref, method.name, ref, ref))
            of_die = Places()
            for pin in pvp.transform_pads(die, die_pads[ref]):
                x, y = pin["x_um"] / self.dbu, pin["y_um"] / self.dbu
                pad = next(of_die.at(x, y, 0.5), None)
                if not pad:
                    pad = Pad(ref, [], x, y, method)
                    of_die.add(pad)
                if pin["name"]:
                    pad.pins.append(pin["name"])
            pads += of_die.rest()
        return pads

    def _drawn_shapes(self) -> Dict[Layer, Places]:
        """The shapes of every registry layer outside the recorded dies."""
        kdb, layout, top = self.drawing.kdb, self.drawing.layout, self.drawing.top
        origin = self.drawing.origin
        instances = [i for i in top.each_inst()
                     if not any(die.owns(i.cell.name) for die in self.drawing.dies)]
        places = {}
        for layer in {l for m in self.registry.methods.values() for l in m.layers}:
            index = layout.find_layer(*layer)
            region = kdb.Region()
            if index is not None:
                region.insert(top.shapes(index))
                for instance in instances:
                    if instance.cell.bbox(index).empty():
                        continue
                    shapes = dvp._region(kdb, instance.cell, index)
                    for trans in instance.cell_inst.each_cplx_trans():
                        region += shapes.transformed(trans)
            boxes = [polygon.bbox() for polygon in region.merged().each()]
            places[layer] = Places([
                Shape(layer, (b.left + b.right) / 2 - origin.x,
                      (b.bottom + b.top) / 2 - origin.y, b.width(), b.height())
                for b in boxes])
        return places

    # Words. Coordinates in a finding are um in the frame of the .chiplet.

    def _um(self, x: float, y: float) -> str:
        return "(%.3f, %.3f) um" % (x * self.dbu, y * self.dbu)

    def _found(self, kind: str, where: str, message: str) -> None:
        self.findings.append(pvp._finding(kind, where, message))

    def _of_pad(self, kind: str, pad: Pad, message: str) -> None:
        pad.found = True
        self._found(kind, pad.name, message)

    # The comparison.

    def run(self) -> None:
        for pad in self.pads:
            for layer in pad.method.layers:
                shape = next(self.places[layer].at(pad.x, pad.y, self.limit), None)
                if shape:
                    self._give(pad, shape)
        for pad in self.pads:
            if pad.shapes:
                self._find_shifted_layers(pad)
        self._pair_the_rest([pad for pad in self.pads if not pad.shapes])
        for pad in self.pads:
            if pad.shapes:
                self._compare_layers(pad)
        self._report_extra(self._groups())
        self._compare_record()

    def _give(self, pad: Pad, shape: Shape) -> None:
        pad.shapes[shape.layer] = shape
        self.places[shape.layer].take(shape)

    def _find_shifted_layers(self, pad: Pad) -> None:
        """A single layer that is drawn beside the others of its pillar."""
        for layer, (name, size) in pad.method.layers.items():
            if layer in pad.shapes:
                continue
            near = min(self.places[layer].at(pad.x, pad.y, size / self.dbu / 2),
                       default=None,
                       key=lambda s: math.hypot(s.x - pad.x, s.y - pad.y))
            if near:
                self._give(pad, near)
                self._moved(pad, near, "the shape on layer %s (%s)"
                            % (_text(layer), name))

    def _moved(self, pad: Pad, shape: Shape, what: str) -> None:
        self._of_pad(
            "MOVED", pad,
            "%s is drawn at %s. The die pad is at %s, %.3f um away. At most %g "
            "um in x and in y is allowed"
            % (what, self._um(shape.x, shape.y), self._um(pad.x, pad.y),
               math.hypot(shape.x - pad.x, shape.y - pad.y) * self.dbu,
               round(self.limit * self.dbu, 6)))

    def _groups(self) -> List[List[Shape]]:
        """The shapes no pad has, those on one centre together."""
        rest = [shape for places in self.places.values() for shape in places.rest()]
        rest.sort(key=lambda s: (s.x, s.y, s.layer))
        groups, seeds = [], Places()
        by_seed: Dict[int, List[Shape]] = {}
        for shape in rest:
            seed = next(seeds.at(shape.x, shape.y, self.limit), None)
            if seed is None:
                seeds.add(shape)
                by_seed[id(shape)] = group = []
                groups.append(group)
            else:
                group = by_seed[id(seed)]
            group.append(shape)
        return groups

    def _pair_the_rest(self, pads: List[Pad]) -> None:
        """Pads with nothing drawn at their place: the pillar moved, or none."""
        groups = self._groups()
        pairs = []
        for i, pad in enumerate(pads):
            for j, group in enumerate(groups):
                if not {s.layer for s in group} & pad.method.layers.keys():
                    continue
                x, y = group[0].x, group[0].y
                far = math.hypot(x - pad.x, y - pad.y)
                named = any(pad.named_by(entry)
                            for entry in self.recorded.at(x, y, self.limit))
                if named or far < pad.method.pitch_um / self.dbu:
                    pairs.append((not named, far, i, j))
        taken: Set[int] = set()
        for _, _, i, j in sorted(pairs):
            if pads[i].shapes or j in taken:
                continue
            taken.add(j)
            for shape in groups[j]:
                if shape.layer in pads[i].method.layers:
                    self._give(pads[i], shape)
            self._judge_shift(pads[i])
        for pad in pads:
            if not pad.shapes:
                self._of_pad("MISSING", pad, "no %s is drawn at the die pad, %s"
                             % (pad.method.kind, self._um(pad.x, pad.y)))

    def _judge_shift(self, pad: Pad) -> None:
        """A shift the export recorded is a warning, any other a finding."""
        shape = next(iter(pad.shapes.values()))
        drawn = math.hypot(shape.x - pad.x, shape.y - pad.y)
        for entry in self.recorded.at(shape.x, shape.y, self.limit):
            if (pad.named_by(entry) and entry.shift is not None
                    and abs(drawn - entry.shift) <= math.hypot(self.limit,
                                                               self.limit)):
                pin = ", pin " + ", ".join(pad.pins) if pad.pins else ""
                self.warnings.append(
                    "die %s%s: the export moved this %s by %.3f um from its "
                    "die pad to keep the smallest distance between %ss"
                    % (pad.ref, pin, pad.method.kind,
                       entry.shift * self.dbu, pad.method.kind))
                return
        self._moved(pad, shape, "the %s" % pad.method.kind)

    def _compare_layers(self, pad: Pad) -> None:
        place = next(iter(pad.shapes.values()))
        for layer, (name, size) in pad.method.layers.items():
            shape = pad.shapes.get(layer)
            if shape is None:
                self._of_pad(
                    "INCOMPLETE", pad,
                    "the %s at %s has no shape on layer %s (%s). The method %s "
                    "needs one" % (pad.method.kind, self._um(place.x, place.y),
                                   _text(layer), name, pad.method.name))
            elif max(abs(shape.width - size / self.dbu),
                     abs(shape.height - size / self.dbu)) > 2 * self.limit:
                self._of_pad(
                    "SIZE", pad,
                    "the shape on layer %s (%s) at %s is %.3f by %.3f um. The "
                    "method %s asks for %.3f um"
                    % (_text(layer), name, self._um(shape.x, shape.y),
                       shape.width * self.dbu, shape.height * self.dbu,
                       pad.method.name, size))

    def _report_extra(self, groups: List[List[Shape]]) -> None:
        bodies = {l for m in self.registry.methods.values() for l in m.bodies}
        with_pads = {pad.ref for pad in self.pads}
        self.drawn = sum(bool(pad.shapes) for pad in self.pads)
        for group in groups:
            layers, first = {shape.layer for shape in group}, group[0]
            pad = next(self.pad_places.at(first.x, first.y, self.limit), None)
            if pad:
                for layer in sorted(layers):
                    self._of_pad(
                        "EXTRA", pad,
                        "a shape on layer %s is drawn at %s. The method %s has "
                        "none there" % (_text(layer), self._um(first.x, first.y),
                                        pad.method.name))
                continue
            ref = self._die_over(first)
            if not ref:
                why = ", and no die has a pad there"
            elif ref in with_pads:
                why = " under this die, and the die has no pad there"
            else:
                why = (" under this die, and the .chiplet names no attachment "
                       "method for this die")
            if layers & bodies:
                self.drawn += 1
                what = ["a " + self.registry.kind(layers)]
            else:
                what = ["a shape on layer " + _text(l) for l in sorted(layers)]
            for each in what:
                self._found("EXTRA", ref or "-", "%s is drawn at %s%s"
                            % (each, self._um(first.x, first.y), why))

    def _die_over(self, shape: Shape) -> Optional[str]:
        origin = self.drawing.origin
        point = self.drawing.kdb.Point(round(shape.x + origin.x),
                                       round(shape.y + origin.y))
        for drawn in self.drawing.free:
            if drawn.cell.bbox().transformed(drawn.trans).contains(point):
                for die in self.drawing.dies:
                    if die.owns(drawn.name):
                        return die.ref
        return None

    def _compare_record(self) -> None:
        """The record against the drawing; a pin is not reported twice."""
        reported = {(pad.ref, pin) for pad in self.pads if pad.found
                    for pin in pad.pins}
        placed = set()
        for pad in self.pads:
            if not pad.shapes:
                continue
            shape = next(iter(pad.shapes.values()))
            entries = list(self.recorded.at(shape.x, shape.y, self.limit))
            placed |= {id(entry) for entry in entries}
            if pad.found:
                continue
            where, kind = self._um(shape.x, shape.y), pad.method.kind
            if not entries:
                self._of_pad("RECORD", pad, "the %s at %s is not in the pillar "
                             "record" % (kind, where))
            for entry in entries:
                if not pad.named_by(entry):
                    self._of_pad(
                        "OTHER_PIN", pad,
                        "the pillar record names the %s at %s %s %s"
                        % (kind, where, entry.ref, entry.pin))
                elif entry.method != pad.method.name:
                    self._of_pad(
                        "RECORD", pad,
                        "the pillar record gives the method %s, and the .chiplet "
                        "gives %s" % (entry.method, pad.method.name))
        for entry in self.record:
            pin = entry.ref, entry.pin
            if id(entry) in placed or pin in reported:
                continue
            self._found(
                "RECORD", "%s %s" % pin,
                "the pillar record puts a %s at %s, and no die pad has one "
                "drawn there"
                % (self.registry.methods[entry.method].kind
                   if entry.method in self.registry.methods else PILLAR,
                   self._um(entry.x, entry.y)))

    @property
    def kinds(self) -> str:
        return " or ".join(sorted({pad.method.kind for pad in self.pads})) or PILLAR


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Compare the pillars and solder bumps drawn in a finished "
                    "assembly GDS with the die pads and with the pillar record.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Example:\n"
               "  python checks/drawn_pillars_vs_pads.py --chiplet demo.chiplet \\\n"
               "      --gds layout/demo_complete.gds \\\n"
               "      --pillars layout/demo_complete.pillars.json \\\n"
               "      --methods interconnect_methods.json --grid-um 0.005 \\\n"
               "      --pins U1=chiplets/die_a.pins.json --gds-pads U2\n")
    parser.add_argument("--chiplet", required=True,
                        help="finished .chiplet file (the places of the dies)")
    parser.add_argument("--gds", required=True,
                        help="assembly GDS, the interposer with its dies")
    parser.add_argument("--pillars", required=True,
                        help="pillar record (<gds-stem>.pillars.json)")
    parser.add_argument("--methods", required=True,
                        help="methods registry (interconnect_methods.json): the "
                             "layers and sizes of each attachment method")
    parser.add_argument("--pins", action="append", default=[],
                        metavar="REF=PINS_JSON",
                        help="pad list of a die (gds_to_kicad *.pins.json), in "
                             "the die's own frame; repeatable")
    parser.add_argument("--gds-pads", action="append", default=[],
                        metavar="REF", dest="gds_pads",
                        help="take the pads of this die from its layout file "
                             "(layers in config/chiplet_pads.json); repeatable")
    parser.add_argument("--grid-um", default=None, metavar="UM",
                        help="manufacturing grid of the interposer in um; "
                             "default: the grid of the assembly GDS")
    return parser.parse_args(argv)


def _grid(text: Optional[str]) -> Optional[float]:
    if text is None:
        return None
    try:
        value = float(text)
    except ValueError:
        value = 0.0
    if not (value > 0 and math.isfinite(value)):
        raise CheckError("--grid-um must be a number above zero, not %s" % text)
    return value


def main(argv=None) -> int:
    args = parse_args(argv)
    # As in the two checks beside this one: exit 1 is reached only by the return
    # at the end, and every failure of the tool itself ends in exit 2.
    try:
        chiplet = Path(args.chiplet).resolve()
        assembly = pvp.load_chiplet(chiplet)
        comparison = PillarComparison(
            assembly, args.gds, chiplet.parent, Registry(args.methods),
            pvp.load_pillar_manifest(args.pillars),
            pvp._gather_die_pads(assembly, chiplet, args.pins, args.gds_pads),
            _grid(args.grid_um))
        comparison.run()
        findings, warnings = comparison.findings, comparison.warnings
        for warning in warnings:
            print("WARNING: %s." % warning, file=sys.stderr)
        for finding in findings:
            print("%s [%s]: %s." % (finding["type"], finding["device_ref"],
                                    finding["message"]))
        if findings:
            print("The drawing, the die pads and the pillar record must agree. "
                  "Write the assembly GDS again from this .chiplet, or correct "
                  "the .chiplet or the pin list.")
        print("drawn_pillars_vs_pads: %d finding(s), %d warning(s), %d die "
              "pad(s), %d drawn %s(s): %s"
              % (len(findings), len(warnings), len(comparison.pads),
                 comparison.drawn, comparison.kinds,
                 "FAILED" if findings else "PASSED"))
        return 1 if findings else 0
    except (pvp.cfio.ChipletFormatError, pvp.chiplet2dbx.ExportError,
            CheckError, OSError) as exc:
        print("drawn_pillars_vs_pads: error: %s." % str(exc).rstrip("."),
              file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc(file=sys.stderr)
        print("drawn_pillars_vs_pads: error: unexpected failure: %s" % exc,
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
