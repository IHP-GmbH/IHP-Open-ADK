# SPDX-License-Identifier: Apache-2.0
"""An adapter's own numbers are the ones that judge, or the deck stops.

The layout breaks the space (90 um) and the pitch (150 um) of an invented bump
method, and keeps those of the IHP copper pillar: judged with the pillar's
numbers it would be clean.
"""

import json
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import klayout.db as kdb
import pytest

from adk_rule_params import load_rule_params
from conftest import _write_manifest
from run_drc import EXIT_ENGINE, get_rules_with_violations

ADK_ROOT = Path(__file__).resolve().parents[1]
RUNNER = ADK_ROOT / "klayout" / "drc" / "run_drc.py"

pytestmark = [
    pytest.mark.klayout_cli,
    pytest.mark.skipif(
        shutil.which("klayout") is None,
        reason="klayout CLI not on PATH (runner shells `klayout -b`)"),
]

ATTACHMENT_LAYER = (999, 0)  # must match test_interposer_adapter.drc
TEST_ADAPTER = ADK_ROOT / "tests" / "fixtures" / "test_interposer_adapter.drc"
OWN = {"IXN_spacing": "90.0", "IXN_pitch": "150.0", "IXN_pad_size": "60.0"}


@pytest.fixture
def two_bumps(tmp_path):
    """One die with two openings of 60 um, 50 um apart, 110 um from centre to
    centre."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    openings = top.shapes(layout.layer(*ATTACHMENT_LAYER))
    for x in (150_000, 260_000):
        openings.insert(kdb.Polygon.ellipse(
            kdb.Box(x - 30_000, 220_000, x + 30_000, 280_000), 256))
    gds = tmp_path / "two_bumps.gds"
    layout.write(str(gds))
    _write_manifest(gds, [(0, 0, 500, 500)])
    return gds


@pytest.fixture
def run(two_bumps, tmp_path, monkeypatch):
    """Run the check on ``two_bumps``: with a bump adapter that sets
    ``numbers``, or with none; with a per-method file that gives ``method`` to
    the die; with one more line in either adapter."""
    def _run(numbers=None, method=None, interposer_line="", bump_line=""):
        interposer = tmp_path / "my_interposer.drc"
        interposer.write_text(f"{interposer_line}\n{TEST_ADAPTER.read_text()}")
        bumps = tmp_path / "my_bumps.drc"
        bumps.write_text("".join(
            f"interconnect_rules['{key}'] = {value}\n"
            for key, value in (numbers or {}).items()) + bump_line)
        layer = tmp_path / "config" / "adk-tools" / "registry.json"
        layer.parent.mkdir(parents=True)
        layer.write_text(json.dumps({
            "schema": "adk-registry", "version": "1.0",
            "adapters": {"my_interposer": str(interposer), "my_bumps": str(bumps)}}))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
        command = [sys.executable, str(RUNNER), "--path", str(two_bumps),
                   "--interposer-adapter", "my_interposer",
                   "--run_dir", str(tmp_path / "run"),
                   "--report", str(tmp_path / "report.lyrdb")]
        if numbers is not None:
            command += ["--interconnect-adapter", "my_bumps"]
        if method is not None:
            methods = tmp_path / "methods.json"
            methods.write_text(json.dumps({
                "schema": "adk-ixn-methods", "version": "1.0.0",
                "methods": {"mine": {**method, "dies": ["U1"]}},
            }).replace("Infinity", "1e999"))  # JSON has no word for it
            command += ["--interconnect-methods", str(methods)]
        proc = subprocess.run(command, capture_output=True, text=True)
        return proc.returncode, proc.stdout + proc.stderr
    return _run


def _rows(tmp_path):
    root = ET.parse(tmp_path / "report.lyrdb").getroot()
    return {row.findtext("name"): row.findtext("description")
            for row in root.findall("categories/category")}


def _without(*keys):
    return {key: value for key, value in OWN.items() if key not in keys}


def test_the_stated_numbers_judge(run, tmp_path):
    code, printed = run(OWN)
    assert code == 1, printed
    assert get_rules_with_violations(tmp_path / "report.lyrdb") == {"IXN.b", "IXN.e"}
    assert "not checked: IXN" not in printed


@pytest.mark.parametrize("missing", [
    ("IXN_spacing",), ("IXN_pitch",), ("IXN_pad_size",),
    ("IXN_spacing", "IXN_pitch"), tuple(OWN)], ids=", ".join)
def test_a_missing_number_stops_the_deck(run, tmp_path, missing):
    code, printed = run(_without(*missing))
    assert code == EXIT_ENGINE, printed
    assert (f'Interconnect adapter "{tmp_path / "my_bumps.drc"}" does not set '
            f"{', '.join(missing)}. Add one line for each, with your own value in "
            f"micrometres: interconnect_rules['{missing[0]}'] = <number>. No value "
            f"is assumed for a number that is left out.") in printed
    assert "ADK DRC PASSED" not in printed


@pytest.mark.parametrize("key, value, shown", [
    ("IXN_spacing", "nil", "nil"), ("IXN_spacing", "'wide'", '"wide"'),
    ("IXN_spacing", "0", "0"), ("IXN_spacing", "-5.0", "-5.0"),
    ("IXN_spacing", "0.0 / 0.0", "NaN"), ("IXN_spacing", "1.0 / 0.0", "Infinity"),
    ("IXN_pitch", "nil", "nil"), ("IXN_pad_size", "nil", "nil")])
def test_an_unusable_number_stops_the_deck(run, tmp_path, key, value, shown):
    code, printed = run({**OWN, key: value})
    assert code == EXIT_ENGINE, printed
    assert (f'Interconnect adapter "{tmp_path / "my_bumps.drc"}" sets {key} to '
            f"{shown}. It must be a number larger than 0, in micrometres.") in printed


@pytest.mark.parametrize("numbers", [OWN, _without("IXN_spacing")],
                         ids=["beside the right name", "in its place"])
def test_a_misspelled_number_stops_the_deck(run, tmp_path, numbers):
    code, printed = run({**numbers, "IXN_Spacing": "90.0"})
    assert code == EXIT_ENGINE, printed
    assert (f'Interconnect adapter "{tmp_path / "my_bumps.drc"}" sets '
            "interconnect_rules['IXN_Spacing'], which is not a rule value of this "
            "check. It has IXN_pad_size, IXN_pitch, IXN_spacing.") in printed


def test_the_interposer_adapter_does_not_supply_a_bump_number(run):
    code, printed = run(_without("IXN_pitch"),
                        interposer_line="interconnect_rules['IXN_pitch'] = 75.0")
    assert code == EXIT_ENGINE, printed
    assert "does not set IXN_pitch." in printed


# --- the per-method file ---------------------------------------------------- #
METHOD = {"IXN_spacing": 90, "IXN_pitch": 150, "IXN_pad_size": 60}


def test_a_per_method_file_alone_checks_the_bumps(run, tmp_path):
    code, printed = run(method=METHOD)
    assert code == 1, printed
    assert get_rules_with_violations(tmp_path / "report.lyrdb") == {
        "IXN.b.mine", "IXN.e.mine"}
    assert not {"IXN.b", "IXN.e"} & set(_rows(tmp_path))
    assert "not checked: IXN" not in printed


def test_a_per_method_file_does_not_stand_in_for_the_adapter(run):
    """The adapter's numbers judge the bumps outside the listed dies."""
    code, printed = run({}, method=METHOD)
    assert code == EXIT_ENGINE, printed
    assert "does not set IXN_spacing, IXN_pitch, IXN_pad_size" in printed


