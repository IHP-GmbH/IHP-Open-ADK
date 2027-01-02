# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 IHP GmbH
"""Tests for checks/dies_vs_placement.py.

Every assembly is drawn here: an interposer, dies in the two forms a composer
writes them (the die's cell with its turn on the instance, and a `_flipped`
cell that holds the shapes already mirrored and turned), and the `.chiplet`
that records them. The interposer's corner is not at (0, 0) and some dies hang
over its lower-left edge, so a check that reads the wrong corner is red here.

The shapes of a `_flipped` cell are worked out point by point by `where`, not
by the transformations the check uses.
"""
import math
import subprocess
import sys
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml", reason="dies_vs_placement needs PyYAML")
kdb = pytest.importorskip("klayout.db", reason="dies_vs_placement needs KLayout")

ADK_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ADK_ROOT / "checks" / "dies_vs_placement.py"
if str(SCRIPT.parent) not in sys.path:
    sys.path.insert(0, str(SCRIPT.parent))

import dies_vs_placement as dvp  # noqa: E402

CORNER = (-300_000, 150_000)      # the interposer's lower-left, in nm
SIZE = (3_000_000, 2_000_000)

#: Two die layouts without any symmetry; polygons per layer, in nm.
SHAPES = {
    "alpha": {(8, 0): [[(0, 0), (0, 400_000), (300_000, 400_000), (300_000, 0)]],
              (134, 0): [[(20_000, 30_000), (20_000, 90_000), (50_000, 90_000),
                          (50_000, 60_000), (90_000, 60_000), (90_000, 30_000)],
                         [(200_000, 300_000), (200_000, 350_000),
                          (250_000, 350_000), (250_000, 300_000)]]},
    "beta": {(8, 0): [[(-10_000, -20_000), (-10_000, 200_000),
                       (250_000, 200_000), (250_000, -20_000)]],
             (134, 0): [[(5_000, 5_000), (5_000, 25_000), (60_000, 25_000),
                         (60_000, 5_000)]]},
}
#: alpha with a pad, and with the outline, cut otherwise inside the same box.
SHAPES["recut"] = {**SHAPES["alpha"], (134, 0): [
    [(20_000, 30_000), (20_000, 90_000), (30_000, 90_000), (30_000, 40_000),
     (90_000, 40_000), (90_000, 30_000)], SHAPES["alpha"][134, 0][1]]}
SHAPES["notched"] = {**SHAPES["alpha"], (8, 0): [
    [(0, 0), (0, 400_000), (200_000, 400_000), (300_000, 350_000),
     (300_000, 0)]]}
#: alpha turned by half a turn about its own centre.
SHAPES["about_centre"] = {
    layer: [[(300_000 - x, 400_000 - y) for x, y in points]
            for points in polygons]
    for layer, polygons in SHAPES["alpha"].items()}


def where(point, place, rotation=0.0, mirrored=False):
    """One die point in the assembly: mirror x, turn, then move."""
    x, y = (-point[0] if mirrored else point[0]), point[1]
    a = math.radians(rotation)
    return (round(place[0] + x * math.cos(a) - y * math.sin(a)),
            round(place[1] + x * math.sin(a) + y * math.cos(a)))


def fill(layout, cell, shapes, **pose):
    for (layer, datatype), polygons in shapes.items():
        for points in polygons:
            cell.shapes(layout.layer(layer, datatype)).insert(kdb.Polygon(
                [kdb.Point(*where(p, (0, 0), **pose)) for p in points]))
    cell.shapes(layout.layer(134, 25)).insert(kdb.Text(
        "PIN", *where((150_000, 200_000), (0, 0), **pose)))


