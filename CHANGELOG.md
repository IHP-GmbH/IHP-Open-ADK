# Changelog

All notable changes to the ADK are recorded here. The number in `VERSION` is
the number of the latest entry with a number. The `version` keys in
`config/*.json` are the number of those four files: they are equal to each
other, and move when one of the files changes.

## Unreleased

An interposer can state its own distances between dies. No existing adapter or
layout is checked differently.

- `run_drc.py` and `generate_assembly_dru.py` take `--assembly-rules FILE`: the
  file with `ASM_b`, `ASM_e` and `ASM_g` that the interposer's technology package
  names. It is used whole in place of `config/rule_params.json`, and the DRC names
  it beside each number at its end. A rule or key that this ADK does not know, a
  missing rule, and a value that is not a number larger than 0 are refused before
  anything runs. `ASM_g` may be missing when the interposer has no wire-bond pads.
  The reader of the file is chiplet-spec's, a copy in `vendor/`, so every tool takes
  and refuses the same files in the same words.
- The adapter of such an interposer begins with one line that stops every check
  started without the file, older ADKs included. With the file, an adapter without
  that line is refused, and so is a `drc_rules` line in either adapter. The ADK
  cannot see that a file belongs to another interposer. See
  `pdk_adapters/interposer/README.md`.
- `config/schema/rule_params.schema.json` is closed: it names the three rules and
  the four keys of the file, and asks for `ASM_b` and `ASM_e`.

## 0.4.0

Three assembly rules see more than they did: a layout with dies that share an
edge, with openings that touch, or with small openings nearer than the pitch,
passed before and is a finding now. All four `config/*.json` move to 0.3.1, for
the words of three descriptions; no rule value changes.

- `ASM.b` reports two dies that share an edge, turned dies too. It used to read
  them as one outline and found nothing; dies that meet at a corner were found.
- `ASM.b` measures each pair of dies. It no longer reports a narrow slot or notch
  in the outline of one die. It finds two sharp corners that come too near.
- `IXN.b` (also per method and `.unclaimed`) reports openings that touch or
  overlap. They reach the deck as one polygon, and it found nothing. A single
  opening that is longer than it is wide, has an inward corner, or is twice as
  wide as `IXN_pad_size` is reported too, since a method has one opening size.
- `IXN.e` (also per method and `.unclaimed`) measures the pitch between the
  centres of the drawn openings. It used to test the gap against `IXN_pitch`
  less `IXN_pad_size`, so openings smaller than `IXN_pad_size` passed below the
  pitch, and larger ones failed at a legal pitch. An opening across a die's edge
  is measured at the centre of its whole outline.
- An interconnect adapter that leaves out `IXN_spacing`, `IXN_pitch` or
  `IXN_pad_size` stops the deck (exit 2), and the missing number is named. It
  used to be judged with the number of the IHP copper pillar (40, 75, 35 um),
  without a word, so bumps too near for their own process could pass. If you
  wrote an adapter, look whether all three stand in it, and run its layouts
  again if one did not. The shipped adapters state all three.
- The deck stops at a value nobody can use, and names the file that set it: a
  bump number that is not a number larger than 0, in an adapter or a per-method
  file (`'90'` in quotes was accepted, write `90`); a name that is no rule value,
  such as `ASM_B` or `IXN_Spacing`; an `ASM_*` value that is negative or not a
  number. A misspelled name was ignored. An unusable `IXN_spacing` or `ASM_*` was
  read as 0 or less, and the rule found nothing.
- When no adapter sets `ASM_b`, `ASM_e` or `ASM_g`, the DRC says at its end which
  of these rules ran with the ADK's own number, and the number. Findings, report
  and exit code stay. Inside an adapter, `drc_rules['ASM_b']` reads the ADK's
  number as before; every other way of reading the table (`key?`, `fetch`, `each`,
  `transform_values!`, `merge!` with a block) now sees only what an adapter has set.
