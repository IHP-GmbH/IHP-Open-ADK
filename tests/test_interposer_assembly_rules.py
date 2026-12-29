# SPDX-License-Identifier: Apache-2.0
"""An interposer that states its own distances between dies is checked by them.

Its file replaces the ADK's whole (``--assembly-rules``), and its adapter begins
with a line that stops every check started without the file. Two dies stand
150 um apart: too near for the ADK's 200 um, far enough for the interposer's 120.
"""

import json
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import klayout.db as kdb
import pytest

from adk_rule_params import (GUARD_LINES, NO_FILE_GIVEN, AssemblyRulesError, check_assembly_rules,
                             has_guard_line, load_rule_params, read_assembly_rules)
from conftest import _write_manifest
from run_drc import EXIT_ENGINE, get_rules_with_violations

ADK_ROOT = Path(__file__).resolve().parents[1]
RUNNER = ADK_ROOT / "klayout" / "drc" / "run_drc.py"
GENERATOR = ADK_ROOT / "kicad" / "dru" / "generate_assembly_dru.py"
ADAPTER = (ADK_ROOT / "tests" / "fixtures" / "test_interposer_adapter.drc").read_text()
PADS = "wire_bond_pad_input = lambda { |src| src.polygons(998, 0) }\n"
BUMPS = "".join(f"interconnect_rules['IXN_{key}'] = {value}\n"
                for key, value in (("spacing", 1.0), ("pitch", 2.0), ("pad_size", 1.0)))
STATED = {"ASM_b": 120.0, "ASM_e": 10000.0, "ASM_g": 200.0}

needs_klayout = pytest.mark.skipif(shutil.which("klayout") is None,
                                   reason="klayout CLI not on PATH (runner shells `klayout -b`)")


def _file(tmp_path, rules=STATED, **change):
    path = tmp_path / "assembly_rules.json"
    path.write_text(json.dumps({"version": "0.3", "rules": rules, **change}))
    return path


def _adapter(tmp_path, first=GUARD_LINES[0] + "\n", more=""):
    path = tmp_path / "kit.drc"
    path.write_text(first + ADAPTER + more, newline="")
    return path


# --- the file ----------------------------------------------------------------- #
NUMBER = " It must be a number larger than 0."
WRONG = {
    "invented rule": ({"rules": {**STATED, "ASM_h": 1.0}},
                      "states the rule ASM_h, which this tool does not know, so it could not be "
                      "checked. Nothing was run. It knows ASM_b, ASM_e and ASM_g. Correct the "
                      "name, or use a newer version of the tool."),
    "invented rule described": ({"rule_descriptions": {"ASM_h": "x"}}, "states the rule ASM_h,"),
    "unknown key": ({"by_method": {}},
                    "has the key by_method, which this tool does not know. Nothing was run. The "
                    "file may have description, version, rules and rule_descriptions."),
    "no distance": ({"rules": {"ASM_e": 1.0}},
                    "does not state ASM_b. An interposer's own file is used whole, and no value "
                    "is taken from the ADK in its place. Add ASM_b."),
    "no area": ({"rules": {"ASM_b": 1.0}}, "does not state ASM_e."),
    "no rules": ({"rules": None}, "has no object rules."),
    "zero": ({"rules": {**STATED, "ASM_b": 0}}, "states ASM_b as 0." + NUMBER),
    "zero area": ({"rules": {**STATED, "ASM_e": 0}}, "states ASM_e as 0." + NUMBER),
    "negative": ({"rules": {**STATED, "ASM_g": -1.5}}, "states ASM_g as -1.5." + NUMBER),
    "text": ({"rules": {**STATED, "ASM_b": "120"}}, 'states ASM_b as "120".' + NUMBER),
    "true": ({"rules": {**STATED, "ASM_b": True}}, "states ASM_b as true." + NUMBER),
    "NaN": ({"rules": {**STATED, "ASM_b": float("nan")}}, "states ASM_b as NaN." + NUMBER),
    "Infinity": ({"rules": {**STATED, "ASM_b": float("inf")}},
                 "states ASM_b as Infinity." + NUMBER),
    "another major": ({"version": "1.0"}, "version 1.0 is of another major than 0.3"),
    "no version": ({"version": None}, "version null is not a version."),
}


