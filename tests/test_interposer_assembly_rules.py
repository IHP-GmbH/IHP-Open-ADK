# SPDX-License-Identifier: Apache-2.0
"""An interposer that states its own distances between dies is checked by them.

Its file replaces the ADK's whole (``--assembly-rules``), and its adapter begins
with a line that stops every check started without the file. Two dies stand
150 um apart: too near for the ADK's 200 um, far enough for the interposer's 120.
"""

import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import klayout.db as kdb
import pytest

import adk_rule_params
from adk_rule_params import (GUARD_LINES, NO_FILE_GIVEN, AssemblyRulesError,
                             check_assembly_rules, has_guard_line, load_rule_params,
                             parse_adapter_overrides, read_assembly_rules)
from conftest import _write_manifest
from test_chiplet2dbx import _copies_match_pin, _judge_pin_verdict, _spec_root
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


def _knowing_a_rule_more(tmp_path):
    """The start of a command that runs a script of the ADK whose list of rules has ASM_x too,
    which a file may leave out. No rule of today may be, except the pads'."""
    schema = json.loads(adk_rule_params.RULE_PARAMS_SCHEMA.read_text())
    schema["properties"]["rules"]["properties"]["ASM_x"] = {"type": "number"}
    path = tmp_path / "rule_params.schema.json"
    path.write_text(json.dumps(schema))
    return [sys.executable, "-c", (
        "import pathlib, runpy, sys; root, schema, *sys.argv = sys.argv[1:]; "
        "sys.path.insert(0, root); import adk_rule_params; "
        "adk_rule_params.RULE_PARAMS_SCHEMA = pathlib.Path(schema); "
        "runpy.run_path(sys.argv[0], run_name='__main__')"), str(ADK_ROOT), str(path)]


def _adapter(tmp_path, first=GUARD_LINES[0] + "\n", more=""):
    path = tmp_path / "kit.drc"
    path.write_text(first + ADAPTER + more, newline="")
    return path


# --- the file ----------------------------------------------------------------- #
CASES = json.loads((ADK_ROOT / "tests" / "fixtures" / "assembly_rules_cases.json").read_text())


def test_the_copies_are_chiplet_specs():
    """The reader, the schema with the names of the rules, and the cases below are the bytes of
    the commit their provenance file names, all three."""
    text = (ADK_ROOT / "tests" / "fixtures" / "assembly_rules.PROVENANCE.txt").read_text()
    pin = re.search(r"^Pinned commit:  ([0-9a-f]{40})$", text, re.M)[1]
    copies = re.findall(r"^(\S+)\n  from  (\S+)\n  sha256 ([0-9a-f]{64})$", text, re.M)
    assert [ADK_ROOT / name for name, _, _ in copies] == [
        adk_rule_params.RULES_READER, adk_rule_params.RULE_PARAMS_SCHEMA,
        ADK_ROOT / "tests" / "fixtures" / "assembly_rules_cases.json"]
    for name, _, digest in copies:
        assert hashlib.sha256((ADK_ROOT / name).read_bytes()).hexdigest() == digest, name
    root, named = _spec_root()
    _judge_pin_verdict(_copies_match_pin(
        root, pin, [(ADK_ROOT / name, source) for name, source, _ in copies],
        "the copy of the assembly rules reader"), named)


def test_the_cases_are_of_the_form_the_reader_reads():
    assert CASES["form"] == adk_rule_params._rules_reader().SUPPORTED_ASSEMBLY_RULES_VERSION


