# Vendored libraries

## chiplet_format_io

Byte-identical copy of the Apache-2.0 reference `.chiplet` reader/writer from
the chiplet-spec repository (`reference/python/chiplet_format_io/__init__.py`).
Same vendoring pattern the other ecosystem consumers use. Only `__init__.py` is
vendored; the package's other modules stay out until something here reads them.

Currently vendored: reader 1.47.0, from chiplet-spec dev
at `91b3b72` (`vendor/chiplet_format_io/__init__.py` sha256 `86ba20ae...`).
More than one chiplet-spec commit carries that number; the commit is the pin.

Do not edit here. To update: copy the file from chiplet-spec verbatim, move the
pin above with it, and verify the checksum matches. `tests/test_chiplet2dbx.py`
resolves the DECLARED pin with git in a discoverable chiplet-spec repository and
cross-checks byte-identity against that commit's blob, never against the
checkout's working tree, so a sibling that has moved ahead does not turn it red
and drift still does.

The mount plane cases under `tests/fixtures/mount_plane` have a pin of their own,
`MOUNT_PLANE_PIN` in `tests/test_chiplet2dbx.py`. It moves only when chiplet-spec
changes those cases, not with the reader's pin above.
