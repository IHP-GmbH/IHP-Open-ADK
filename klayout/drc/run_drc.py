# SPDX-License-Identifier: Apache-2.0
"""
ADK assembly DRC runner.

Standalone CLI for the assembly DRC wrapper. Requires an interposer adapter,
named by a REGISTRY ID (never a path), so the wrapper can resolve abstract
inputs. Adapter ids resolve only through the anchored ADK registry
(adk_registry); an unregistered deck is registered in a registry layer, never
passed as a path. See docs/adapter_contract.md for the contract.
"""

import argparse
import json
import logging
import os
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple, Union

import klayout.db

# The ADK root holds adk_registry, the single anchored id->location resolver.
# Bootstrap it onto sys.path so this runner works when invoked by absolute path
# (the normal case: `python klayout/drc/run_drc.py ...`).
_ADK_ROOT = Path(__file__).resolve().parents[2]
if str(_ADK_ROOT) not in sys.path:
    sys.path.insert(0, str(_ADK_ROOT))

import adk_registry  # noqa: E402
from adk_rule_params import (  # noqa: E402
    AssemblyRulesError,
    check_assembly_rules,
    refuse_without_assembly_rules,
)

# Exit codes of this runner. 0 and 1 are verdicts, and only for a run that
# reached the deck, ran it to completion and came back with a valid report:
#   0  clean: the deck ran to the end, the report has no item
#   1  findings: the deck ran to the end, some rule has items
#   2  engine failure: the deck aborted (KLayout's own exit for a raise is 1,
#      which is why it is not passed through) or wrote no report
# This table does NOT classify every exit of this process. The paths around the
# deck keep their own codes: argument validation and the input/sidecar
# preconditions exit 1, adapter and registry resolution exits with
# adk_registry's table (1 usage, 5 source, 6 version, 7 internal) before the
# deck is spawned, and a report that cannot be parsed raises out of main. So
# exit 1 is not by itself a findings verdict; a caller that reads any exit 1 as
# "findings", or any non-zero code as "not clean", is wrong.
EXIT_CLEAN = 0
EXIT_FINDINGS = 1
EXIT_ENGINE = 2

# Exact-match pin on the boundary-manifest version this runner understands;
# schema and version policy live in docs/boundary_manifest.md. The viewer
# macro (klayout/macros/boundaries_to_rdb.py) keeps its own copy because it
# deliberately does not import this module tree -- a test pins the two
# constants equal.
SUPPORTED_MANIFEST_VERSION = "1.0.0"

# Exact-match pin on the per-method interconnect (ixn_methods) sidecar version.
# Mirrors the boundary-manifest version policy: a stale or foreign methods file
# is rejected here before the deck (which JSON-parses it blind) ever runs.
# Schema: config/schema/ixn_methods.schema.json.
SUPPORTED_IXN_METHODS_VERSION = "1.0.0"


# ================================================================
# -------------------- REPORT UTILITIES --------------------------
# ================================================================


def get_rules_with_violations(results_database: Union[str, Path]) -> Set[str]:
    """Parse a KLayout RDB file and return rule names that have violations."""
    results_database = Path(results_database)
    if not results_database.is_file():
        logging.error(f"Results database not found: {results_database}")
        raise FileNotFoundError(f"No such file: {results_database}")

    try:
        tree = ET.parse(results_database)
        root = tree.getroot()
    except ET.ParseError as e:
        logging.error(f"Failed to parse results database: {results_database}")
        raise e

    # Address the <items> element and each <item>'s <category> by tag rather
    # than by fixed position: a truncated/partially-written .lyrdb, or a
    # KLayout build that reorders or omits a top-level element, must not raise
    # an IndexError here. A report with no <items> yields an empty set.
    violating_rules = set()
    items = root.find("items")
    for item in (items if items is not None else []):
        category = item.find("category")
        if category is not None and category.text:
            violating_rules.add(category.text.replace("'", ""))

    return violating_rules


