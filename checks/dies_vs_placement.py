# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 IHP GmbH
"""dies_vs_placement -- compare the drawn dies of an assembly with their record.

The ``.chiplet`` file of a finished assembly records where each die stands.
The assembly GDS holds the drawing of each die. This check reads both files
and reports a die that is drawn at another place, turned or mirrored in
another way, missing, or drawn without a record. It reads the layout itself
and none of the manifests written next to it.

Frame. A ``.chiplet`` position counts from the lower-left corner of the
interposer's own bounding box. That corner is taken from the assembly GDS as
the bounding box of the top cell without its dies. The recorded place of a
die is ``position + R(rotation.z) * M``, with ``M`` the x-mirror of a
``flip_chip`` die, as in pads_vs_pillars. Like that check, this one reads
only dies with ``anchor: gds_origin``.

Which cell is which die. Each die is one instance in the top cell, and its
cell is named ``<die id>_<layout file name without extension>``. A cell with
the ending ``_flipped`` holds the die's shapes already mirrored and turned,
so its instance carries only the place. The layout file is
``metadata.assembly_view_layout`` when the die has that key, else ``layout``.

What is compared:

  - Always: the instance. Its place must be the recorded one on the layout's
    grid, and its turn and mirror the recorded ones.
  - When the die's layout file is there: the shapes inside the cell, so
    that a wrong turn or mirror of the shapes is seen too. Every layer is
    compared by its bounding box, and every layer with at most
    ``MAX_SHAPES`` shapes also shape by shape. Labels count only as part of
    their layer's box. At a turn that is not a quarter turn the boxes are not
    compared, only the shapes.
  - When the interposer's layout file is there: the cells of the top cell
    that are neither the interposer's nor a recorded die's are reported.

A layout file that is not there is not an error. A warning then says what was
not compared.

Findings: ``MOVED`` (another place, turn or mirror), ``OTHER_LAYOUT`` (the
cell is not the die's layout), ``MISSING``, ``EXTRA`` (drawn without a
record, or more than once) and ``AMBIGUOUS`` (two dies share a cell name).

Exit codes: 0 clean, 1 findings, 2 usage/validation/tooling errors.
"""
from __future__ import annotations

import argparse
import re
import sys
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

CHECKS_DIR = Path(__file__).resolve().parent
if str(CHECKS_DIR) not in sys.path:
    sys.path.insert(0, str(CHECKS_DIR))

# The .chiplet reader, the ${VAR} expansion and the reading of a die's
# placement are the neighbour's: one frame contract, one reader.
import pads_vs_pillars as pvp  # noqa: E402

CheckError = pvp.CheckError

#: A layer with more shapes than this is compared by its bounding box only.
#: A processor die has millions of shapes, and its lighter layers already
#: tell every turn and mirror apart.
MAX_SHAPES = 200_000

#: Half a grid step, plus the rounding of a decimal position to binary.
HALF_STEP = 0.5 + 1e-6

#: Angles closer than this are the same angle, in degrees.
ANGLE_EPS = 1e-6

FLIPPED = "_flipped"


class NoFile(CheckError):
    """A layout file the .chiplet does not name, or that is not there."""


def _base(cell_name: str) -> str:
    """A cell name without the `$1` KLayout adds to a name that is taken."""
    return re.sub(r"\$\d+$", "", cell_name)


def _layer_key(info) -> Tuple[int, int]:
    return info.layer, info.datatype


def _view(comp: Dict[str, Any]) -> Optional[str]:
    """The abstract a component is drawn from, when it names one."""
    return (comp.get("metadata") or {}).get("assembly_view_layout")


def _cell_name(ref: Any, layout: Any) -> str:
    """The cell the GDS export makes for a component."""
    return "%s_%s" % (ref, Path(str(layout)).stem)


def _made_for(cell_name: str, component_cell: str) -> bool:
    """True for a component's cell, flipped or renamed by KLayout too."""
    names = (component_cell, component_cell + FLIPPED)
    return cell_name in names or _base(cell_name) in names


def _kdb():
    try:
        import klayout.db as kdb
    except ImportError:
        raise CheckError(
            "this check needs the klayout.db Python module (pip install "
            "klayout)") from None
    return kdb


