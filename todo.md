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

## In flight (v0.6.4)

- Work happens in a separate worktree on branch `release-0.6.4` with its own venv; push with `git push origin release-0.6.4:master`. The 0.6.2 worktree stays frozen for the print-job pipeline's runs, and the main checkout is not touched until migration.
- On `master`: VM-132 (Windows project save), VM-123, VM-124, VM-125.
- In progress: VM-130 and VM-120 (routing), golden determinism across CI runners, VM-122 (`assembly.exact_union_max_faces`), GOO layer z (top of layer, `pause_position_z`), display_model thresholds for CT parts and `repair.fill_voids_max_mm3`, bracing matched to CHITUBOX Light with the resin selecting its preset.
- Then: regenerate goldens, full suite, docs pass, release notes ("New in 0.6.4" holds the Windows save fix), tag v0.6.4 as a pre-release, three-platform battery, `reports/releases/v0.6.4.md`.
- Hardware: print the mirror glyph and the anti-aliasing wedge (VM-117, VM-118, VM-119).

## Deferred past beta

- Open in ISSUES.md: VM-096 (partial: cleanup skipped above `assembly.union_cleanup_max_faces`), VM-120 to VM-126, VM-130. `deferred (post-beta)`: VM-042, VM-043, VM-015, VM-014, VM-083, B3, E3, I1, F4, C8, D1, G13, C10, A8, G12 A/B diff, B8, VM-082, VM-085, F7, C11, A9, E6, E2, A10, A4, A5.
- Hardware-bound (`open (hardware)`, no printer available here): B5, E7, C5, D4, D6, H4, I3, VM-084.
