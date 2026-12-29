# SPDX-License-Identifier: Apache-2.0
"""ADK assembly DRC regression tests.

Each test invokes the standalone runner via subprocess against a synthesized
fixture and asserts the expected ASM rule set. PDK-independent: uses the
synthetic adapter at tests/fixtures/test_interposer_adapter.drc.
"""

import json
import math
import os
import random
import shutil
import subprocess
import sys
from pathlib import Path

import klayout.db as kdb
import klayout.rdb as rdb
import pytest

from adk_rule_params import load_rule_params
from conftest import _emit, write_registry
from run_drc import SUPPORTED_MANIFEST_VERSION, get_rules_with_violations

ADK_ROOT = Path(__file__).resolve().parents[1]
RUNNER = ADK_ROOT / "klayout" / "drc" / "run_drc.py"

# The runner shells `klayout -b` for the deck itself; on a bare checkout
# without the KLayout binary (e.g. a CI runner) the whole module skips.
# The in-image verify gate has the binary and runs everything.
pytestmark = [
    pytest.mark.klayout_cli,
    pytest.mark.skipif(
        shutil.which("klayout") is None,
        reason="klayout CLI not on PATH (runner shells `klayout -b`)"),
]


def _run(layout: Path, adapter_id: str, run_dir: Path,
         report: Path, legacy: bool = False,
         env: dict = None) -> subprocess.CompletedProcess:
    cmd = [
        sys.executable, str(RUNNER),
        "--path", str(layout),
        "--interposer-adapter", adapter_id,
        "--run_dir", str(run_dir),
        "--report", str(report),
    ]
    if legacy:
        cmd.append("--legacy-exchange0")
    return subprocess.run(cmd, capture_output=True, text=True, env=env)


def _violations(layout: Path, adapter_id: str, run_dir: Path,
                legacy: bool = False) -> set:
    run_dir = Path(run_dir)
    report = run_dir / "report.lyrdb"
    proc = _run(layout, adapter_id, run_dir, report, legacy=legacy)
    assert report.is_file(), (
        f"Report not generated: {report}\n"
        f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )
    # Pin the documented exit-code contract (run.sh consumes it): 0 = clean,
    # 1 = violations; never a crash/tooling code on a well-formed input.
    assert proc.returncode in (0, 1), (
        f"runner exited {proc.returncode} (expected 0=clean / 1=violations).\n"
        f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )
    return get_rules_with_violations(report)


def test_assembly_ok_has_no_violations(fixture_layouts, test_adapter, tmp_path):
    violations = _violations(
        fixture_layouts["assembly_ok"], test_adapter, tmp_path
    )
    assert violations == set(), (
        f"Expected no violations on assembly_ok, got: {sorted(violations)}"
    )


def test_assembly_overlap_triggers_asm_a(fixture_layouts, test_adapter, tmp_path):
    violations = _violations(
        fixture_layouts["assembly_overlap"], test_adapter, tmp_path
    )
    assert "ASM.a" in violations, (
        f"Expected ASM.a on assembly_overlap, got: {sorted(violations)}"
    )


def test_assembly_too_close_triggers_asm_b(fixture_layouts, test_adapter, tmp_path):
    violations = _violations(
        fixture_layouts["assembly_too_close"], test_adapter, tmp_path
    )
    assert violations == {"ASM.b"}, (
        f"Expected ASM.b only on assembly_too_close, got: {sorted(violations)}"
    )


@pytest.mark.parametrize("second, expected", [
    ((200, 0, 400, 200), {"ASM.b"}),               # a whole edge in common
    ((200, 100, 400, 300), {"ASM.b"}),             # part of an edge
    ((200, 200, 400, 400), {"ASM.b"}),             # one corner
    ((200.001, 0, 400.001, 200), {"ASM.b"}),
    ((199.999, 0, 399.999, 200), {"ASM.a"}),
    ((399.999, 0, 599.999, 200), {"ASM.b"}),
    ((400, 0, 600, 200), set()),
], ids=["edge", "part-of-edge", "corner", "1nm-gap", "1nm-overlap",
        "just-under", "at-the-limit"])
