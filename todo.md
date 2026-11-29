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

## In flight (0.6.2)

- Code and documentation are done (VM-105 to VM-116 in ISSUES.md; version 0.6.2). The release is being verified.
- The 0.6.1 known issue "island badge counts the model before supports" is fixed: the badge reads "islands before supports: N" until Compute attachments runs.
- Next:
  1. CI and release builds green, tag v0.6.2, re-test the published assets (`reports/releases/v0.6.2.md`).
  2. Hardware: print the mirror glyph and the anti-aliasing wedge (VM-117, VM-118, VM-119).
- Anatomical re-run done: deferred plate routing kept (791 anchors on the CT-derived pilot); a replacement post-pass was measured worse and reverted (VM-120, docs/algorithms.md).

## Deferred past beta

- Open in ISSUES.md: VM-096 (partial: cleanup skipped above `assembly.union_cleanup_max_faces`), VM-120 to VM-127. `deferred (post-beta)`: VM-042, VM-043, VM-015, VM-014, VM-083, B3, E3, I1, F4, C8, D1, G13, C10, A8, G12 A/B diff, B8, VM-082, VM-085, F7, C11, A9, E6, E2, A10, A4, A5.
- Hardware-bound (`open (hardware)`, no printer available here): B5, E7, C5, D4, D6, H4, I3, VM-084.