@pytest.mark.parametrize("case", WRONG)
def test_a_file_that_cannot_be_used_is_refused(tmp_path, case):
    change, words = WRONG[case]
    path = _file(tmp_path, **change)
    with pytest.raises(AssemblyRulesError) as caught:
        read_assembly_rules(path)
    assert str(caught.value).startswith(str(path)) and words in str(caught.value)


def test_a_file_is_read_as_it_stands(tmp_path):
    assert read_assembly_rules(_file(tmp_path)) == STATED
    without = {key: STATED[key] for key in ("ASM_b", "ASM_e")}
    assert read_assembly_rules(_file(tmp_path, without)) == without


def test_a_newer_form_is_read_and_said(tmp_path):
    seen = []
    path = _file(tmp_path, version="0.4")
    assert read_assembly_rules(path, on_warn=seen.append) == STATED
    assert seen == [f"{path}: version '0.4' is newer than the supported '0.3' (same major 0); "
                    "reading it as '0.3'; anything in it that this version does not know is refused"]


def test_a_file_that_is_not_there_is_refused(tmp_path):
    with pytest.raises(AssemblyRulesError, match="cannot be read: No such file or directory. No "
                       "other values were used in its place. Check the path given to --assembly-rules."):
        read_assembly_rules(tmp_path / "none.json")


def test_the_adks_own_file_would_pass_as_an_interposers():
    assert read_assembly_rules(ADK_ROOT / "config" / "rule_params.json") == load_rule_params(ADK_ROOT)


# --- the adapter --------------------------------------------------------------- #
@pytest.mark.parametrize("first, found", [
    (GUARD_LINES[0] + "\n", True), (f"# a comment\r\n\r\n  {GUARD_LINES[0]} \r\n", True),
    ("", False), (f"# {GUARD_LINES[0]}\n", False), (f"x = 1\n{GUARD_LINES[0]}\n", False),
    (f"=begin\n{GUARD_LINES[0]}\n=end\n", False), (GUARD_LINES[0][:-1] + "\n", False)],
    ids=["first", "windows-ends", "absent", "commented", "second", "in-a-block", "cut"])
def test_the_line_is_the_first_line_of_code(tmp_path, first, found):
    adapter = _adapter(tmp_path, first)
    assert has_guard_line(adapter) is found
    path = _file(tmp_path)
    if found:
        assert check_assembly_rules(path, adapter) == STATED
        return
    with pytest.raises(AssemblyRulesError) as caught:
        check_assembly_rules(path, adapter)
    assert str(caught.value) == (
        f"The interposer adapter {adapter} does not start with the line that belongs to a kit "
        f"with its own distances, so {path} was not used and nothing was checked. If this is the "
        f"kit's own adapter, make this its first line of code: {GUARD_LINES[0]}\nIf the file "
        "belongs to another kit, give that kit's adapter.")


@pytest.mark.parametrize("kind", ["interposer", "interconnect"])
@pytest.mark.parametrize("line", ["drc_rules['ASM_b'] = 90.0", "drc_rules.merge!('ASM_b' => 90.0)",
                                  "# drc_rules['ASM_b'] = 90.0"])
def test_an_adapter_does_not_set_what_the_file_states(tmp_path, kind, line):
    bumps = tmp_path / "bumps.drc"
    bumps.write_text(BUMPS + (line if kind == "interconnect" else ""))
    adapter = _adapter(tmp_path, more=line if kind == "interposer" else "")
    with pytest.raises(AssemblyRulesError) as caught:
        check_assembly_rules(_file(tmp_path), adapter, bumps)
    assert re.fullmatch(
        rf"The {kind} adapter \S+ names drc_rules in line \d+, and the interposer states its own "
        r"values in \S+\. A line of an adapter would replace one of them, so nothing was checked\. "
        r"Take the line out, and set the value in the file\.", str(caught.value))


def test_an_adapter_in_another_encoding_is_read(tmp_path):
    adapter = tmp_path / "kit.drc"
    adapter.write_bytes(b"# Stra\xdfe\n" + GUARD_LINES[0].encode() + b"\n")
    assert has_guard_line(adapter)


