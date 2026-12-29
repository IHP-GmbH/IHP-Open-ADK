# Interconnect adapters

The second, optional adapter axis. Where an interposer adapter
(`../interposer/`) says *where* chiplet attachment lands, an interconnect
adapter says *how*; it carries the bump-to-bump method rules (pitch/spacing).
Swap the adapter to retighten or relax those rules without touching the
interposer geometry: same layout, different verdict.

## Location & selection

An adapter is a `.drc` file. Those of this repository lie in
`pdk_adapters/interconnect/`; the id of each is its file basename (e.g.
`ihp_cupillar`), registered in `adk_registry.builtin.json`.
Select it at the runner with `--interconnect-adapter <id>`, or through the
orchestrator via the `.chiplet` YAML's `interconnect.adapter` field. A path is
refused. An adapter that lies outside this repository gets its id in a registry
file of your own; see
[An adapter outside this repository](../interposer/README.md#an-adapter-outside-this-repository).

Omitting it is fully backward-compatible: no interconnect rules run and the
assembly DRC behaves exactly as without this axis. The axis also activates on
a per-method file alone (`--interconnect-methods`, below), even with no
adapter.

## Contract

An interconnect adapter is a **parameter pack**. It MUST set these keys on the
`interconnect_rules` dict (defaults loaded from `config/interconnect.json`
before the adapter is eval'd):

| Key            | Meaning                                                        |
|----------------|----------------------------------------------------------------|
| `IXN_spacing`  | Min edge-to-edge spacing between attachment points (um)        |
| `IXN_pitch`    | Min centre-to-centre pitch (um)                                |
| `IXN_pad_size` | Opening of one attachment point (um); the pitch must be larger |

Each key is set as [the interposer README](../interposer/README.md#optional-rule-overrides)
describes: one literal `interconnect_rules['NAME'] = NUMBER` per line, above
any other code in the adapter. The ADK tools refuse any other line naming a
rule table.

The deck measures the pitch between the centres of the drawn openings, whatever
their size.

An adapter MAY declare `interconnect_region` to narrow the checked region; if
omitted, the deck uses `chiplet_attachment_input` (exposed by the interposer
adapter). An adapter MUST NOT redeclare `chiplet_attachment_input` or any fab
layer; those belong to the interposer axis.

## Per-method refinement (optional)

When an assembly mixes interconnect methods (each die's `connection:` selects
its method), pass `--interconnect-methods <gds-stem>.ixn_methods.json` to scope
the checks per method instead of assembly-globally. The exporter derives that
file from the `.chiplet`'s per-die connections plus the interconnect PDK
manifest. Each method then runs its own numbers on the attachment pads under
its dies' boundaries (`IXN.b.<method>` / `IXN.e.<method>`), plus a conservative
cross-method spacing between different methods' pads (`IXN.x.<m1>.<m2>`, the
larger of the two spacings). Pads outside every method region keep the
assembly-global adapter numbers (`IXN.b.unclaimed` / `IXN.e.unclaimed`) when an
adapter is also loaded, and each method is checked against them with the larger
of the method's and the adapter's spacing (`IXN.x.<method>.unclaimed`; the
larger-of-two is the deck's compatibility convention for pads under unequal
rules, not a manufacturing rule from either PDK). Without an adapter those pads
carry no rule and are reported as `IXN.unassociated`, a coverage finding rather
than a geometric one, instead of passing unchecked. This mode requires the
boundary manifest. See
`../../docs/adapter_contract.md` for the full per-method spec.

## Shipped adapters

- `ihp_cupillar`: IHP/PacTech Cu pillar (Table 6.1 Option 1 defaults; 35 um
  opening, 40 um space, 75 um pitch).
- `ihp_sbump`: IHP/PacTech SAC305 solder bump.
- `vendorx_microbump`: fictional non-IHP fine-pitch microbump demo.

See `../../docs/adapter_contract.md` and `../../docs/architecture.md`.
