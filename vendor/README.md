# Vendored libraries

## technology_package_rules_file.py

Copy of chiplet-spec's one reader of an assembly rules file, the file an
interposer's technology package names. `adk_rule_params.read_assembly_rules` loads
it by its path. It imports the standard library only, so the DRC needs no other
package for it. Its commit, and those of its schema and cases, are in
`tests/fixtures/assembly_rules.PROVENANCE.txt`; the three move together.

## chiplet_format_io

Byte-identical copy of the Apache-2.0 reference `.chiplet` reader/writer from
the chiplet-spec repository (`reference/python/chiplet_format_io/__init__.py`).
Same vendoring pattern the other ecosystem consumers use. Only `__init__.py` is
vendored; the package's other modules stay out until something here reads them.

Currently vendored: reader 1.45.0, from chiplet-spec dev
at `73e4749` (`vendor/chiplet_format_io/__init__.py` sha256 `a5c42715...`),
the dev commit that carries reader release 1.45.0.

Do not edit here. To update: copy the file from chiplet-spec verbatim, move the
pin above with it, and verify the checksum matches. `tests/test_chiplet2dbx.py`
resolves the DECLARED pin with git in a discoverable chiplet-spec repository and
cross-checks byte-identity against that commit's blob, never against the
checkout's working tree, so a sibling that has moved ahead does not turn it red
and drift still does.

The mount plane cases under `tests/fixtures/mount_plane` have a pin of their own,
`MOUNT_PLANE_PIN` in `tests/test_chiplet2dbx.py`. It moves only when chiplet-spec
changes those cases, not with the reader's pin above.
