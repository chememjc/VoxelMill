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

- 0.7.2 release (VM-173 to VM-178 done, VM-179 measured and deferred; spec = plan file
  "gleaming-wishing-toucan" in the user's plans dir). Plan audit done (all WPs present).
  Committed since the bump: intrusion audit counts sunk anchor/short-gap ends as own (the
  ear slab now has 0 intrusions before repair).
  Now: router clearance fix in progress (direct check found 30 of 9220 slab edges within
  0.25 mm of the model outside their zones: tips at the padded zone edge, model-anchor bottom
  connectors on slopes, one shaft). Checker: scratchpad clearance_check.py (copy into
  output/v072/ if the scratchpad is gone).
  Then: re-record goldens + mechanical baseline, GOLD runs `output/v072/run.sh slab`,
  `run_exact.sh slabexact` (exact_union_max_faces=0), `run.sh halfL`, clearance check on
  slab and halfL, fill `<!-- GOLD: ... -->` (CHANGELOG x5, algorithms x1, performance x2) and
  the TBD slots in reports/releases/v0.7.2.md (drafted, uncommitted), full suite, push,
  CI, release.yml dispatch, iMac + Win11 candidate checks, tag v0.7.2, verify assets,
  delete branch wip-0.7.2, VM off. Real-printer CLI, probe and GUI checks are done.

## Deferred past beta

- Open in ISSUES.md: VM-096 (partial: 7 crossing pairs left on the overhang bracket, and two-body edge contacts after the float32 snap) and VM-121. `deferred (post-beta)`: VM-042, VM-043, VM-015, VM-014, VM-083, B3, E3, I1, F4, C8, D1, G13, C10, A8, G12 A/B diff, B8, VM-082, VM-085, F7, C11, A9, E6, E2, A10, A4, A5.
- Hardware-bound (`open (hardware)`, no printer available here): B5, E7, C5, D4, D6, H4, I3, VM-084.