class Case:
    """An assembly folder: record what `die` is told, draw what `draw` is."""

    def __init__(self, folder):
        self.folder, self.dies, self.drawn = folder, [], []
        self.extra_components = []
        self.outlines = []
        for name, shapes in SHAPES.items():
            layout = kdb.Layout()
            fill(layout, layout.create_cell(name.upper()), shapes)
            layout.write(str(folder / (name + ".gds")))

    def die(self, ref, stem, x, y, rotation=0.0, flip=True, draw=True, **keys):
        self.dies.append({
            "id": ref, "type": "die", "layout": stem + ".gds",
            "anchor": "gds_origin", "position": {"x": x, "y": y, "z": 0.0},
            "rotation": {"z": rotation},
            "orientation": "flip_chip" if flip else "face_up", **keys})
        if draw:
            self.draw(ref, stem, x, y, rotation, flip)
        return self

    def draw(self, ref, stem, x, y, rotation=0.0, flip=True, mirrored=None,
             shapes=None, name=None, scale=1.0):
        self.drawn.append((
            name or "%s_%s%s" % (ref, stem, "_flipped" if flip else ""),
            shapes or stem, (round(x * 1000), round(y * 1000)), rotation, flip,
            flip if mirrored is None else mirrored, scale))
        return self

    def _interposer(self, layout):
        top = layout.create_cell("INTERPOSER")
        via = layout.create_cell("VIA")
        via.shapes(layout.layer(133, 0)).insert(kdb.Box(0, 0, 900, 900))
        top.insert(kdb.CellInstArray(via.cell_index(), kdb.Trans(9000, 400_000)))
        edge = layout.create_cell("EDGE_LEFT")     # it sets the corner in x
        edge.shapes(layout.layer(39, 4)).insert(
            kdb.Box(0, 0, 5_000, SIZE[1]))
        top.insert(kdb.CellInstArray(
            edge.cell_index(), kdb.Trans(CORNER[0], CORNER[1])))
        top.shapes(layout.layer(39, 4)).insert(kdb.Box(
            CORNER[0] + 5_000, CORNER[1], CORNER[0] + SIZE[0], CORNER[1] + SIZE[1]))
        return top

    def write(self, interposer=True):
        alone = kdb.Layout()
        self._interposer(alone)
        if interposer:
            alone.write(str(self.folder / "interposer.gds"))
        layout = kdb.Layout()
        top = self._interposer(layout)
        for name, stem, at, rotation, baked, mirrored, scale in self.drawn:
            cell = layout.create_cell(name)
            place = kdb.Vector(at[0] + CORNER[0], at[1] + CORNER[1])
            if baked:
                fill(layout, cell, SHAPES[stem], rotation=rotation,
                     mirrored=mirrored)
                turn = kdb.CplxTrans(scale, 0.0, False, place)
            else:
                fill(layout, cell, SHAPES[stem])
                turn = kdb.CplxTrans(scale, rotation, False, place)
            top.insert(kdb.CellInstArray(cell.cell_index(), turn))
        for box in self.outlines:
            top.shapes(layout.layer(189, 4)).insert(kdb.Box(*box))
        layout.write(str(self.folder / "complete.gds"))
        (self.folder / "unit.chiplet").write_text(yaml.safe_dump({
            "format_version": "1.0",
            "assembly": {"name": "unit", "units": "um"},
            "components": [
                {"id": "interposer", "type": "interposer",
                 "layout": "interposer.gds", "top_cell": "INTERPOSER",
                 "position": {"x": 0.0, "y": 0.0, "z": 0.0}},
                *self.dies, *self.extra_components]}, sort_keys=False))
        return self

    def check(self, capsys, **kwargs):
        self.write(**kwargs)
        code = dvp.main(["--chiplet", str(self.folder / "unit.chiplet"),
                         "--gds", str(self.folder / "complete.gds")])
        out, err = capsys.readouterr()
        return code, [line for line in out.splitlines()
                      if " [" in line], err


@pytest.fixture
def case(tmp_path):
    return Case(tmp_path)


def kinds(lines):
    return [line.split(":")[0] for line in lines]


@pytest.mark.parametrize("rotation", [0.0, 90.0, 180.0, 270.0, 30.0])
@pytest.mark.parametrize("flip", [True, False])
def test_a_die_drawn_as_recorded_is_clean(case, capsys, rotation, flip):
    case.die("U1", "alpha", 700.0004, 800.0, rotation, flip)   # off the grid
    case.die("U2", "beta", 5.5, 10.123, rotation, flip)   # over the corner
    assert case.check(capsys) == (0, [], "")


@pytest.mark.parametrize("flip", [True, False])
@pytest.mark.parametrize("dx", [0.001, 40.0])
def test_a_moved_die_is_named_with_both_places(case, capsys, flip, dx):
    case.die("U1", "alpha", 700.0, 800.0, flip=flip)
    case.die("U2", "beta", 1500.0, 400.0, flip=flip, draw=False)
    case.draw("U2", "beta", 1500.0 + dx, 400.0, flip=flip)
    code, lines, _ = case.check(capsys)
    assert (code, kinds(lines)) == (1, ["MOVED [U2]"])
    assert "(%.3f, 400.000)" % (1500.0 + dx) in lines[0]
    assert "(1500.000, 400.000)" in lines[0]


