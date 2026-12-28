# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 IHP GmbH
"""pillar_manifest -- read an assembly's ``<gds-stem>.pillars.json``.

The one reader of the pillar manifest in this repository, used by
checks/pads_vs_pillars.py and by the 3Dblox export."""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict

#: Manifest identity: readers pin the schema string and an EXACT set of
#: versions, mirroring the boundary-manifest policy (docs/pillar_manifest.md,
#: version policy). 1.1.0 only ADDS the optional "methods" block (the
#: per-method attachment rules the pillars were checked against), which this
#: check does not read, so both versions are accepted rather than forcing a
#: lockstep upgrade on every consumer of a sidecar it does not use.
PILLAR_MANIFEST_SCHEMA = "adk-pillar-manifest"
SUPPORTED_PILLAR_MANIFEST_VERSIONS = ("1.0.0", "1.1.0")

#: Only micrometer manifests are supported.
SUPPORTED_UNITS = "um"


class PillarManifestError(ValueError):
    """Raised when a pillar manifest cannot be read as one."""


def load_pillar_manifest(path) -> Dict[str, Any]:
    """Load and loudly validate a pillar manifest (exact-version pin).

    Mirrors the boundary-manifest validation in run_drc.py: a stale, foreign
    or malformed sidecar must fail here with a readable message, never be
    silently reinterpreted under new semantics.
    """
    path = Path(path)
    if not path.is_file():
        raise PillarManifestError(
            "pillar manifest not found: %s\n"
            "The manifest (<assembly-gds-stem>.pillars.json) is written next "
            "to the assembly GDS by hyp_to_gds when the Cu-pillar/bump path "
            "runs. See docs/pillar_manifest.md." % path)
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PillarManifestError(
            "pillar manifest is not readable JSON: %s\n%s" % (path, exc)
        ) from None
    if not isinstance(manifest, dict):
        raise PillarManifestError(
            "pillar manifest is not a JSON object: %s (got %s). See "
            "docs/pillar_manifest.md."
            % (path, type(manifest).__name__))
    if manifest.get("schema") != PILLAR_MANIFEST_SCHEMA:
        raise PillarManifestError(
            "not an ADK pillar manifest: %s (schema=%r; expected %r). See "
            "docs/pillar_manifest.md."
            % (path, manifest.get("schema"), PILLAR_MANIFEST_SCHEMA))
    if manifest.get("version") not in SUPPORTED_PILLAR_MANIFEST_VERSIONS:
        raise PillarManifestError(
            "unsupported pillar-manifest version in %s: found %r, this "
            "checker expects one of %s. Regenerate the sidecar with a current "
            "hyp_to_gds, or update the ADK. Version policy: "
            "docs/pillar_manifest.md."
            % (path, manifest.get("version"),
               ", ".join(repr(v) for v in SUPPORTED_PILLAR_MANIFEST_VERSIONS)))
    if manifest.get("units") != SUPPORTED_UNITS:
        raise PillarManifestError(
            "pillar manifest %s: units is %r; only %r is supported "
            "(x_um/y_um are a coordinate contract)."
            % (path, manifest.get("units"), SUPPORTED_UNITS))
    pillars = manifest.get("pillars")
    if not isinstance(pillars, list):
        raise PillarManifestError(
            "pillar manifest %s: 'pillars' must be a list (got %s). See "
            "docs/pillar_manifest.md."
            % (path, type(pillars).__name__))
    for i, entry in enumerate(pillars):
        if not isinstance(entry, dict):
            raise PillarManifestError(
                "pillar manifest %s: pillars[%d] is not an object" % (path, i))
        for key, types in (("device_ref", str), ("pin_name", str),
                           ("method", str)):
            if not isinstance(entry.get(key), types):
                raise PillarManifestError(
                    "pillar manifest %s: pillars[%d].%s must be a string"
                    % (path, i, key))
        if not entry["device_ref"]:
            raise PillarManifestError(
                "pillar manifest %s: pillars[%d].device_ref is empty"
                % (path, i))
        for key in ("x_um", "y_um", "diameter_um"):
            value = entry.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise PillarManifestError(
                    "pillar manifest %s: pillars[%d].%s must be a number"
                    % (path, i, key))
            if not math.isfinite(float(value)):
                # NaN/Inf would make every distance comparison fail-open
                # ('dist > tol' is False for NaN); reject at read time.
                raise PillarManifestError(
                    "pillar manifest %s: pillars[%d].%s must be finite "
                    "(got %r)" % (path, i, key, value))
        if float(entry["diameter_um"]) <= 0:
            raise PillarManifestError(
                "pillar manifest %s: pillars[%d].diameter_um must be > 0"
                % (path, i))
        moved = entry.get("moved_by_auto_resolve")
        if moved is not None and not isinstance(moved, bool):
            raise PillarManifestError(
                "pillar manifest %s: pillars[%d].moved_by_auto_resolve must "
                "be a boolean when present (omit it when unknown)" % (path, i))
        shift = entry.get("auto_resolve_shift_um")
        if shift is not None:
            if (isinstance(shift, bool)
                    or not isinstance(shift, (int, float))
                    or not math.isfinite(float(shift)) or float(shift) < 0):
                raise PillarManifestError(
                    "pillar manifest %s: pillars[%d].auto_resolve_shift_um "
                    "must be a finite non-negative number when present"
                    % (path, i))
    return manifest