@pytest.mark.parametrize("legacy", [False, True], ids=["manifest", "legacy"])
def test_asm_b_from_overlap_to_the_limit(test_adapter, tmp_path, second, expected, legacy):
    """Dies that touch have no space between them; ASM.b must say so."""
    gds = tmp_path / "pair.gds"
    _emit(gds, boundary_boxes=[(0, 0, 200, 200), second], pad_boxes=[])
    assert _violations(gds, test_adapter, tmp_path / "run", legacy=legacy) == expected


def _emit_outlines(gds, outlines):
    """One die for each outline, given in nm."""
    _emit(gds, boundary_boxes=[(i, 0, i + 0.5, 0.5) for i in range(len(outlines))],
          pad_boxes=[])
    sidecar = gds.with_suffix(".boundaries.json")
    manifest = json.loads(sidecar.read_text())
    for record, outline in zip(manifest["boundaries"], outlines):
        record["polygon_dbu"] = [list(point) for point in outline]
    sidecar.write_text(json.dumps(manifest))


def _box(x1, y1, x2, y2):
    return [(x1, y1), (x1, y2), (x2, y2), (x2, y1)]


# A die of 1000 x 1000 um with a slot of 100 um in its upper edge.
SLOTTED = [(0, 0), (0, 1000000), (400000, 1000000), (400000, 600000),
           (500000, 600000), (500000, 1000000), (1000000, 1000000), (1000000, 0)]
# The same outline with an opening of 800 um, wide enough for another die.
WIDE_SLOT = [(0, 0), (0, 1000000), (100000, 1000000), (100000, 300000),
             (900000, 300000), (900000, 1000000), (1000000, 1000000), (1000000, 0)]


@pytest.mark.parametrize("outlines, expected", [
    ([SLOTTED], set()),
    ([SLOTTED, _box(1200000, 0, 1700000, 500000)], set()),
    ([SLOTTED, _box(1199999, 0, 1699999, 500000)], {"ASM.b"}),
    ([WIDE_SLOT, _box(250000, 450000, 750000, 950000)], {"ASM.b"}),
    # Two sharp corners 33 um apart: no edge of one faces an edge of the other.
    ([[(331060, 483193), (-173761, 275111), (267938, 632389)],
      [(-194858, 249627), (-76009, -472473), (-511743, -139716)]], {"ASM.b"}),
], ids=["slot", "slot-at-the-limit", "slot-just-under", "die-in-the-slot", "sharp-corners"])
def test_asm_b_is_between_two_dies(test_adapter, tmp_path, outlines, expected):
    """A narrow slot in one die's own outline is no distance between dies."""
    gds = tmp_path / "outlines.gds"
    _emit_outlines(gds, outlines)
    assert _violations(gds, test_adapter, tmp_path / "run") == expected


def test_one_die_still_lists_asm_b(test_adapter, tmp_path):
    """No pair to measure, but a report without the rule reads as not checked."""
    gds = tmp_path / "one.gds"
    _emit_outlines(gds, [SLOTTED])
    assert _violations(gds, test_adapter, tmp_path / "run") == set()
    report = rdb.ReportDatabase("")
    report.load(str(tmp_path / "run" / "report.lyrdb"))
    assert "ASM.b" in {category.name() for category in report.each_category()}


def _asm_b_values(run_dir):
    report = rdb.ReportDatabase("")
    report.load(str(run_dir / "report.lyrdb"))
    return [value for item in report.each_item()
            if report.category_by_id(item.category_id()).name() == "ASM.b"
            for value in item.each_value()]


@pytest.mark.parametrize("outlines, others", [
    # They share the edge at x = 1000 below y = 200 and are 100 um apart above.
    ([_box(0, 0, 1000000, 1000000),
      [(1000000, 0), (1000000, 200000), (1100000, 200000), (1100000, 1000000),
       (1600000, 1000000), (1600000, 0)]], set()),
    # 100 um apart, and a third die lies over both.
    ([_box(0, 0, 1000000, 1000000), _box(1100000, 0, 1600000, 1000000),
      _box(900000, 0, 1200000, 200000)], {"ASM.a"}),
    # The first shape again, but the two overlap below.
    ([_box(0, 0, 1000000, 1000000),
      [(900000, 0), (900000, 200000), (1100000, 200000), (1100000, 1000000),
       (1600000, 1000000), (1600000, 0)]], {"ASM.a"}),
], ids=["they-touch-below", "a-third-die-over-both", "they-overlap-below"])
def test_asm_b_marks_a_gap_between_joined_dies(test_adapter, tmp_path, outlines, others):
    gds = tmp_path / "joined.gds"
    _emit_outlines(gds, outlines)
    assert _violations(gds, test_adapter, tmp_path / "run") == {"ASM.b"} | others
    gaps = [value.edge_pair() for value in _asm_b_values(tmp_path / "run")
            if value.is_edge_pair()]
    assert (1000.0, 1100.0) in {(gap.bbox().left, gap.bbox().right) for gap in gaps}


