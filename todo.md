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

## In flight (after v0.6.2)

- v0.6.2 is published as a pre-release (tag on `f00314c`); see `reports/releases/v0.6.2.md`. Linux and the Intel iMac passed the battery on the published assets.
- `master` has two plate-routing fixes that the published assets lack (VM-128, VM-129). They make the next release a 0.6.3 candidate, or a re-tag if the user chooses that.
- Next:
  1. Windows 11 battery on the published zip: the guest account was locked out, so unlock it at the VM console first.
  2. Hardware: print the mirror glyph and the anti-aliasing wedge (VM-117, VM-118, VM-119).
  3. The CT-derived pilot still exits 2 on voids, sealed drainage, unroutable contacts and 26 residual islands. Decide thresholds with the print-job pipeline (`validation.*`) or reduce residual islands.

## Deferred past beta

- Open in ISSUES.md: VM-096 (partial: cleanup skipped above `assembly.union_cleanup_max_faces`), VM-120 to VM-126. `deferred (post-beta)`: VM-042, VM-043, VM-015, VM-014, VM-083, B3, E3, I1, F4, C8, D1, G13, C10, A8, G12 A/B diff, B8, VM-082, VM-085, F7, C11, A9, E6, E2, A10, A4, A5.
- Hardware-bound (`open (hardware)`, no printer available here): B5, E7, C5, D4, D6, H4, I3, VM-084.