- A run without an interconnect adapter and without a per-method file lists
  `IXN.b` and `IXN.e` as not checked, in the report and after the result.
  `run_drc.py` also says after every result that a die over the interposer's edge
  is not checked (`ASM.h`; the report has no category for it). Exit codes stay.
- Added `checks/dies_vs_placement.py`, which compares the dies drawn in a
  finished assembly GDS with the places its `.chiplet` records. A die that is
  moved, turned, mirrored in another way, missing, drawn without a record or
  drawn with other shapes is a finding (exit 1). See `checks/README.md`.
- Added `checks/drawn_pillars_vs_pads.py`, which compares the pillars and solder
  bumps drawn in a finished assembly GDS with the die pads and with the pillar
  record. One that is moved, missing, incomplete, of another size, drawn without
  a pad or recorded otherwise is a finding (exit 1).
- `checks/assembly_admission.py --profile strict` needs strict admission API
  revision 5 (`chiplet-format-io` 1.43.0) and no longer accepts revision 4. The
  revision 5 reader reads die contract 1.3, where a supply domain may state its
  current; revision 4 ignored that current with a warning.
- The built-in registry gains the root `CARRIER_TECHNOLOGY`, the technology
  package a new assembly takes when none is named. It points at the same
  checkout as `INTERPOSER_PDK`. To use another carrier by default, set the root
  in your own registry layer (`$XDG_CONFIG_HOME/adk-tools/registry.json` or
  `$ADK_REGISTRY_DIR/registry.json`).
- `openroad/chiplet2dbx.py` places a `gds_origin` die by its anchor. It used
  to put the outline's centre at the die's `position`, which holds only when
  the GDS origin is the outline's centre: Metal_Test.gds is 31.202 um off in
  y, and a corner-origin die was off by half its size. The outline is now
  placed from the die contract's `die.bbox_um` (`--contract REF=DIR` without
  `--views`; `die_boxes=` in the API), and the bump map is taken against the
  same box, mirrored against x0/x1 for `flip_chip`. The contract must be the
  die's (top cell, layout bytes, frame, and the `--pins` file when given), and
  the box must span the declared dimensions within one DBU. A `gds_origin` die
  without a contract is refused; there is no fallback to centring.
  `--list-layouts` prints the layouts those contracts are checked against,
  resolved as the `.chiplet` names them, for a launcher to mount.
- `chiplet2dbx.py` gives each technology its own bump macro,
  `BUMP_<METHOD>__<technology>`, when dies of more than one technology use the
  same connection method. The bump LEFs of those technologies used to define
  one macro name, and OpenROAD stopped with ODB-0532 on reading the export.
  Every other export is unchanged.
- `chiplet2dbx.py --pillars PILLARS_JSON` gives the interposer its bumps, from
  the assembly's pillar manifest, each on the net the design gives its pad.
  OpenROAD compared the dies' bumps with nothing before, so two swapped dies or
  a die off its place passed `check_3dblox`. The export adds a system top
  `<name>.v` and `<name>.check.tcl`, which runs the check with an alignment
  rule of 1 um per connection method, set up here for the bumps; without that
  rule OpenROAD compares nets only where a pad and a pillar have the same
  position, and the script prints at how many. `--netlist CHIPLET` takes the
  nets of the design for an assembly that has none. A flipped die without
  pillars, without a pin list, or with names that do not agree is refused.
  Without these options the export is unchanged, but for a pin list with the
  names `a`, `a`, `a_2`: its bump map named two bumps `a_2`, and no longer does.
- The reader of the pillar manifest moved to `openroad/pillar_manifest.py`;
  `checks/pads_vs_pillars.py` uses it and keeps its function and its messages.
- `run_drc.py` runs on when a registry of yours names an adapter whose file is
  gone or cannot be read, and the run does not use it: one line names the entry
  that was left out. A missing file used to stop every run, with the shipped
  adapters too. Selecting such an entry ends with exit 5.
- `run_drc.py --list-adapters` marks such an entry and goes on. For a registry
  file that is broken as a whole it says which file and where, and exits 5 (6 for
  a version it does not read). It used to end in a traceback. A registry file that
  is not UTF-8 text, or lies in a folder you may not read, is exit 5 in a DRC run
  too; that was a traceback as well.