# The description the deck gives a rule it did not check (8_1_assembly.drc and
# adk_assembly.drc):
# "<rule> : not applicable: <reason>", over a category with no item.
NOT_APPLICABLE = " : not applicable: "
# Rules the deck does not have, so its report has no category for them.
NO_RULE_YET = {
    "ASM.h": "this check does not read the interposer's outline, so a chiplet "
             "over its edge is not found",
}


def get_rules_not_checked(results_database: Union[str, Path]) -> Dict[str, str]:
    """Rule names the deck reported as not applicable, each with its reason."""
    root = ET.parse(Path(results_database)).getroot()
    not_checked = {}
    for category in root.findall("categories/category"):
        name = (category.findtext("name") or "").strip().replace("'", "")
        description = (category.findtext("description") or "").strip()
        if description.startswith(name + NOT_APPLICABLE):
            not_checked[name] = description[len(name + NOT_APPLICABLE):]
    return not_checked


# ================================================================
# -------------------- LAYOUT UTILITIES --------------------------
# ================================================================


def get_top_cell_names(gds_path: str) -> List[str]:
    """Get top cell names from a GDS file."""
    layout = klayout.db.Layout()
    try:
        layout.read(gds_path)
    except Exception as e:
        # check_layout_path only validated the extension, not the content; a
        # file that ends in .gds but is not a valid stream raises here. Fail
        # with a clean message instead of a raw KLayout traceback.
        logging.error(f"Could not read layout '{gds_path}': {e}")
        sys.exit(1)
    return [t.name for t in layout.top_cells()]


def check_klayout_version():
    """Check that KLayout >= 0.29.11 is available."""
    try:
        result = subprocess.run(
            ["klayout", "-b", "-v"], capture_output=True, text=True
        )
    except FileNotFoundError:
        logging.error("KLayout not found. Make sure it is installed and in PATH.")
        sys.exit(1)
    except OSError as e:
        logging.error(f"Error while checking KLayout version: {e}")
        sys.exit(1)

    klayout_version_output = (result.stdout or "").strip()
    if not klayout_version_output:
        logging.error(
            "KLayout did not report a version. Make sure it is installed and "
            "in PATH. (stderr: %s)", (result.stderr or "").strip()
        )
        sys.exit(1)

    version_str = klayout_version_output.split()[-1]
    version_parts = version_str.split(".")

    try:
        major = int(version_parts[0])
        minor = int(version_parts[1]) if len(version_parts) > 1 else 0
        patch = int(version_parts[2]) if len(version_parts) > 2 else 0
    except ValueError:
        logging.error(f"Failed to parse KLayout version: '{klayout_version_output}'")
        sys.exit(1)

    if (major, minor, patch) < (0, 29, 11):
        logging.error(f"Minimum KLayout version is 0.29.11. Found: {version_str}")
        sys.exit(1)

    logging.info(f"KLayout version: {version_str}")


def check_layout_path(layout_path: str) -> str:
    """Validate layout file exists and is GDS/OAS format. Returns absolute path."""
    path = Path(layout_path)

    if not path.is_file():
        logging.error(f"Layout file '{layout_path}' does not exist.")
        sys.exit(1)

    if not layout_path.lower().endswith((".gds", ".gds.gz", ".gds2", ".gds2.gz", ".oas")):
        logging.error(f"Layout '{layout_path}' is not GDS or OAS format.")
        sys.exit(1)

    return str(path.resolve())


def get_run_top_cell_name(topcell_arg: str, layout_path: str) -> str:
    """Resolve top cell name: use provided value or auto-detect from layout."""
    if topcell_arg:
        return topcell_arg

    top_cells = get_top_cell_names(layout_path)
    if len(top_cells) > 1:
        logging.error("Layout has multiple top cells. Specify one with --topcell.")
        sys.exit(1)
    elif not top_cells:
        logging.error("No top cell found in layout.")
        sys.exit(1)
    return top_cells[0]


