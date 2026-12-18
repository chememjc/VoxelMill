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

- 0.7.2 release (VM-173 to VM-178 done; VM-179 deferred; VM-180, VM-181 opened; spec = plan
  file "gleaming-wishing-toucan" in the user's plans dir). Plan audit, clearance fix, goldens,
  GOLD runs (output/v072/{slab,slabexact,halfL}; clearance check slab 0, halfL 2 sub-cell),
  GOLD placeholders and the 0.7.2 release notes are done; full suite green.
  Now: push master, CI green, dispatch release.yml on master (platforms=all), selftest on
  all three runners; iMac (was unreachable) + Win11 candidate checks; fill TBD-CI-MASTER,
  TBD-CANDIDATE, TBD-IMAC, TBD-WIN11, TBD-ASSETS in reports/releases/v0.7.2.md (uncommitted;
  the tag goes on the commit that adds it); tag v0.7.2; verify assets; delete branch
  wip-0.7.2; VM off.

## Deferred past beta

- Open in ISSUES.md: VM-096 (partial: 7 crossing pairs left on the overhang bracket, and two-body edge contacts after the float32 snap) and VM-121. `deferred (post-beta)`: VM-042, VM-043, VM-015, VM-014, VM-083, B3, E3, I1, F4, C8, D1, G13, C10, A8, G12 A/B diff, B8, VM-082, VM-085, F7, C11, A9, E6, E2, A10, A4, A5.
- Hardware-bound (`open (hardware)`, no printer available here): B5, E7, C5, D4, D6, H4, I3, VM-084.
