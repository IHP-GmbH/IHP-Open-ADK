# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 IHP GmbH
"""Tests for the interposer's side of the 3Dblox export
(openroad/carrier_bumps.py, ``chiplet2dbx.py --pillars``).

The live cases read the export in the pinned OpenROAD image: a correct
assembly is clean, and a swapped pair and a die moved by 100 um, neither of
which the target sees without the interposer's bumps, are reported.
"""
import copy
import json
import re
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "openroad"))

import chiplet2dbx  # noqa: E402
import pillar_manifest  # noqa: E402
from carrier_bumps import ExportError, identifiers, with_netlist  # noqa: E402
from test_chiplet2dbx import (  # noqa: E402,F401  (the fixture is autouse)
    _StubGenerator, _assert_clean, _export_with_bumps, _run_openroad,
    _skip_without_openroad_image,
    centred, export_views_fixture, needs_openroad_image, two_technology_bump_assembly)

PINS = {
    "D1": [{"name": "d[0]", "x_um": -100.0, "y_um": -50.0},
           {"name": "d[1]", "x_um": 100.0, "y_um": -50.0},
           {"name": "VDD", "x_um": 0.0, "y_um": 60.0}],
    "D2": [{"name": "d[0]", "x_um": -50.0, "y_um": 30.0},
           {"name": "d[1]", "x_um": 50.0, "y_um": 30.0},
           {"name": "NC", "x_um": 0.0, "y_um": -60.0}],
}


def pair():
    """Two flipped dies with a two-wire bus, one supply pad and one free pad."""
    assembly = two_technology_bump_assembly()
    assembly["netlist"] = {"nets": [
        {"name": "bus[%d]" % i,
         "connections": [{"component": ref, "pin": "d[%d]" % i, "layer": "TopMetal2"}
                         for ref in ("D1", "D2")]} for i in (0, 1)]
        + [{"name": "VDD", "connections": [
            {"component": "D1", "pin": "VDD", "layer": "TopMetal2"}]}]}
    return assembly


def pillars_of(assembly):
    """Where the pillars belong: a flipped die shows its pads mirrored in x,
    then turned with it."""
    turned = {0: lambda x, y: (x, y), 90: lambda x, y: (-y, x),
              180: lambda x, y: (-x, -y), 270: lambda x, y: (y, -x)}
    pillars = []
    for die in assembly["components"][1:]:
        at, turn = die["position"], turned[die["rotation"]["z"]]
        for pin in PINS[die["id"]]:
            x, y = turn(-pin["x_um"], pin["y_um"])
            pillars.append({"device_ref": die["id"], "pin_name": pin["name"],
                            "method": "cupillar_opt1",
                            "x_um": at["x"] + x, "y_um": at["y"] + y})
    return pillars


def swapped(assembly):
    dies = [c for c in assembly["components"] if c["type"] == "die"]
    dies[0]["position"], dies[1]["position"] = dies[1]["position"], dies[0]["position"]


def moved(assembly):
    assembly["components"][1]["position"]["x"] += 100.0


def export(tmp_path, monkeypatch, assembly=None, pillars=None, **kwargs):
    monkeypatch.setattr(chiplet2dbx, "_bump_lef_generator", _StubGenerator)
    assembly = assembly or pair()
    kwargs = {"die_pins": PINS, "die_boxes": centred(assembly), **kwargs}
    chiplet2dbx.export_3dblox(
        assembly, tmp_path, name="a",
        pillars=pillars_of(assembly) if pillars is None else pillars, **kwargs)
    return tmp_path


def bump_rows(path):
    return [line.split() for line in path.read_text().splitlines()
            if not line.startswith("#")]


def test_interposer_bumps_carry_the_net_of_the_pad_they_were_made_for(
        tmp_path, monkeypatch):
    export(tmp_path, monkeypatch)
    cell = "BUMP_CUPILLAR_OPT1__techa"
    assert bump_rows(tmp_path / "SUBSTRATE.bmap") == [
        ["D1_d_0_", cell, "350", "250", "D1_d_0_", "bus[0]"],
        ["D1_d_1_", cell, "150", "250", "D1_d_1_", "bus[1]"],
        ["D1_VDD", cell, "250", "360", "D1_VDD", "VDD"],
        ["D2_d_0_", cell, "750", "330", "D2_d_0_", "bus[0]"],
        ["D2_d_1_", cell, "650", "330", "D2_d_1_", "bus[1]"],
        ["D2_NC", cell, "700", "240", "-", "-"]]
    dbv = (tmp_path / "a.3dbv").read_text()
    assert "bmap: SUBSTRATE.bmap" in dbv
    assert "LEF_file: [cupillar_opt1__techa.lef]" in dbv
    assert (tmp_path / "cupillar_opt1__techa.lef").read_text() == "MACRO %s\n" % cell