- CHANGED EXIT CODE: an id of a wrong form in a registry file, such as
  `my/bumps`, makes the whole file broken: exit 5, with the file named. For one
  among the adapters `run_drc.py` used to exit 1, its code for findings too.
  Every reader of the registry now refuses such a file, also when the id is among
  the roots or interpreters, or when it asks for another id.
- BREAKING: `chiplet2dbx.py` refuses a `gds_origin` die exported without
  `--views` unless `--contract REF=DIR` gives its die contract (in the API,
  `die_boxes=`). A command line or caller that exported such a die before
  now stops with an error naming the die and the option to add.
- BREAKING: `chiplet2dbx.py` refuses an interposer that seats dies and declares
  no `attachment_surface_z`. It used to take `dimensions.thickness`, which is
  the body of the interposer and not the plane the dies stand on.

## 0.3.0 - 2026-11-06

The assembly rules change verdicts: `ASM.b` moves from 50 to 200 um, and a new
rule, `ASM.g`, holds every interposer wire-bond pad at least 200 um from a die
edge. All four `config/*.json` and `VERSION` move to 0.3.0.

- `config/rule_params.json`: `ASM_b` 200.00, new `ASM_g` 200.00. A layout that
  passed with dies 50 to 200 um apart now raises `ASM.b`. A reader of
  `rule_params.json` that pins 0.2 sees a higher minor.
- `ASM.g`, die edge to interposer wire-bond pad, euclidean, edge to edge; a pad
  that touches or overlaps a boundary is flagged. It is checked only when the
  interposer adapter declares the new optional input `wire_bond_pad_input`, a
  lambda over a layout source. The deck calls it on a source with every die
  cell the boundary manifest names pruned by exact name (the record's optional
  `cell`, else `<instance>_<source_die>`, `_flipped` for a mirrored record), so
  a die's own bond pads are never read and a carrier pad under a die is. A
  record whose die cell is not in the layout stops the deck. `intm4tm2`
  declares its pads as Passiv 9/0 AND dfpad 41/0 AND TopMetal2 134/0; an
  attachment sidecar derived against the previous `intm4tm2.drc` no longer
  matches its `binds.adapter_deck` and is derived again.
- The resolved-v2 entry writes `cell` into each boundary record: it shares one
  die cell between instances of a die, which the exporter's naming cannot
  express. The schema already admits the property.
- An adapter without `wire_bond_pad_input` runs `ASM.g` as not applicable: the
  report gets an `ASM.g` category with no item, described
  `ASM.g : not applicable: <reason>`, and `run_drc.py` logs
  `ADK DRC not checked: ASM.g (<reason>)` after its banner. A reader that takes
  every category without items for a passed rule must read this one as not
  checked.
- The KiCad DRU `ASM.b` rule holds only die footprints (both with a `GDS_FILE`
  field), so a wire-bond pad footprint with a courtyard no longer counts as a
  chiplet. `ASM.g` has no DRU mapping and is deck-only.
- The KiCad DRU writes the `ASM.b` clearance in mm (`0.2mm`). KiCad applies
  no clearance written in `um` and reports no error, so the rule never fired
  with the KiCad in the ADK image.
- The adapter README no longer shows an override below the default; an
  override is the technology's own rule.
- New `adk_rule_params.py` at the ADK root: `load_rule_params(adk_root)`,
  `read_rule_table(path)`, `parse_adapter_overrides(path)` and
  `parse_interconnect_overrides(path)`, moved out of the KiCad DRU generator,
  which imports them from there. Standard library only, so a consumer pinning
  an ADK tree loads it by file, as `adk_registry.py` loads, and resolves an
  adapter id through `adk_registry.resolve_adapter`.
