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

- 0.6.5 (master; the frozen 0.6.1 and 0.6.2 worktrees stay as they are for the print-job pipeline). Pushed `269aebc`: VM-142 (GOO motion flag, `goo-fix`, `goo_motion` check, `goo_diff.py`), VM-140 done, VM-139 partial, VM-143 and VM-144 opened.
- Local checks passed: full suite 1859 passed, 8 skipped; ruff, mypy; goldens 18/18; AppImage acceptance; the 0.6.5 battery (0.6.4 steps unchanged, plus goo-fix and old-file verify).
- Next: CI green, `release.yml` on all platforms, tag `v0.6.5`, iMac and Win11 smoke, `reports/releases/v0.6.5.md`.
- Grid-raft (1.0 mm) re-slice of half_postop_R at 0.05 mm is running; check its status file, then verify, `goo_motion`, raft fit, and write its README.

## Deferred past beta

- Open in ISSUES.md: VM-096 (partial: cleanup skipped above `assembly.union_cleanup_max_faces`), VM-120 to VM-126, VM-130. `deferred (post-beta)`: VM-042, VM-043, VM-015, VM-014, VM-083, B3, E3, I1, F4, C8, D1, G13, C10, A8, G12 A/B diff, B8, VM-082, VM-085, F7, C11, A9, E6, E2, A10, A4, A5.
- Hardware-bound (`open (hardware)`, no printer available here): B5, E7, C5, D4, D6, H4, I3, VM-084.