@pytest.mark.parametrize("case", CASES["cases"], ids=[case["name"] for case in CASES["cases"]])
def test_a_file_is_read_or_refused_as_every_reader_does(tmp_path, case):
    """chiplet-spec's cases. Whether the interposer has wire-bond pads is known only to the
    deck, so a file without their distance is read here, and
    test_the_pad_distance_is_asked_for_only_with_pads holds the refusal to the case's words."""
    path = tmp_path / "assembly_rules.json"
    path.write_text(case["text"])
    seen = []
    if "values" in case or "wire_bond_pads" in case:
        values = case.get("values", {key: STATED[key] for key in ("ASM_b", "ASM_e")})
        assert read_assembly_rules(path, on_warn=seen.append) == values
    else:
        with pytest.raises(AssemblyRulesError) as caught:
            read_assembly_rules(path, on_warn=seen.append)
        assert str(path) in str(caught.value)
        if case["refused"] is not None:
            assert str(caught.value) == f"{path}{case['refused']}"
    assert seen == ([f"{path}{case['warned']}"] if "warned" in case else [])


def test_a_file_that_is_not_there_is_refused(tmp_path):
    with pytest.raises(AssemblyRulesError, match="cannot be read: No such file or directory. No "
                       "other values were used in its place. Check the file and its path."):
        read_assembly_rules(tmp_path / "none.json")


@pytest.mark.parametrize("damage, reason", [
    (None, "No such file or directory"), ("{", None), ("[]", "it holds no list of rules"),
    ('{"properties": {}}', "it holds no list of rules")])
def test_a_damaged_list_of_rules_is_said(tmp_path, monkeypatch, damage, reason):
    schema = tmp_path / "rule_params.schema.json"
    if damage is not None:
        schema.write_text(damage)
    monkeypatch.setattr(adk_rule_params, "RULE_PARAMS_SCHEMA", schema)
    with pytest.raises(AssemblyRulesError) as caught:
        read_assembly_rules(_file(tmp_path))
    said = re.fullmatch(
        r"The ADK's list of the assembly rules, (\S+), cannot be read: (.*)\. This copy of the ADK "
        r"is incomplete or damaged\. Nothing was run\. Install the ADK again\.", str(caught.value))
    assert said[1] == str(schema) and reason in (None, said[2])


@pytest.mark.parametrize("damage, reason", [
    (None, "No such file or directory"), ("def read_rules(", "was never closed"),
    ("raise KeyError('x')\n", "'x'"), ("", "no attribute 'read_rules'"),
    ("def read_rules(): pass\n", "no attribute 'RulesFileError'")])
def test_a_missing_or_damaged_reader_is_said(tmp_path, monkeypatch, damage, reason):
    reader = tmp_path / "technology_package_rules_file.py"
    if damage is not None:
        reader.write_text(damage)
    monkeypatch.setattr(adk_rule_params, "RULES_READER", reader)
    with pytest.raises(AssemblyRulesError) as caught:
        read_assembly_rules(_file(tmp_path))
    said = str(caught.value)
    assert said.startswith(f"The ADK's reader of assembly rules files, {reader}, cannot be loaded: ")
    assert reason in said
    assert said.endswith(". This copy of the ADK is incomplete or damaged. Nothing was run. "
                         "Install the ADK again.")


def test_the_module_loads_alone_from_its_file(tmp_path):
    """A flow loads it from a pinned ADK by its path, without the ADK on sys.path: only
    reading an interposer's file needs the reader beside it."""
    alone = tmp_path / "adk_rule_params.py"
    shutil.copyfile(ADK_ROOT / "adk_rule_params.py", alone)
    run = subprocess.run([sys.executable, "-I", "-S", "-c", (
        "import importlib.util as u, sys; s = u.spec_from_file_location('m', sys.argv[1]); "
        "m = u.module_from_spec(s); s.loader.exec_module(m); print(len(m.GUARD_LINES))"),
        str(alone)], capture_output=True, text=True)
    assert (run.returncode, run.stdout) == (0, "1\n"), run.stderr


def test_the_adks_own_file_would_pass_as_an_interposers():
    """Without a word about its form: the number of the ADK's own file is that of its set of
    values too, and the two have to part before the one moves without the other."""
    seen = []
    assert read_assembly_rules(ADK_ROOT / "config" / "rule_params.json",
                               on_warn=seen.append) == load_rule_params(ADK_ROOT)
    assert seen == []