@dataclass(frozen=True)
class Pose:
    """Where a die's own origin lies (in grid steps), and how it is turned."""
    x: float
    y: float
    rotation: float
    mirrored: bool

    def same_as(self, other: "Pose") -> bool:
        turn = abs((self.rotation - other.rotation + 180.0) % 360.0 - 180.0)
        return (abs(self.x - other.x) <= HALF_STEP
                and abs(self.y - other.y) <= HALF_STEP
                and turn <= ANGLE_EPS and self.mirrored == other.mirrored)

    def text(self, dbu: float) -> str:
        turn = round(self.rotation, 6) % 360.0
        return "(%.3f, %.3f) um, turned %g degrees, %s" % (
            self.x * dbu, self.y * dbu, turn,
            "mirrored" if self.mirrored else "not mirrored")


@dataclass(frozen=True)
class Die:
    """One die of the record."""
    ref: str
    pose: Pose
    layout: str               # as the .chiplet writes it
    top_cell: Optional[str]   # only for a die drawn from its `layout`

    @property
    def cell(self) -> str:
        return _cell_name(self.ref, self.layout)

    def owns(self, cell_name: str) -> bool:
        return _made_for(cell_name, self.cell)

    def flipped_in(self, cell_name: str) -> bool:
        """True when the cell holds the shapes already mirrored and turned."""
        return _base(cell_name) == self.cell + FLIPPED


@dataclass(frozen=True)
class Drawn:
    """One instance in the top cell."""
    cell: Any
    trans: Any                # ICplxTrans

    @property
    def name(self) -> str:
        return self.cell.name


def _turn(kdb, rotation: float, mirrored: bool):
    """R(rotation) * M as a KLayout transformation (KLayout mirrors y first)."""
    return kdb.ICplxTrans(1.0, rotation + (180.0 if mirrored else 0.0),
                          mirrored, kdb.Vector())


def _pose(trans, origin) -> Pose:
    return Pose(trans.disp.x - origin.x, trans.disp.y - origin.y,
                (trans.angle - (180.0 if trans.is_mirror() else 0.0)) % 360.0,
                trans.is_mirror())


def recorded_dies(assembly: Dict[str, Any], dbu: float) -> List[Die]:
    """The dies of a .chiplet with their recorded places, in grid steps."""
    units = (assembly.get("assembly") or {}).get("units")
    if units is not None and units != pvp.SUPPORTED_UNITS:
        raise CheckError("assembly.units is %r; only %r is supported"
                         % (units, pvp.SUPPORTED_UNITS))
    dies = []
    for comp in assembly.get("components") or []:
        ref = str(comp.get("id"))
        if comp.get("type") == "die_array":
            raise CheckError(
                "component %r is a die_array, which this check cannot "
                "compare. Write its dies as single dies." % ref)
        if comp.get("type") != "die":
            continue
        if comp.get("anchor") != "gds_origin":
            raise CheckError(
                "die %r has anchor %r, and this check reads only gds_origin. "
                "Write anchor: gds_origin and the position of the die "
                "layout's own origin." % (ref, comp.get("anchor")))
        x, y, rotation, mirrored = pvp._die_placement(comp)
        view = _view(comp)
        if not (view or comp.get("layout")):
            raise CheckError(
                "die %r names no layout file, so the name of its cell is not "
                "known. Add its key 'layout' to the .chiplet." % ref)
        dies.append(Die(ref, Pose(x / dbu, y / dbu, rotation % 360.0, mirrored),
                        view or comp["layout"],
                        None if view else comp.get("top_cell")))
    return dies


def _read(kdb, path: Path):
    layout = kdb.Layout()
    try:
        layout.read(str(path))
    except Exception as exc:  # KLayout raises RuntimeError subclasses
        raise CheckError(
            "cannot read the layout %s: %s" % (path, exc)) from None
    return layout


def _top(layout, name: Optional[str], path: Path):
    if name and layout.has_cell(name):
        return layout.cell(name)
    tops = layout.top_cells()
    if len(tops) != 1:
        raise CheckError("the layout %s has %d top cells, not one"
                         % (path, len(tops)))
    return tops[0]