def test_a_pillar_is_placed_from_the_interposers_corner(tmp_path, monkeypatch):
    """The manifest and the .chiplet share one frame, whose origin need not be
    the interposer's corner."""
    assembly = pair()
    for component in assembly["components"]:
        component["position"]["x"] += 40.0
        component["position"]["y"] -= 25.0
    export(tmp_path, monkeypatch, assembly)
    row = bump_rows(tmp_path / "SUBSTRATE.bmap")[0]
    assert row[2:4] == ["350", "250"]


def test_top_connects_both_sides_and_is_named_in_the_design(tmp_path, monkeypatch):
    export(tmp_path, monkeypatch)
    top = (tmp_path / "a.v").read_text()
    ports = {inst: dict(re.findall(r"\.(\w+)\((\w+)\)", body)) for inst, body in
             re.findall(r"^  \w+ (\w+) \(\n(.*?)\n  \);", top, re.S | re.M)}
    assert ports == {
        "interposer": {"D1_d_0_": "bus_0_", "D1_d_1_": "bus_1_", "D1_VDD": "VDD",
                       "D2_d_0_": "bus_0_", "D2_d_1_": "bus_1_"},
        "D1": {"d_0_": "bus_0_", "d_1_": "bus_1_", "VDD": "VDD"},
        "D2": {"d_0_": "bus_0_", "d_1_": "bus_1_"}}
    assert "verilog_file: a.v" in (tmp_path / "a.3dbx").read_text()


def test_a_name_with_a_dot_is_one_module_name_in_both_files(tmp_path, monkeypatch):
    assembly = pair()
    assembly["assembly"]["name"] = "pair.draft"
    export(tmp_path, monkeypatch, assembly)
    assert 'name: "pair_draft"' in (tmp_path / "a.3dbx").read_text()
    assert "module pair_draft ();" in (tmp_path / "a.v").read_text()


def test_repeated_pad_name_gets_a_port_per_bump(tmp_path, monkeypatch):
    """The target keeps one bump per port, so two pads of one name need two."""
    assembly, pins = pair(), copy.deepcopy(PINS)
    pins["D1"][1]["name"] = "d[0]"
    assembly["netlist"]["nets"][1]["connections"].pop(0)
    pillars = pillars_of(assembly)
    pillars[1]["pin_name"] = "d[0]"
    export(tmp_path, monkeypatch, assembly, pillars, die_pins=pins)
    bmap, = tmp_path.glob("DIE_A__*.bmap")
    assert [row[4:] for row in bump_rows(bmap)] == [
        ["d_0_", "bus[0]"], ["d_0__2", "bus[0]"], ["VDD", "VDD"]]


def test_check_script_has_one_rule_per_pair_of_bump_macros(tmp_path, monkeypatch):
    export(tmp_path, monkeypatch)
    lines = [line for line in (tmp_path / "a.check.tcl").read_text().splitlines()
             if not line.startswith("#")]
    rule = ("add_3dblox_alignment_marker_rule -master_a BUMP_CUPILLAR_OPT1__%s "
            "-master_b BUMP_CUPILLAR_OPT1__techa -tolerance 1.0")
    assert lines == [
        "read_3dbx {a.3dbx}", rule % "techb", rule % "techc", "check_3dblox",
        'puts "Nets compared at 6 of 6 die bumps: those with an interposer bump '
        'on the same point."']


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_script_says_where_nets_are_compared(tmp_path, monkeypatch, turn):
    """In every turn a pad meets its pillar; one 0.4 um off, within the rule's
    tolerance, does not, and the target compares no net there."""
    assembly = pair()
    assembly["components"][1]["rotation"]["z"] = float(turn)
    pillars = pillars_of(assembly)
    pillars[0]["x_um"] += 0.4
    export(tmp_path, monkeypatch, assembly, pillars=pillars)
    assert "Nets compared at 5 of 6 die bumps" in (tmp_path / "a.check.tcl").read_text()