- The override parsers refuse what they cannot read instead of skipping it:
  a rule table named anywhere but at the start of a literal `<table>['NAME']
  = NUMBER` of the table being read (comment lines included, so a
  commented-out override, which used to be ignored, is refused), a name
  assigned twice, a line continuing an override or an override below other
  code raises `UnreadOverrideError` with every such line and its reason.
  Overrides therefore sit above any other code in the adapter, where no code
  can turn one into text, a branch or part of a larger statement. A number
  whose integer part has a leading zero (`0250`, octal in Ruby) is refused
  as well, and lines split on newlines only, as Ruby's do. The DRU
  generator therefore exits 1 on such an adapter where it used to emit the
  default.
- `read_rule_table` refuses a NaN or infinite rule value.

Also in this release, landed since 0.2.0:

- Re-vendored the `chiplet_format_io` reader 1.5.0 -> 1.21.0, byte-identical
  to the chiplet-spec reference (`vendor/README.md` names the commit). The four
  schemas under `config/schema/` already carry the bytes of that commit and do
  not move. The reader now refuses more on load: `assembly.units` other than
  `um`, a top-level `system` block (a source document), a root `unplaced` key,
  and vocabulary members stamped below their minor version. No ADK fixture or
  example carries any of them; a `.chiplet` that does is now refused by
  chiplet2dbx and pads_vs_pillars before their own checks run.
  The vendored copy now names a commit that the chiplet-spec release carries.
- `checks/assembly_admission.py` admits the dies of a finalized `.chiplet`
  through the installed reader's `die_contract.admit_component` (`--chiplet`,
  `--profile legacy|strict`, `--json`). Legacy asks nothing and imports no
  `die_contract`; strict exits 0 admitted, 1 refused or 2 undecidable, and never
  degrades to a warning. Strict needs the installed `chiplet-format-io`
  distribution with strict admission API revision 4 (its schema ships inside the
  package, so the vendored copy is refused, as is a package that resolves partly
  into `vendor/`).
- The pytest configuration moved unchanged from `pytest.ini` into
  `pyproject.toml`, which also gains a `[tool.tierrun]` table and
  two markers, `klayout_cli` and `openroad_image`, for the cases that shell
  KLayout or run the OpenROAD image. A bare `pytest` still selects every case.
- `bridges/assembly_lvs/resolved_v2_entry.py` checks a die's declared
  `dimensions` against its 206/0 outline in both directions, per axis, in the
  die-local frame: the two must be equal in DBU, where a declared size larger
  than the outline used to pass. The synthetic tests declare each die at its
  outline, and the corpus test expects 2000 and 1600 um, the outline sizes,
  instead of the courtyard's 2020 and 1620; it holds once the corpus `.chiplet`
  is re-finalized by a plugin that sizes dies from their outline. The check
  reads 206/0 for every die, never the layer a die was sized from, so it admits
  any die whose single 206/0 polygon has a bounding box equal to the declared
  size. The `expect_chiplet` round trip now compares each die's width and height
  too, where it used to record them only; the carrier's dimensions and die
  thickness stay recorded. A compared position or die size that is not a finite
  number is a refusal naming its path, where it used to raise. The accepted
  file's `rotation.z` and its `connection_stacks` layers are not yet read that
  way: a non-number there still raises instead of refusing.
