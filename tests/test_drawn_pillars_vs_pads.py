# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 IHP GmbH
"""Tests for checks/drawn_pillars_vs_pads.py.

Every assembly is drawn here: an interposer whose corner is not at (0, 0), a
turned flip-chip die on pillars and a face-up die on solder bumps. Both dies
draw the pad layer of their own side of the joint too, 10 nm beside the
interposer's, as real dies do. The places of the pads in the assembly are
written down as numbers and not worked out with the check's own transform.
"""
import json
import math
import sys
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml", reason="the check needs PyYAML")
kdb = pytest.importorskip("klayout.db", reason="the check needs KLayout")

ADK_ROOT = Path(__file__).resolve().parents[1]
if str(ADK_ROOT / "checks") not in sys.path:
    sys.path.insert(0, str(ADK_ROOT / "checks"))

import drawn_pillars_vs_pads as dpp  # noqa: E402

CORNER = (-300_000, 150_000)      # the interposer's lower-left, in nm
BODY, CAP, OPENING, PAD, MARK = (500, 35), (501, 35), (9, 35), (41, 35), (99, 35)
BALL, BUMP_OPENING, BUMP_PAD, BUMP_MARK = (502, 36), (9, 36), (41, 36), (99, 36)
PILLAR = {BODY: 44, CAP: 44, OPENING: 35, PAD: 50, MARK: 50}
BUMP = {BALL: 80, BUMP_OPENING: 60, BUMP_PAD: 80, BUMP_MARK: 80}

#: Die pads in the die's frame, and by hand in the frame of the .chiplet:
#: U1 stands at (1000, 800), mirrored in x and then turned by 90 degrees;
#: U2 stands at (2000, 500) as drawn.
PADS = {"U1": {"A": (100, 50), "B": (200, 50), "VDD": (100, 250)},
        "U2": {"C": (100, 100), "D": (300, 100)}}
PLACES = {("U1", "A"): (950, 700), ("U1", "B"): (950, 600),
          ("U1", "VDD"): (750, 700),
          ("U2", "C"): (2100, 600), ("U2", "D"): (2300, 600)}
METHOD = {"U1": "pillar_35", "U2": "bump_60"}


def registry():
    def method(anchor, stack, opening, enclosure, pitch):
        return {"fab_anchor": anchor, "layers_3d": [name for name, *_ in stack],
                "connection_stack": {"layers": [
                    {"name": n, "material": m, "height": 20.0, "diameter": d}
                    for n, m, d in stack]},
                "fab_params": {"passiv_opening_um": opening,
                               "tm2_enclosure_um": enclosure},
                "pitch_rules": {"IXN_pitch": pitch}}
    return {
        "schema_version": "1.2",
        "layer_registry": {
            "Post": {"gds_layer": 500, "gds_datatype": 35},
            "Cap": {"gds_layer": 501, "gds_datatype": 35},
            "Ball": {"gds_layer": 502, "gds_datatype": 36},
            "Other": {"gds_layer": 510, "gds_datatype": 35}},
        "fab_anchors": {
            "small": {"layers": {"passiv": "9/35", "dfpad": "41/35", "recog": "99/35"}},
            "large": {"layers": {"passiv": "9/36", "dfpad": "41/36", "recog": "99/36"}}},
        "methods": {
            "pillar_35": method("small", [("Post", "Cu", 44.0), ("Cap", "SnAg", 44.0)],
                                35.0, 7.5, 75.0),
            "pillar_other": method("small", [("Other", "Cu", 44.0)], 35.0, 7.5, 75.0),
            "bump_60": method("large", [("Ball", "SAC305", 80.0)], 60.0, 10.0, 130.0)}}