# ================================================================
# -------------------- ADAPTER RESOLUTION ------------------------
# ================================================================


# An adapter is EVALUATED Ruby inside the deck, so the argument that selects
# one is code selection, not data. It is therefore a registry id and nothing
# else: no directory join, no CWD-relative path, no ".drc" branch. Both
# resolvers below never build a Path from their argument, so their return range
# is by construction a subset of the vetted registry table's values. Do not
# reintroduce a search directory here.


def resolve_adapter(adapter_id: str) -> str:
    """Resolve a --interposer-adapter registry id to its vetted .drc path."""
    try:
        adk_registry.validate_adapter_id(adapter_id, "interposer adapter")
        res = adk_registry.resolve_adapter(adapter_id)
    except adk_registry.RegistryError as exc:
        logging.error("%s", exc)
        sys.exit(adk_registry.exit_code_for(exc))
    logging.info("Interposer adapter %r -> %s (registry: %s)",
                 res.id, res.value, res.source)
    return str(res.value)


def resolve_interconnect_adapter(adapter_id: str) -> str:
    """Resolve a --interconnect-adapter registry id to its vetted .drc path."""
    try:
        adk_registry.validate_adapter_id(adapter_id, "interconnect adapter")
        res = adk_registry.resolve_adapter(adapter_id)
    except adk_registry.RegistryError as exc:
        logging.error("%s", exc)
        sys.exit(adk_registry.exit_code_for(exc))
    logging.info("Interconnect adapter %r -> %s (registry: %s)",
                 res.id, res.value, res.source)
    return str(res.value)


def _registered_adapter_files() -> Tuple[
        Set[str], Dict[str, adk_registry.AdapterFileError]]:
    """The files the deck may run, one per registered adapter id, and by path
    the entries whose own file cannot be resolved.

    Only that fault is caught: a registry that is broken as a whole must stop
    the run.
    """
    allowed, left_out = set(), {}
    for adapter_id in adk_registry.available("adapter"):
        try:
            allowed.add(str(adk_registry.resolve_adapter(adapter_id).value))
        except adk_registry.AdapterFileError as exc:
            left_out[str(exc.path)] = exc
    return allowed, left_out


def _name_left_out(entry: adk_registry.AdapterFileError) -> None:
    fault = (f"{entry.path} cannot be read, {entry.read_error}"
             if entry.read_error else f"there is no file at {entry.path}")
    logging.warning(
        "Registered adapter %r is left out: %s (registry: %s). "
        "This run does not use it.", entry.adapter_id, fault, entry.source)


def list_adapters() -> int:
    """Print every registered adapter id, its deck and the registry that
    supplied it (the ``--list-adapters`` diagnostic); return the exit code.

    An entry whose file cannot be resolved is marked in its row. A registry
    that is broken as a whole gives no list."""
    try:
        for adapter_id in adk_registry.available("adapter"):
            try:
                res = adk_registry.resolve_adapter(adapter_id)
                deck, source = str(res.value), res.source
            except adk_registry.AdapterFileError as exc:
                mark = "CANNOT BE READ" if exc.read_error else "FILE MISSING"
                deck, source = f"{mark}: {exc.path}", exc.source
            print(f"{adapter_id}\t{deck}\t(registry: {source})")
    except adk_registry.RegistryError as exc:
        print(f"Cannot list the adapters. {exc}", file=sys.stderr)
        return adk_registry.exit_code_for(exc)
    return EXIT_CLEAN