- `openroad/chiplet2dbx.py` exports a die from its eda-views record
  (`--views INST=RECORD`, `chiplet-flow-eda-views/v1`) bound to a named die
  contract (`--contract INST=DIR`), at one corner (`--corner`, default the
  records' shared default). The ChipletDef names the record's technology LEF,
  cell LEFs, Liberty and DEF in place; the bump map lists the DEF pad
  instances and masters at their DEF-frame centres with the die's ports and
  nets (`- -` for supply pads). Every file used is re-hashed; the record must
  be bound to the contract; pad centres, DEF units and the die area are
  checked against the DEF. A pad must be placed `N` on a one-pin master, and a
  port may have one pad, because OpenROAD places a bump by its unrotated master,
  ties it to the first pin and binds a port to one bump. The system top must
  have the generated shape (one module of wires and dies with named
  connections). Record dies declare `anchor: bbox_center` and a
  flipped one is placed `MZ_MY`. Technology or LEF files that share a stem
  with different bytes are refused (OpenROAD would load only the first), and a
  Liberty file two records name is listed once. `--top-verilog` names a system
  top in the Design block after checking it against the records. The docstring
  now says the target dedupes by file stem, not filename. Exports without the
  new options are byte-identical. The live tests run the OpenROAD container
  with 2 CPUs, 6 GiB and no network.
- Added the ADK-side entry for assembly-lvs resolved v2 documents:
  `bridges/assembly_lvs/resolved_v2_entry.py` reads one
  `assembly-lvs.resolved/v2` document plus an `adk-resolved-attachment` 1.0.0
  sidecar (`config/schema/resolved_attachment.schema.json`) and writes the ADK
  view: an assembled GDS whose carrier cell is a geometry-preserved flattened
  copy of the resolved interposer layout with the ADK die layouts instanced on
  it, the boundary manifest, the per-method IXN sidecar, the pillar manifest
  (1.1.0) written from the attachment bodies measured on the carrier, a
  `.chiplet` with real `connection_stacks` and z computed in Decimal, and an
  entry manifest with every input and output hash, the frame constants, the
  per-layer preservation proof and the exhaustive terminal, proxy, pad, label,
  opening and body correspondence tables. The decoder is a strict nominal subset
  of v2 (duplicate keys refused at the syntax level, every number a Decimal from
  its text, identity carrier, empty equivalences, zero uncertainty bounds, one
  terminal per port). `derive_attachment_sidecar.py` derives the sidecar from an
  accepted `.chiplet` plus pillar manifest, recomputing z and refusing a
  disagreement. Profile `nominal-identity-carrier/1.0.0`; the attachment shape
  and contact predicates are corpus-binding controls, not process rules. Two are
  authored predicates that form the nominal bbox/correspondence profile: the
  exact bbox-diameter relation on concentric shapes (no regular-polygon geometry
  and no numerical local-clearance bound is enforced) and the whole dfpad
  covered by one merged contact conductor with shared boundaries allowed; the
  literal physical predicates (Euclidean `enclosing_check` at the manifest
  enclosure, strict containment in the conductor) are measured on every body and
  recorded as data, never as a clearance (`docs/resolved_v2_entry.md` keeps the
  finding visible: 400 edge pairs at 7.5 um on the first reference-design body).
  Six LVS review findings on an earlier version of the entry are closed with
  controls: `assembly.id` is admitted only as one plain path component and every
  output name must stay inside the fresh directory; every declared interface
  contact is inspected in either role order (one contact per die-side
  conductor); a holed 206/0 outline is refused, not filled; every consumed input
  including `chiplet_pads.json` is bound and re-hashed after the outputs exist;
  the derive tool validates before atomic publication and requires the pillar
  method inventory, recording the derivation inputs as `derived_from`; a
  leading-zero numeric scalar is refused as ambiguous and the differential
  compares normalized values, not only verdicts, with numeric strings an
  explicit supported-subset difference; the grid power-of-ten test is numeric,
  not textual; strict containment is interior containment (no implied one-DBU
  clearance); the vertex-count invariant is enforced across dies. The second LVS
  review closes seven more with controls: the differential's two projections
  canonicalize numbers by value (not spelling) over an explicit denominator that
  now includes carrier io_pads and logical nets; output names are checked with
  their own 255 rule so every valid id (up to 64) produces every output; the
  `derived_from` sources are opened and authenticated, the sidecar, the expected
  chiplet and the derivation inputs join the closure, every parsed input is
  parsed from the bytes that were hashed and layouts are hashed before and after
  the KLayout read; the derive tool publishes with a hard link that never
  replaces a destination, even one that appears during validation; the label
  predicate is point-interior; the method-global vertex control discriminates.
  The corpus run and the frozen-parser differential are gated tests that never
  count as unit evidence.
- Re-vendored the chiplet-spec contract files from the chiplet-spec reader
  1.5.0 integration: the four schemas under
  `config/schema/` (boundary_manifest, interconnect, layers, rule_params) and
  the `chiplet_format_io` reader, 1.3.0 -> 1.5.0, byte-identical to the
  reference. Schema changes: every key and name pattern now ends in
  `(?![\s\S])` instead of `$`, so a value with a trailing line break is
  refused instead of matched, and `layers` caps `gds_layer` / `gds_datatype`
  at 65535 (the 16-bit stream field; the intm4tm2 interposer maps datatypes
  300 and 301) instead of 255. `tests/test_chiplet_pads.py`, which mirrors the
  layers schema by hand, follows both; `tests/test_config_consistency.py`
  gains controls that prove the anchors and the cap are live in the copies
  here. The shipped data files are unchanged and still validate. Reader
  1.4.0/1.5.0 refuse to write a top-level key the emitter cannot spell and
  expose the top-level key sequence as a public verdict;
  `SUPPORTED_FORMAT_VERSION` stays 1.0, which only says the accepted format
  version did not move; whether a given existing `.chiplet` passes the 1.5.0
  reader's other checks is decided by that reader on that file, not here.
- `klayout/drc/run_drc.py` exits 2 with an "ADK DRC engine failure" diagnostic
  when the deck aborts or writes no report. It used to pass KLayout's
  own exit through, and KLayout exits 1 on a deck raise, the runner's code for
  findings, while the aborted run leaves an empty report that reads as clean;
  a caller could take an engine failure for either verdict. Exit 0 and 1 keep
  their meaning, and they are verdicts only for a run that reached the deck and
  came back with a valid report: the preflight, tooling and parser paths
  (argument validation, adapter and registry resolution through `adk_registry`'s
  table, report parsing) still exit 1 or their own codes, so the 0/1/2 mapping
  is not a global classifier of every exit 1. `tests/test_interconnect_axis.py`
  asserts the abort exit plus the deck's own diagnostic
  (`test_abort_exits_2_with_an_engine_diagnostic`, a method naming an unknown
  die); `tests/test_run_drc_exit_codes.py` pins the mapping with no KLayout
  spawn, so it stays covered on a bare checkout.
- Fixed a physical false clean in per-method interconnect DRC.
  `klayout/drc/rule_decks/8_2_interconnect.drc` never checked a NAMED method's
  pads against the pads OUTSIDE every method region: `IXN.b.<m>` sees only its
  own method's pads, `IXN.b.unclaimed` only unclaimed pairs and
  `IXN.x.<m1>.<m2>` only two named methods, so a claimed pad 20 um from an
  unclaimed pad under a 40 um rule signed off clean (exit 0) in per-method
  mode while assembly-global mode flagged it. New `IXN.x.<method>.unclaimed`
  checks each named method against the unclaimed pads with the stricter of the
  method's and the adapter's spacing, mirroring the existing cross-method
  rule (the larger-of-two is the deck's compatibility convention for pads
  under unequal rules, not a manufacturing rule from either PDK). Without an
  adapter the unclaimed pads have no rule at all; they are now reported as
  `IXN.unassociated` (a coverage finding, exit 1: the pad was not checked,
  not a geometric violation) instead of a log line and a clean exit. No number
  is invented for that case. Assembly-global mode is unchanged.
- Vendored `chiplet_format_io` reader bumped 1.1.0 -> 1.3.0 (verbatim from
  chiplet-spec `0d850ca`). 1.3.0 rejects the non-LF/CRLF line breaks a smuggled
  value can hide behind (NEL U+0085, U+2028, U+2029); `SUPPORTED_FORMAT_VERSION`
  is unchanged (1.0), which only says the accepted format version did not move;
  a file that carries one of those line breaks is now refused. The vendored
  adapter oracle (`tests/fixtures/adapter_id_cases.json`) is unchanged (same
  sha256); its provenance note now points at chiplet-spec `origin/dev`.
- BREAKING: adapters are selected by REGISTRY ID ONLY. `run_drc.py` and
  `kicad/dru/generate_assembly_dru.py` no longer accept a path for
  `--interposer-adapter` / `--interconnect-adapter`, and no longer join a
  shortname onto `pdk_adapters/<axis>/`; both resolve through `adk_registry`
  and nothing else. The old resolvers accepted any existing `.drc` (absolute or
  CWD-relative) and let a shortname like `../interconnect/ihp_cupillar` escape
  the vetted directory, which mattered because the adapter is `eval`'d Ruby and
  the field naming it comes from an untrusted `.chiplet`. Removed with no
  deprecation window: a window keeps the hole open for its length. Shipped ids
  (`intm4tm2`, `ihp_cupillar`, `ihp_sbump`, `vendorx_microbump`) are unchanged.
  To use an unregistered deck, register it in a registry layer
  (`$ADK_REGISTRY_DIR/registry.json` or
  `$XDG_CONFIG_HOME/adk-tools/registry.json`) and name the id; see the new
  `docs/adapter_contract.md`, which the code has referenced since 0.2.0 without
  it existing. `run_drc.py` gains `--list-adapters`, resolves adapters before
  probing the KLayout binary, and reports the registry that answered; the DRU
  generator maps registry failures onto exit 1/5/6 instead of a traceback. The
  deck splices the adapter path into eval'd Ruby as an inspected literal.
  `adk_registry.validate_adapter_id` extends the id check with the adapter
  field's `.drc` negative (an `evil.drc`-shaped id is refused at validation, not
  only at lookup), matching `chiplet.schema.json`'s `*.adapter` pair; a parity
  test runs the shared chiplet-spec oracle
  (`tests/fixtures/adapter_id_cases.json`) so the ADK, the KiCad plugin,
  chiplet-studio and other readers of the format reject the same set.