class Case:
    """An assembly folder. `drawn` holds, per pin, a place and sizes per layer."""

    def __init__(self, folder):
        self.folder, self.registry = folder, registry()
        self.positions = {"U1": (1000.0, 800.0), "U2": (2000.0, 500.0)}
        self.drawn = {key: [place, dict(PILLAR if key[0] == "U1" else BUMP)]
                      for key, place in PLACES.items()}
        self.record = {key: {"device_ref": key[0], "pin_name": key[1],
                             "method": METHOD[key[0]], "x_um": float(place[0]),
                             "y_um": float(place[1]), "diameter_um": 44.0}
                       for key, place in PLACES.items()}
        self.io_pads, self.pins = [], ["U1", "U2"]
        self.names, self.no_method, self.alone = {}, [], True

    def also(self, name, place, shapes):
        self.drawn["-", name] = [place, shapes]

    def circle(self, cell, layer, x_um, y_um, size_um):
        x, y, r = round(x_um * 1000), round(y_um * 1000), round(size_um * 500)
        cell.shapes(cell.layout().layer(*layer)).insert(
            kdb.Polygon.ellipse(kdb.Box(x - r, y - r, x + r, y + r), 32))

    def _interposer(self, layout):
        top = layout.create_cell("INTERPOSER")
        body = layout.create_cell("BODY")
        body.shapes(layout.layer(39, 4)).insert(kdb.Box(0, 0, 3_000_000, 2_000_000))
        top.insert(kdb.CellInstArray(body.cell_index(), kdb.Trans(*CORNER)))
        pillars = layout.create_cell("ATTACHMENTS")
        for place, shapes in self.drawn.values():
            for layer, size in shapes.items():
                dx, size = size if isinstance(size, tuple) else (0, size)
                self.circle(pillars, layer, place[0] + dx, place[1], size)
        top.insert(kdb.CellInstArray(pillars.cell_index(), kdb.Trans(*CORNER)))
        return top

    def write(self):
        alone = kdb.Layout()
        self._interposer(alone)
        if self.alone:
            alone.write(str(self.folder / "interposer.gds"))
        layout = kdb.Layout()
        top = self._interposer(layout)
        for ref, pads in PADS.items():
            die = layout.create_cell(ref + "_die" + ("_flipped" if ref == "U1" else ""))
            x0, y0 = self.positions[ref]
            box = ((-500_000, -500_000, 100_000, 100_000) if ref == "U1"
                   else (0, 0, 500_000, 500_000))
            die.shapes(layout.layer(8, 0)).insert(kdb.Box(*box))
            for pin in pads:
                x, y = PLACES[ref, pin]
                self.circle(die, PAD if ref == "U1" else BUMP_PAD,
                            x + 0.01 - x0, y - y0, 50)
            top.insert(kdb.CellInstArray(die.cell_index(), kdb.Trans(
                round(x0 * 1000) + CORNER[0], round(y0 * 1000) + CORNER[1])))
            (self.folder / (ref + ".pins.json")).write_text(json.dumps({
                "dbu_um": 0.001, "pins": [
                    {"name": n, "center_x_dbu": x * 1000, "center_y_dbu": y * 1000}
                    for pin, (x, y) in pads.items()
                    for n in self.names.get((ref, pin), [pin])]}))
        layout.write(str(self.folder / "complete.gds"))
        (self.folder / "methods.json").write_text(json.dumps(self.registry))
        (self.folder / "complete.pillars.json").write_text(json.dumps({
            "schema": "adk-pillar-manifest", "version": "1.1.0", "units": "um",
            "pillars": list(self.record.values())}))
        (self.folder / "unit.chiplet").write_text(yaml.safe_dump({
            "format_version": "1.0", "assembly": {"name": "unit", "units": "um"},
            "components": [
                {"id": "interposer", "type": "interposer", "layout": "interposer.gds",
                 "top_cell": "INTERPOSER", "io_pads": self.io_pads,
                 "position": {"x": 0.0, "y": 0.0, "z": 0.0}},
                *({"id": ref, "type": "die", "layout": "die.gds",
                   "anchor": "gds_origin",
                   **({} if ref in self.no_method else {"connection": METHOD[ref]}),
                   "position": {"x": x, "y": y, "z": 0.0},
                   "rotation": {"z": 90.0 if ref == "U1" else 0.0},
                   "orientation": "flip_chip" if ref == "U1" else "face_up"}
                  for ref, (x, y) in self.positions.items())]}, sort_keys=False))

    def check(self, capsys, grid="0.005"):
        self.write()
        at = self.folder
        code = dpp.main(["--chiplet", str(at / "unit.chiplet"),
                         "--gds", str(at / "complete.gds"),
                         "--pillars", str(at / "complete.pillars.json"),
                         "--methods", str(at / "methods.json"),
                         *(["--grid-um", grid] if grid else []),
                         *(a for ref in self.pins for a in
                           ("--pins", "%s=%s" % (ref, at / (ref + ".pins.json"))))])
        out, err = capsys.readouterr()
        return code, [line for line in out.splitlines() if " [" in line], err