def _named_file(named: Optional[str], folder: Path) -> Path:
    """A layout file the .chiplet names; NoFile when there is none."""
    if not named:
        raise NoFile("the .chiplet names no layout file for it")
    path = Path(pvp.expand_path_vars(str(named)))
    path = path if path.is_absolute() else folder / path
    if not path.is_file():
        raise NoFile("its layout file %s is not there" % path)
    return path


def _region(kdb, cell, index):
    """The shapes of one layer without its labels.

    A region read with labels in it calls itself not empty.
    """
    shapes = cell.begin_shapes_rec(index)
    shapes.shape_flags = kdb.Shapes.SRegions
    return kdb.Region(shapes)


def _same_shapes(kdb, cell, die_top, inside, tolerance: int) -> bool:
    """True when the cell holds the die's shapes under the transformation."""
    drawn_ly, die_ly = cell.layout(), die_top.layout()

    def layers(layout, top):
        return {_layer_key(info): index for index, info in
                zip(layout.layer_indexes(), layout.layer_infos())
                if not top.bbox(index).empty()}

    drawn, own = layers(drawn_ly, cell), layers(die_ly, die_top)
    if drawn.keys() != own.keys():
        return False
    right_angle = tolerance == 0
    if right_angle and any(
            cell.bbox(drawn[key]) != die_top.bbox(own[key]).transformed(inside)
            for key in own):
        return False
    regions = {key: _region(kdb, die_top, own[key]) for key in own}
    counts = {key: region.count() for key, region in regions.items()}
    lightest = min(filter(None, counts.values()), default=0)
    for key in sorted(counts, key=counts.get):
        if counts[key] > max(MAX_SHAPES, lightest):
            break
        differs = (_region(kdb, cell, drawn[key])
                   ^ regions[key].transformed(inside))
        if not right_angle:
            differs.size(-tolerance)
        if not differs.is_empty():
            return False
    return True


def _inside(kdb, cell, die_top, expected: Tuple[float, bool]):
    """How the die's shapes lie inside its cell, or None when they are others.

    The expected (rotation, mirrored) is tried first, so a die that looks the
    same turned is taken as expected.
    """
    turns = dict.fromkeys(
        [expected] + [(base + quarter, mirrored)
                      for mirrored in (expected[1], not expected[1])
                      for base in (expected[0] % 90.0, 0.0)
                      for quarter in (0.0, 90.0, 180.0, 270.0)])
    for rotation, mirrored in turns:
        turn = _turn(kdb, rotation, mirrored)
        # Shapes turned by an odd angle are rounded to the grid point by point.
        tolerance = 0 if rotation % 90.0 == 0.0 else 1
        shift = kdb.Vector()
        if tolerance == 0:
            shift = cell.bbox().p1 - die_top.bbox().transformed(turn).p1
        inside = kdb.ICplxTrans(shift) * turn
        if _same_shapes(kdb, cell, die_top, inside, tolerance):
            return inside
    return None