- Hardened the frame-contract handling shared with the interposer pipeline.
  `checks/pads_vs_pillars.py` now validates each die's `anchor:`: it supports
  only `gds_origin` (die-local pads + `position`, its existing transform); a die
  declaring `bbox_center`, an unknown anchor, or NO `anchor:` is a hard error
  (exit 2) instead of a silent bbox-corner misplacement that could flip a match
  to open. Absent is rejected rather than assumed because the frame contract
  (`coord_frame_contract.md` 2.2) defaults an absent anchor to `bbox_center`
  (which this check cannot consume), so a die must declare `anchor: gds_origin`
  explicitly -- which every gds_to_kicad die and the plugin writer already
  emit. It also guards the die `rotation.z` parse (a non-numeric/malformed
  rotation is exit 2, not an uncaught exception leaking to exit 1 and colliding
  with the findings tier), and `main()` runs the whole pipeline -- check AND
  report emission -- inside one guard with an unexpected-exception catch-all, so
  exit 1 is structurally reachable only via the deliberate findings return.
  `openroad/chiplet2dbx.py` gets the same die-anchor guard (`bbox_center`/
  unknown/absent -> `ExportError`) and wraps its `rotation.z` parse into a clean
  `ExportError` (keeps its 0/1 exporter contract). Both tools reject the
  non-canonical `face_down` orientation token pointing at `flip_chip` (the
  frame contract defines only `face_up` and `flip_chip`).
