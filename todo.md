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

- 0.7.0 beta (started 2026-12-03). Everything is committed and pushed to master (`9039394`): waves 1-4 code, docs, goldens and the version bump. The user's iMM-6 project was resliced at -30 deg in place; the originals are kept as `*.pre070.bak`.
- Now: the release battery. `workflow_dispatch` run 47456523221, then the Linux AppImage, iMac DMG and Win11 zip batteries (scratchpad `verify070/`).
- Next: write `reports/releases/v0.7.0.md`, commit and push it, then tag `v0.7.0` (the user approved push and tag after local tests), check the published pre-release, and power off the VM.

## Deferred past beta

- Open in ISSUES.md: VM-096 (partial: 7 crossing pairs left on the overhang bracket, and two-body edge contacts after the float32 snap), VM-121 and VM-126. `deferred (post-beta)`: VM-042, VM-043, VM-015, VM-014, VM-083, B3, E3, I1, F4, C8, D1, G13, C10, A8, G12 A/B diff, B8, VM-082, VM-085, F7, C11, A9, E6, E2, A10, A4, A5.
- Hardware-bound (`open (hardware)`, no printer available here): B5, E7, C5, D4, D6, H4, I3, VM-084.
