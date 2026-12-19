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

- 0.7.2 release (VM-173 to VM-178 done; VM-179 deferred; VM-180, VM-181 opened; VM-182 done;
  spec = plan file "gleaming-wishing-toucan" in the user's plans dir). Candidate 50405911033
  (0f89641) passed on Linux, Win11 and the iMac, but master CI was red: fixed in 2431d4e
  (numpy-2 PLY test writer, libva in ci.yml), 48e763e (canonical STL face order, VM-182,
  found on an Intel SkylakeX runner, verified on six) and bebe4ad (FFmpeg 9 probe test).
  CI 50420965734 green and candidate 50420970366 passed everywhere (STL byte-identical on all
  three). Now: tag v0.7.2 on the commit that adds reports/releases/v0.7.2.md -> verify the
  published assets (hashes, battery spot check) -> fill TBD-ASSETS -> delete wip-0.7.2.

## Deferred past beta

- Open in ISSUES.md: VM-096 (partial: 7 crossing pairs left on the overhang bracket, and two-body edge contacts after the float32 snap) and VM-121. `deferred (post-beta)`: VM-042, VM-043, VM-015, VM-014, VM-083, B3, E3, I1, F4, C8, D1, G13, C10, A8, G12 A/B diff, B8, VM-082, VM-085, F7, C11, A9, E6, E2, A10, A4, A5.
- Hardware-bound (`open (hardware)`, no printer available here): B5, E7, C5, D4, D6, H4, I3, VM-084.