# --- the adapter --------------------------------------------------------------- #
@pytest.mark.parametrize("first, found", [
    (GUARD_LINES[0] + "\n", True), (f"# a comment\r\n\r\n  {GUARD_LINES[0]} \r\n", True),
    ("", False), (f"# {GUARD_LINES[0]}\n", False), (f"x = 1\n{GUARD_LINES[0]}\n", False),
    (f"=begin\n{GUARD_LINES[0]}\n=end\n", False), (GUARD_LINES[0].split("  #")[0] + "\n", False),
    (GUARD_LINES[0].replace("&& kit", "|| kit") + "\n", False),
    (GUARD_LINES[0] + "\n# a comment\n  || true\n", False),
    (GUARD_LINES[0].replace(NO_FILE_GIVEN, r"Words of \"another\" ADK.") + "\n", True),
    (GUARD_LINES[0].replace("Without that file the ADK's own", "No") + "\n", True)],
    ids=["first", "windows-ends", "absent", "commented", "second", "in-a-block", "no-comment",
         "another-condition", "goes-on", "another-message", "another-comment"])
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


def _public_reader(commit):
    """The rules module of an ADK that is public and cannot be changed any more, as it is
    there. A later one is added beside it."""
    path = ADK_ROOT / "tests" / "fixtures" / "public_adk" / f"adk_rule_params_{commit[:8]}.py"
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("commit", ["0ac3c77e13356ed645ff0a26a6287cd9bf88d5bb"])
def test_a_public_adk_without_the_option_stops_at_the_line(tmp_path, commit):
    """It reads the adapter for its KiCad rules, and for a flow, without running it. Without
    the comment it would find no value there and take its own."""
    public = _public_reader(commit)
    assert not hasattr(public, "check_assembly_rules")
    line = GUARD_LINES[0]
    with pytest.raises(public.UnreadOverrideError) as caught:
        public.parse_adapter_overrides(_adapter(tmp_path, line + "\n"))
    assert NO_FILE_GIVEN in str(caught.value)
    bare = _adapter(tmp_path, line.split("  #")[0] + "\n")
    assert public.parse_adapter_overrides(bare) == {}


def test_this_adk_reads_the_line_as_no_override(tmp_path):
    assert parse_adapter_overrides(_adapter(tmp_path)) == {}