@pytest.fixture
def case(tmp_path):
    return Case(tmp_path)


def words(lines):
    return [line.split(":")[0] for line in lines]


def shifted(place, dx, dy=0.0):
    return place[0] + dx, place[1] + dy


def test_drawn_as_recorded_is_clean(case, capsys):
    assert case.check(capsys) == (0, [], "")


KEYS = [("U1", "VDD"), ("U2", "C")]
NOUN = {"U1": "pillar", "U2": "solder bump"}


@pytest.mark.parametrize("key", KEYS)
@pytest.mark.parametrize("with_record", [False, True])
@pytest.mark.parametrize("dx", [0.004, 20, 60])
def test_a_moved_pillar(case, capsys, key, with_record, dx):
    place = shifted(PLACES[key], dx)
    case.drawn[key][0] = place
    if with_record:
        case.record[key]["x_um"] = place[0]
    code, lines, _ = case.check(capsys)
    assert (code, words(lines)) == (1, ["MOVED [%s %s]" % key])
    assert lines[0].split(": ", 1)[1] == (
        "the %s is drawn at (%.3f, %.3f) um. The die pad is at (%.3f, %.3f) um, "
        "%.3f um away. At most 0.0035 um in x and in y is allowed."
        % (NOUN[key[0]], *place, *PLACES[key], dx))


def test_a_pillar_moved_far_with_its_record_is_still_paired(case, capsys):
    case.drawn["U1", "A"][0] = (400, 1500)
    case.record["U1", "A"].update(x_um=400.0, y_um=1500.0)
    code, lines, _ = case.check(capsys)
    assert (code, words(lines)) == (1, ["MOVED [U1 A]"])


@pytest.mark.parametrize("dx, grid, code", [
    (0.003, "0.005", 0), (0.004, "0.005", 1), (0.001, None, 0), (0.002, None, 1)])
def test_the_limit_comes_from_the_grid(case, capsys, dx, grid, code):
    x, y = case.positions["U2"]
    case.positions["U2"] = (x - dx, y)
    assert case.check(capsys, grid)[0] == code


@pytest.mark.parametrize("key", KEYS)
def test_a_missing_pillar(case, capsys, key):
    del case.drawn[key]
    code, lines, _ = case.check(capsys)
    assert (code, lines) == (1, [
        "MISSING [%s %s]: no %s is drawn at the die pad, (%.3f, %.3f) um."
        % (*key, NOUN[key[0]], *PLACES[key])])


@pytest.mark.parametrize("place, shapes, line", [
    ((2300, 800), BUMP, "EXTRA [U2]: a solder bump is drawn at (2300.000, 800.000) "
     "um under this die, and the die has no pad there."),
    ((200, 1500), PILLAR, "EXTRA [-]: a pillar is drawn at (200.000, 1500.000) um, "
     "and no die has a pad there."),
    ((200, 1500), {BODY: 44}, "EXTRA [-]: a pillar is drawn at (200.000, 1500.000) "
     "um, and no die has a pad there."),
])
def test_a_pillar_without_a_pad(case, capsys, place, shapes, line):
    case.also("extra", place, shapes)
    assert case.check(capsys)[:2] == (1, [line])


@pytest.mark.parametrize("layer, name, size", [
    (BODY, "500/35 (Post)", 44), (CAP, "501/35 (Cap)", 44),
    (OPENING, "9/35 (passiv)", 35), (PAD, "41/35 (dfpad)", 50),
    (MARK, "99/35 (recog)", 50)])