def _validate_boundary_structure(manifest: dict, manifest_path: Path) -> None:
    """Validate the boundary entries the deck consumes so a version-valid but
    structurally malformed sidecar fails here with a readable message instead
    of as a Ruby backtrace inside the deck (layers_def.drc reads polygon_dbu
    blind). Mirrors config/schema/boundary_manifest.schema.json without a
    jsonschema dependency: 'boundaries' must be a list, and each entry must
    carry a 'polygon_dbu' of >= 3 [x, y] integer pairs.
    """
    boundaries = manifest.get("boundaries")
    if not isinstance(boundaries, list):
        logging.error(
            "Boundary manifest %s: 'boundaries' must be a list (got %s). "
            "See docs/boundary_manifest.md.",
            manifest_path, type(boundaries).__name__,
        )
        sys.exit(1)
    for i, b in enumerate(boundaries):
        if not isinstance(b, dict):
            logging.error(
                "Boundary manifest %s: boundaries[%d] is not an object.",
                manifest_path, i,
            )
            sys.exit(1)
        poly = b.get("polygon_dbu")
        if (not isinstance(poly, list) or len(poly) < 3 or not all(
                isinstance(p, (list, tuple)) and len(p) == 2 for p in poly)):
            logging.error(
                "Boundary manifest %s: boundaries[%d].polygon_dbu must be a "
                "list of >= 3 [x, y] pairs (the DRC reads it directly). "
                "See docs/boundary_manifest.md.",
                manifest_path, i,
            )
            sys.exit(1)


def resolve_manifest_path(layout_path: str, manifest_arg: Optional[str],
                          legacy_exchange0: bool) -> Optional[Path]:
    """Resolve the boundary manifest path (fail-loud).

    In manifest mode (default) an explicit ``--manifest`` is used if given,
    otherwise ``<layout-stem>.boundaries.json`` next to the GDS is
    auto-discovered. A missing manifest is a hard error: the runner never
    checks an assembly with no boundary source, which would pass vacuously.
    The manifest is also opened and its schema/version/structure validated
    here, so a stale, foreign, or malformed sidecar fails before the deck
    (which JSON-parses it blind) ever runs. In legacy mode the manifest is not
    used (boundaries come from the GDS exchange0 fab layer).
    """
    if legacy_exchange0:
        if manifest_arg:
            logging.warning(
                "--manifest %s is ignored in --legacy-exchange0 mode "
                "(boundaries come from the GDS exchange0 fab layer).",
                manifest_arg,
            )
        return None

    if manifest_arg:
        manifest_path = Path(manifest_arg).resolve()
    else:
        layout = Path(layout_path)
        manifest_path = layout.with_name(layout.stem + ".boundaries.json")

    if not manifest_path.is_file():
        logging.error(
            "Boundary manifest not found: %s\n"
            "The assembly DRC needs the chiplet boundaries. Either:\n"
            "  - provide the <gds-stem>.boundaries.json sidecar (emitted by "
            "hyp_to_gds / blackbox_chiplet), or\n"
            "  - pass --legacy-exchange0 to check a pre-migration GDS that "
            "carries boundaries on the exchange0 fab layer.",
            manifest_path,
        )
        sys.exit(1)

    try:
        manifest = json.loads(manifest_path.read_text())
    except (OSError, json.JSONDecodeError) as e:
        logging.error(
            "Boundary manifest is not readable JSON: %s\n%s", manifest_path, e)
        sys.exit(1)
    if not isinstance(manifest, dict):
        logging.error(
            "Boundary manifest is not a JSON object: %s (got %s). See "
            "docs/boundary_manifest.md.",
            manifest_path, type(manifest).__name__,
        )
        sys.exit(1)
    if manifest.get("schema") != "adk-boundary-manifest":
        logging.error(
            "Not an ADK boundary manifest: %s (schema=%r; expected "
            "'adk-boundary-manifest'). See docs/boundary_manifest.md.",
            manifest_path, manifest.get("schema"),
        )
        sys.exit(1)
    if manifest.get("version") != SUPPORTED_MANIFEST_VERSION:
        logging.error(
            "Unsupported boundary-manifest version in %s: found %r, this "
            "runner expects %r.\n"
            "Regenerate the sidecar with a current hyp_to_gds / "
            "blackbox_chiplet, or update the ADK. Version policy: "
            "docs/boundary_manifest.md.",
            manifest_path, manifest.get("version"), SUPPORTED_MANIFEST_VERSION,
        )
        sys.exit(1)
    _validate_boundary_structure(manifest, manifest_path)
    return manifest_path