def test_identifiers_are_valid_and_different():
    assert identifiers(["a[0]", "a_0_", "1v2", "wire", "a_0__2", "a[0"]) == [
        "a_0_", "a_0__2", "_1v2", "_wire", "a_0__2_2", "a_0"]


def without_netlist(assembly, pillars):
    del assembly["netlist"]


def odd_id(assembly, pillars):
    assembly["components"][0]["id"] = "carrier-1"


def no_pillars(assembly, pillars):
    pillars.clear()


def die_array(assembly, pillars):
    assembly["components"][1]["type"] = "die_array"


def another_die(assembly, pillars):
    pillars[0]["device_ref"] = "U9"


def die_without_pillars(assembly, pillars):
    del pillars[3:]


def another_method(assembly, pillars):
    pillars[0]["method"] = "cupillar_opt2"


def netlist_of_other_pads(assembly, pillars):
    assembly["netlist"]["nets"][2]["connections"][0]["pin"] = "VDDX"


def pillar_of_no_pad(assembly, pillars):
    pillars[2]["pin_name"] = ""


@pytest.mark.parametrize("edit, message", [
    (without_netlist, "no netlist"),
    (odd_id, "'carrier-1' cannot be used"),
    (no_pillars, "list of pillars is empty"),
    (another_die, "pillars of U9"),
    (die_array, "supports die and interposer components only"),
    (die_without_pillars, "has no pillars of D2"),
    (another_method, "D1 is mounted with cupillar_opt1, but .* pillars of "
                     "cupillar_opt1, cupillar_opt2"),
    (netlist_of_other_pads, r"netlist names 1 pad\(s\) of D1 .*: 'VDDX'"),
    (pillar_of_no_pad, r"pillar manifest names 1 pad\(s\) of D1 .*: ''"),
])
def test_refusals_write_nothing(tmp_path, monkeypatch, edit, message):
    assembly = pair()
    pillars = pillars_of(assembly)
    edit(assembly, pillars)
    out = tmp_path / "out"
    with pytest.raises(ExportError, match=message):
        export(out, monkeypatch, assembly, pillars)
    assert not out.exists()


@pytest.mark.parametrize("pins", [{"D1": PINS["D1"]}, {}])
def test_a_die_with_pillars_needs_its_pin_list(tmp_path, monkeypatch, pins):
    with pytest.raises(ExportError, match="add --pins D[12]=PINS_JSON"):
        export(tmp_path, monkeypatch, die_pins=pins)


def test_a_face_up_die_needs_no_pillars(tmp_path, monkeypatch):
    """A wire-bonded die stands beside the flipped ones without any."""
    assembly = pair()
    pillars = pillars_of(assembly)[:3]
    del assembly["components"][2]["orientation"]
    export(tmp_path, monkeypatch, assembly, pillars, die_pins={"D1": PINS["D1"]})
    assert {row[0][:2] for row in bump_rows(tmp_path / "SUBSTRATE.bmap")} == {"D1"}


def test_dies_with_records_are_refused(tmp_path):
    with pytest.raises(ExportError, match="works with --pins only"):
        export_views_fixture(tmp_path, top_verilog=None, pillars=pillars_of(pair()))


def test_command_line_takes_the_nets_of_the_design(tmp_path, monkeypatch, capsys):
    """The finished file of a KiCad export has no netlist; its design has."""
    monkeypatch.setattr(chiplet2dbx, "_bump_lef_generator", _StubGenerator)
    boxes = centred(pair())
    monkeypatch.setattr(chiplet2dbx, "load_die_box",
                        lambda contract, die, *args, **kwargs: boxes[die["id"]])
    design, assembly = pair(), pair()
    del assembly["netlist"]
    for name, doc in (("a", assembly), ("design", design)):
        (tmp_path / (name + ".chiplet")).write_text(yaml.safe_dump(doc, sort_keys=False))
    (tmp_path / "a.pillars.json").write_text(json.dumps({
        "schema": pillar_manifest.PILLAR_MANIFEST_SCHEMA, "version": "1.1.0",
        "units": "um", "pillars": [
            dict(p, diameter_um=44.0, moved_by_auto_resolve=False)
            for p in pillars_of(design)]}))
    for layout in ("d1.gds", "d2.gds"):
        (tmp_path / layout).touch()
    args = ["--chiplet", str(tmp_path / "a.chiplet"), "--out-dir", str(tmp_path / "out"),
            "--pillars", str(tmp_path / "a.pillars.json")]
    for ref, pins in PINS.items():
        path = tmp_path / (ref + ".pins.json")
        path.write_text(json.dumps({"dbu_um": 0.001, "pins": [
            {"name": p["name"], "center_x_dbu": p["x_um"] * 1000,
             "center_y_dbu": p["y_um"] * 1000} for p in pins]}))
        args += ["--pins", "%s=%s" % (ref, path), "--contract", "%s=%s" % (ref, tmp_path)]
    assert chiplet2dbx.main(args) != 0
    assert "give the design it was made from with --netlist" in capsys.readouterr().err
    assert chiplet2dbx.main(args + ["--netlist", str(tmp_path / "design.chiplet")]) == 0
    row = bump_rows(tmp_path / "out" / "SUBSTRATE.bmap")[0]
    assert row[2:] == ["350", "250", "D1_d_0_", "bus[0]"]