- Added `checks/pads_vs_pillars.py`, a manifest-level check that verifies die
  pad positions against the interposer's as-drawn Cu-pillar/bump positions
  from the new `<gds-stem>.pillars.json` sidecar (pillar manifest, schema
  `config/schema/pillar_manifest.schema.json`, documented in
  `docs/pillar_manifest.md`; produced by hyp_to_gds alongside the boundary
  manifest, exact-version pinned by the reader). Pad sources: gds_to_kicad
  `*.pins.json` pin lists or extraction from the die layout GDS using the
  `config/chiplet_pads.json` layer vocabulary. Matching by pin name with a
  nearest-unique fallback; findings `MISALIGNED`, `PAD_WITHOUT_PILLAR`,
  `PILLAR_WITHOUT_PAD`, `AMBIGUOUS_MATCH` (plus `NO_PAD_SOURCE` under
  `--strict`). Pillars the producer's collision auto-resolve moved are
  demoted to warnings, bounded by the optional `auto_resolve_shift_um`
  magnitude the manifest records (a deviation beyond shift + tolerance stays
  `MISALIGNED`). Rejects a non-`um` assembly and non-finite/negative
  tolerances rather than passing silently.
- Added `openroad/chiplet2dbx.py`: exports a finalized `.chiplet` assembly to
  3Dblox (`.3dbv` + `.3dbx` + minimal per-technology LEFs) for OpenROAD's
  `read_3dbx` / `check_3dblox`. Geometric and lossy by declaration; verifies
  the z-mounting rule and fails loudly rather than emit inconsistent geometry.
  Ships with the vendored `chiplet_format_io` reference reader (`vendor/`) and
  a three-tier test suite (goldens, semantics, live linter answer-key).
  Bump-aware mode: per-die `--pins` lists (gds_to_kicad `*.pins.json`) add
  `.bmap` bump maps and per-method bump macro LEFs generated from the
  interconnect PDK manifest, activating the linter's bump-alignment check.
