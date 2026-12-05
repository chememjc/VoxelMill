# VoxelMill -- local recovery ledger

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

- 0.7.0 beta round (started 2026-12-03). Work happens in this checkout on master; no worktree.
  - Wave 1 (done, committed): FreeCAD 26.3, GUI toggles and contrast with VM-149, settings schema 2 with the migration chain (VM-040, VM-041, VM-049).
  - Wave 2 (done, committed f830e1d): base undercut (signed `base_edge_slope_deg` from vertical, default -30, `raft_slope_deg` merged in, `base_min_foot_mm`), VM-148/150/151, and the three reserved settings (`output_formats`, `remove_tiny_features`, `auto_drain_holes`).
  - Wave 3 (done, committed 73afec9, 4812ca0, 363d85e): VM-144 raster phase, VM-143 deferred bracing, VM-096 union cleanup rewrite (still partial), VM-120 unfence on by default (anatomical keeps it off), and the ASCII sweep plus guard.
  - Wave 4 (in progress): docs, goldens, version bump, iMM-6 project reslice (back it up first), battery, `workflow_dispatch`, push, tag `v0.7.0` (ask before tagging). Docs and CHANGELOG (with the missing 0.6.6 section) are written; the rest is open.
- 0.6.6 was released 2026-12-01: `v0.6.6` on `72a7222`, verification record `reports/releases/v0.6.6.md`.

## Deferred past beta

- Open in ISSUES.md: VM-096 (partial: 7 crossing pairs left on the overhang bracket, and two-body edge contacts after the float32 snap), VM-121 and VM-126. `deferred (post-beta)`: VM-042, VM-043, VM-015, VM-014, VM-083, B3, E3, I1, F4, C8, D1, G13, C10, A8, G12 A/B diff, B8, VM-082, VM-085, F7, C11, A9, E6, E2, A10, A4, A5.
- Hardware-bound (`open (hardware)`, no printer available here): B5, E7, C5, D4, D6, H4, I3, VM-084.
