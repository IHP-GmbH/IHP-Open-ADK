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
import os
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
    """The user's registry file, with no other layer set. Call it with the
    adapters table, or with the bytes of the whole file."""
    monkeypatch.delenv("ADK_REGISTRY_DIR", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    path = tmp_path / "config" / "adk-tools" / "registry.json"
    path.parent.mkdir(parents=True)

    def write(content):
        if isinstance(content, dict):
            content = json.dumps({"schema": "adk-registry", "version": "1.0",
                                  "adapters": content}).encode()
        path.write_bytes(content)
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


@pytest.fixture(params=["folder", "file"])
def closed_file(request, tmp_path):
    """An adapter file that may not be read, or in a folder that may not."""
    folder = tmp_path / "closed"
    folder.mkdir()
    path = folder / "my_bumps.drc"
    path.write_text("")
    closed = folder if request.param == "folder" else path
    closed.chmod(0)
    try:
        if os.access(path, os.R_OK):
            pytest.skip("this user may read every file (root), so none can be "
                        "closed to them")
        yield path
    finally:
        closed.chmod(0o700)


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


def test_a_closed_file_does_not_stop_a_run_without_it(
        user_registry, deck_spawns, tmp_path, caplog, closed_file):
    registry = user_registry({"my_bumps": str(closed_file)})
    with caplog.at_level(logging.WARNING):
        _assembly_drc(tmp_path, run_drc.resolve_adapter("intm4tm2"))
    assert len(deck_spawns) == 1
    assert [r.getMessage() for r in caplog.records] == [
        f"Registered adapter 'my_bumps' is left out: {closed_file} cannot be "
        f"read, permission denied (registry: {registry}). This run does not "
        f"use it."]


def test_selecting_a_closed_file_exits_5(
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
        user_registry, deck_spawns, tmp_path, caplog, axis):
    """Beside a missing entry: a real file that no registry names (exit 1), and
    the path of the missing entry itself (exit 5, and not called unused), are
    refused before the deck starts."""
    gone = tmp_path / "gone.drc"
    user_registry({"my_bumps": str(gone)})
    planted = tmp_path / "planted.drc"
    planted.write_text("chiplet_attachment_input = polygons(999, 0)\n")
    shipped = run_drc.resolve_adapter("intm4tm2")
    for path, error in ((planted, adk_registry.IdLookupError),
                        (gone, adk_registry.AdapterFileError)):
        pair = (path, None) if axis == "interposer" else (shipped, str(path))
        with pytest.raises(error):
            _assembly_drc(tmp_path, *pair)
    assert deck_spawns == []
    assert "This run does not use it" not in caplog.text


def test_a_link_that_points_at_itself_does_not_stop_a_run_without_it(
        user_registry, deck_spawns, tmp_path, caplog):
    loop = tmp_path / "loop.drc"
    loop.symlink_to(loop)
    user_registry({"my_bumps": str(loop)})
    _assembly_drc(tmp_path, run_drc.resolve_adapter("intm4tm2"))
    assert len(deck_spawns) == 1
    assert "Registered adapter 'my_bumps' is left out" in caplog.text


def _listed(capsys):
    assert run_drc.list_adapters() == 0
    out = capsys.readouterr().out
    rows = {line.split("\t")[0]: line for line in out.splitlines()}
    assert BUILTIN_IDS <= set(rows)
    return rows


def test_the_list_marks_a_missing_file_and_goes_on(
        user_registry, tmp_path, capsys):
    gone = tmp_path / "gone.drc"
    registry = user_registry({"my_bumps": str(gone)})
    assert _listed(capsys)["my_bumps"] == (
        f"my_bumps\tFILE MISSING: {gone}\t(registry: {registry})")


def test_the_list_marks_a_closed_file_and_goes_on(
        user_registry, closed_file, capsys):
    registry = user_registry({"my_bumps": str(closed_file)})
    assert _listed(capsys)["my_bumps"] == (
        f"my_bumps\tCANNOT BE READ: {closed_file}\t(registry: {registry})")


# --- a registry file that is broken as a whole ------------------------------ #
_HEAD = b'{"schema": "adk-registry", "version": "1.0", '
_NOT_AN_ID = ("is not a valid id: use letters, digits, '_', '.' and '-', and "
              "start with a letter, a digit or '_'.")
#: The file, the exit code and what the message says after the file's name.
BROKEN = {
    "not JSON": (b"{,", 5, "registry is not valid JSON: "),
    "another schema": (b'{"schema": "x", "version": "1.0"}', 5,
                       "not an adk-registry"),
    "adapters is a list": (_HEAD + b'"adapters": []}', 5,
                           "'adapters' must be a JSON object"),
    "not UTF-8": (_HEAD + b"\xff}", 5,
                  f"registry is not UTF-8 text: invalid byte at position {len(_HEAD)}"),
    "a path as an id": (_HEAD + b'"adapters": {"my/bumps": "/work/b.drc"}}', 5,
                        f"adapters['my/bumps'] {_NOT_AN_ID}"),
    "a path as a root's id": (_HEAD + b'"roots": {"my/root": "/work"}}', 5,
                              f"roots['my/root'] {_NOT_AN_ID}"),
    "a later major": (b'{"schema": "adk-registry", "version": "2.0"}', 6,
                      "registry declares major 2"),
}


@pytest.mark.parametrize("content, code, words", BROKEN.values(), ids=BROKEN)
def test_a_broken_registry_file_stops_run_and_list(
        user_registry, deck_spawns, tmp_path, capsys, content, code, words):
    shipped = run_drc.resolve_adapter("intm4tm2")
    registry = user_registry(content)
    with pytest.raises(adk_registry.RegistryError) as exc:
        _assembly_drc(tmp_path, shipped)
    assert adk_registry.exit_code_for(exc.value) == code
    assert str(exc.value).startswith(f"{registry}: {words}")
    assert deck_spawns == []

    assert run_drc.list_adapters() == code
    printed = capsys.readouterr()
    assert printed.out == ""
    assert printed.err == f"Cannot list the adapters. {exc.value}\n"


def test_a_closed_registry_folder_stops_run_and_list(user_registry, capsys):
    folder = user_registry({}).parent
    folder.chmod(0)
    try:
        if os.access(folder, os.R_OK):
            pytest.skip("this user may read every file (root), so none can be "
                        "closed to them")
        with pytest.raises(adk_registry.RegistrySourceError, match="cannot read"):
            adk_registry.resolve_adapter("intm4tm2")
        assert run_drc.list_adapters() == 5
    finally:
        folder.chmod(0o700)


def test_the_command_line_passes_the_lists_exit_code_on(user_registry):
    user_registry(b"{,")
    proc = _cli("--list-adapters")
    assert proc.returncode == 5, proc.stderr
    assert proc.stderr.startswith("Cannot list the adapters. ")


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