def test_each_layer_of_a_pillar_is_compared(case, capsys, layer, name, size):
    shapes = case.drawn["U1", "A"][1]
    del shapes[layer]
    assert case.check(capsys)[:2] == (1, [
        "INCOMPLETE [U1 A]: the pillar at (950.000, 700.000) um has no shape on "
        "layer %s. The method pillar_35 needs one." % name])
    shapes[layer] = size - 5
    assert case.check(capsys)[:2] == (1, [
        "SIZE [U1 A]: the shape on layer %s at (950.000, 700.000) um is %.3f by "
        "%.3f um. The method pillar_35 asks for %.3f um."
        % (name, size - 5, size - 5, size)])
    shapes[layer] = (0.01, size)
    assert case.check(capsys)[:2] == (1, [
        "MOVED [U1 A]: the shape on layer %s is drawn at (950.010, 700.000) um. "
        "The die pad is at (950.000, 700.000) um, 0.010 um away. At most 0.0035 um "
        "in x and in y is allowed." % name])
    shapes[layer] = (12, size)           # still one finding, and one pillar
    assert words(case.check(capsys)[1]) == ["MOVED [U1 A]"]
    shapes[layer] = (0.003, size)
    assert case.check(capsys)[0] == 0


def test_the_bodies_of_another_method(case, capsys):
    shapes = case.drawn["U1", "A"][1]
    del shapes[BODY], shapes[CAP]
    shapes[510, 35] = 44
    code, lines, _ = case.check(capsys)
    assert (code, words(lines)) == (1, ["INCOMPLETE [U1 A]"] * 2 + ["EXTRA [U1 A]"])
    assert lines[2].endswith("a shape on layer 510/35 is drawn at (950.000, 700.000) "
                             "um. The method pillar_35 has none there.")


def moved_by_export(case, drawn, recorded, shift):
    key = "U1", "VDD"
    case.drawn[key][0] = shifted(PLACES[key], drawn)
    case.record[key].update(x_um=PLACES[key][0] + recorded, moved_by_auto_resolve=True,
                            **({} if shift is None else {"auto_resolve_shift_um": shift}))


def test_a_recorded_move_of_the_export_is_a_warning(case, capsys):
    moved_by_export(case, 5, 5, 5.0)
    assert case.check(capsys) == (0, [], (
        "WARNING: die U1, pin VDD: the export moved this pillar by 5.000 um from its "
        "die pad to keep the smallest distance between pillars.\n"))


@pytest.mark.parametrize("drawn, recorded, shift", [
    (8, 5, 5.0), (8, 8, 5.0), (5, 5, None), (5, 0, 5.0)])
def test_a_move_the_record_does_not_explain(case, capsys, drawn, recorded, shift):
    moved_by_export(case, drawn, recorded, shift)
    code, lines, err = case.check(capsys)
    assert (code, words(lines), err) == (1, ["MOVED [U1 VDD]"], "")


def test_the_record_against_the_drawing(case, capsys):
    entry = case.record.pop(("U1", "A"))
    assert case.check(capsys)[:2] == (1, [
        "RECORD [U1 A]: the pillar at (950.000, 700.000) um is not in the pillar "
        "record."])
    case.record["U1", "A"] = {**entry, "method": "pillar_other"}
    assert case.check(capsys)[:2] == (1, [
        "RECORD [U1 A]: the pillar record gives the method pillar_other, and the "
        ".chiplet gives pillar_35."])
    case.record["U1", "A"] = {**entry, "pin_name": "Z"}
    assert case.check(capsys)[:2] == (1, [
        "OTHER_PIN [U1 A]: the pillar record names the pillar at (950.000, 700.000) "
        "um U1 Z."])
    case.record["U1", "A"] = entry
    case.record["U2", "Z"] = {**case.record["U2", "C"], "pin_name": "Z",
                              "x_um": 2200.0, "y_um": 900.0}
    assert case.check(capsys)[:2] == (1, [
        "RECORD [U2 Z]: the pillar record puts a solder bump at (2200.000, 900.000) "
        "um, and no die pad has one drawn there."])


@pytest.mark.parametrize("place, where, line", [
    ((300, 1500), "-", ", and no die has a pad there"),
    ((810, 875), "U1", " under this die, and the die has no pad there")])
def test_an_opening_alone_is_not_called_a_pillar(case, capsys, place, where, line):
    # The first place is an external pad; nothing else looks at an opening there.
    case.io_pads = [{"id": "J1", "io_class": "wire_bond", "net": "A",
                     "position": {"x": 300.0, "y": 1500.0}, "size": {"x": 80.0}}]
    case.also("opening", place, {OPENING: 35, PAD: 50})
    assert case.check(capsys) == (1, [
        "EXTRA [%s]: a shape on layer %s is drawn at (%.3f, %.3f) um%s."
        % (where, layer, *place, line) for layer in ("9/35", "41/35")], "")