def test_the_last_lines_of_a_failed_check(case, capsys):
    case.die("U1", "alpha", 700.0, 800.0, draw=False).write()
    assert dvp.main(["--chiplet", str(case.folder / "unit.chiplet"),
                     "--gds", str(case.folder / "complete.gds")]) == 1
    assert capsys.readouterr().out.splitlines()[1:] == [
        "The drawing and the record must agree. Write the assembly GDS again "
        "from this .chiplet, or correct the .chiplet.",
        "dies_vs_placement: 1 finding(s), 0 warning(s), 1 recorded die(s): "
        "FAILED"]


@pytest.mark.parametrize("flip", [True, False])
def test_a_turned_die_is_found(case, capsys, flip):
    case.die("U1", "alpha", 700.0, 800.0, flip=flip, draw=False)
    case.draw("U1", "alpha", 700.0, 800.0, rotation=180.0, flip=flip)
    code, lines, _ = case.check(capsys)
    assert (code, kinds(lines)) == (1, ["MOVED [U1]"])
    assert "turned 180 degrees" in lines[0]


@pytest.mark.parametrize("recorded, drawn", [(30.0, 0.0), (0.0, 90.0)])
def test_shapes_turned_inside_the_cell_are_found(case, capsys, recorded, drawn):
    case.die("U1", "alpha", 700.0, 800.0, recorded, draw=False)
    case.draw("U1", "alpha", 700.0, 800.0, drawn)
    code, lines, _ = case.check(capsys)
    assert (code, kinds(lines)) == (1, ["MOVED [U1]"])
    assert "turned %g degrees, mirrored; the record" % drawn in lines[0]


def test_shapes_turned_about_the_centre_of_the_die_are_found(case, capsys):
    case.die("U1", "alpha", 700.0, 800.0, draw=False)
    case.draw("U1", "alpha", 700.0, 800.0, shapes="about_centre")
    code, lines, _ = case.check(capsys)
    assert (code, kinds(lines)) == (1, ["MOVED [U1]"])
    assert "drawn at (400.000, 1200.000) um, turned 180 degrees" in lines[0]


def test_shapes_that_were_not_mirrored_are_found(case, capsys):
    case.die("U1", "alpha", 700.0, 800.0, draw=False)
    case.draw("U1", "alpha", 700.0, 800.0, mirrored=False)
    code, lines, _ = case.check(capsys)
    assert (code, kinds(lines)) == (1, ["MOVED [U1]"])
    assert "not mirrored" in lines[0]


def test_a_flip_chip_die_drawn_face_up_is_found(case, capsys):
    case.die("U1", "alpha", 700.0, 800.0, draw=False)
    case.draw("U1", "alpha", 700.0, 800.0, flip=False)
    code, lines, _ = case.check(capsys)
    assert (code, kinds(lines)) == (1, ["MOVED [U1]"])


def test_a_die_drawn_larger_is_found(case, capsys):
    case.die("U1", "alpha", 700.0, 800.0, draw=False)
    case.draw("U1", "alpha", 700.0, 800.0, scale=2.0)
    code, lines, _ = case.check(capsys)
    assert (code, kinds(lines)) == (1, ["MOVED [U1]"])
    assert "2 times its size" in lines[0]


def test_of_two_drawings_the_recorded_one_is_kept(case, capsys):
    case.die("U1", "alpha", 700.0, 800.0, draw=False)
    case.draw("U1", "alpha", 1500.0, 800.0)
    case.draw("U1", "alpha", 700.0, 800.0, name="U1_alpha_flipped$1")
    code, lines, _ = case.check(capsys)
    assert (code, kinds(lines)) == (1, ["EXTRA [U1]"])
    assert "U1_alpha_flipped," in lines[0]


def test_missing_doubled_and_unrecorded_dies(case, capsys):
    case.die("U1", "alpha", 100.0, 800.0, draw=False)
    case.die("U2", "beta", 1500.0, 400.0)
    case.draw("U2", "beta", 1500.0, 1200.0, name="U2_beta_flipped$1")
    case.draw("U9", "beta", 2200.0, 1200.0, flip=False)
    code, lines, _ = case.check(capsys)
    assert code == 1
    assert kinds(lines) == ["MISSING [U1]", "EXTRA [U2]", "EXTRA [U9_beta]"]


