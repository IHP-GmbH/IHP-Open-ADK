# KiCad assets

Generate the ADK assembly DRU section so it can be dropped into a KiCad
project's `.kicad_dru` file. The output mirrors the ADK KLayout deck: the
only assembly rule with a clean KiCad mapping is `ASM.b` (chiplet-to-chiplet
spacing, emitted as a `courtyard_clearance` constraint between die
footprints, the ones with a `GDS_FILE` field). `ASM.a` is left to KiCad's
native courtyard collision check, and `ASM.e`/`ASM.f`/`ASM.g` (plus the
optional interconnect `IXN.*` rules) are post-layout only and enforced by the
KLayout deck, not here. `ASM.g` (die edge to wire-bond pad) would need a
courtyard on the pad footprint, which the flow's pad footprints do not carry.

## Usage

```sh
# Defaults from config/rule_params.json, written to stdout
python dru/generate_assembly_dru.py

# Merge per-interposer overrides, then write the section to a file
python dru/generate_assembly_dru.py --interposer-adapter intm4tm2 --out adk_section.txt

# Add an interconnect-axis provenance block (bump pitch/spacing)
python dru/generate_assembly_dru.py --interconnect-adapter ihp_cupillar
```

CLI flags:

- `--interposer-adapter <id>`: merge numeric `drc_rules[...]` overrides from
  an interposer adapter on top of the defaults. The id resolves through the
  ADK registry only; a path is refused.
- `--interconnect-adapter <id>`: add an interconnect-axis (`IXN.*`)
  provenance comment. Resolved the same way. Omit for interposer-only
  output, which is byte-identical to before this axis existed.
- `--out <path>`: write the section to a file instead of stdout.
- `--rule-params <path>`: use another copy of the ADK's own `rule_params.json`
  (default: `../config/rule_params.json`). An adapter's overrides replace its values.
- `--assembly-rules <path>`: use the file of an interposer that states its own
  distances. It is used whole, so an adapter that sets a value is refused. Not
  together with `--rule-params`.

## Importing into another generator

A downstream per-project DRU generator can import the renderer and append its
output as a section:

```python
from adk.kicad.dru.generate_assembly_dru import render_assembly_rules, load_defaults

section = render_assembly_rules(load_defaults())
```

The section has no `(version 1)` header, so it goes below the one the
project's `.kicad_dru` opens with; KiCad ignores a rules file without it and
says nothing. A template passed through `template_dir` must write lengths
with the `mm` filter: KiCad applies no clearance written in `um` or `nm`, and
nothing checks the template for it.

The signature is append-only, so existing importers stay source-compatible:

```python
render_assembly_rules(
    rules,                              # dict of ASM_* defaults (required)
    adapter_name=None,                 # interposer provenance label
    template_dir=None,                 # override the template search dir
    interconnect_rules=None,           # IXN_* values; not written yet
    interconnect_adapter_name=None,    # interconnect provenance label
    own_file=None,                     # the interposer's own file, when `rules` are its
) -> str
```

See `../docs/integration.md` for the downstream contract.

## Files

- `dru/generate_assembly_dru.py`: the generator; reads `../config/rule_params.json`
  for `ASM_*` defaults and, when an interconnect adapter is given,
  `../config/interconnect.json` for the names of the `IXN_*` values.
- `dru/templates/assembly_rules.dru.jinja`: Jinja2 template for the rendered section.
