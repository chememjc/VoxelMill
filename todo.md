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

- 0.7.2 round (VM-173 to VM-178; spec = plan file "gleaming-wishing-toucan" in the user's plans dir).
  Committed: every WP except WP-A3 (running). WP-C and its slide-probe speedup committed
  (drained_cup 1.4x, overhang_bracket 1.6x of 0.7.1 routing). WIP release build on branch wip-0.7.2
  (run 50261916823): native code compiles on all 3; Linux smoke ok; win/mac selftest lacked FFmpeg
  -> FFmpeg 9 (PySide6 6.12) support + spec bundling: run 50265997554 green, win/mac decode ok;
  Linux runner lacked libEGL -> apt install added, re-run 50269553945 (linux). Delete the branch after the release.
  THIRD-PARTY.md must now list the bundled FFmpeg (LGPL, from PySide6) for win/mac.
  Real printer (192.168.1.74, user left it on): discover (broadcast and --host), status, ls,
  history, time-lapse download, sdcp_probe --allow-write x3 clean, live video 1280x720, printer
  window connect/idle (0 SDCP messages in 30 s) all verified 2026-12-18. Fixed on the way: post-
  upload settle (~10 s state 2), RTSP RTP/AVP/UDP + Annex-B payloads + 9000 Hz clock quirks.
  Known: mechanical baseline and goldens change (new defaults; >=200k-face plates take the tree
  union); re-record at GOLD. Docs to fix at the end: CHANGELOG 3b8ba16 entry, VMMESH1 float64,
  bytes/voxel table in docs/performance.md, docs/platforms.md:59 websocket-client,
  licenses/THIRD-PARTY.md, sdcp.md (download path /media/mmcblk0p3, camera quirks, settle).
  Next: review C perf + A3 -> GOLD -> release. Windows/macOS compile of native code is untested until
  a release.yml dispatch (CI is Linux only).

## Deferred past beta

- Open in ISSUES.md: VM-096 (partial: 7 crossing pairs left on the overhang bracket, and two-body edge contacts after the float32 snap) and VM-121. `deferred (post-beta)`: VM-042, VM-043, VM-015, VM-014, VM-083, B3, E3, I1, F4, C8, D1, G13, C10, A8, G12 A/B diff, B8, VM-082, VM-085, F7, C11, A9, E6, E2, A10, A4, A5.
- Hardware-bound (`open (hardware)`, no printer available here): B5, E7, C5, D4, D6, H4, I3, VM-084.