- Interposer adapter renamed to `intm4tm2` (was the SG13G2-named adapter), with
  no aliases. Use `--interposer-adapter intm4tm2`. This is a contract-visible
  change to the adapter id.
- Chiplet boundaries now come from a per-assembly boundary manifest
  (`config/schema/boundary_manifest.schema.json`, documented in
  `docs/boundary_manifest.md`) instead of the `exchange0` 190/0 layer. The old
  layer path is legacy-only, reachable via `run_drc.py --legacy-exchange0` for
  pre-migration GDS; `config/layers.json` is now marked legacy-compat.
- Boundary-viewer KLayout macros (`klayout/macros/boundaries_to_rdb.py`,
  `klayout/macros/show_boundaries.lym`) turn a manifest into a `.lyrdb` marker
  database so chiplet outlines can be inspected. Both manifest readers validate
  the manifest version.
- Generic chiplet pad vocabulary `config/chiplet_pads.json` is now the single
  source of truth for the black-box pad layers; the standalone `generic.lyp`
  generator was dropped.
- Ecosystem discovery convention documented (including `${VAR}` path
  references), and a GitHub Actions test workflow added
  (`.github/workflows/tests.yml`).

## 0.2.0 - 2026-06-03

Added an optional second adapter axis for interconnect (bumps, pillars,
microbumps) on top of the existing interposer axis. The change is purely
additive: with no interconnect adapter, behaviour is identical to 0.1.0.

- New `run_drc.py --interconnect-adapter` flag (alongside `--interposer-adapter`).
  Shipped adapters: `pdk_adapters/interconnect/ihp_cupillar.drc`,
  `ihp_sbump.drc`, `vendorx_microbump.drc`.
- Interconnect rule defaults in `config/interconnect.json` with schema
  `config/schema/interconnect.schema.json`; consumed by the KLayout deck's
  interconnect rule block. Defaults match the IHP cu-pillar Option 1 numbers
  (35 um opening, 40 um space, 75 um pitch).
- IXN checks are scoped per interconnect method.
- Adapter contract updated to v0.2.0 (`docs/adapter_contract.md`).

## 0.1.0 - 2026-05-31

Initial scaffolding: directory layout, shared registries
(`config/layers.json`, `config/rule_params.json`), adapter contract
documentation, and reserved stubs for future ADK domains (`thermal/`,
`power/`, `timing/`).

The first working pieces landed in the commits that followed the scaffold:

- KLayout assembly DRC deck (`klayout/drc/adk_assembly.drc`),
  interposer-agnostic.
- IHP interposer adapter (now `intm4tm2`,
  `pdk_adapters/interposer/intm4tm2.drc`).
- Standalone DRC runner and regression harness
  (`klayout/drc/run_drc.py`).
- KiCad DRU generator (`kicad/dru/generate_assembly_dru.py`) with
  per-interposer override support.