def test_a_pillar_under_a_die_without_a_method(case, capsys):
    case.no_method = ["U2"]
    case.drawn = {key: value for key, value in case.drawn.items() if key[0] == "U1"}
    case.record = {key: value for key, value in case.record.items() if key[0] == "U1"}
    assert case.check(capsys) == (0, [], "")
    case.also("bump", (2200, 700), BUMP)
    assert case.check(capsys)[:2] == (1, [
        "EXTRA [U2]: a solder bump is drawn at (2200.000, 700.000) um under this die, "
        "and the .chiplet names no attachment method for this die."])


def test_two_names_on_one_pad(case, capsys):
    case.names = {("U2", "C"): ["C", "C2"]}
    assert case.check(capsys) == (0, [], "")
    case.record["U2", "C2"] = {**case.record["U2", "C"], "pin_name": "C2"}
    assert case.check(capsys) == (0, [], "")
    del case.drawn["U2", "C"]
    assert case.check(capsys)[:2] == (1, [
        "MISSING [U2 C, C2]: no solder bump is drawn at the die pad, (2100.000, "
        "600.000) um."])


def test_pads_without_a_name(case, capsys):
    """As read from a die layout without labels; a ring around a pad gives two."""
    case.names = {("U2", "C"): ["", ""]}
    assert case.check(capsys) == (0, [], "")
    place = shifted(PLACES["U2", "C"], 5)
    case.drawn["U2", "C"][0] = place
    case.record["U2", "C"].update(x_um=place[0], moved_by_auto_resolve=True,
                                  auto_resolve_shift_um=5.0)
    code, lines, warnings = case.check(capsys)
    assert (code, lines) == (0, [])
    assert warnings.startswith("WARNING: die U2: the export moved this solder bump")


def test_the_interposer_layout_is_not_there(case, capsys):
    warning = ("WARNING: the interposer's corner is that of everything drawn beside "
               "the dies, because its layout file %s is not there. If every pillar is "
               "reported moved by the same distance, provide this file and run the "
               "check again.\n" % (case.folder / "interposer.gds"))
    case.alone = False
    assert case.check(capsys) == (0, [], warning)


def test_a_recorded_pin_goes_before_a_nearer_pad(case, capsys):
    """A and B are drawn past each other: each goes to the pad the record names."""
    a, b = PLACES["U1", "A"], PLACES["U1", "B"]
    near_b = (b[0] + 20, b[1] + 3)
    case.drawn["U1", "A"][0] = near_b
    case.record["U1", "A"].update(x_um=near_b[0], y_um=near_b[1])
    del case.drawn["U1", "B"], case.record["U1", "B"]
    code, lines, _ = case.check(capsys)
    assert (code, words(lines)) == (1, ["MOVED [U1 A]", "MISSING [U1 B]"])
    assert "%.3f um away" % math.dist(a, near_b) in lines[0]


def test_a_pillar_past_the_pitch_is_not_paired(case, capsys):
    case.drawn["U1", "A"][0] = shifted(PLACES["U1", "A"], 0, 76)
    assert words(case.check(capsys)[1]) == ["MISSING [U1 A]", "EXTRA [U1]"]


def test_the_record_names_another_die(case, capsys):
    case.record["U1", "A"]["device_ref"] = "U2"
    code, lines, _ = case.check(capsys)
    assert (code, words(lines)) == (1, ["OTHER_PIN [U1 A]"])


def test_the_last_lines_of_a_failed_check(case, capsys):
    del case.drawn["U1", "A"]
    case.write()
    at = case.folder
    assert dpp.main(["--chiplet", str(at / "unit.chiplet"), "--gds",
                     str(at / "complete.gds"), "--pillars",
                     str(at / "complete.pillars.json"), "--methods",
                     str(at / "methods.json"), "--pins", "U1=%s" % (at / "U1.pins.json"),
                     "--pins", "U2=%s" % (at / "U2.pins.json")]) == 1
    assert capsys.readouterr().out.splitlines()[1:] == [
        "The drawing, the die pads and the pillar record must agree. Write the "
        "assembly GDS again from this .chiplet, or correct the .chiplet or the pin "
        "list.",
        "drawn_pillars_vs_pads: 1 finding(s), 0 warning(s), 5 die pad(s), 4 drawn "
        "pillar or solder bump(s): FAILED"]