@pytest.mark.parametrize("key, value, shown", [
    ("IXN_spacing", None, "null"), ("IXN_spacing", "wide", '"wide"'),
    ("IXN_spacing", 0, "0"), ("IXN_spacing", -90, "-90"),
    ("IXN_spacing", float("inf"), "Infinity"),
    ("IXN_pitch", None, "null"), ("IXN_pad_size", None, "null")])
def test_an_unusable_number_of_a_method_stops_the_deck(
        run, tmp_path, key, value, shown):
    code, printed = run(method={**METHOD, key: value})
    assert code == EXIT_ENGINE, printed
    assert (f'Interconnect methods file "{tmp_path / "methods.json"}" sets {key} '
            f"of method 'mine' to {shown}. It must be a number larger than 0, in "
            f"micrometres.") in printed


# --- the assembly rules' values --------------------------------------------- #
@pytest.mark.parametrize("line, fault", [
    ("drc_rules['ASM_B'] = 300.0",
     "drc_rules['ASM_B'], which is not a rule value of this check. It has "
     f"{', '.join(sorted(load_rule_params(ADK_ROOT)))}."),
    ("drc_rules['ASM_b'] = nil",
     "ASM_b to nil. It must be a number, 0 or larger."),
    ("drc_rules['ASM_e'] = 'large'",
     'ASM_e to "large". It must be a number, 0 or larger.'),
    ("drc_rules['ASM_g'] = -1.0",
     "ASM_g to -1.0. It must be a number, 0 or larger."),
], ids=["misspelled", "nil", "text", "negative"])
@pytest.mark.parametrize("where", ["interposer", "interconnect"])
def test_a_rule_value_nobody_can_use_stops_the_deck(run, tmp_path, where, line, fault):
    """The bump adapter runs after the interposer adapter in the same source, so
    a line in either one moves the assembly rules; the text names its file."""
    if where == "interposer":
        code, printed = run(OWN, interposer_line=line)
        adapter = f'Interposer adapter "{tmp_path / "my_interposer.drc"}"'
    else:
        code, printed = run(OWN, bump_line=line)
        adapter = f'Interconnect adapter "{tmp_path / "my_bumps.drc"}"'
    assert code == EXIT_ENGINE, printed
    assert f"{adapter} sets {fault}" in printed


