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

- 0.6.6 released 2026-12-01: `v0.6.6` on `72a7222`, 4 assets, verification record `reports/releases/v0.6.6.md`. Linux, the iMac (CLI) and Win11 batteries match; half_postop_R/L resliced at 0.05 and 0.03 mm into the ctscans print-ready folder dated 2026-12-01 (L with the 4 mm³ volume cap, approved). Before/after on the ear slab and half skull L recorded in the release report (actionable islands 19→1 and 36→0).
- Next: a test print of a truncated file; watch for unroutable deep keep-out islands like the L one (3.6 mm³, `branch_exhausted`), which needed `remaining_max_volume_mm3=4`.
- Open from this round: VM-148, VM-149, VM-150, VM-151. Open from 0.6.5: VM-143, VM-144, VM-139 (partial).

## Deferred past beta

- Open in ISSUES.md: VM-096 (partial: cleanup skipped above `assembly.union_cleanup_max_faces`), VM-120 to VM-126, VM-130. `deferred (post-beta)`: VM-042, VM-043, VM-015, VM-014, VM-083, B3, E3, I1, F4, C8, D1, G13, C10, A8, G12 A/B diff, B8, VM-082, VM-085, F7, C11, A9, E6, E2, A10, A4, A5.
- Hardware-bound (`open (hardware)`, no printer available here): B5, E7, C5, D4, D6, H4, I3, VM-084.