# --- the check ------------------------------------------------------------------ #
@pytest.fixture
def check(tmp_path, monkeypatch):
    """Run the check on two dies ``gap`` um apart, and a wire-bond pad ``pad`` um below
    the first, with the interposer adapter ``adapter``."""
    def _check(rules_file, adapter, gap=150, pad=None, python=(sys.executable,)):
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
        command = [*python, str(RUNNER), "--path", str(gds), "--interposer-adapter", "kit",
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
def test_a_rule_that_is_not_checked_is_said(check, tmp_path):
    rules = _file(tmp_path)
    code, printed, found = check(rules, _adapter(tmp_path), gap=121,
                                 python=_knowing_a_rule_more(tmp_path))
    assert (code, found) == (0, set()), printed
    assert f"{rules} does not state ASM_x, so ASM_x is not checked." in printed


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


def _by_hand(tmp_path, adapter, rules=None):
    """The deck on the layout of the check before, started without run_drc.py: as an ADK that
    does not know the option starts it, or a person."""
    given = {"input": tmp_path / "two.gds", "adapter": adapter, "topcell": "TOP",
             "report": tmp_path / "by_hand.lyrdb", "manifest": tmp_path / "two.boundaries.json"}
    if rules is not None:
        given["assembly_rules"] = rules
    done = subprocess.run(
        ["klayout", "-b", "-r", str(RUNNER.with_name("adk_assembly.drc")),
         *(word for key, value in given.items() for word in ("-rd", f"{key}={value}"))],
        capture_output=True, text=True)
    return done.returncode, done.stdout + done.stderr


@needs_klayout
@pytest.mark.klayout_cli
def test_the_adapter_itself_stops_a_deck_without_the_file(check, tmp_path):
    adapter, rules = _adapter(tmp_path), _file(tmp_path)
    assert check(rules, adapter)[0] == 0
    assert _by_hand(tmp_path, adapter, rules)[0] == 0
    code, printed = _by_hand(tmp_path, adapter)
    assert code != 0 and NO_FILE_GIVEN in printed


@needs_klayout
@pytest.mark.klayout_cli
def test_a_deck_started_by_hand_takes_no_value_beside_the_file(check, tmp_path):
    adapter, rules = _adapter(tmp_path), _file(tmp_path)
    assert check(rules, adapter)[0] == 0
    adapter = _adapter(tmp_path, more="drc_rules['ASM_b'] = 90.0\n")
    code, printed = _by_hand(tmp_path, adapter, rules)
    assert code != 0
    assert (f"Interposer adapter \"{adapter}\" sets drc_rules['ASM_b'], and the interposer states "
            f"its own values in {rules}. The line would replace one of them, so nothing was "
            "checked. Take the line out, and set the value in the file.") in printed
    code, printed = _by_hand(tmp_path, _adapter(tmp_path), _file(tmp_path, {**STATED, "ASM_b": "12O"}))
    assert code != 0
    assert f'{rules} states ASM_b as "12O". It must be a finite number larger than 0.' in printed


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
    (words,) = [case["refused"] for case in CASES["cases"]
                if case.get("wire_bond_pads") and "refused" in case]
    assert f"{tmp_path / 'assembly_rules.json'}{words}" in printed
    near = _file(tmp_path, {**STATED, "ASM_g": 150.0})
    code, printed, found = check(near, _adapter(tmp_path, more=PADS), pad=160)
    assert (code, found) == (0, set()), printed
    code, printed, found = check(near, _adapter(tmp_path, more=PADS), pad=140)
    assert (code, found) == (1, {"ASM.g"}), printed


# --- the KiCad rules --------------------------------------------------------------- #
def _generate(*args, python=(sys.executable,)):
    done = subprocess.run([*python, str(GENERATOR), *map(str, args)],
                          capture_output=True, text=True)
    return done.returncode, done.stdout, done.stderr


def test_the_kicad_rules_use_the_file_and_name_it(tmp_path, monkeypatch):
    rules = _file(tmp_path)
    _register(tmp_path, monkeypatch, _adapter(tmp_path))
    code, out, err = _generate("--interposer-adapter", "kit", "--assembly-rules", rules)
    assert (code, err) == (0, "")
    assert f"# Source: {rules}, stated by the interposer of adapter kit\n" in out
    assert "(min 0.12mm)" in out


def test_the_kicad_rules_say_a_rule_that_is_not_checked(tmp_path, monkeypatch):
    rules = _file(tmp_path)
    _register(tmp_path, monkeypatch, _adapter(tmp_path))
    code, _, err = _generate("--interposer-adapter", "kit", "--assembly-rules", rules,
                             python=_knowing_a_rule_more(tmp_path))
    assert (code, err) == (
        0, f"warning: {rules} does not state ASM_x, so ASM_x is not checked.\n")


def test_the_kicad_rules_hold_the_adapter_to_the_file(tmp_path, monkeypatch):
    _register(tmp_path, monkeypatch, _adapter(tmp_path))
    assert _generate("--interposer-adapter", "kit") == (1, "", f"error: {NO_FILE_GIVEN}\n")
    _register(tmp_path, monkeypatch, _adapter(tmp_path, first=""))
    code, out, err = _generate("--interposer-adapter", "kit", "--assembly-rules", _file(tmp_path))
    assert (code, out) == (1, "") and "does not start with the line" in err


def test_the_two_files_are_not_given_together(tmp_path):
    code, _, err = _generate("--rule-params", "a.json", "--assembly-rules", "b.json")
    assert code == 2 and "not allowed with argument" in err