def test_an_empty_manifest_is_named(tmp_path):
    path = tmp_path / "a.pillars.json"
    path.write_text(json.dumps({
        "schema": pillar_manifest.PILLAR_MANIFEST_SCHEMA, "version": "1.1.0",
        "units": "um", "pillars": []}))
    with pytest.raises(ExportError, match="manifest .*a.pillars.json has no pillars"):
        chiplet2dbx.export_3dblox(pair(), tmp_path, pillars=path)


def test_netlist_of_another_design_is_refused():
    design, assembly = pair(), pair()
    with pytest.raises(ExportError, match="netlist of its own"):
        with_netlist(assembly, design, "design.chiplet")
    del assembly["netlist"]
    design["components"][1]["top_cell"] = "OTHER"
    with pytest.raises(ExportError, match=(
            r"^design.chiplet, .* dies are D1 \(OTHER\), D2 \(DIE_B\), "
            r"the assembly's are D1 \(DIE_A\)")):
        with_netlist(assembly, design, "design.chiplet")
    with pytest.raises(ExportError, match="^design.chiplet, .* has no netlist"):
        with_netlist(assembly, assembly, "design.chiplet")


def run_written_check(tmp_path, assembly, pillars):
    _export_with_bumps(assembly, tmp_path, PINS, pillars=pillars)
    script, = tmp_path.glob("*.check.tcl")
    return _run_openroad(tmp_path, script.name, read="source %s")


def moved_in_the_interposers_technology(assembly):
    """Both sides then have the same bump cell, and the rule names it twice."""
    interposer, d1 = assembly["components"][:2]
    d1["technology"] = interposer["technology"]
    moved(assembly)


# What the target reports: no edit, nothing; each edit, the pads and pillars
# without a counterpart within 1 um. The two dies' pads differ in place, so
# after a swap no pad meets a pillar, and no net is compared.
@needs_openroad_image
@pytest.mark.parametrize("edit, unmatched", [
    (None, 0), (swapped, 12), (moved, 6), (moved_in_the_interposers_technology, 6)])
def test_live_check_sees_a_die_in_the_wrong_place(tmp_path, edit, unmatched):
    assembly = pair()
    pillars = pillars_of(assembly)
    if edit:
        edit(assembly)
    output = run_written_check(tmp_path, assembly, pillars)
    if not edit:
        _assert_clean(output)
        assert "Nets compared at 6 of 6 die bumps" in output
    else:
        assert "Found %d alignment marker violation" % unmatched in output, output


@needs_openroad_image
@pytest.mark.parametrize("turn", [0, 90, 270])
def test_live_check_sees_two_nets_exchanged(tmp_path, turn):
    """In a turned die too, the target finds pads and pillars on one point."""
    assembly = pair()
    assembly["components"][1]["rotation"]["z"] = float(turn)
    pillars = pillars_of(assembly)
    pillars[0]["pin_name"], pillars[1]["pin_name"] = (
        pillars[1]["pin_name"], pillars[0]["pin_name"])
    output = run_written_check(tmp_path, assembly, pillars)
    found = {line for line in output.splitlines() if "[WARNING ODB-0208]" in line}
    assert len(found) == 2, output
    assert "alignment marker" not in output
    assert "Nets compared at 6 of 6 die bumps" in output
