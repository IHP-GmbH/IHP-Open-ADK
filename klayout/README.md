# KLayout assets

The assembly DRC deck, its standalone runner, and a boundary viewer.

The chiplet boundary the DRC checks lives in the per-assembly boundary manifest
(`<gds-stem>.boundaries.json`, see `config/schema/boundary_manifest.schema.json`),
outside any fabrication-layer namespace. So it can never alias a PDK layer or a
chiplet's internal geometry. The historical exchange0 fab layer (190/0) is
legacy-compat only, reached via `--legacy-exchange0` for GDS produced before the
manifest migration; see `config/layers.json` (marked LEGACY).

## DRC deck

- `drc/adk_assembly.drc`: top-level wrapper. Interposer-agnostic. It loads the
  shared registries (`config/layers.json` and `config/rule_params.json`, or the
  interposer's own file in place of the second, `-rd assembly_rules=<path>`), reads
  the boundary manifest passed as `-rd manifest=<path>` (required unless `legacy_exchange0` is set), and selects
  a required interposer adapter (`-rd adapter=<path>`) plus an optional
  interconnect adapter and per-method interconnect file. It validates that the
  adapter declares every required abstract input and that no number of the
  adapters or the per-method file is left out, misspelled, zero where it may not
  be, negative or not a number, then concatenates the rule
  decks and runs them in a single `eval` so all locals are shared. See
  `docs/adapter_contract.md`.
- `drc/rule_decks/layers_def.drc`: builds the single abstract layer
  `chiplet_boundary`. By default it is populated from the injected boundary
  manifest; in `legacy_exchange0` mode it reads the exchange0 fab layer
  (`config/layers.json`) instead.
- `drc/rule_decks/wire_bond_pads.drc`: reads the adapter's optional
  `wire_bond_pad_input` from the carrier only, with every die cell the boundary
  manifest names pruned by its exact name; refuses when a named die cell is not
  in the layout.
- `drc/rule_decks/8_1_assembly.drc`: the ASM placement rules (`ASM.a`,
  `ASM.b`, `ASM.e`, `ASM.f`, `ASM.g`), expressed over the abstract inputs
  `chiplet_boundary`, `chiplet_attachment_input` and the wire-bond pads.
  Two dies that touch, along an edge or at a corner, are an `ASM.b` finding.
  In a legacy GDS each drawn outline counts as one die.
  Without wire-bond pads, `ASM.g` is written as not applicable (a category
  with no item whose description says so) and `run_drc.py` lists it as not
  checked.
- `drc/rule_decks/8_2_interconnect.drc`: the optional interconnect axis,
  appended to the eval chain only when an interconnect adapter and/or a
  per-method file is loaded. Assembly-global mode (adapter only) emits `IXN.b`
  and `IXN.e` over the whole attachment region (`IXN.b` also reports openings
  that touch or overlap, and with them any opening longer than it is wide, with
  an inward corner, or twice as wide as the method's; `IXN.e` measures from
  the centre of one opening to the centre of the next); per-method mode (an
  `ixn_methods` file) scopes each method to the pads under its dies' boundaries,
  emitting `IXN.b.<method>` / `IXN.e.<method>`, a cross-method spacing check
  `IXN.x.<m1>.<m2>`, and, for pads outside every method region,
  `IXN.b.unclaimed` / `IXN.e.unclaimed` plus a named-vs-unclaimed spacing check
  `IXN.x.<method>.unclaimed` (both need the adapter's numbers). Without an
  adapter those unclaimed pads are reported as `IXN.unassociated`, since no
  rule can be verified for them. With neither an adapter nor a per-method file,
  `IXN.b` and `IXN.e` are written as not applicable, like `ASM.g` above.

## Runner

`drc/run_drc.py` drives the deck through `klayout -b`, resolving adapters,
auto-discovering the boundary manifest, and reporting pass/fail. Required inputs
are validated fail-loud before the deck runs, so an assembly with no boundary
source never passes vacuously. After the result it lists the rules that were not
checked, among them `ASM.h`: no rule yet finds a die over the interposer's edge.

    python klayout/drc/run_drc.py --path design.gds --interposer-adapter intm4tm2

Exit codes: 0 clean, 1 findings, 2 engine failure (the deck aborted or wrote no
report; never a verdict, the report may be missing or empty). 0 and 1 say what
they say only for a run that reached the deck and came back with a valid report.
The paths around the deck keep their own codes: argument validation and the
input/sidecar preconditions exit 1, adapter and registry resolution errors exit
before the deck runs with `adk_registry`'s table (1 usage, 5 source, 6 version,
7 internal), and an unparseable report raises. Exit 1 on its own is therefore not
a findings verdict. Read the report for the findings, the exit code only says
which of the three outcomes happened.

Flags:

- `--path` (required): input GDS/OAS file.
- `--interposer-adapter` (required): the id of a registered interposer adapter,
  such as `intm4tm2`. A path is refused. For an adapter of your own, see
  [An adapter outside this repository](../pdk_adapters/README.md#an-adapter-outside-this-repository).
- `--interconnect-adapter`: optional id of a registered interconnect adapter,
  such as `ihp_cupillar`; adds the bump-to-bump pitch/spacing axis (IXN rules).
  A path is refused here too.
- `--list-adapters`: print the registered ids, the adapter file of each and the
  registry file that names it, then exit. Needs no other flag.
- `--interconnect-methods`: optional `<gds-stem>.ixn_methods.json`; scopes the
  IXN checks per method. Requires the boundary manifest.
- `--assembly-rules`: the file with the distances between dies that the interposer
  states itself, used whole in place of `config/rule_params.json`. See
  [An interposer with its own distances](../pdk_adapters/interposer/README.md#an-interposer-with-its-own-distances).
- `--manifest`: boundary manifest sidecar; auto-discovered as
  `<gds-stem>.boundaries.json` next to `--path` if omitted. Its schema
  (`adk-boundary-manifest`) and version (`1.0.0`) are validated before the deck
  runs.
- `--legacy-exchange0`: compat mode; read boundaries from the exchange0 fab
  layer in the GDS instead of a manifest.
- `--topcell`: top cell name (auto-detected if omitted).
- `--run_dir`: output directory (default: timestamped subdir in cwd).
- `--report`: explicit report path (overrides default naming).
- `--threads` and `--run_mode`: accepted for older calls. They have no effect: the
  check always runs flat.

## Macros (boundary viewer)

These render the boundary manifest back for eyeball inspection. Viewer only:
nothing is written into the GDS and no DRC rule reads them. They consume the
*same* `<gds-stem>.boundaries.json` sidecar `run_drc.py` does, so what you see is
exactly what the checker injects (single source of truth).

- `macros/boundaries_to_rdb.py`: core plus CLI. Builds a KLayout report database
  (`.lyrdb`) with one marker per placed chiplet, grouped under a
  `chiplet_boundary` category with a sub-category per instance. Importable from
  both the standalone `klayout` python module and the in-KLayout `pya`.
- `macros/show_boundaries.lym`: thin GUI macro over the same `build_rdb`.

### CLI

    python klayout/macros/boundaries_to_rdb.py <assembly.gds | manifest.json> [-o out.lyrdb]

Auto-discovers `<gds-stem>.boundaries.json` next to a GDS (or takes the manifest
directly) and writes the `.lyrdb`; load it via *Tools > Marker Browser*.

### GUI

Make the macro discoverable, then open an assembly GDS and run
*Tools > Show chiplet boundaries (ADK boundary manifest)*; one click loads the
markers into the Marker Browser:

    export KLAYOUT_PATH=$KLAYOUT_PATH:/path/to/adk/klayout   # or export ADK_ROOT=/path/to/adk
    # or: ln -s /path/to/adk/klayout/macros/show_boundaries.lym ~/.klayout/macros/

Markers carry micron coordinates (a `.lyrdb` value is in micron user units), so
they align on the layout regardless of its DBU.
