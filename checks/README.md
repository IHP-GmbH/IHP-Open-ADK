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
not fail the check. Exit codes: 0 no findings, 1 findings, 2
usage/validation/tooling errors.

A die that has pillars or a connection method needs a pad source. Without one it
is not compared: a warning says so, and with `--strict` it is a `NO_PAD_SOURCE`
finding (exit 1). Pillars of a device that is no die of the `.chiplet` are not
compared either, and a warning says so. The report lists both, in `not_compared`
and `pillars_of_no_die`, and its `passed` is then false. When there is no
finding, the last line names them in place of `PASSED`. When there was something
to compare and no pad list was given for any die, the check could not be run and
ends with exit code 2, unless `--strict` already made findings of it.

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
place in height (z) is not compared; `drawn_pillars_vs_pads.py` compares the
pillars. Components that are not
dies are left out. Places are compared on the layout's grid, 1 nm: a die that
faces up and is recorded off the 5 nm grid is drawn on it by the GDS export,
and is reported as `MOVED` by those 1 or 2 nm; place it on the 5 nm grid on the
board. When the export drew die outlines (`--annotate-boundaries`), keep the
interposer's layout file in its place: without it, the outline of a die over
the interposer's lower or left edge is taken for part of the interposer. A
flip-chip die drawn at a turn that is neither a quarter turn nor a quarter
turn from the recorded one is reported as `OTHER_LAYOUT`. Needs the `klayout.db` Python
module. A pair of small dies takes under a second; four dies with
wide redistribution layers took 30 s and 0.9 GB. Exit codes: 0 clean, 1
findings, 2 usage/validation/tooling errors.

## drawn_pillars_vs_pads.py

Compares the Cu pillars and solder bumps drawn in a finished assembly GDS with
the die pads, as the `.chiplet` places them, and with the pillar record written
beside the GDS. `pads_vs_pillars.py` compares the pads with that record only,
so it does not see a pillar that is drawn elsewhere, or drawn without a record.

```bash
python checks/drawn_pillars_vs_pads.py \
    --chiplet demo.chiplet \
    --gds layout/demo_complete.gds \
    --pillars layout/demo_complete.pillars.json \
    --methods interconnect_methods.json --grid-um 0.005 \
    --pins U1=chiplets/die_a.pins.json --gds-pads U2
```

The methods registry says which layers one pillar consists of and how large it
is on each: the bodies (`layers_3d`), and every layer of its `fab_anchor`. The
layer `passiv` is the opening. Any other layer NAME is as wide as the opening
plus twice `fab_params.NAME_enclosure_um`, whatever the name is, and a method
without that number stops the check (exit 2). Only `dfpad` and `recog` may leave
it out: they then take the enclosure of the pad metal, `tm2_enclosure_um`. Parts
that share a layer count as one, the widest. Each layer is compared by the
centre and the size of its drawn shape. Shapes inside the cells of the recorded
dies are left out, since a die draws its own side of the joint on the same
layers.

The largest difference allowed, in x and in y, is half a step of `--grid-um`
plus one step of the layout's grid: 3.5 nm for 5 nm and 1 nm. Give the
manufacturing grid of the interposer technology there; without it the grid of
the GDS counts. A pillar that the export moved to keep the smallest distance is
a warning with its shift when the record states that shift and the drawing
agrees with it.

Findings:

- `MOVED`: a pillar, or one of its layers, is drawn away from its die pad.
- `MISSING`: nothing is drawn at a die pad.
- `EXTRA`: a pillar where no die has a pad, or a layer the method does not have.
- `INCOMPLETE`: one layer of the method is missing.
- `SIZE`: a layer has another size than the method asks for.
- `OTHER_PIN`: the record names another pin at that place.
- `RECORD`: a drawn pillar is not in the record, or a recorded one is not drawn,
  or the methods differ.

A pillar away from every pad is reported as `MOVED` for the pad the record names
there, or else for a pad nearer than the method's pitch. Without either it is
`EXTRA`, and its pad is `MISSING`.

Limits: every die with a `connection` needs a pad list, else the check stops
with exit code 2. The pads of a die without a `connection` are not compared, and
anything drawn under it is `EXTRA`. Shapes are compared by their bounding box, so
a square in place of a circle of the same width is not seen. Pins of one die at
the same place count as one pad. A warning says that a pillar was moved by the
export; whether it still stands on the metal of its pad is not checked. The
check also reads the interposer's own layout, named in the `.chiplet`, to find
its corner; a warning says when it is not there. Needs the `klayout.db` Python module. Exit
codes: 0 clean, 1 findings, 2 usage/validation/tooling errors.