class Comparison:
    """One assembly GDS against the dies of its .chiplet."""

    def __init__(self, assembly: Dict[str, Any], gds_path, folder):
        """``folder`` is where the relative paths of the .chiplet start."""
        self.kdb = _kdb()
        self.folder = Path(folder)
        self.findings: List[Dict[str, Any]] = []
        self.warnings: List[str] = []
        self.no_interposer = ""     # why the interposer was not compared
        self.files: Dict[Path, Any] = {}    # a cell lives as long as its layout
        gds_path = Path(gds_path)
        if not gds_path.is_file():
            raise CheckError("assembly GDS not found: %s" % gds_path)
        self.layout = _read(self.kdb, gds_path)
        self.dies = recorded_dies(assembly, self.layout.dbu)
        components = assembly.get("components") or []
        carrier = next((c for c in components
                        if c.get("type") == "interposer"), {})
        others = [_cell_name(c.get("id"), _view(c) or c.get("layout"))
                  for c in components
                  if c.get("type") not in ("die", "interposer")
                  and (_view(c) or c.get("layout"))]
        self.top = _top(self.layout, carrier.get("top_cell"), gds_path)
        self.free, corner = self._sort_top(
            self.top, self._interposer_top(carrier), others)
        if corner.empty():
            raise CheckError("the assembly GDS %s holds no interposer: nothing "
                             "is drawn beside the dies" % gds_path)
        self.origin = corner.p1

    def _open(self, named: Optional[str]) -> Tuple[Any, Path]:
        path = _named_file(named, self.folder)
        if path not in self.files:
            self.files[path] = _read(self.kdb, path)
        return self.files[path], path

    def _interposer_top(self, carrier: Dict[str, Any]):
        """The top cell of the interposer's own layout; None without it."""
        try:
            layout, path = self._open(carrier.get("layout"))
        except NoFile as exc:
            self.no_interposer = str(exc)
            self.warnings.append(
                "the interposer was not compared: %s. A die without a record "
                "is reported only when its cell name ends in %s"
                % (exc, FLIPPED))
            return None
        return _top(layout, carrier.get("top_cell"), path)

    def _sort_top(self, top, alone, others: List[str]) -> Tuple[List[Drawn], Any]:
        """What may be a die, and the bounding box of the interposer alone.

        ``alone`` is the top cell of the interposer's own layout, or None.
        """
        dies: List[Drawn] = []
        box = self.kdb.Box()
        cells = alone and {i.cell.name for i in alone.each_inst()}
        layers = alone and {
            _layer_key(alone.layout().get_info(index))
            for index in alone.layout().layer_indexes()
            if not alone.shapes(index).is_empty()}
        for index in self.layout.layer_indexes():
            # The export can add the outlines of the dies to the top cell.
            if alone and _layer_key(self.layout.get_info(index)) not in layers:
                continue
            for shape in top.shapes(index).each():
                box += shape.bbox()
        for instance in top.each_inst():
            name = instance.cell.name
            recorded = any(die.owns(name) for die in self.dies)
            if not recorded and any(_made_for(name, o) for o in others):
                continue             # a component that is not a die
            foreign = (name not in cells if alone
                       else _base(name).endswith(FLIPPED))
            if recorded or foreign:
                dies += [Drawn(instance.cell, trans)
                         for trans in instance.cell_inst.each_cplx_trans()]
            else:
                box += instance.bbox()
        return dies, box

    def _found(self, kind: str, ref: str, message: str) -> None:
        self.findings.append(pvp._finding(kind, ref, message))

    def _at(self, drawn: Drawn) -> str:
        box = drawn.cell.bbox().transformed(drawn.trans).moved(
            -self.origin.x, -self.origin.y).to_dtype(self.layout.dbu)
        return "cell %s, from (%.3f, %.3f) to (%.3f, %.3f) um" % (
            drawn.name, box.left, box.bottom, box.right, box.top)

    def _die_top(self, die: Die):
        """The top cell of the die's own layout; None, and said, without it."""
        try:
            layout, path = self._open(die.layout)
        except NoFile as exc:
            self.warnings.append(
                "die %s: the shapes inside its cell were not compared: %s. A "
                "wrong turn or mirror of these shapes is not seen"
                % (die.ref, exc))
            return None
        if abs(layout.dbu - self.layout.dbu) > 1e-9:
            raise CheckError(
                "the layout file %s of die %r has a grid of %g um and the "
                "assembly GDS one of %g um. Write both on the same grid"
                % (path, die.ref, layout.dbu, self.layout.dbu))
        return _top(layout, die.top_cell, path)

    def _pose_of(self, die: Die, drawn: Drawn, die_top) -> Optional[Pose]:
        """The drawn place of a die; None when its cell holds other shapes."""
        expected = ((die.pose.rotation, True) if die.flipped_in(drawn.name)
                    else (0.0, False))
        inside = (_turn(self.kdb, *expected) if die_top is None
                  else _inside(self.kdb, drawn.cell, die_top, expected))
        return inside and _pose(drawn.trans * inside, self.origin)

    def run(self) -> None:
        by_cell: Dict[str, List[Die]] = {}
        for die in self.dies:
            by_cell.setdefault(die.cell, []).append(die)
        for sharing in by_cell.values():
            mine = [d for d in self.free if sharing[0].owns(d.name)]
            self.free = [d for d in self.free if d not in mine]
            if len(sharing) > 1:
                self._found(
                    "AMBIGUOUS", ", ".join(die.ref for die in sharing),
                    "these dies have the same cell name %s, so their drawings "
                    "cannot be told apart. Give one of them another id"
                    % sharing[0].cell)
            elif mine:
                self._compare(sharing[0], mine)
            else:
                self._not_drawn(sharing[0])
        for drawn in self.free:
            self._found("EXTRA", drawn.name,
                        "drawn without a record: %s" % self._at(drawn))

    def _not_drawn(self, die: Die) -> None:
        other = [d for d in self.free if d.name.startswith(die.ref + "_")
                 and not any(one.owns(d.name) for one in self.dies)]
        if len(other) == 1:
            self.free.remove(other[0])
            self._found("OTHER_LAYOUT", die.ref,
                        "drawn as %s; the record names the layout file %s"
                        % (self._at(other[0]), die.layout))
        else:
            self._found("MISSING", die.ref,
                        "not drawn: no cell %s in the top cell. The record "
                        "puts it at %s"
                        % (die.cell, die.pose.text(self.layout.dbu)))

    def _compare(self, die: Die, mine: List[Drawn]) -> None:
        die_top = self._die_top(die)
        poses = [self._pose_of(die, drawn, die_top) for drawn in mine]
        # Of several drawings the one at the recorded place is the die.
        kept = next((i for i, pose in enumerate(poses)
                     if pose is not None and pose.same_as(die.pose)), 0)
        pose, drawn, dbu = poses[kept], mine[kept], self.layout.dbu
        if pose is None:
            self._found("OTHER_LAYOUT", die.ref,
                        "the shapes in %s are not those of the layout file "
                        "%s, in any turn or mirror"
                        % (self._at(drawn), die.layout))
        elif not pose.same_as(die.pose):
            self._found("MOVED", die.ref, "drawn at %s; the record says %s"
                        % (pose.text(dbu), die.pose.text(dbu)))
        elif abs(drawn.trans.mag - 1.0) > 1e-9:
            self._found("MOVED", die.ref,
                        "drawn %g times its size" % drawn.trans.mag)
        for i, extra in enumerate(mine):
            if i != kept:
                self._found("EXTRA", die.ref,
                            "drawn once more: %s" % self._at(extra))


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Compare the dies drawn in a finished assembly GDS with "
                    "the places its .chiplet file records.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Example:\n"
               "  python checks/dies_vs_placement.py --chiplet demo.chiplet \\\n"
               "      --gds layout/demo_complete.gds\n")
    parser.add_argument("--chiplet", required=True,
                        help="finished .chiplet file (the recorded places)")
    parser.add_argument("--gds", required=True,
                        help="assembly GDS, the interposer with its dies")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    # As in pads_vs_pillars: exit 1 is reached only by the return at the end,
    # and every failure of the tool itself ends in exit 2.
    try:
        comparison = Comparison(pvp.load_chiplet(args.chiplet), args.gds,
                                Path(args.chiplet).resolve().parent)
        comparison.run()
        findings, warnings = comparison.findings, comparison.warnings
        for warning in warnings:
            print("WARNING: %s." % warning, file=sys.stderr)
        for finding in findings:
            print("%s [%s]: %s." % (finding["type"], finding["device_ref"],
                                    finding["message"]))
        if findings:
            print("The drawing and the record must agree. Write the assembly "
                  "GDS again from this .chiplet, or correct the .chiplet.")
        print("dies_vs_placement: %d finding(s), %d warning(s), %d recorded "
              "die(s): %s" % (len(findings), len(warnings),
                              len(comparison.dies),
                              "FAILED" if findings else "PASSED"))
        return 1 if findings else 0
    except (pvp.cfio.ChipletFormatError, CheckError, OSError) as exc:
        print("dies_vs_placement: error: %s" % exc, file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc(file=sys.stderr)
        print("dies_vs_placement: error: unexpected failure: %s" % exc,
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
