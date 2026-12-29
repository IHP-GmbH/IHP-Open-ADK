# SPDX-License-Identifier: Apache-2.0
"""A fault in a user's adapter registry stops only what depends on it.

A user registers adapters of their own in a registry file. An entry whose file
is gone must not stop a run that does not use it, and must still stop a run that
does. A registry file that is broken as a whole stops every run. In all of these
run_assembly_drc keeps refusing a deck that no registry names: its list of
allowed files is the last guard before an adapter is run as code.
"""

import json
import logging
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import run_drc
from test_interconnect_axis import _build_close_pads_gds

import adk_registry

ADK_ROOT = Path(__file__).resolve().parents[1]
RUNNER = ADK_ROOT / "klayout" / "drc" / "run_drc.py"
BUILTIN_IDS = {"intm4tm2", "ihp_cupillar", "ihp_sbump", "vendorx_microbump"}


@pytest.fixture
def user_registry(monkeypatch, tmp_path):
    """The user's registry file, in ~/.config, with no other layer set. Call it
    with the adapters table, or with the text of the whole file."""
    monkeypatch.delenv("ADK_REGISTRY_DIR", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    path = tmp_path / "home" / ".config" / "adk-tools" / "registry.json"
    path.parent.mkdir(parents=True)

    def write(content):
        if isinstance(content, dict):
            content = json.dumps({"schema": "adk-registry", "version": "1.0",
                                  "adapters": content})
        path.write_bytes(content.encode("latin-1"))
        return path

    return write


@pytest.fixture
def deck_spawns(monkeypatch):
    """The commands run_assembly_drc would start, instead of starting them."""
    commands = []

    def record(cmd):
        commands.append([str(part) for part in cmd])

    monkeypatch.setattr(run_drc.subprocess, "check_call", record)
    return commands


def _assembly_drc(tmp_path, interposer, interconnect=None):
    manifest = tmp_path / "x.boundaries.json"
    manifest.write_text("{}")
    return run_drc.run_assembly_drc(
        str(tmp_path / "x.gds"), str(interposer), "TOP", tmp_path,
        manifest_path=manifest, interconnect_adapter_path=interconnect)


@pytest.fixture
def closed_file(tmp_path):
    """An adapter file in a folder that may not be read."""
    folder = tmp_path / "closed"
    folder.mkdir()
    path = folder / "my_bumps.drc"
    path.write_text("")
    folder.chmod(0)
    try:
        try:
            path.is_file()
        except PermissionError:
            pass
        else:
            pytest.skip("this user may read every folder (root), so no folder "
                        "can be closed to them")
        yield path
    finally:
        folder.chmod(0o700)


def _cli(*args):
    return subprocess.run([sys.executable, str(RUNNER), *map(str, args)],
                          capture_output=True, text=True)


# --- one entry whose file is gone ------------------------------------------ #
def test_a_missing_file_does_not_stop_a_run_without_it(
        user_registry, deck_spawns, tmp_path, caplog):
    """The deck is started with the same command as without the entry, and one
    line names what was left out."""
    shipped = run_drc.resolve_adapter("intm4tm2")
    _assembly_drc(tmp_path, shipped)
    gone = tmp_path / "gone.drc"
    registry = user_registry({"my_bumps": str(gone)})
    with caplog.at_level(logging.WARNING):
        _assembly_drc(tmp_path, shipped)
    assert len(deck_spawns) == 2 and deck_spawns[0] == deck_spawns[1]
    assert [r.getMessage() for r in caplog.records] == [
        f"Registered adapter 'my_bumps' is left out: there is no file at {gone} "
        f"(registry: {registry}). This run does not use it."]


def test_a_closed_folder_does_not_stop_a_run_without_it(
        user_registry, deck_spawns, tmp_path, caplog, closed_file):
    registry = user_registry({"my_bumps": str(closed_file)})
    with caplog.at_level(logging.WARNING):
        _assembly_drc(tmp_path, run_drc.resolve_adapter("intm4tm2"))
    assert len(deck_spawns) == 1
    assert [r.getMessage() for r in caplog.records] == [
        f"Registered adapter 'my_bumps' is left out: {closed_file} cannot be "
        f"read, permission denied (registry: {registry}). This run does not "
        f"use it."]


def test_selecting_a_file_in_a_closed_folder_exits_5(
        user_registry, tmp_path, closed_file):
    registry = user_registry({"my_bumps": str(closed_file)})
    proc = _cli("--path", tmp_path / "x.gds", "--run_dir", tmp_path / "run",
                "--interposer-adapter", "my_bumps")
    assert proc.returncode == 5, proc.stderr
    assert (f"adapter 'my_bumps' maps to {closed_file}, which cannot be read: "
            f"permission denied (registry: {registry}).") in proc.stderr


@pytest.mark.parametrize("flag", ["--interposer-adapter", "--interconnect-adapter"])
def test_selecting_the_missing_file_exits_5(user_registry, tmp_path, flag):
    gone = tmp_path / "gone.drc"
    user_registry({"my_adapter": str(gone)})
    ids = {"--interposer-adapter": "intm4tm2", flag: "my_adapter"}
    proc = _cli("--path", tmp_path / "x.gds", "--run_dir", tmp_path / "run",
                *(part for pair in ids.items() for part in pair))
    assert proc.returncode == 5, proc.stderr
    assert "'my_adapter'" in proc.stderr and str(gone) in proc.stderr


@pytest.mark.parametrize("axis", ["interposer", "interconnect"])
def test_the_guard_still_refuses_what_no_entry_resolves(
        user_registry, deck_spawns, tmp_path, axis):
    """Beside a missing entry: a real file that no registry names, and the path
    of the missing entry itself, are refused before the deck starts."""
    gone = tmp_path / "gone.drc"
    user_registry({"my_bumps": str(gone)})
    planted = tmp_path / "planted.drc"
    planted.write_text("chiplet_attachment_input = polygons(999, 0)\n")
    shipped = run_drc.resolve_adapter("intm4tm2")
    for path in (planted, gone):
        pair = (path, None) if axis == "interposer" else (shipped, str(path))
        with pytest.raises(adk_registry.IdLookupError):
            _assembly_drc(tmp_path, *pair)
    assert deck_spawns == []


# --- a registry file that is broken as a whole ------------------------------ #
BROKEN = {
    "not JSON": ("{,", 5),
    "another schema": ('{"schema": "x", "version": "1.0"}', 5),
    "adapters is a list":
        ('{"schema": "adk-registry", "version": "1.0", "adapters": []}', 5),
    "not UTF-8": ('{"schema": "adk-registry", "version": "1.0", "_": "\xff"}', 5),
    "a path as an id": ('{"schema": "adk-registry", "version": "1.0", '
                        '"adapters": {"my/bumps": "/work/my_bumps.drc"}}', 5),
    "a later major": ('{"schema": "adk-registry", "version": "2.0"}', 6),
}


@pytest.mark.parametrize("text, code", BROKEN.values(), ids=BROKEN.keys())
def test_a_broken_registry_file_stops_the_run(
        user_registry, deck_spawns, tmp_path, text, code):
    shipped = run_drc.resolve_adapter("intm4tm2")
    user_registry(text)
    with pytest.raises(adk_registry.RegistryError) as exc:
        _assembly_drc(tmp_path, shipped)
    assert adk_registry.exit_code_for(exc.value) == code
    assert deck_spawns == []


@pytest.mark.parametrize("text, code", BROKEN.values(), ids=BROKEN.keys())
def test_the_list_names_the_broken_registry_file(user_registry, text, code):
    registry = user_registry(text)
    proc = _cli("--list-adapters")
    assert proc.returncode == code, proc.stderr
    assert proc.stdout == ""
    assert proc.stderr.startswith(f"Cannot list the adapters. {registry}: ")
    assert proc.stderr.count("\n") == 1, proc.stderr


@pytest.mark.parametrize("case, words", [
    ("not UTF-8", "registry is not UTF-8 text: invalid byte at position "
                  + str(BROKEN["not UTF-8"][0].index("\xff"))),
    ("a path as an id",
     "adapters['my/bumps'] is not a valid id: use letters, digits, '_', '.' "
     "and '-', and start with a letter, a digit or '_'."),
])
def test_the_message_says_where_the_registry_file_is_wrong(
        user_registry, case, words):
    registry = user_registry(BROKEN[case][0])
    with pytest.raises(adk_registry.RegistrySourceError) as exc:
        adk_registry.available("adapter")
    assert str(exc.value) == f"{registry}: {words}"


def test_the_list_marks_a_file_in_a_closed_folder(user_registry, closed_file):
    registry = user_registry({"my_bumps": str(closed_file)})
    proc = _cli("--list-adapters")
    assert proc.returncode == 0, proc.stderr
    assert (f"my_bumps\tCANNOT BE READ: {closed_file}\t(registry: {registry})"
            in proc.stdout.splitlines())


def test_the_list_marks_a_missing_file_and_goes_on(user_registry, tmp_path):
    gone = tmp_path / "gone.drc"
    registry = user_registry({"my_bumps": str(gone)})
    proc = _cli("--list-adapters")
    assert proc.returncode == 0, proc.stderr
    rows = {line.split("\t")[0]: line for line in proc.stdout.splitlines()}
    assert set(rows) == BUILTIN_IDS | {"my_bumps"}
    assert rows["my_bumps"] == (
        f"my_bumps\tFILE MISSING: {gone}\t(registry: {registry})")


# --- the same with the deck itself ------------------------------------------ #
@pytest.mark.klayout_cli
@pytest.mark.skipif(shutil.which("klayout") is None,
                    reason="klayout CLI not on PATH (runner shells `klayout -b`)")
def test_the_report_is_the_same_with_and_without_the_missing_entry(
        user_registry, tmp_path):
    adapter = tmp_path / "my_interposer.drc"
    adapter.write_text("chiplet_attachment_input = polygons(999, 0)\n")
    layout = tmp_path / "pads.gds"
    _build_close_pads_gds(layout)
    report = tmp_path / "report.lyrdb"
    seen = []
    for extra in ({}, {"my_bumps": str(tmp_path / "gone.drc")}):
        user_registry({"my_interposer": str(adapter), **extra})
        proc = _cli("--path", layout, "--interposer-adapter", "my_interposer",
                    "--interconnect-adapter", "ihp_cupillar",
                    "--run_dir", tmp_path / "run", "--report", report)
        assert proc.returncode == 1, proc.stderr
        seen.append(report.read_text())
        report.unlink()
    assert seen[0] == seen[1]
