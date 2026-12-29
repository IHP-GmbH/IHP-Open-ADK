# PDK adapters

The ADK assembly DRC is written against abstract layer names, never PDK
fabrication layer numbers. Adapters are the one place that mapping is allowed to
live, so the same rule deck runs on any interposer and any bumping method without
edits. Add a PDK by adding an adapter file and registering its id in
`adk_registry.builtin.json`; the rules stay untouched.

There are two independent adapter axes.

## Structure

- `interposer/`, one file per supported interposer PDK. An interposer adapter is
  **required** for every ADK run. It declares *where* chiplet attachment lands,
  for example `chiplet_attachment_input` built from IHP layers in
  `interposer/intm4tm2.drc`. Selected via the runner's `--interposer-adapter
  <id>` flag, or, through the orchestrator, the `.chiplet` YAML's
  `interposer.adapter` field.

- `interconnect/`, one file per bumping method (`ihp_cupillar`, `ihp_sbump`,
  `vendorx_microbump`). An interconnect adapter is **optional**. It declares
  *how* attachment is checked, the bump-to-bump pitch and spacing (IXN rules).
  Selected via `--interconnect-adapter <id>`, or the `.chiplet`
  `interconnect.adapter` field. Without it, and without a per-method file, the
  report says that bump spacing and pitch were not checked. See `interconnect/README.md`.

## An adapter outside this repository

Give the adapter an id in a registry file of your own,
`~/.config/adk-tools/registry.json`:

```json
{
  "schema": "adk-registry",
  "version": "1.0",
  "adapters": {
    "my_interposer": "/path/to/my_interposer.drc",
    "my_bumps": "/path/to/my_bumps.drc"
  }
}
```

Write the full path of each file; `~` is not expanded. Then select the adapters
by id:

```bash
python klayout/drc/run_drc.py --path design.gds \
    --interposer-adapter my_interposer --interconnect-adapter my_bumps
```

`python klayout/drc/run_drc.py --list-adapters` prints every registered id with
its file.

The DRC runs an adapter as code. Register only files you have read, and keep the
registry file outside any project you downloaded. An id that this repository
already uses, such as `intm4tm2`, would replace the shipped adapter, so choose a
new one.

If `XDG_CONFIG_HOME` is set, it takes the place of `~/.config`. For a second
registry file, set `ADK_REGISTRY_DIR` to the full path of a folder that holds a
`registry.json`; its entries are added to the others and win over them. See
[Registry layers](../docs/adapter_contract.md#registry-layers).

## No chiplet adapter

There is intentionally no chiplet adapter. The rules know a chiplet only by
`chiplet_boundary`, a mechanical outline carried by a per-assembly boundary
manifest (`<gds-stem>.boundaries.json`) that the runner injects into the deck,
and treat every chiplet alike through it.

The assembled GDS can hold the layouts of the dies too, and a bare
`polygons(...)` in an interposer adapter reads them with the rest. If a die may
draw on the layers your attachment openings use, read those layers from the
interposer alone: take the die cells named in the boundary manifest out of the
source with `source.select`, as `klayout/drc/rule_decks/wire_bond_pads.drc`
does. Otherwise a die's own pads are checked as attachment points.

A chiplet-adapter mechanism will be designed only if a real consumer appears.
See `docs/architecture.md` for the rationale and `docs/layer_registry.md` for
the boundary's migration off the legacy `exchange0` fab layer.

## Contract

See `docs/adapter_contract.md` for the formal contract. The KLayout deck
(`adk_assembly.drc`) holds the required-input list
(`required_inputs = ['chiplet_attachment_input']`) and, right after the adapter
runs and before the rule decks, appends a generated check into the single eval
chain. A missing input aborts the run with an explicit error that names it.

The interconnect axis is purely additive, introduced in v0.2.0. Interposer
adapters that predate it run unchanged.