@pytest.mark.parametrize("one, other", [
    # Two dies side by side, turned together. Rounding to 1 nm leaves a fraction
    # of 1 nm between the first two; the second two share their edge exactly.
    ([(963467, 863179), (863243, 1036772), (1036533, 1136821), (1136757, 963228)],
     [(1173878, 898933), (1098421, 1029628), (1250459, 1117407), (1325916, 986712)]),
    ([(0, 0), (141421, 141421), (0, 282843), (-141421, 141421)],
     [(141421, 141421), (282843, 282843), (141422, 424264), (0, 282843)]),
    # Rounding makes the edges cross by a fraction of 1 nm: neither an overlap
    # nor a gap, and only the 2 dbu find it.
    ([(521037, -210783), (482560, 120606), (952378, 175156), (990855, -156233)],
     [(-89662, -660254), (-166690, 3163), (487379, 79106), (564407, -584311)]),
], ids=["30-degrees", "45-degrees", "crossing-by-less-than-1nm"])
def test_turned_dies_that_touch_are_asm_b(test_adapter, tmp_path, one, other):
    gds = tmp_path / "turned.gds"
    _emit_outlines(gds, (one, other))
    assert _violations(gds, test_adapter, tmp_path / "run") == {"ASM.b"}


def _distance(one, other):
    """The distance between two outlines that do not overlap, without KLayout."""
    def to_edge(p, a, b):
        dx, dy = b[0] - a[0], b[1] - a[1]
        t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy)
        t = max(0, min(1, t))
        return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)

    return min(to_edge(p, a, b)
               for points, outline in ((one, other), (other, one))
               for p in points for a, b in zip(outline, outline[1:] + outline[:1]))


def _random_die(rng, at):
    """A rectangle or an L, turned or not, near ``at``."""
    w, h = rng.randint(100, 600), rng.randint(100, 600)
    corners = [(0, 0), (0, h), (w, h), (w, 0)]
    if rng.random() < 0.5:
        a, b = rng.randint(20, w - 20), rng.randint(20, h - 20)
        corners[2:3] = [(a, h), (a, b), (w, b)]
    x, y = at[0] + rng.randint(0, 900), at[1] + rng.randint(0, 900)
    turn = math.radians(rng.choice([0, 0, 0, 17, 30, 45]))
    return [(round(1000 * (x + u * math.cos(turn) - v * math.sin(turn))),
             round(1000 * (y + u * math.sin(turn) + v * math.cos(turn)))) for u, v in corners]


