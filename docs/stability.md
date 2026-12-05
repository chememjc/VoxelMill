# Stability policy

VoxelMill is pre-1.0: anything may still change, and the changes are listed in
ISSUES.md. From 1.0 on, the interfaces below follow semantic versioning. A
minor release may add to them; only a major release may remove or change the
meaning of something already there, and only after one minor release that
warns about it.

| Interface | What is promised | How it is guarded |
| --- | --- | --- |
| Command line | Command names, option names and their meaning | `tests/test_cli_surface.py` fails when a recorded command or option disappears; `tests/data/cli_surface.json` is the record |
| Exit codes | `0` success, `2` answered no (report written), `3` structured error, `64` usage error, `130` canceled ([cli.md](cli.md#exit-codes)) | Command tests |
| Report JSON | Report schema version 1, frozen in `schemas/voxelmill-report.schema.json`: every top-level field the commands write is described there and keeps its name, type and meaning; fields may be added | `tests/test_report_schema.py` validates real `prepare`, `inspect`, `slice`, `validate`, `islands`, `verify` and `info` reports and fails when one writes an undescribed field |
| Files VoxelMill writes and reads | Printer (`.ptr`) and resin (`.res`) profiles, presets, resolved settings (also inside `.voxmil` projects), `.voxmil` projects | `voxelmill/versioning.py`: a new schema version needs a migration from the previous one, or an entry in `REFUSED` saying why not; `tests/test_versioning.py` |
| Settings keys | `section.key` paths accepted by `--set` and profiles | Settings validation rejects unknown keys, so a rename breaks visibly |
| Printer output | GOO v3 and classic CTB v3 bytes for a given input and settings | `reports/golden/` via `scripts/equivalence.py`; layer digests in slice reports |

## File format versions

Every persisted kind carries an integer `schema_version`, and
`voxelmill.versioning.upgrade` is the only place that reads it. Today:
profiles 1, presets 1, resolved settings 2, projects 2, and the report JSON
schema 1 (`schemas/voxelmill-report.schema.json`; every report carries
`schema_version`, `info` included). A file from a newer build is refused as
newer; an older one is migrated one step at a time through
`MIGRATIONS[kind][n]`. Settings schema 1 (0.6.6 and earlier) upgrades to 2 on
load, from the command line, projects and the editor alike: the step converts
the base slopes (`raft_slope_deg` is gone) and fills the keys that 0.7.0 added
with the values that keep the old behaviour. Project schema 1 is refused, with
the reason in the message, and a settings tree without a `schema_version` is
refused inside a project manifest.

- Before 1.0 the formats may still change and a version may be reset: the
  final pre-1.0 format can become version 1 at 1.0, with the older migration
  steps and the deprecated `config.fill_legacy_settings` wrapper deleted.
  Nothing older than that final pre-1.0 format needs to load at 1.0.
- From 1.0 on, every version bump needs a migration step from the previous
  version (or a `REFUSED` entry that tells the user why) and a test that loads
  a file of the previous version.

Not covered: Python module APIs inside `voxelmill` (the command line and the
file formats are the interface), the editor's layout, and timing or memory
figures.

Dependencies are pinned to compatible ranges in `pyproject.toml`.
`manifold3d` allows patch releases only, because boolean results can change
between minor versions and that changes output geometry.
