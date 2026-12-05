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

- 0.7.1 round, all committed through 5175ff1 (VM-163 kernels, VM-165 STEP invalid faces, VM-167/168 paint,
  VM-166 defaults = mars5-ultra.ptr by the user's choice). Suite 2894 passed; equivalence 18/18.
- output/appimage-071 rebuilt from HEAD; acceptance passed (output/acceptance-071). UI battery in
  output/ui-battery-071 (REPORT.md); paint retest running.
- Root disk is nearly full: point TMPDIR at a scratch directory on the large data disk for heavy jobs.
- Next: push; release.yml workflow_dispatch all; test artifacts (Linux, Win11 guest, iMac FreeCAD 1.1.3 ->
  version warning expected); tag v0.7.1; recheck published assets; reports/releases/v0.7.1.md.

## Deferred past beta

- Open in ISSUES.md: VM-096 (partial: 7 crossing pairs left on the overhang bracket, and two-body edge contacts after the float32 snap), VM-121 and VM-126. `deferred (post-beta)`: VM-042, VM-043, VM-015, VM-014, VM-083, B3, E3, I1, F4, C8, D1, G13, C10, A8, G12 A/B diff, B8, VM-082, VM-085, F7, C11, A9, E6, E2, A10, A4, A5.
- Hardware-bound (`open (hardware)`, no printer available here): B5, E7, C5, D4, D6, H4, I3, VM-084.