def without(case, *path):
    table = case.registry
    for key in path[:-1]:
        table = table[key]
    del table[path[-1]]


RING = (600, 7)


def drawn_of_u1(case):
    return [shapes for (ref, _), (_, shapes) in case.drawn.items() if ref == "U1"]


def anchor(case, layers, **fab_params):
    """Give the pillars of U1 these anchor layers and leave only the opening drawn
    of them. Returns the shapes of each pillar."""
    case.registry["fab_anchors"]["small"]["layers"] = layers
    for name in ("pillar_35", "pillar_other"):      # the methods on this anchor
        case.registry["methods"][name]["fab_params"].update(fab_params)
    for shapes in drawn_of_u1(case):
        del shapes[PAD], shapes[MARK]
    return drawn_of_u1(case)


@pytest.mark.parametrize("enclosure, size", [(3.0, 41), (0, 35)])
def test_a_layer_of_any_name_has_the_size_the_method_states(case, capsys, enclosure,
                                                            size):
    drawn = anchor(case, {"passiv": "9/35", "ring": "600/7"},
                   ring_enclosure_um=enclosure)
    code, lines, _ = case.check(capsys)
    assert (code, len(lines)) == (1, len(drawn))
    assert "has no shape on layer 600/7 (ring)" in lines[0]
    for shapes in drawn:
        shapes[RING] = size
    assert case.check(capsys) == (0, [], "")
    drawn[0][RING] = size + 2
    code, lines, _ = case.check(capsys)
    assert (code, len(lines)) == (1, 1)
    assert lines[0].endswith("The method pillar_35 asks for %.3f um." % size)


def test_an_anchor_with_the_opening_alone(case, capsys):
    anchor(case, {"passiv": "9/35"})
    assert case.check(capsys) == (0, [], "")


@pytest.mark.parametrize("ring_first", [False, True])
@pytest.mark.parametrize("on, enclosure, wrong, right", [
    (PAD, 1.0, 37, 50),         # less than the pad on the same layer
    (PAD, 9.0, 50, 53),         # more than the pad
    (OPENING, 3.0, 35, 41),     # more than the opening
    (BODY, 0, 35, 44),          # less than the pillar's body
    (BODY, 6.0, 44, 47)])       # more than the body
def test_parts_on_one_layer_are_drawn_as_the_widest(case, capsys, ring_first, on,
                                                    enclosure, wrong, right):
    anchors = case.registry["fab_anchors"]["small"]
    ring, others = {"ring": "%d/%d" % on}, anchors["layers"]
    anchors["layers"] = {**ring, **others} if ring_first else {**others, **ring}
    for name in ("pillar_35", "pillar_other"):
        case.registry["methods"][name]["fab_params"]["ring_enclosure_um"] = enclosure
    for size, expected in ((wrong, 1), (right, 0)):
        for shapes in drawn_of_u1(case):
            shapes[on] = size
        code, lines, _ = case.check(capsys)
        assert (code, words(lines)) == (expected, [
            "SIZE [U1 %s]" % pin for ref, pin in PLACES if ref == "U1"] * expected)


@pytest.mark.parametrize("name, layer", [("dfpad", PAD), ("recog", MARK)])
def test_a_stated_enclosure_goes_before_the_one_of_the_pad_metal(case, capsys, name,
                                                                 layer):
    enclosure = 4.0
    case.registry["methods"]["pillar_35"]["fab_params"][
        name + "_enclosure_um"] = enclosure
    code, lines, _ = case.check(capsys)
    assert code == 1 and set(words(lines)) == {
        "SIZE [U1 %s]" % pin for ref, pin in PLACES if ref == "U1"}
    for shapes in drawn_of_u1(case):
        shapes[layer] = 35 + 2 * enclosure
    assert case.check(capsys) == (0, [], "")