@pytest.mark.parametrize("rotation", [0.0, 30.0])
def test_other_shapes_in_the_same_box_are_found(case, capsys, rotation):
    case.die("U1", "alpha", 700.0, 800.0, rotation, draw=False)
    case.draw("U1", "alpha", 700.0, 800.0, rotation, shapes="recut")
    code, lines, _ = case.check(capsys)
    assert (code, kinds(lines)) == (1, ["OTHER_LAYOUT [U1]"])


@pytest.mark.parametrize("most, shapes, kind", [
    (2, "recut", ["OTHER_LAYOUT [U1]"]),
    (0, "recut", []),                          # two pads: only their box
    (0, "notched", ["OTHER_LAYOUT [U1]"]),     # the lightest layer, always
])
def test_heavy_layers_are_compared_by_their_box(case, capsys, monkeypatch,
                                                most, shapes, kind):
    monkeypatch.setattr(dvp, "MAX_SHAPES", most)
    case.die("U1", "alpha", 700.0, 800.0, draw=False)
    case.draw("U1", "alpha", 700.0, 800.0, shapes=shapes)
    assert kinds(case.check(capsys)[1]) == kind


def test_a_die_with_the_shapes_of_another_is_found(case, capsys):
    case.die("U1", "alpha", 700.0, 800.0, draw=False)
    case.draw("U1", "alpha", 700.0, 800.0, shapes="beta")
    case.die("U2", "beta", 1500.0, 400.0, draw=False)
    case.draw("U2", "alpha", 1500.0, 400.0)
    code, lines, _ = case.check(capsys)
    assert (code, kinds(lines)) == (1, ["OTHER_LAYOUT [U1]", "OTHER_LAYOUT [U2]"])


def test_two_dies_that_share_a_cell_name_are_said(case, capsys):
    (case.folder / "b_alpha.gds").write_bytes(
        (case.folder / "alpha.gds").read_bytes())
    case.die("U1_b", "alpha", 700.0, 800.0)
    case.die("U1", "b_alpha", 1500.0, 400.0, draw=False)
    code, lines, _ = case.check(capsys)
    assert (code, kinds(lines)) == (1, ["AMBIGUOUS [U1_b, U1]"])


def test_an_id_that_starts_like_another_is_not_taken_for_it(case, capsys):
    case.die("U1", "alpha", 700.0, 800.0, draw=False)
    case.die("U1_b", "beta", 1500.0, 400.0)
    code, lines, _ = case.check(capsys)
    assert (code, kinds(lines)) == (1, ["MISSING [U1]"])


def test_a_die_drawn_from_its_abstract(case, capsys):
    case.die("U1", "beta", 700.0, 800.0, top_cell="NOT_IN_THE_ABSTRACT",
             layout="not_here.gds",
             metadata={"assembly_view": "abstract",
                       "assembly_view_layout": "beta.gds"})
    assert case.check(capsys) == (0, [], "")


def test_a_layout_whose_own_name_ends_in_flipped(case, capsys):
    case.die("U1", "chip_flipped", 700.0, 800.0, flip=False, draw=False)
    case.draw("U1", "alpha", 700.0, 800.0, flip=False, name="U1_chip_flipped")
    code, lines, err = case.check(capsys)
    assert (code, lines) == (0, [])
    assert err.count("WARNING: ") == 1


def test_an_abstract_with_an_inner_cell_named_like_the_top_cell(case, capsys):
    layout = kdb.Layout()
    layout.read(str(case.folder / "beta.gds"))
    inner = layout.create_cell("DIE")
    inner.shapes(layout.layer(8, 0)).insert(kdb.Box(0, 0, 1000, 1000))
    layout.cell("BETA").insert(
        kdb.CellInstArray(inner.cell_index(), kdb.Trans()))
    layout.write(str(case.folder / "beta.gds"))
    case.die("U1", "beta", 700.0, 800.0, top_cell="DIE",
             metadata={"assembly_view": "abstract",
                       "assembly_view_layout": "beta.gds"})
    assert case.check(capsys) == (0, [], "")


def test_a_layout_name_that_ends_like_a_renamed_cell(case, capsys):
    (case.folder / "alpha$1.gds").write_bytes(
        (case.folder / "alpha.gds").read_bytes())
    case.die("U1", "alpha$1", 700.0, 800.0, flip=False, draw=False)
    case.draw("U1", "alpha", 700.0, 800.0, flip=False, name="U1_alpha$1")
    assert case.check(capsys) == (0, [], "")