def test_a_rule_value_of_zero_is_a_value(run):
    code, printed = run(interposer_line="drc_rules['ASM_b'] = 0")
    assert code == 0, printed


# --- a rule value no adapter sets --------------------------------------------- #
ADK_RULES = load_rule_params(ADK_ROOT)
RULE_TEXTS = {
    "ASM_b": f"ASM.b : Min. chiplet-to-chiplet spacing is {ADK_RULES['ASM_b']} um",
    "ASM_e": f"ASM.e : Min. chiplet area is {ADK_RULES['ASM_e']} um2",
    "ASM_g": f"ASM.g : Min. die edge to wire-bond pad distance is {ADK_RULES['ASM_g']} um",
}
WIRE_BOND_PADS = "wire_bond_pad_input = lambda { |src| src.polygons(998, 0) }"


def _said(tmp_path, *keys):
    """The lines a run prints when the interposer adapter leaves ``keys`` out."""
    adapter = tmp_path / "my_interposer.drc"
    return [f"{RULE_TEXTS[key]}. This is the ADK's own number: interposer adapter "
            f'"{adapter}" does not set {key}.' for key in keys]


def _own_number_lines(printed):
    return [line.split(": ", 1)[1] for line in printed.splitlines()
            if "the ADK's own number" in line]


HINT = ("If your process needs another number, set it at the top of the adapter, one "
        "line for each: drc_rules['{}'] = <number>.")