@pytest.mark.parametrize("change, message", [
    (lambda c: c.registry["fab_anchors"]["large"]["layers"].update(ring="600/7"),
     "the methods registry {at}/methods.json gives no size for the fab_anchors layer "
     "ring of the method bump_60. Add fab_params.ring_enclosure_um to this method: how "
     "far the layer reaches beyond the opening on each side, in um."),
    (lambda c: without(c, "methods", "bump_60", "fab_params", "tm2_enclosure_um"),
     "the methods registry {at}/methods.json gives no fab_params.tm2_enclosure_um for "
     "the method bump_60."),
    (lambda c: (c.registry["methods"]["bump_60"]["fab_params"].update(
        tm2_enclosure_um=0), c.registry["fab_anchors"]["large"].update(
            layers={"passiv": "9/36"})), "the methods registry {at}/methods.json gives "
     "fab_params.tm2_enclosure_um = 0 for the method bump_60. It must be a size "
     "above zero, in um."),
    (lambda c: c.registry["methods"]["bump_60"]["fab_params"].update(
        dfpad_enclosure_um=-1), "the methods registry {at}/methods.json gives "
     "fab_params.dfpad_enclosure_um = -1 for the method bump_60. It must be zero or "
     "more, in um."),
    (lambda c: c.registry["methods"]["bump_60"]["fab_params"].update(
        dfpad_enclosure_um="5"), "the methods registry {at}/methods.json gives "
     "fab_params.dfpad_enclosure_um = '5' for the method bump_60. It must be zero or "
     "more, in um."),
    (lambda c: without(c, "fab_anchors", "large", "layers", "passiv"),
     "the methods registry {at}/methods.json gives no fab_anchors layer passiv for the "
     "method bump_60."),
    (lambda c: c.pins.remove("U2"), "die U2 has the connection bump_60 and no pad "
     "list. Give one with --pins U2=FILE, or --gds-pads U2."),
    (lambda c: without(c, "methods", "bump_60"), "the method bump_60 of die U2 is not "
     "in the methods registry {at}/methods.json. It has: pillar_35, pillar_other."),
    (lambda c: without(c, "methods", "bump_60", "fab_params", "passiv_opening_um"),
     "the methods registry {at}/methods.json gives no fab_params.passiv_opening_um "
     "for the method bump_60."),
    (lambda c: c.registry["methods"]["bump_60"]["fab_params"].update(
        passiv_opening_um=0), "the methods registry {at}/methods.json gives "
     "fab_params.passiv_opening_um = 0 for the method bump_60. It must be a size "
     "above zero, in um."),
    (lambda c: c.registry["fab_anchors"]["large"]["layers"].update(passiv="9-36"),
     "the methods registry {at}/methods.json gives the layer '9-36' for passiv of the "
     "method bump_60. Write it as LAYER/DATATYPE."),
    (lambda c: c.registry["layer_registry"]["Ball"].update(gds_layer="ball"),
     "the methods registry {at}/methods.json gives the layer 'ball/36' for Ball of the "
     "method bump_60. Write it as LAYER/DATATYPE."),
    (lambda c: (c.pins.append("U9"), (c.folder / "U9.pins.json").write_text(json.dumps(
        {"dbu_um": 0.001, "pins": [{"name": "A", "center_x_dbu": 0,
                                    "center_y_dbu": 0}]}))), "a pad list was given for U9, and the .chiplet has "
     "no such die. It has: U1, U2."),
])
def test_input_errors(case, capsys, change, message):
    change(case)
    code, lines, err = case.check(capsys)
    assert (code, lines) == (2, [])
    assert err == "drawn_pillars_vs_pads: error: %s\n" % message.format(at=case.folder)


@pytest.mark.parametrize("grid, message", [
    ("0", "--grid-um must be a number above zero, not 0."),
    ("nan", "--grid-um must be a number above zero, not nan."),
    ("five", "--grid-um must be a number above zero, not five."),
    ("5", "--grid-um 5 is too coarse for the grid of the assembly GDS, 0.001 um. "
     "Give the manufacturing grid in um, for example 0.005.")])
def test_a_grid_that_cannot_be(case, capsys, grid, message):
    code, _, err = case.check(capsys, grid)
    assert (code, err) == (2, "drawn_pillars_vs_pads: error: %s\n" % message)