def resolve_ixn_methods_path(methods_arg: str) -> Path:
    """Resolve and validate the per-method interconnect sidecar (fail-loud).

    Mirrors resolve_manifest_path's policy: the file must exist and carry the
    expected schema string and exact version, so a stale or foreign methods
    file is rejected here before the deck (which reads it blind) ever runs.
    Per-method numeric keys are further validated by the deck.
    """
    methods_path = Path(methods_arg).resolve()
    if not methods_path.is_file():
        logging.error("Interconnect methods file not found: %s", methods_path)
        sys.exit(1)
    try:
        methods = json.loads(methods_path.read_text())
    except (OSError, json.JSONDecodeError) as e:
        logging.error(
            "Interconnect methods file is not readable JSON: %s\n%s",
            methods_path, e)
        sys.exit(1)
    if not isinstance(methods, dict):
        logging.error(
            "Interconnect methods file is not a JSON object: %s (got %s).",
            methods_path, type(methods).__name__)
        sys.exit(1)
    if methods.get("schema") != "adk-ixn-methods":
        logging.error(
            "Not an ADK interconnect-methods file: %s (schema=%r; expected "
            "'adk-ixn-methods').", methods_path, methods.get("schema"))
        sys.exit(1)
    if methods.get("version") != SUPPORTED_IXN_METHODS_VERSION:
        logging.error(
            "Unsupported interconnect-methods version in %s: found %r, this "
            "runner expects %r. Regenerate the sidecar with a current "
            "exporter, or update the ADK.",
            methods_path, methods.get("version"), SUPPORTED_IXN_METHODS_VERSION)
        sys.exit(1)
    return methods_path


# ================================================================
# -------------------- DRC EXECUTION -----------------------------
# ================================================================