@pytest.mark.parametrize("line, left_out", [
    ("", ["ASM_b", "ASM_e"]),
    ("drc_rules['ASM_b'] = 300.0", ["ASM_e"]),
    (f"drc_rules['ASM_b'] = {ADK_RULES['ASM_b']}", ["ASM_e"]),
    ("drc_rules.merge!('ASM_b' => 300.0, 'ASM_e' => 1.0)", []),
    ("drc_rules['ASM_b'] = drc_rules['ASM_b'] + 100", ["ASM_e"]),
], ids=["none-set", "one-set", "set-to-the-same-number", "both-set", "computed"])
def test_a_rule_value_left_out_is_said(run, tmp_path, line, left_out):
    """Said on the terminal, by name and with the number; exit code and report
    are those of any run."""
    code, printed = run(OWN, interposer_line=line)
    assert code == 1, printed
    assert _own_number_lines(printed) == _said(tmp_path, *left_out)
    assert printed.count("If your process needs another number") == bool(left_out)
    if left_out:
        assert HINT.format(left_out[0]) in printed
    assert "own number" not in (tmp_path / "report.lyrdb").read_text()


def _put_the_die_in_a_cell(two_bumps):
    """Interposer pads are told from die pads by the die's cell."""
    sidecar = two_bumps.with_suffix(".boundaries.json")
    manifest = json.loads(sidecar.read_text())
    layout = kdb.Layout()
    layout.read(str(two_bumps))
    layout.top_cell().insert(kdb.CellInstArray(
        layout.create_cell("DIE").cell_index(), kdb.Trans()))
    layout.write(str(two_bumps))
    manifest["boundaries"][0].update(instance="U1", source_die="DIE", cell="DIE")
    sidecar.write_text(json.dumps(manifest))


def test_the_wire_bond_distance_is_said_when_there_are_pads(run, two_bumps, tmp_path):
    _put_the_die_in_a_cell(two_bumps)
    _, printed = run(OWN, interposer_line=WIRE_BOND_PADS)
    assert _own_number_lines(printed) == _said(tmp_path, "ASM_b", "ASM_e", "ASM_g")


def test_a_bump_adapter_that_sets_a_rule_value_counts(run, tmp_path):
    _, printed = run(OWN, bump_line="drc_rules['ASM_b'] = 300.0\n")
    assert _own_number_lines(printed) == _said(tmp_path, "ASM_e")


@pytest.mark.parametrize("key", sorted(RULE_TEXTS))
def test_a_rule_value_the_adk_does_not_state_stops_the_run(
        run, two_bumps, tmp_path, monkeypatch, key):
    tree = tmp_path / "adk"
    shutil.copytree(ADK_ROOT, tree, ignore=shutil.ignore_patterns(".git", "tests", "docs"))
    table = tree / "config" / "rule_params.json"
    data = json.loads(table.read_text())
    del data["rules"][key]
    table.write_text(json.dumps(data))
    monkeypatch.setattr(sys.modules[__name__], "RUNNER", tree / "klayout" / "drc" / "run_drc.py")
    _put_the_die_in_a_cell(two_bumps)
    code, printed = run(OWN, interposer_line=WIRE_BOND_PADS)
    assert code == 2, printed
    assert f"ADK rule parameters have no '{key}'" in printed


# --- what a run did not check ------------------------------------------------ #
def test_without_a_bump_adapter_the_report_says_what_was_not_checked(run, tmp_path):
    code, printed = run()
    assert code == 0, printed
    rows = _rows(tmp_path)
    for rule, what in (("IXN.b", "spacing"), ("IXN.e", "pitch")):
        reason = (f"no interconnect adapter was given, so there is no bump {what} "
                  f"to check against")
        assert rows[rule] == f"{rule} : not applicable: {reason}"
        assert f"ADK DRC not checked: {rule} ({reason})" in printed


@pytest.mark.parametrize("numbers", [None, OWN], ids=["clean", "findings"])
def test_every_run_says_that_the_edge_is_not_checked(run, tmp_path, numbers):
    """Said on the terminal only: the report has no row for a rule that does
    not exist yet."""
    _, printed = run(numbers)
    assert ("ADK DRC not checked: ASM.h (this check does not read the "
            "interposer's outline, so a chiplet over its edge is not found)") in printed
    assert "ASM.h" not in _rows(tmp_path)
