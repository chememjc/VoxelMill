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

- 0.6.5 (master; the frozen 0.6.1 and 0.6.2 worktrees stay as they are for the print-job pipeline).
- VM-142 (new): GOO files set `per_layer_settings = 1` with 0.05 mm placeholder lifts, so the Mars 5 Ultra plate never lifts clear and parts bind. CHITUBOX writes 0 and the printer drives its tilt release (fast/slow mode is chosen on the touchscreen, not in the file). Fix: `printer.goo_motion_mode`, grayscale 1, CHITUBOX transition curve, a `goo_motion` verify check, `voxelmill goo-fix`, `scripts/goo_diff.py`.
- VM-140: incremental island passes (route only new contacts, move only crowded neighbours, drop superfluous ones). VM-139 time-boxed after it.
- Control slices from CHITUBOX of VoxelMill-supported meshes, to diff against.
- Then: patched copies of half_postop_R/L (0.05 and 0.03 mm) in `print_ready_2026-11-29_goofix/`, bump to 0.6.5, full local test, push, release, and a grid-raft (1.0 mm) reslice of half_postop_R at 0.05 mm.

## Deferred past beta

- Open in ISSUES.md: VM-096 (partial: cleanup skipped above `assembly.union_cleanup_max_faces`), VM-120 to VM-126, VM-130. `deferred (post-beta)`: VM-042, VM-043, VM-015, VM-014, VM-083, B3, E3, I1, F4, C8, D1, G13, C10, A8, G12 A/B diff, B8, VM-082, VM-085, F7, C11, A9, E6, E2, A10, A4, A5.
- Hardware-bound (`open (hardware)`, no printer available here): B5, E7, C5, D4, D6, H4, I3, VM-084.
