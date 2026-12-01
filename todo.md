# VoxelMill — local recovery ledger

This file only records **the task in flight**, so work can
resume after a context reset or an interrupted session. Everything else lives
elsewhere:

- Open work, priorities and status → [ISSUES.md](ISSUES.md) (single source of truth)
- Verified lessons → [gotchas.md](gotchas.md)
- Benchmarks and refuted ideas → [docs/performance.md](docs/performance.md)

Rules: name the ISSUES.md IDs being worked, the exact next command or step, and
any uncommitted state. When an item finishes, update ISSUES.md and delete it
here. Keep this file under a screen.

- Commit rule: messages describe only the diff since the last commit, with no tool or session references and no attribution trailers.
- Verification habits: byte-identical output checks before/after every perf or refactor change; mark ISSUES.md status in both table and detail (`Status:` line), re-sort table by ease×benefit.

## In flight

- 0.6.6 round (island truncation, preset store, truncation viewer). Plan steps:
  1. `island_handling` settings section (config, schema, cli SECTIONS).
  2. Truncation core `island_truncation.py` + `validation.analyze_layers` hook + `keepout.contact_blocked`.
  3. Guard/supports policy; `goo.slice_stl` replay; `truncation_mesh.py`; `preset_store.py`; `gui/truncation_view.py`.
  4. `pipeline.py`/`reslice.py` wiring; model classes from the store + project embedding; `gui/presets_dialog.py`.
  5. CLI flags, `preset` subcommands, `--truncation-plan`, report schema.
  6. GUI wiring (window, document, services, editors).
  7. Anatomical overlay `island_handling.mode=keepout`, docs, bump 0.6.6, release, then reslice half_postop_R/L at 0.05 and 0.03 mm.
- 0.6.5 is tagged and published (`v0.6.5` on `896de59`). Open from it: VM-143, VM-144, VM-139 (partial).

## Deferred past beta

- Open in ISSUES.md: VM-096 (partial: cleanup skipped above `assembly.union_cleanup_max_faces`), VM-120 to VM-126, VM-130. `deferred (post-beta)`: VM-042, VM-043, VM-015, VM-014, VM-083, B3, E3, I1, F4, C8, D1, G13, C10, A8, G12 A/B diff, B8, VM-082, VM-085, F7, C11, A9, E6, E2, A10, A4, A5.
- Hardware-bound (`open (hardware)`, no printer available here): B5, E7, C5, D4, D6, H4, I3, VM-084.