def run_assembly_drc(layout_path: str, adapter_path: str, topcell: str,
                     run_dir: Path, threads: int = 4,
                     run_mode: str = "tiling",
                     report_path: Optional[Path] = None,
                     manifest_path: Optional[Path] = None,
                     legacy_exchange0: bool = False,
                     interconnect_adapter_path: Optional[str] = None,
                     interconnect_methods_path: Optional[Path] = None,
                     *, assembly_rules_path: Optional[Path] = None,
                     unvetted_ok: bool = False) -> Path:
    """Run the ADK assembly DRC wrapper via klayout -b.

    Chiplet boundaries come from the producer's boundary manifest
    (``manifest_path``) unless ``legacy_exchange0`` is set, in which case the
    deck reads the historical exchange0 fab layer from the GDS.

    ``assembly_rules_path`` names the file of an interposer that states its own rule
    values. It is held to its form, and both adapters to it, before the deck starts;
    the deck itself does not repeat this (:class:`AssemblyRulesError`). Without it, the
    adapter of such an interposer is refused, and no report is written.

    ``adapter_path`` (and ``interconnect_adapter_path``) name Ruby the deck
    ``eval``s, so this function will only run a deck the registry produced. The
    CLI passes values straight from :func:`resolve_adapter`, but this function is
    importable, and a caller in the same process may forward document-derived
    values. A guard further up can be bypassed, so the last enforcement point
    re-checks here rather than trusting the caller.
    Pass ``unvetted_ok=True`` only from a context that has established the path
    by other means.

    Returns the path to the generated .lyrdb report.
    """
    if not unvetted_ok:
        vetted, left_out = _registered_adapter_files()
        for axis, candidate in (("interposer", adapter_path),
                                ("interconnect", interconnect_adapter_path)):
            if candidate is not None and str(candidate) not in vetted:
                if str(candidate) in left_out:
                    raise left_out[str(candidate)]
                raise adk_registry.IdLookupError(
                    f"{axis} adapter path {str(candidate)!r} is not a "
                    f"registry-resolved adapter; run_assembly_drc runs only "
                    f"vetted decks. Resolve the adapter by id "
                    f"(adk_registry.resolve_adapter) or, in a trusted context, "
                    f"pass unvetted_ok=True."
                )
        for entry in left_out.values():
            _name_left_out(entry)

    if assembly_rules_path is None:
        refuse_without_assembly_rules(adapter_path)
    else:
        check_assembly_rules(assembly_rules_path, adapter_path, interconnect_adapter_path,
                             on_warn=logging.warning)

    drc_script = str(_ADK_ROOT / "klayout" / "drc" / "adk_assembly.drc")
    layout_stem = Path(layout_path).stem
    if report_path is None:
        report_path = run_dir / f"{layout_stem}_{topcell}_assembly.lyrdb"

    # Build an argv list (shell=False): KLayout receives each `-rd key=value`
    # as a single token, so paths/topcell with spaces, quotes, or shell
    # metacharacters are passed verbatim with no quoting and no injection
    # surface (topcell can come straight from an untrusted GDS top-cell name).
    cmd = [
        "klayout", "-b",
        "-r", drc_script,
        "-rd", f"input={layout_path}",
        "-rd", f"adapter={adapter_path}",
        "-rd", f"report={report_path}",
        "-rd", f"topcell={topcell}",
        "-rd", f"threads={threads}",
        "-rd", f"run_mode={run_mode}",
        "-rd", f"legacy_exchange0={'true' if legacy_exchange0 else 'false'}",
    ]
    if manifest_path is not None:
        cmd += ["-rd", f"manifest={manifest_path}"]
    if interconnect_adapter_path is not None:
        cmd += ["-rd", f"interconnect_adapter={interconnect_adapter_path}"]
    if interconnect_methods_path is not None:
        cmd += ["-rd", f"interconnect_methods={interconnect_methods_path}"]
    if assembly_rules_path is not None:
        cmd += ["-rd", f"assembly_rules={assembly_rules_path}"]

    logging.info(
        f"Running assembly DRC on {Path(layout_path).name} "
        f"(topcell: {topcell}, adapter: {Path(adapter_path).name})"
    )
    logging.debug(f"Command: {cmd}")

    try:
        subprocess.check_call(cmd)
    except subprocess.CalledProcessError as e:
        logging.error(f"Assembly DRC failed with exit code {e.returncode}")
        raise

    return Path(report_path)


def check_drc_results(report_path: Path) -> Set[str]:
    """Parse the report and log a pass/fail banner. Returns the rule set."""
    if not report_path.is_file():
        # The deck exited 0 without writing its report: no verdict either.
        logging.error(
            "ADK DRC engine failure: result database not generated at %s "
            "(no findings, no clean result). Exit %d.", report_path, EXIT_ENGINE,
        )
        sys.exit(EXIT_ENGINE)

    violating_rules = get_rules_with_violations(report_path)

    if violating_rules:
        logging.warning("=" * 70)
        logging.warning("ADK DRC FAILED: Violations detected")
        logging.warning("=" * 70)
        logging.warning(f"Violated rules: {sorted(violating_rules)}")
    else:
        logging.info("=" * 70)
        logging.info("ADK DRC PASSED: No violations detected")
        logging.info("=" * 70)

    # A rule the deck did not apply is neither passed nor failed: list it apart.
    not_checked = {**NO_RULE_YET, **get_rules_not_checked(report_path)}
    for rule, reason in sorted(not_checked.items()):
        logging.info("ADK DRC not checked: %s (%s)", rule, reason)

    logging.info(f"Report: {report_path}")
    return violating_rules