def test_asm_b_agrees_with_a_distance_computed_without_klayout(test_adapter, tmp_path):
    """40 pairs of random dies in one layout, each pair on a site of its own."""
    limit, site = round(1000 * load_rule_params(ADK_ROOT)["ASM_b"]), 5000
    rng = random.Random(27)  # has pairs that a square or a projected distance gets wrong
    outlines, too_near = [], set()
    pairs = 0
    while pairs < 40:
        at = (site * (pairs % 8), site * (pairs // 8))
        one, other = _random_die(rng, at), _random_die(rng, at)
        regions = [kdb.Region(kdb.Polygon([kdb.Point(*p) for p in die])) for die in (one, other)]
        distance = _distance(one, other)
        if not (regions[0] & regions[1]).is_empty() or abs(distance - limit) < 2:
            continue
        if distance < limit:
            too_near.add((pairs % 8, pairs // 8))
        outlines += [one, other]
        pairs += 1
    assert 10 < len(too_near) < 30
    gds = tmp_path / "pairs.gds"
    _emit_outlines(gds, outlines)
    _violations(gds, test_adapter, tmp_path / "run")
    boxes = [(value.edge_pair() if value.is_edge_pair() else value.polygon()).bbox()
             for value in _asm_b_values(tmp_path / "run")]
    # A turned die reaches less than 1000 um to the left of its site.
    marked = {(int((box.center().x + 1000) // site), int((box.center().y + 1000) // site))
              for box in boxes}
    assert marked == too_near


def test_assembly_too_small_triggers_asm_e(fixture_layouts, test_adapter, tmp_path):
    violations = _violations(
        fixture_layouts["assembly_too_small"], test_adapter, tmp_path
    )
    assert violations == {"ASM.e"}, (
        f"Expected ASM.e only on assembly_too_small, got: {sorted(violations)}"
    )


def test_assembly_pad_outside_triggers_asm_f(fixture_layouts, test_adapter, tmp_path):
    violations = _violations(
        fixture_layouts["assembly_pad_outside"], test_adapter, tmp_path
    )
    assert violations == {"ASM.f"}, (
        f"Expected ASM.f only on assembly_pad_outside, got: {sorted(violations)}"
    )


def test_runner_aborts_when_adapter_missing_required_input(
        fixture_layouts, tmp_path):
    """An adapter that does NOT declare chiplet_attachment_input must cause
    the runner to exit non-zero with an error naming the missing input.

    The broken deck reaches the runner the only way an unshipped deck can: by
    being REGISTERED in an operator registry layer (the documented migration
    route for the removed path form), never by being named as a path.
    """
    bad_adapter = tmp_path / "broken_adapter.drc"
    bad_adapter.write_text(
        "# Deliberately broken adapter: declares the wrong name.\n"
        "wrong_name = polygons(999, 0)\n"
    )
    layer_dir = tmp_path / "registry_layer"
    layer_dir.mkdir()
    write_registry(layer_dir / "registry.json", {"broken_test_adapter": bad_adapter})
    env = dict(os.environ, ADK_REGISTRY_DIR=str(layer_dir))

    report = tmp_path / "report.lyrdb"
    proc = _run(fixture_layouts["assembly_ok"], "broken_test_adapter",
                tmp_path, report, env=env)
    assert proc.returncode != 0, (
        "Runner must abort when adapter is missing required input.\n"
        f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )
    combined = proc.stdout + proc.stderr
    assert "chiplet_attachment_input" in combined, (
        f"Error message must name the missing input. Combined output:\n{combined}"
    )


# Standard fixtures whose authoritative manifest matches their GDS exchange0
# geometry, so manifest-native and legacy modes must agree exactly.
_STANDARD = [
    "assembly_ok", "assembly_overlap", "assembly_too_close",
    "assembly_too_small", "assembly_pad_outside",
]


def test_legacy_and_manifest_modes_agree(fixture_layouts, test_adapter, tmp_path):
    """For every standard fixture the manifest-native path and the legacy
    exchange0 path must report the identical violation set (the manifest is
    built to match the GDS exchange0 geometry). This is the migration
    equivalence gate: switching the boundary source must not change results."""
    for i, name in enumerate(_STANDARD):
        manifest_v = _violations(
            fixture_layouts[name], test_adapter, tmp_path / f"m_{i}")
        legacy_v = _violations(
            fixture_layouts[name], test_adapter, tmp_path / f"l_{i}", legacy=True)
        assert manifest_v == legacy_v, (
            f"{name}: manifest {sorted(manifest_v)} != legacy {sorted(legacy_v)}"
        )


def test_collision_internal_exchange0_ignored_in_manifest_mode(
        fixture_layouts, test_adapter, tmp_path):
    """The collision fixture has overlapping exchange0 boxes in the GDS but a
    clean manifest. Manifest-native mode must be clean (it never reads the fab
    layer); legacy mode must see ASM.a. This is the collision-proofness gate."""
    manifest_v = _violations(
        fixture_layouts["collision_internal_exchange0"], test_adapter,
        tmp_path / "m")
    assert manifest_v == set(), (
        "Manifest mode must ignore the GDS exchange0 geometry; "
        f"got {sorted(manifest_v)}"
    )
    legacy_v = _violations(
        fixture_layouts["collision_internal_exchange0"], test_adapter,
        tmp_path / "l", legacy=True)
    assert "ASM.a" in legacy_v, (
        f"Legacy mode reads the overlapping exchange0; expected ASM.a, "
        f"got {sorted(legacy_v)}"
    )


def test_runner_rejects_wrong_manifest_version(
        fixture_layouts, test_adapter, tmp_path):
    """A sidecar with an unsupported version must abort the runner before the
    deck runs (never silently interpret stale semantics). The error must name
    found and expected versions."""
    gds = tmp_path / "stale.gds"
    shutil.copy(fixture_layouts["assembly_ok"], gds)
    sidecar = fixture_layouts["assembly_ok"].with_name(
        fixture_layouts["assembly_ok"].stem + ".boundaries.json")
    manifest = json.loads(sidecar.read_text())
    manifest["version"] = "0.9.0"
    (tmp_path / "stale.boundaries.json").write_text(json.dumps(manifest))

    report = tmp_path / "report.lyrdb"
    proc = _run(gds, test_adapter, tmp_path, report)
    assert proc.returncode != 0, (
        "Runner must abort on an unsupported manifest version.\n"
        f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )
    combined = proc.stdout + proc.stderr
    assert "0.9.0" in combined, f"Error must name the found version:\n{combined}"
    assert SUPPORTED_MANIFEST_VERSION in combined, (
        f"Error must name the expected version:\n{combined}"
    )
    assert not report.is_file(), "No report may be produced on abort"


def test_runner_rejects_unparseable_manifest(
        fixture_layouts, test_adapter, tmp_path):
    """A corrupt sidecar (invalid JSON) must abort the runner loudly, not
    crash the deck with a Ruby JSON backtrace."""
    gds = tmp_path / "corrupt.gds"
    shutil.copy(fixture_layouts["assembly_ok"], gds)
    (tmp_path / "corrupt.boundaries.json").write_text("{not json")

    report = tmp_path / "report.lyrdb"
    proc = _run(gds, test_adapter, tmp_path, report)
    assert proc.returncode != 0
    combined = (proc.stdout + proc.stderr).lower()
    assert "json" in combined, f"Error must name the JSON problem:\n{combined}"


def test_runner_aborts_without_manifest(fixture_layouts, test_adapter, tmp_path):
    """A GDS with no boundary manifest must make the runner exit non-zero in
    manifest mode (never a vacuous pass). The error must name the manifest."""
    orphan = tmp_path / "orphan.gds"
    shutil.copy(fixture_layouts["assembly_ok"], orphan)  # GDS only, not its sidecar
    report = tmp_path / "report.lyrdb"
    proc = _run(orphan, test_adapter, tmp_path, report)
    assert proc.returncode != 0, (
        "Runner must abort when no manifest is present.\n"
        f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )
    combined = (proc.stdout + proc.stderr).lower()
    assert "manifest" in combined, (
        f"Error must mention the missing manifest. Output:\n{combined}"
    )


def test_asm_f_allows_abutting_outside_pad(test_adapter, tmp_path):
    """ASM.f must NOT flag attachment geometry that abuts a chiplet boundary
    edge with no area overlap (wholly outside). The deck uses overlapping()
    rather than interacting(); the old interacting() wrongly flagged this,
    contradicting the rule's own 'wholly outside is allowed' comment."""
    def _um(v):
        return int(round(v * 1000))

    gds = tmp_path / "abut.gds"
    ly = kdb.Layout()
    ly.dbu = 0.001
    top = ly.create_cell("TOP")
    pad = ly.layer(999, 0)  # attachment layer (matches test_interposer_adapter)
    # Pad at x[200,300] shares the chiplet's x=200 right edge, fully outside it.
    top.shapes(pad).insert(kdb.Box(_um(200), _um(50), _um(300), _um(150)))
    ly.write(str(gds))
    manifest = {
        "schema": "adk-boundary-manifest", "version": SUPPORTED_MANIFEST_VERSION,
        "dbu_um": 0.001, "top_cell": "TOP",
        "boundaries": [{"instance": "U1", "source_die": "T", "class": "chiplet",
                        "polygon_dbu": [[_um(0), _um(0)], [_um(200), _um(0)],
                                        [_um(200), _um(200)], [_um(0), _um(200)]]}],
    }
    gds.with_name(gds.stem + ".boundaries.json").write_text(json.dumps(manifest))

    violations = _violations(gds, test_adapter, tmp_path)
    assert "ASM.f" not in violations, (
        f"abutting-but-outside pad must not trigger ASM.f, got {sorted(violations)}"
    )


def test_interposer_adapter_id_resolves_plain_only():
    """'intm4tm2' is the only id for the IHP interposer adapter. The
    pre-rename spellings must NOT resolve: no alias map, no fallback."""
    from run_drc import resolve_adapter
    resolved = resolve_adapter("intm4tm2")
    assert resolved.endswith("intm4tm2.drc")
    assert Path(resolved).is_file()
    for stale in ("ihp_intm4tm2", "ihp_sg13g2_interposer"):
        with pytest.raises(SystemExit) as exc:
            resolve_adapter(stale)
        assert exc.value.code == 1


# ---------------------------------------------------------------------------
# ASM.g: die edge to interposer wire-bond pad. The wire-bond adapter declares
# pads on 998/0; the fixtures lay dies out as the exporter does (one cell per
# manifest record), so the deck must read the carrier's pads and never a die's.
# ---------------------------------------------------------------------------

def _categories(report: Path) -> dict:
    import xml.etree.ElementTree as ET
    root = ET.parse(report).getroot()
    return {(c.findtext("name") or "").strip(): (c.findtext("description") or "").strip()
            for c in root.findall("categories/category")}


@pytest.mark.parametrize("name, expected", [
    ("wire_bond_ok", set()),
    ("wire_bond_too_close", {"ASM.g"}),
    ("wire_bond_diagonal", set()),
    ("wire_bond_under_die", {"ASM.g"}),
    ("wire_bond_die_own_pads", set()),
    ("wire_bond_flipped", set()),
    ("wire_bond_subcell", {"ASM.g"}),
    ("wire_bond_shared_cell", set()),
])
def test_asm_g(fixture_layouts, wire_bond_adapter, tmp_path, name, expected):
    violations = _violations(fixture_layouts[name], wire_bond_adapter, tmp_path)
    assert violations == expected, f"{name}: got {sorted(violations)}"


def test_asm_g_counts_carrier_pads_only(fixture_layouts, wire_bond_adapter, tmp_path):
    """The die's own two pads are pruned; the one carrier pad is checked."""
    report = tmp_path / "report.lyrdb"
    proc = _run(fixture_layouts["wire_bond_die_own_pads"], wire_bond_adapter,
                tmp_path, report)
    combined = proc.stdout + proc.stderr
    assert proc.returncode == 0, combined
    assert "ASM.g 1 pads checked" in combined, combined
    assert "1 die cells excluded" in combined, combined


def test_asm_g_refuses_a_die_cell_the_layout_lacks(
        fixture_layouts, wire_bond_adapter, tmp_path):
    """A record whose die cell is not in the layout stops the deck: reading
    pads without excluding that die would read the die's own pads."""
    report = tmp_path / "report.lyrdb"
    proc = _run(fixture_layouts["wire_bond_unnamed_die"], wire_bond_adapter,
                tmp_path, report)
    combined = proc.stdout + proc.stderr
    assert proc.returncode == 2, combined
    assert '"U1_TEST"' in combined and "not in the layout" in combined, combined


def test_asm_g_not_applicable_without_wire_bond_pads(
        fixture_layouts, test_adapter, tmp_path):
    """An adapter that declares no wire-bond pads: ASM.g is written as a
    category with no item that says it is not applicable, and the runner lists
    it apart from the passed rules."""
    report = tmp_path / "report.lyrdb"
    proc = _run(fixture_layouts["assembly_ok"], test_adapter, tmp_path, report)
    combined = proc.stdout + proc.stderr
    assert proc.returncode == 0, combined
    assert get_rules_with_violations(report) == set()
    assert _categories(report)["ASM.g"] == (
        "ASM.g : not applicable: the interposer adapter declares no wire-bond pads")
    assert ("ADK DRC not checked: ASM.g (the interposer adapter declares no "
            "wire-bond pads)") in combined, combined


def test_asm_g_checked_category_says_its_value(fixture_layouts, wire_bond_adapter, tmp_path):
    report = tmp_path / "report.lyrdb"
    proc = _run(fixture_layouts["wire_bond_ok"], wire_bond_adapter, tmp_path, report)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _categories(report)["ASM.g"] == (
        "ASM.g : Min. die edge to wire-bond pad distance is 200.0 um")
