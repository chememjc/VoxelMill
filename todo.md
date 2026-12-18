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

- 0.7.2 release (VM-173 to VM-178 done, VM-179 measured and deferred, VM-180 opened; spec =
  plan file "gleaming-wishing-toucan" in the user's plans dir). Plan audit done.
  Committed since the bump: sunk ends in the audit's own capsule; exact clearance outside
  own zones (slab: 0 edges below 0.25 mm with output/v072/agent/clearance_check_v2.py,
  V2_BOTTOM=0); goldens + mechanical baseline re-recorded (both legs 18/18); batch test
  runs uncapped. Full suite green (3307 passed).
  Now: GOLD chain `output/v072/chain.sh` (slab -> slabexact -> halfL; `chain.done` when
  finished; statuses in each run's status.txt). Then clearance check on slab and halfL,
  fill `<!-- GOLD: ... -->` (CHANGELOG x5, algorithms x1, performance x2) and the TBD slots
  in reports/releases/v0.7.2.md (drafted, uncommitted), push, CI, release.yml dispatch,
  iMac (was unreachable) + Win11 candidate checks, tag v0.7.2, verify assets, delete branch
  wip-0.7.2, VM off. Real-printer CLI, probe and GUI checks are done.

## Deferred past beta

- Open in ISSUES.md: VM-096 (partial: 7 crossing pairs left on the overhang bracket, and two-body edge contacts after the float32 snap) and VM-121. `deferred (post-beta)`: VM-042, VM-043, VM-015, VM-014, VM-083, B3, E3, I1, F4, C8, D1, G13, C10, A8, G12 A/B diff, B8, VM-082, VM-085, F7, C11, A9, E6, E2, A10, A4, A5.
- Hardware-bound (`open (hardware)`, no printer available here): B5, E7, C5, D4, D6, H4, I3, VM-084.