def test_the_page_for_adapters_gives_the_line():
    page = (ADK_ROOT / "pdk_adapters" / "interposer" / "README.md").read_text()
    assert f"```ruby\n{GUARD_LINES[0]}\n```" in page


# --- the check ------------------------------------------------------------------ #
@pytest.fixture
def check(tmp_path, monkeypatch):
    """Run the check on two dies ``gap`` um apart, and a wire-bond pad ``pad`` um below
    the first, with the interposer adapter ``adapter``."""
    def _check(rules_file, adapter, gap=150, pad=None):
        gds = tmp_path / "two.gds"
        layout = kdb.Layout()
        layout.dbu = 0.001
        top = layout.create_cell("TOP")
        for name in ("U1_TEST", "U2_TEST"):
            top.insert(kdb.CellInstArray(layout.create_cell(name).cell_index(), kdb.Trans()))
        top.shapes(layout.layer(999, 0)).insert(kdb.DBox(100, 100, 110, 110))
        if pad is not None:
            top.shapes(layout.layer(998, 0)).insert(kdb.DBox(100, -pad - 80, 180, -pad))
        layout.write(str(gds))
        _write_manifest(gds, [(0, 0, 500, 500), (500 + gap, 0, 1000 + gap, 500)])
        _register(tmp_path, monkeypatch, adapter)
        report = tmp_path / "report.lyrdb"
        report.unlink(missing_ok=True)
        command = [sys.executable, str(RUNNER), "--path", str(gds), "--interposer-adapter", "kit",
                   "--run_dir", str(tmp_path / "run"), "--report", str(report)]
        if rules_file is not None:
            command += ["--assembly-rules", str(rules_file)]
        done = subprocess.run(command, capture_output=True, text=True)
        found = get_rules_with_violations(report) if report.is_file() else None
        return done.returncode, done.stdout + done.stderr, found
    return _check


def _register(tmp_path, monkeypatch, adapter):
    layer = tmp_path / "config" / "adk-tools" / "registry.json"
    layer.parent.mkdir(parents=True, exist_ok=True)
    layer.write_text(json.dumps({"schema": "adk-registry", "version": "1.0",
                                 "adapters": {"kit": str(adapter)}}))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))


@needs_klayout
@pytest.mark.klayout_cli
def test_the_interposers_distance_judges(check, tmp_path):
    rules, adapter = _file(tmp_path), _adapter(tmp_path)
    code, printed, found = check(rules, adapter, gap=121)
    assert (code, found) == (0, set()), printed
    assert (f"ASM.b : Min. chiplet-to-chiplet spacing is 120.0 um. The interposer states this "
            f"number in {rules}.") in printed
    assert "the ADK's own number" not in printed and "If your process needs" not in printed
    code, printed, found = check(rules, adapter, gap=119)
    assert (code, found) == (1, {"ASM.b"}), printed
    names = {row.findtext("description") for row in
             ET.parse(tmp_path / "report.lyrdb").getroot().findall("categories/category")}
    assert "ASM.b : Min. chiplet-to-chiplet spacing is 120.0 um" in names


@needs_klayout
@pytest.mark.klayout_cli
def test_a_larger_distance_judges_too(check, tmp_path):
    """Dies the ADK's 200 um would pass."""
    rules = _file(tmp_path, {**STATED, "ASM_b": 300.0})
    code, printed, found = check(rules, _adapter(tmp_path), gap=299)
    assert (code, found) == (1, {"ASM.b"}), printed


@needs_klayout
@pytest.mark.klayout_cli
def test_a_check_without_the_file_is_refused(check, tmp_path):
    code, printed, found = check(None, _adapter(tmp_path))
    assert (code, found) == (1, None), printed
    assert NO_FILE_GIVEN in printed


