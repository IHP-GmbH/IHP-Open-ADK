# checks/

Assembly checks: tools that verify an assembly against its records, the
sidecar manifests (boundary manifest, pillar manifest) or the `.chiplet` file.
They complement the KLayout DRC deck under `klayout/drc/`, which owns the
geometric fab-layer rules.

## pads_vs_pillars.py

Verifies die pad positions against the interposer's as-drawn Cu-pillar/bump
positions recorded in the assembly's pillar manifest
(`<gds-stem>.pillars.json`, see `docs/pillar_manifest.md`).

```bash
python checks/pads_vs_pillars.py \
    --chiplet demo.chiplet \
    --pillars build/demo_interposer.pillars.json \
    --pins U1=chiplets/die_a.pins.json \
    --gds-pads U2 \
    [--tolerance-um 1.0] [--json report.json] [--strict]
```

Per-die pad sources: a gds_to_kicad `*.pins.json` pin list (`--pins`), or
extraction from the die's `.chiplet` layout GDS (`--gds-pads`; pad layers
from `config/chiplet_pads.json`, requires the `klayout.db` Python module).
Findings: `MISALIGNED`, `PAD_WITHOUT_PILLAR`, `PILLAR_WITHOUT_PAD`,
`AMBIGUOUS_MATCH` (and `NO_PAD_SOURCE` with `--strict`). A named pair
beyond tolerance whose pillar is flagged `moved_by_auto_resolve: true`
demotes to a warning: the producer's collision auto-resolve shifted that
bump away from its pad on purpose, so the deviation is expected and must
not fail the check. Exit codes: 0 clean, 1 findings, 2
usage/validation/tooling errors.

## dies_vs_placement.py

Compares the dies drawn in a finished assembly GDS with the places the
`.chiplet` file records. The dimensional and connectivity checks of an
assembly read either the records or the drawing; this one holds the two
against each other. It reads the layout itself and none of the manifests
written next to it. Run it on its own, on any finished assembly.

```bash
python checks/dies_vs_placement.py \
    --chiplet demo.chiplet \
    --gds layout/demo_complete.gds
```

For each die it compares the place, the turn and the mirror of the instance
in the top cell. When the die's layout file is there, it also compares the
shapes inside the cell with that file, because a flip-chip die can be written
with its mirror and turn already in the shapes. Layers with more than 200 000
shapes are compared by their bounding box only, and not at all at a turn that
is not a quarter turn. When the interposer's layout
file is there, cells that belong to neither the interposer nor a recorded die
are reported. Layout files are looked for where the `.chiplet` names them; for
a file that is not there, a warning says what was not compared.

Findings:

- `MOVED`: drawn at another place, turned or mirrored in another way, or
  scaled. The line gives the drawn and the recorded place.
- `OTHER_LAYOUT`: the shapes in the cell are not those of the die's layout.
- `MISSING`: a recorded die is not drawn.
- `EXTRA`: a die is drawn without a record, or more than once.
- `AMBIGUOUS`: two recorded dies share one cell name and cannot be told apart.

Limits: a die needs `anchor: gds_origin`, and a `die_array` is refused. The
place in height (z) and the pillars are not compared. Components that are not
dies are left out. Places are compared on the layout's grid, 1 nm: a die that
faces up and is recorded off the 5 nm grid is drawn on it by the GDS export,
and is reported as `MOVED` by those 1 or 2 nm; place it on the 5 nm grid on the
board. When the export drew die outlines (`--annotate-boundaries`), keep the
interposer's layout file in its place: without it, the outline of a die over
the interposer's lower or left edge is taken for part of the interposer. A
flip-chip die drawn at a turn that is neither a quarter turn nor a quarter
turn from the recorded one is reported as `OTHER_LAYOUT`. Needs the `klayout.db` Python
module. A pair of small dies takes under a second; four dies with
wide redistribution layers took 22 s and 0.5 GB. Exit codes: 0 clean, 1
findings, 2 usage/validation/tooling errors.