# ================================================================
# -------------------- CLI & MAIN --------------------------------
# ================================================================


def parse_args():
    parser = argparse.ArgumentParser(
        description="Run ADK assembly DRC checks via KLayout",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s --path design.gds --interposer-adapter intm4tm2
  %(prog)s --path design.gds --interposer-adapter intm4tm2 --interconnect-adapter ihp_cupillar
  %(prog)s --list-adapters
""",
    )

    parser.add_argument(
        "--path", type=str, required=True,
        help="Path to the input GDS/OAS file.",
    )
    parser.add_argument(
        "--interposer-adapter", type=str, required=True,
        help="Interposer adapter: a registry id (see "
             "docs/adapter_contract.md); resolved through the ADK registry "
             "only. A path is refused.",
    )
    parser.add_argument(
        "--interconnect-adapter", type=str, default=None,
        help="Optional interconnect adapter: a registry id (see "
             "docs/adapter_contract.md); resolved through the ADK registry "
             "only. A path is refused. Adds the bump-to-bump pitch/spacing "
             "axis (IXN rules). Without it, and without a per-method file, "
             "bump spacing and pitch are not checked, and the report says so.",
    )
    parser.add_argument(
        "--list-adapters", action="store_true",
        help="List the registered adapter ids with their decks and the "
             "registry that supplied each, then exit.",
    )
    parser.add_argument(
        "--interconnect-methods", type=str, default=None,
        help="Optional per-method interconnect file "
             "(<gds-stem>.ixn_methods.json, emitted by the exporter from the "
             ".chiplet's per-die connections + the interconnect PDK manifest). "
             "Scopes the IXN checks per method: each method's pitch/spacing "
             "runs on the attachment pads under ITS dies' boundaries, plus a "
             "conservative cross-method spacing check. Requires the boundary "
             "manifest. Without it the IXN axis stays assembly-global.",
    )
    parser.add_argument(
        "--assembly-rules", type=str, default=None, metavar="FILE",
        help="The file with the distances between dies that the interposer states "
             "itself; its technology package names it in assembly_rules. Used whole in "
             "place of the ADK's config/rule_params.json. Needed for an interposer that "
             "has one, and refused with the adapter of another.",
    )
    parser.add_argument(
        "--topcell", type=str, default=None,
        help="Top-level cell name (auto-detected if omitted).",
    )
    parser.add_argument(
        "--run_dir", type=str, default=None,
        help="Output directory for reports (default: timestamped subdir in cwd).",
    )
    parser.add_argument(
        "--threads", type=int, default=4,
        help="Accepted for older calls. It has no effect: the check always runs flat.",
    )
    parser.add_argument(
        "--run_mode", type=str, choices=["tiling", "deep", "flat"],
        default="tiling",
        help="Accepted for older calls. It has no effect: the check always runs flat.",
    )
    parser.add_argument(
        "--report", type=str, default=None,
        help="Explicit report path (overrides default naming).",
    )
    parser.add_argument(
        "--manifest", type=str, default=None,
        help="Boundary manifest sidecar (<gds-stem>.boundaries.json). "
             "Auto-discovered next to --path if omitted. Holds the chiplet "
             "boundaries the assembly DRC checks (PDK-agnostic; not a fab layer).",
    )
    parser.add_argument(
        "--legacy-exchange0", action="store_true",
        help="Compat mode: read chiplet boundaries from the historical "
             "exchange0 fab layer in the GDS instead of a manifest "
             "(for pre-migration assemblies).",
    )

    return parser.parse_args()


def main():
    # --list-adapters is a diagnostic that needs no input layout, so it is
    # handled before argparse can demand the required --path.
    if "--list-adapters" in sys.argv[1:]:
        return list_adapters()

    args = parse_args()

    now_str = datetime.now(timezone.utc).strftime("adk_drc_run_%Y_%m_%d_%H_%M_%S")
    if args.run_dir in ["pwd", "", None]:
        run_dir = Path.cwd().resolve() / now_str
    else:
        run_dir = Path(args.run_dir).resolve()
    os.makedirs(run_dir, exist_ok=True)

    logging.basicConfig(
        level=logging.DEBUG,
        handlers=[
            logging.FileHandler(run_dir / f"{now_str}.log"),
            logging.StreamHandler(),
        ],
        format="%(asctime)s | %(levelname)-7s | %(message)s",
        datefmt="%d-%b-%Y %H:%M:%S",
    )

    time_start = time.time()

    # Per-method interconnect maps method ids to die instance names from the
    # boundary manifest, so it is meaningless in legacy mode (no manifest).
    # Reject the combination here with a clean message instead of letting the
    # deck raise it after a full KLayout spawn.
    if args.interconnect_methods and args.legacy_exchange0:
        logging.error(
            "--interconnect-methods requires the boundary manifest and cannot "
            "be combined with --legacy-exchange0 (legacy mode carries no "
            "per-die instance names)."
        )
        sys.exit(1)

    # Adapter resolution runs FIRST, before any tooling probe: an adapter
    # argument that is not a registered id is refused without spawning KLayout
    # and without touching the input layout. Do not move this below
    # check_klayout_version(); a security test pins the order.
    adapter_path = resolve_adapter(args.interposer_adapter)
    interconnect_adapter_path = (
        resolve_interconnect_adapter(args.interconnect_adapter)
        if args.interconnect_adapter else None
    )

    check_klayout_version()
    layout_path = check_layout_path(args.path)
    topcell = get_run_top_cell_name(args.topcell, layout_path)
    interconnect_methods_path = (
        resolve_ixn_methods_path(args.interconnect_methods)
        if args.interconnect_methods else None
    )
    manifest_path = resolve_manifest_path(
        layout_path, args.manifest, args.legacy_exchange0
    )

    report_path = Path(args.report).resolve() if args.report else None
    try:
        report = run_assembly_drc(
            layout_path, adapter_path, topcell, run_dir,
            threads=args.threads, run_mode=args.run_mode,
            report_path=report_path,
            manifest_path=manifest_path,
            legacy_exchange0=args.legacy_exchange0,
            interconnect_adapter_path=interconnect_adapter_path,
            interconnect_methods_path=interconnect_methods_path,
            assembly_rules_path=(
                None if args.assembly_rules is None else Path(args.assembly_rules).absolute()),
        )
    except AssemblyRulesError as e:
        logging.error("%s", e)
        return 1
    except adk_registry.RegistryError as e:
        # run_assembly_drc's vetted-adapter guard fired. In the CLI this cannot
        # happen (adapter_path came from resolve_adapter above); it is here so a
        # future refactor that reordered the two could not turn the guard into
        # an uncaught traceback. Same exit-code table as resolve_adapter.
        logging.error("%s", e)
        return adk_registry.exit_code_for(e)
    except subprocess.CalledProcessError as e:
        # The deck (klayout) exited non-zero: an adapter missing a required
        # input, a deck raise, etc. The KLayout error is already on stderr and
        # run_assembly_drc logged a one-line banner. KLayout exits 1 on a
        # raise, the same code this runner uses for findings, so the deck's
        # code is NOT passed through: an engine failure is not a verdict and
        # must never read as one.
        logging.error(
            "ADK DRC engine failure: the deck exited %s before a verdict "
            "(no findings, no clean result). Exit %d.",
            e.returncode, EXIT_ENGINE,
        )
        return EXIT_ENGINE

    violations = check_drc_results(report)

    elapsed = time.time() - time_start
    logging.info(f"Total DRC time: {elapsed:.2f}s")

    return EXIT_FINDINGS if violations else EXIT_CLEAN


if __name__ == "__main__":
    sys.exit(main())