@needs_klayout
@pytest.mark.klayout_cli
def test_the_adapter_itself_stops_a_deck_without_the_file(check, tmp_path):
    """As an ADK that does not know the option starts it, or a person by hand."""
    adapter = _adapter(tmp_path)
    assert check(_file(tmp_path), adapter)[0] == 0
    deck = ["klayout", "-b", "-r", str(RUNNER.with_name("adk_assembly.drc")),
            "-rd", f"input={tmp_path / 'two.gds'}", "-rd", f"adapter={adapter}",
            "-rd", f"report={tmp_path / 'by_hand.lyrdb'}", "-rd", "topcell=TOP",
            "-rd", f"manifest={tmp_path / 'two.boundaries.json'}"]
    given = [*deck, "-rd", f"assembly_rules={tmp_path / 'assembly_rules.json'}"]
    assert subprocess.run(given, capture_output=True).returncode == 0
    done = subprocess.run(deck, capture_output=True, text=True)
    assert done.returncode != 0 and NO_FILE_GIVEN in done.stdout + done.stderr


@needs_klayout
@pytest.mark.klayout_cli
def test_without_line_and_file_the_adks_number_judges(check, tmp_path):
    code, printed, found = check(None, _adapter(tmp_path, first=""))
    assert (code, found) == (1, {"ASM.b"}), printed
    assert "spacing is 200.0 um. This is the ADK's own number" in printed


@needs_klayout
@pytest.mark.klayout_cli
@pytest.mark.parametrize("fault", ["file", "adapter"])
def test_a_refused_check_writes_no_report(check, tmp_path, fault):
    rules = _file(tmp_path, {**STATED, "ASM_b": True} if fault == "file" else STATED)
    adapter = _adapter(tmp_path, **({"first": ""} if fault == "adapter" else {}))
    code, printed, found = check(rules, adapter)
    assert (code, found) == (1, None)
    assert ("states ASM_b as true." if fault == "file" else "does not start with the line") in printed


@needs_klayout
@pytest.mark.klayout_cli
def test_the_pad_distance_is_asked_for_only_with_pads(check, tmp_path):
    without = {key: STATED[key] for key in ("ASM_b", "ASM_e")}
    code, printed, found = check(_file(tmp_path, without), _adapter(tmp_path))
    assert (code, found) == (0, set()), printed
    code, printed, _ = check(_file(tmp_path, without), _adapter(tmp_path, more=PADS), pad=160)
    assert code == EXIT_ENGINE
    assert (f"{tmp_path / 'assembly_rules.json'} does not state ASM_g. An interposer's own file is "
            "used whole, and no value is taken from the ADK in its place. Add ASM_g.") in printed
    near = _file(tmp_path, {**STATED, "ASM_g": 150.0})
    code, printed, found = check(near, _adapter(tmp_path, more=PADS), pad=160)
    assert (code, found) == (0, set()), printed
    code, printed, found = check(near, _adapter(tmp_path, more=PADS), pad=140)
    assert (code, found) == (1, {"ASM.g"}), printed


# --- the KiCad rules --------------------------------------------------------------- #
def _generate(*args):
    done = subprocess.run([sys.executable, str(GENERATOR), *map(str, args)],
                          capture_output=True, text=True)
    return done.returncode, done.stdout, done.stderr


def test_the_kicad_rules_use_the_file_and_name_it(tmp_path, monkeypatch):
    rules = _file(tmp_path)
    _register(tmp_path, monkeypatch, _adapter(tmp_path))
    code, out, err = _generate("--interposer-adapter", "kit", "--assembly-rules", rules)
    assert (code, err) == (0, "")
    assert f"# Source: {rules}, stated by the interposer of adapter kit\n" in out
    assert "(min 0.12mm)" in out


def test_the_kicad_rules_hold_the_adapter_to_the_file(tmp_path, monkeypatch):
    _register(tmp_path, monkeypatch, _adapter(tmp_path))
    assert _generate("--interposer-adapter", "kit") == (1, "", f"error: {NO_FILE_GIVEN}\n")
    _register(tmp_path, monkeypatch, _adapter(tmp_path, first=""))
    code, out, err = _generate("--interposer-adapter", "kit", "--assembly-rules", _file(tmp_path))
    assert (code, out) == (1, "") and "does not start with the line" in err


def test_the_two_files_are_not_given_together(tmp_path):
    code, _, err = _generate("--rule-params", "a.json", "--assembly-rules", "b.json")
    assert code == 2 and "not allowed with argument" in err