@pytest.mark.parametrize("recorded, kind", [(-60.0, []),
                                            (0.0, ["MOVED [U1]"])])
def test_outlines_in_the_top_cell_do_not_move_the_corner(case, capsys,
                                                         recorded, kind):
    case.die("U1", "alpha", recorded, 800.0, flip=False, draw=False)
    case.draw("U1", "alpha", -60.0, 800.0, flip=False)
    left = CORNER[0] - 60_000
    case.outlines.append((left, CORNER[1] + 800_000,
                          left + 300_000, CORNER[1] + 1_200_000))
    assert kinds(case.check(capsys)[1]) == kind


def test_an_interposer_without_dies_is_clean(case, capsys):
    assert case.check(capsys) == (0, [], "")


@pytest.mark.parametrize("flip", [True, False])
@pytest.mark.parametrize("keys", [
    {"layout": "beta.gds"},
    {"layout": "part.gds", "metadata": {"assembly_view_layout": "beta.gds"}}])
def test_a_component_that_is_not_a_die_is_left_alone(case, capsys, flip, keys):
    case.extra_components.append({"id": "R1", "type": "passive", **keys})
    case.die("U1", "alpha", 700.0, 800.0)
    case.draw("R1", "beta", -400.0, 100.0, flip=flip)     # over the edge
    assert case.check(capsys) == (0, [], "")


@pytest.mark.parametrize("interposer", [True, False])
def test_an_interposer_cell_named_like_another_component(case, capsys,
                                                         interposer):
    case.extra_components.append({"id": "EDGE", "type": "passive",
                                  "layout": "part.gds"})
    case.die("U1", "alpha", 700.0, 800.0)
    assert case.check(capsys, interposer=interposer)[:2] == (0, [])


def test_without_the_layout_files_the_place_is_still_compared(case, capsys):
    case.die("U1", "alpha", 700.0, 800.0)
    case.die("U2", "beta", 2900.0, 400.0, draw=False)
    case.draw("U2", "beta", 2940.0, 400.0)
    (case.folder / "alpha.gds").unlink()
    (case.folder / "beta.gds").unlink()
    code, lines, err = case.check(capsys, interposer=False)
    assert (code, kinds(lines)) == (1, ["MOVED [U2]"])
    assert err.count("WARNING: ") == 3
    assert "the interposer was not compared" in err
    assert "die U1: the shapes inside its cell were not compared" in err


@pytest.mark.parametrize("change, words", [
    ({"anchor": "bbox_center"}, "anchor 'bbox_center'"),
    ({"anchor": None}, "anchor None"),
    ({"orientation": "face_down"}, "face_down"),
    ({"position": {"x": "left", "y": 0.0}}, "position"),
    ({"type": "die_array"}, "die_array"),
    ({"layout": None}, "names no layout file"),
])
def test_a_record_the_check_cannot_read_ends_in_2(case, capsys, change, words):
    case.die("U1", "alpha", 700.0, 800.0, **change)
    code, lines, err = case.check(capsys)
    assert (code, lines) == (2, [])
    assert words in err


def test_files_the_check_cannot_read_end_in_2(case, capsys):
    case.die("U1", "alpha", 700.0, 800.0).write()
    other_grid = kdb.Layout()
    other_grid.dbu = 0.005
    other_grid.create_cell("ALPHA").shapes(other_grid.layer(8, 0)).insert(
        kdb.Box(0, 0, 10, 10))
    other_grid.write(str(case.folder / "alpha.gds"))
    code, _, err = case.check(capsys)
    assert code == 2 and "grid of 0.005 um" in err
    (case.folder / "alpha.gds").write_bytes(b"not a layout")
    code, _, err = case.check(capsys)
    assert code == 2 and "cannot read the layout" in err
    code = dvp.main(["--chiplet", str(case.folder / "unit.chiplet"),
                     "--gds", str(case.folder / "nowhere.gds")])
    assert code == 2 and "assembly GDS not found" in capsys.readouterr().err


def test_the_command_line(case):
    case.die("U1", "alpha", 700.0, 800.0).write()
    run = subprocess.run(
        [sys.executable, str(SCRIPT), "--chiplet", "unit.chiplet",
         "--gds", "complete.gds"],
        cwd=case.folder, capture_output=True, text=True)
    assert (run.returncode, run.stderr) == (0, "")
    assert run.stdout == ("dies_vs_placement: 0 finding(s), 0 warning(s), "
                          "1 recorded die(s): PASSED\n")
