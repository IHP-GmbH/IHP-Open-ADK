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
    _assert_clean, _export_with_bumps, _run_openroad, _skip_without_openroad_image,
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
    """Where the pillars belong: a flipped die shows its pads mirrored in x."""
    at = {c["id"]: c["position"] for c in assembly["components"]}
    return [{"device_ref": ref, "pin_name": pin["name"], "method": "cupillar_opt1",
             "x_um": at[ref]["x"] - pin["x_um"], "y_um": at[ref]["y"] + pin["y_um"]}
            for ref, pins in PINS.items() for pin in pins]


def swapped(assembly):
    dies = [c for c in assembly["components"] if c["type"] == "die"]
    dies[0]["position"], dies[1]["position"] = dies[1]["position"], dies[0]["position"]


def moved(assembly):
    assembly["components"][1]["position"]["x"] += 100.0


class _StubGenerator:
    @staticmethod
    def render_bump_lef(method_id, layer_name, *, macro_name):
        return "MACRO %s\n" % macro_name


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
    export(tmp_path, monkeypatch, assembly, die_pins=pins)
    bmap, = tmp_path.glob("DIE_A__*.bmap")
    assert [row[4:] for row in bump_rows(bmap)] == [
        ["d_0_", "bus[0]"], ["d_0__2", "bus[0]"], ["VDD", "VDD"]]


def test_check_script_has_one_rule_per_pair_of_bump_macros(tmp_path, monkeypatch):
    export(tmp_path, monkeypatch)
    lines = [line for line in (tmp_path / "a.check.tcl").read_text().splitlines()
             if not line.startswith("#")]
    rule = ("add_3dblox_alignment_marker_rule -master_a BUMP_CUPILLAR_OPT1__%s "
            "-master_b BUMP_CUPILLAR_OPT1__techa -tolerance 1.0")
    assert lines == ["read_3dbx {a.3dbx}", rule % "techb", rule % "techc",
                     "check_3dblox"]


def test_identifiers_are_valid_and_different():
    assert identifiers(["a[0]", "a_0_", "1v2", "wire", "a_0__2", "a[0"]) == [
        "a_0_", "a_0__2", "_1v2", "_wire", "a_0__2_2", "a_0"]


def _without_netlist(assembly):
    del assembly["netlist"]


def _odd_id(assembly):
    assembly["components"][0]["id"] = "carrier-1"


@pytest.mark.parametrize("edit, kwargs, message", [
    (_without_netlist, {}, "no netlist"),
    (_odd_id, {}, "'carrier-1' cannot be used"),
    (None, {"die_pins": {"D1": PINS["D1"]}}, "no pin list for D2, .* --pins D2=PINS_JSON"),
    (None, {"pillars": [dict(device_ref="U9", pin_name="A", x_um=1.0, y_um=1.0,
                             method="cupillar_opt1")]}, "pillars of U9"),
    (None, {"pillars": []}, "has no pillars"),
])
def test_refusals_write_nothing(tmp_path, monkeypatch, edit, kwargs, message):
    assembly = pair()
    if edit:
        edit(assembly)
    out = tmp_path / "out"
    with pytest.raises(ExportError, match=message):
        export(out, monkeypatch, assembly, **kwargs)
    assert not out.exists()


def test_dies_with_records_are_refused(tmp_path):
    with pytest.raises(ExportError, match="works with --pins only"):
        export_views_fixture(tmp_path, pillars=pillars_of(pair()))


def _files(tmp_path, assembly, design):
    """The assembly as a KiCad export leaves it (no netlist), its design, its
    pillars and its pin lists, as files."""
    (tmp_path / "a.chiplet").write_text(yaml.safe_dump(assembly, sort_keys=False))
    (tmp_path / "design.chiplet").write_text(yaml.safe_dump(design, sort_keys=False))
    (tmp_path / "a.pillars.json").write_text(json.dumps({
        "schema": pillar_manifest.PILLAR_MANIFEST_SCHEMA, "version": "1.1.0",
        "units": "um",
        "pillars": [dict(p, diameter_um=44.0, moved_by_auto_resolve=False)
                    for p in pillars_of(pair())]}))


@pytest.mark.parametrize("edit, message", [
    (None, None),
    (lambda design: design["components"][1].update(top_cell="OTHER"), r"dies are D1 \(OTHER\), D2 \(DIE_B\), the assembly's are D1 \(DIE_A\)"),
    (_without_netlist, "has no netlist"),
])
def test_netlist_comes_from_the_design(tmp_path, monkeypatch, edit, message):
    assembly, design = pair(), pair()
    _without_netlist(assembly)
    if edit:
        edit(design)
        with pytest.raises(ExportError, match=message):
            with_netlist(assembly, design)
        return
    _files(tmp_path, assembly, design)
    loaded = with_netlist(
        chiplet2dbx.load_chiplet(tmp_path / "a.chiplet"),
        chiplet2dbx.load_chiplet(tmp_path / "design.chiplet"))
    out = export(tmp_path / "out", monkeypatch, loaded,
                 pillars=tmp_path / "a.pillars.json")
    assert bump_rows(out / "SUBSTRATE.bmap")[0][5] == "bus[0]"
    with pytest.raises(ExportError, match="netlist of its own"):
        with_netlist(loaded, design)


# What the target reports: no edit, nothing; each edit, the pads and pillars
# without a counterpart within 1 um. The two dies' pads differ in place, so
# after a swap no pad meets a pillar, and no net is compared.
@needs_openroad_image
@pytest.mark.parametrize("edit, unmatched", [(None, 0), (swapped, 12), (moved, 6)])
def test_live_check_sees_a_die_in_the_wrong_place(tmp_path, edit, unmatched):
    assembly = pair()
    pillars = pillars_of(assembly)
    if edit:
        edit(assembly)
    _dbv, dbx, _extra = _export_with_bumps(assembly, tmp_path, PINS, pillars=pillars)
    script = next(tmp_path.glob("*.check.tcl")).read_text().splitlines()
    rules = [line for line in script if line.startswith("add_3dblox")]
    output = _run_openroad(tmp_path, dbx.name, before_check=rules)
    if not edit:
        _assert_clean(output)
    else:
        assert "Found %d alignment marker violation" % unmatched in output, output


@needs_openroad_image
def test_live_check_sees_two_nets_exchanged(tmp_path):
    assembly = pair()
    pillars = pillars_of(assembly)
    pillars[0]["pin_name"], pillars[1]["pin_name"] = (
        pillars[1]["pin_name"], pillars[0]["pin_name"])
    _dbv, dbx, _extra = _export_with_bumps(assembly, tmp_path, PINS, pillars=pillars)
    output = _run_openroad(tmp_path, dbx.name)
    assert output.count("[WARNING ODB-0208]") == 2, output
