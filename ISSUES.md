# ISSUES -- work before the first stable release

The single source of truth for open work: bugs, performance, architecture, tooling, release and the
feature backlog. It replaces `plan.md`, `plan2.md`, `nextsteps.md` and the task half of `platforms.md`
(now [docs/platforms.md](docs/platforms.md)). Those files were last current at commit `92ea91a`; read
them with `git show 92ea91a:nextsteps.md` and so on.

Related, and **not** trackers:

- [gotchas.md](gotchas.md) holds verified lessons. Read it before touching an area it covers.
- [docs/performance.md](docs/performance.md) holds the benchmark history and the refuted optimization ideas.
- [docs/competitor-research.md](docs/competitor-research.md) explains where the feature backlog came from.
- `todo.md` is a short recovery ledger for the task in flight. It names the ISSUES.md
  IDs being worked on and the exact next step, so work can resume after a context reset. When an item
  finishes, update it **here** and remove it from `todo.md`.

## Conventions

- **IDs.** `VM-0xx` items come from the 2026-09-23 architecture and performance audit. Feature items keep
  their original roadmap IDs (A-I, N) so older commits and reports still resolve.
- **Ease** runs 1–5, where 5 means an afternoon and 1 means a multi-week restructure. **Benefit** runs 1–5, where 5 is
  correctness or release-critical. **Score** = ease × benefit. For feature items, ease and benefit are
  mapped from the old `Diff`/`Imp` planning scores (Diff ≤14→5, ≤24→4, ≤34→3, ≤49→2, else 1; Imp
  ≥75→5, ≥60→4, ≥45→3, ≥30→2, else 1).
- **Confidence**: *sure* means reproduced or read in code; *likely* means strong evidence, confirm first;
  *measure* means decide only after a benchmark (see `docs/performance.md`: benchmark the candidate,
  not the theory).
- **Status**: `open`, `partial`, `open (hardware)` (needs a physical printer or prints),
  `deferred (decision)` (rejected for now by an explicit scope decision), `deferred (post-beta)` (open,
  but explicitly out of scope until after the first beta).
- The schema, CLI and file formats may change freely until 1.0 (see VM-049). Prefer clean redesigns
  over compatibility shims.
- License rule: VoxelMill source is MIT. New dependencies must be permissive (MIT/BSD/Apache).
  The existing LGPL PySide6/Qt use is accepted, see `licenses/THIRD-PARTY.md`. TBB and CUDA stay optional.

## Recommended sequencing

The score favours small wins. Some large items still have to land before 1.0, because they change
formats or public contracts that stable will freeze. A suggested order:

1. **Quick fixes and a safety net:** VM-001, VM-002, VM-003, VM-010, VM-060, VM-061, VM-011, then cut a
   release for VM-080.
2. **Measure before optimizing:** VM-014 (retry/hollow fixtures), VM-019 (16K scale check), then pick
   from VM-012, VM-013, VM-015 and VM-018 by what the profile shows.
3. **Redesign while nothing is frozen:** VM-040 (typed settings) → VM-041 (versioned envelope) →
   VM-044/VM-045 (registries) → VM-043 and VM-042 (splitting the god functions and `window.py`) → G3.
4. **Freeze:** VM-049, then 1.0.
5. **Hardware campaign** (whenever the printer is free): B5, E7, C5, D4, D6, H4, I3 (N12 closed 2026-11).

## Priority table

Sorted from easiest and most significant to hardest and least valuable.

| ID | Item | Area | Ease | Benefit | Score | Status |
| --- | --- | --- | ---: | ---: | ---: | --- |
| VM-109 | Island loop capped at 128 islands per pass | Bug | 5 | 5 | 25 | done |
| VM-116 | PySide6 6.12 corrupts the heap on `Signal.emit` | Bug | 5 | 5 | 25 | done |
| VM-142 | GOO files bind the plate: per-layer motion with 0.05 mm placeholders | Bug | 5 | 5 | 25 | done |
| VM-095 | Default settings fail validation on simple shapes | Bug | 4 | 5 | 20 | done |
| VM-001 | `hollow.infill = "hex"` crashes | Bug | 5 | 4 | 20 | done |
| VM-002 | Editor job pool runs one job at a time by default | Bug | 5 | 4 | 20 | done |
| VM-080 | Release the line-actor fix | Release | 5 | 4 | 20 | done |
| N12 | Resolve GOO mirroring against both references | Feature | 4 | 5 | 20 | done |
| VM-060 | CI workflow that runs the tests | Test/CI | 4 | 5 | 20 | done |
| VM-099 | Gizmo rotation snaps back to the import pose | Bug | 4 | 5 | 20 | done |
| VM-154 | Paint and Add point blocked once supports exist | Bug | 4 | 5 | 20 | done |
| VM-155 | STEP import fails from the 0.7.0 AppImage (GLIBCXX) | Bug | 4 | 5 | 20 | done |
| VM-132 | Saving a project fails on Windows | Bug | 5 | 4 | 20 | done |
| VM-133 | GOO layer z is half a layer low | Bug | 5 | 4 | 20 | done |
| VM-141 | A large project manifest loses the whole `prepare` report | Bug | 5 | 4 | 20 | done |
| VM-166 | Built-in printer defaults disagree with the verified Mars 5 Ultra profile | Bug | 4 | 4 | 16 | done |
| B3 | Printer database beyond the Mars 5 Ultra | Feature | 4 | 4 | 16 | deferred (post-beta) |
| VM-011 | Release builds ship without TBB (confirmed) | Perf | 4 | 4 | 16 | done |
| VM-098 | STEP import replaces the plate; Open/Import take one file | Bug | 4 | 4 | 16 | done |
| VM-102 | Support failures do not say why or what to change | Feature | 4 | 4 | 16 | done |
| VM-104 | Resin usage split into model, supports and total | Feature | 4 | 4 | 16 | done |
| VM-110 | Display-model validation profile | Feature | 4 | 4 | 16 | done |
| VM-128 | Plate routes whose pillars cross the edge clearance fail the plate fit | Bug | 4 | 4 | 16 | done |
| VM-129 | Plate routes landing on a diagonal push the union below the plate | Bug | 4 | 4 | 16 | done |
| VM-134 | display_model thresholds agreed for CT parts | Feature | 4 | 4 | 16 | done |
| VM-131 | Clear paint from the command line and across the whole plate | Feature | 4 | 4 | 16 | done |
| VM-136 | Bracing sparser than CHITUBOX Light; resin selects its support preset | Feature | 4 | 4 | 16 | done |
| VM-137 | Golden reports differ across CI runners | Test/CI | 4 | 4 | 16 | done |
| VM-182 | Exported STL bytes depend on the CPU's BLAS kernel | Bug | 4 | 4 | 16 | done (0.7.2) |
| VM-156 | STEP resolution tied to the printer pixel pitch | Feature | 4 | 4 | 16 | done |
| VM-159 | support_coverage names its gaps; removed contacts explain them | Feature | 4 | 4 | 16 | done |
| VM-175 | Support scar: the 0.8 mm break-point ball is on by default | Bug | 4 | 4 | 16 | done (0.7.2) |
| VM-138 | `last_resort` leaves contacts unroutable that `allow` anchors | Bug | 3 | 5 | 15 | done |
| VM-003 | Editor leaks a scratch directory on every reload | Bug | 5 | 3 | 15 | done |
| VM-004 | Wall-thickness analysis could refine past the memory budget | Bug | 5 | 3 | 15 | done |
| VM-010 | Vectorize `hollow._bottom_open` | Perf | 5 | 3 | 15 | done |
| B5 | Print-time estimation: physical calibration | Feature | 3 | 5 | 15 | open (hardware) |
| VM-030 | Slicing cost scaled with the LCD panel, not the part | Perf | 3 | 5 | 15 | done |
| VM-090 | Multi-part support collision audit | Feature | 3 | 5 | 15 | done |
| VM-091 | Default supports that look like CHITUBOX Light | Feature | 3 | 5 | 15 | done |
| VM-093 | `release.yml` platform selector | Release | 5 | 3 | 15 | done |
| VM-101 | Sloped-edge islands on a STEP part cannot be routed | Bug | 3 | 5 | 15 | done |
| VM-126 | Lift the PySide6 `<6.12` cap | Release | 5 | 3 | 15 | done |
| VM-158 | The CLI ignored the editor FreeCAD path | Bug | 5 | 3 | 15 | done |
| VM-167 | Paint undo/redo does not recolour the parts | Bug | 5 | 3 | 15 | done |
| VM-171 | Scrolling the Setup panel changes spin boxes under the wheel | Bug | 4 | 3 | 12 | done |
| VM-168 | The brush skips a triangle larger than itself | Bug | 4 | 3 | 12 | done |
| VM-135 | Fill small enclosed voids | Feature | 3 | 4 | 12 | done |
| VM-146 | User-editable presets of every kind, model classes included | Feature | 3 | 4 | 12 | done |
| VM-147 | Show what island truncation removed | Feature | 3 | 4 | 12 | done |
| VM-152 | Implement the reserved repair settings and enforce output_formats | Feature | 3 | 4 | 12 | done |
| VM-153 | Base undercut pry lip: one signed `base_edge_slope_deg`, default -30 | Feature | 3 | 4 | 12 | done |
| VM-157 | STEP tessellation off the UI thread, with an import dialog | Feature | 3 | 4 | 12 | done |
| D4 | Raft adhesion / removal-force calibration | Feature | 4 | 3 | 12 | open (hardware) |
| G2 | Fuzzy, mode-aware settings search | Feature | 4 | 3 | 12 | done |
| VM-061 | Lint and type-check configuration | Test/CI | 4 | 3 | 12 | done |
| A7 | GUI profile manager: dirty-state save/discard | Feature | 3 | 4 | 12 | done |
| E7 | TSMC: define, validate and document all 18 motion fields | Feature | 3 | 4 | 12 | partial |
| VM-014 | Retry/hollow benchmark fixture and CI perf gate | Perf | 3 | 4 | 12 | deferred (post-beta) |
| VM-049 | Public-contract freeze checklist for 1.0 | Arch | 3 | 4 | 12 | partial (tag only) |
| VM-094 | Edge-case test matrix | Test/CI | 3 | 4 | 12 | done |
| VM-103 | Tree-support trunk thicker than its branches | Feature | 4 | 3 | 12 | done |
| VM-106 | Island correction honours removals, paint and thresholds | Feature | 3 | 4 | 12 | done |
| VM-107 | Keep-out meshes | Feature | 3 | 4 | 12 | done |
| VM-108 | Raft autofit and lift above raft | Feature | 3 | 4 | 12 | done |
| VM-111 | GOO reader mirror key | Feature | 4 | 3 | 12 | done |
| VM-112 | `reslice` at another layer height | Feature | 3 | 4 | 12 | done |
| VM-115 | Calibration patterns: mirror glyph and anti-aliasing wedge | Feature | 4 | 3 | 12 | done |
| VM-145 | Islands that cannot print stay in the file: support or truncate each one | Feature | 2 | 5 | 10 | done |
| A8 | Presets embedded in profiles | Feature | 5 | 2 | 10 | deferred (post-beta) |
| VM-023 | Cheap boolean pre-checks for added models | Perf | 5 | 2 | 10 | done |
| VM-064 | Goldens for the invalid-mesh fixtures | Test/CI | 5 | 2 | 10 | done |
| VM-041 | One versioned envelope and migration registry for every file format | Arch | 2 | 5 | 10 | done |
| VM-092 | CHITUBOX-style cross bracing | Feature | 2 | 5 | 10 | done |
| VM-105 | Plate-first support routing and model-anchor policy | Feature | 2 | 5 | 10 | done |
| VM-114 | Process flag aliases | Feature | 5 | 2 | 10 | done |
| VM-160 | Settings table: auto-or-number fields edited as text | Bug | 5 | 2 | 10 | done |
| VM-165 | STEP import passes invalid CAD faces through silently | Bug | 5 | 2 | 10 | done |
| VM-170 | No Help > About; the window title has no version | Feature | 5 | 2 | 10 | open |
| VM-173 | Collision audit skipped past 256 solids; other support booleans still uncapped | Bug | 2 | 5 | 10 | done (0.7.2) |
| VM-174 | A native crash or OOM kills the run or the editor; the memory budget is fixed | Bug | 2 | 5 | 10 | done (0.7.2) |
| VM-176 | Supports fuse into the model: pillars tested at clearance 0, tips excluded | Bug | 2 | 5 | 10 | done (0.7.2) |
| VM-143 | Bracing dominates an island pass that routes only new contacts | Perf | 3 | 3 | 9 | done |
| VM-130 | Deferred contacts reserve full plate tips | Bug | 3 | 3 | 9 | done |
| A4 | Profile inheritance with delta storage | Feature | 3 | 3 | 9 | deferred (post-beta) |
| A5 | Profile compatibility conditions | Feature | 3 | 3 | 9 | deferred (post-beta) |
| B2 | CTB v4/v5 reader | Feature | 3 | 3 | 9 | deferred (decision) |
| B8 | 3MF / OBJ / PLY import | Feature | 3 | 3 | 9 | partial (3MF open) |
| C10 | Orientation weight calibration + real per-candidate support volume | Feature | 3 | 3 | 9 | deferred (post-beta) |
| F6 | Disk-backed tiled layer records | Feature | 3 | 3 | 9 | won't fix (measured) |
| G12 | Layer viewer: pixel inspection, A/B layer diff | Feature | 3 | 3 | 9 | deferred (post-beta) |
| H4 | SDCP upload and print-control acceptance | Feature | 3 | 3 | 9 | open (hardware) |
| I1 | Persist and replay analysis artifacts | Feature | 3 | 3 | 9 | deferred (post-beta) |
| VM-013 | Spatial index for routed-capsule collision checks | Perf | 3 | 3 | 9 | done |
| VM-016 | Keep VTK actors and update their input | Perf | 3 | 3 | 9 | done |
| VM-017 | Optional single-raster fast path for `slice` | Perf | 3 | 3 | 9 | won't fix (measured) |
| VM-018 | Persist the rasterizer Z-interval structure across passes (F3) | Perf | 3 | 3 | 9 | won't fix (measured) |
| VM-019 | Scale check at 12K-16K panels | Perf | 3 | 3 | 9 | done |
| VM-029 | Island scan grows faster than the geometry braces add | Perf | 3 | 3 | 9 | explained (not a defect) |
| VM-044 | Output-format registry | Arch | 3 | 3 | 9 | done |
| VM-081 | Test the Apple Silicon build | Release | 3 | 3 | 9 | done |
| VM-100 | Dock resizing is slow on the Intel Mac | Perf | 3 | 3 | 9 | done |
| VM-113 | Support tree export and exclusion | Feature | 3 | 3 | 9 | done |
| VM-123 | A GUI re-save drops the supports store | Bug | 3 | 3 | 9 | done |
| VM-163 | Native kernels for island_guard hot loops | Perf | 3 | 3 | 9 | done |
| VM-164 | Collision audit and drainage EDT lead the rest of a CT `prepare` | Perf | 2 | 4 | 8 | open |
| VM-140 | Island passes route the whole plate again | Perf | 2 | 4 | 8 | done |
| VM-144 | Raster edges sit half a pixel off CHITUBOX | Bug | 4 | 2 | 8 | done |
| VM-149 | The editor does not restore a project's truncation plan on open | Bug | 4 | 2 | 8 | done |
| G8 | Keyboard shortcut editor (theme shipped) | Feature | 4 | 2 | 8 | done |
| I3 | Print-time auto-calibration from measured prints | Feature | 4 | 2 | 8 | open (hardware) |
| VM-020 | Cache the support KD-tree across island passes | Perf | 4 | 2 | 8 | won't fix (measured) |
| VM-022 | Cheaper per-override setting validation | Perf | 4 | 2 | 8 | done |
| VM-065 | Platform-honest affinity tests | Test/CI | 4 | 2 | 8 | done |
| C8 | Cap non-planar open cuts | Feature | 2 | 4 | 8 | deferred (post-beta) |
| G3 | Typed settings pages replace the raw JSON box | Feature | 2 | 4 | 8 | partial |
| VM-124 | `reslice` skips the advisory checks `prepare` runs | Bug | 4 | 2 | 8 | done |
| VM-178 | Per-layer intrusion audit with a repair loop | Feature | 2 | 4 | 8 | done (0.7.2) |
| VM-181 | The union cleanup time budget covers only the repair loop | Perf | 4 | 2 | 8 | open |
| VM-139 | Few lattice routes pass the full-resolution check | Perf | 2 | 3 | 6 | partial |
| VM-148 | Plain `slice` decides islands without the keep-out context | Bug | 3 | 2 | 6 | done |
| VM-150 | A keep-out override contact that finds no route has no fallback besides the volume cap | Enhancement | 2 | 3 | 6 | done |
| E2 | Per-Z-band / per-object slice overrides | Feature | 3 | 2 | 6 | deferred (post-beta) |
| E3 | Cross-sectional-area-driven exposure | Feature | 3 | 2 | 6 | deferred (post-beta) |
| E6 | LED uniformity mask compensation | Feature | 3 | 2 | 6 | deferred (post-beta) |
| F5 | SIMD in the rasterizer inner loop | Feature | 3 | 2 | 6 | won't fix (measured) |
| VM-021 | Vectorize contour/boundary sampling | Perf | 3 | 2 | 6 | done |
| VM-024 | Only one of the three `analyze_layers` calls in `prepare` can be shared | Perf | 3 | 2 | 6 | deferred (decision) |
| VM-025 | Fold `UnionLayerStream` per-group slices into one native call | Perf | 3 | 2 | 6 | done (earlier) |
| VM-063 | Direct tests for `gui/services.py` and camera math | Test/CI | 3 | 2 | 6 | done |
| VM-083 | Memory ceiling on macOS and Windows | Release | 3 | 2 | 6 | deferred (post-beta) |
| VM-085 | PyPI wheels / Flatpak (H5) | Release | 3 | 2 | 6 | deferred (post-beta) |
| A10 | Per-Z-band overrides (per-object support overrides shipped) | Feature | 2 | 3 | 6 | deferred (post-beta) |
| C5 | Suction-cup / peel force calibration | Feature | 2 | 3 | 6 | open (hardware) |
| F4 | Incremental re-slice after a local edit | Feature | 2 | 3 | 6 | deferred (post-beta) |
| G13 | Direct-manipulation gizmos for supports, holes and cut planes | Feature | 2 | 3 | 6 | deferred (post-beta) |
| VM-043 | Break up the god functions in routing and orchestration | Arch | 2 | 3 | 6 | deferred (post-beta) |
| VM-045 | Strategy registry for bases, tips and anchors | Arch | 2 | 3 | 6 | done |
| VM-082 | macOS signing and notarization | Release | 2 | 3 | 6 | deferred (post-beta) |
| VM-120 | Simple routes fence openings, leaving `collides_supports` anchors | Bug | 2 | 3 | 6 | done |
| VM-122 | The exact union of a 20 M face part needs 23 GiB | Perf | 2 | 3 | 6 | done |
| VM-127 | `plate_reachable_but_anchored` is always 0 | Bug | 3 | 2 | 6 | done |
| VM-097 | A tip can touch a neighbouring model anchor's foot | Bug | 3 | 2 | 6 | done |
| VM-162 | Brace model-standing pillars; crowded-row fallback; slenderness test | Perf | 2 | 3 | 6 | open |
| VM-161 | Optional Linux CUDA AppImage for slice morphology | Release | 3 | 2 | 6 | open |
| VM-179 | Support generation still runs in the editor process | Architecture | 2 | 3 | 6 | open |
| VM-180 | Tilt and slide are tried only when the tip itself is refused | Routing | 3 | 2 | 6 | open |
| VM-169 | The move gizmo stays drawn after File > New project | Bug | 5 | 1 | 5 | open |
| VM-177 | Printer link: discovery misses the LAN, typed IP refused, 5 s polling, no video | Bug | 1 | 4 | 4 | done (0.7.2) |
| VM-172 | macOS CLI prints a PyInstaller AppleEvent warning over SSH | Bug | 3 | 1 | 3 | open |
| VM-026 | Link-time optimization for `_native` | Perf | 5 | 1 | 5 | won't fix (measured) |
| VM-046 | One structured error helper | Arch | 5 | 1 | 5 | won't fix (typed instead) |
| VM-047 | Deduplicate voxel-size bisection | Arch | 5 | 1 | 5 | done |
| VM-048 | Consistent dtype contract at the pybind boundary | Arch | 5 | 1 | 5 | done |
| VM-062 | Shared `tests/conftest.py` | Test/CI | 5 | 1 | 5 | done |
| VM-070 | Docstrings for the largest undocumented functions | Docs | 5 | 1 | 5 | done |
| VM-040 | Typed settings model as the single source of truth | Arch | 1 | 5 | 5 | done (typed access deferred) |
| VM-151 | A reslice can end with an empty layer | Bug | 4 | 1 | 4 | done |
| VM-096 | Exact-union exports can hold zero-volume folds | Bug | 2 | 2 | 4 | partial |
| VM-012 | Stop re-sampling downward faces for the overhang check | Perf | 4 | 1 | 4 | won't fix (measured) |
| VM-071 | Section-aware help for repeated field names | Docs | 4 | 1 | 4 | done |
| VM-084 | Windows topology on real hybrid hardware | Release | 4 | 1 | 4 | open |
| F7 | GPU orientation search (CPU fallback mandatory) | Feature | 2 | 2 | 4 | deferred (post-beta) |
| VM-027 | x86-64-v3 kernels with runtime dispatch | Perf | 2 | 2 | 4 | won't fix (measured) |
| B1 | Encrypted CTB writer | Feature | 1 | 4 | 4 | deferred (decision) |
| VM-015 | Incremental island-guard passes | Perf | 1 | 4 | 4 | done (residual noted) |
| VM-042 | Split `gui/window.py` (5,200 lines) into controllers | Arch | 1 | 4 | 4 | deferred (post-beta) |
| VM-117 | Print the mirror glyph on the Mars 5 Ultra and with SatelLite | Release | 1 | 4 | 4 | open (hardware) |
| VM-119 | Establish the real Mars 5 Ultra motion settings | Release | 1 | 4 | 4 | open (hardware) |
| VM-121 | Plate-route A* is GIL-bound | Perf | 2 | 2 | 4 | open |
| VM-125 | No hover tooltip on a model anchor | Feature | 4 | 1 | 4 | done |
| A9 | Import CHITUBOX / Lychee profiles | Feature | 3 | 1 | 3 | deferred (post-beta) |
| C11 | Text / serial embossing | Feature | 3 | 1 | 3 | deferred (post-beta) |
| VM-028 | Minor: CUDA morphology allocation, MST, lock polling, undo copies | Perf | 3 | 1 | 3 | won't fix (measured) |
| VM-072 | The historical `part-to-part` support example routes nothing | Docs | 3 | 1 | 3 | done |
| D1 | Joint support type | Feature | 1 | 3 | 3 | deferred (post-beta) |
| D6 | Support mechanics calibration; promote anchor-load warn→fail | Feature | 1 | 3 | 3 | open (hardware) |
| VM-118 | Calibrate anti-aliasing on the Mars 5 Ultra | Release | 1 | 3 | 3 | open (hardware) |

## Bugs

### VM-001 -- `hollow.infill = "hex"` crashes

Ease 5 | Benefit 4 | Confidence: sure | Status: done

**Problem.** Config validation accepts `hex`, but `_infill_mask` raises `IndexError` for any grid wider than 1×1: `struts[(kk % period) == 0] = True` indexes a (nz, ny, nx) array with an ogrid mask of shape (nz, 1, 1). Nothing tests it. The same branch also builds struts in a pure-Python O(nx·ny) loop.

**Fix.** Build the XY strut mask from the `ii`/`jj` ogrids (`phase = (jj // row_pitch) % 2`, `(ii - phase * (col_pitch // 2)) % col_pitch == 0 | jj % row_pitch == 0`), then OR in the Z decks with `struts |= (kk % period) == 0`. Add tests for all three lattices that check shape, a nonempty result, and struts confined to `cavity`.

**Where.** `src/voxelmill/hollow.py:300-311`, `src/voxelmill/config.py:544`

### VM-002 -- Editor job pool runs one job at a time by default

Ease 5 | Benefit 4 | Confidence: sure | Status: done

**Problem.** `JobRunner(max_threads=max(1, settings.resources.workers))` treats the default `workers = 0` (auto) as 1, so every background job in the editor (placement, routing, island checks, layer scrubs) waits behind the job before it.

**Fix.** Resolve auto with `topology.default_workers()`, the helper the CLI uses, and cap it at a small number (2–4) because each job already runs its own internal pool. The generation counter in `jobs.py` already drops stale results, so running jobs in parallel is safe for the document.

**Where.** `src/voxelmill/gui/window.py:162`, `src/voxelmill/contracts.py:56-58`

### VM-003 -- Editor leaks a scratch directory on every reload

Ease 5 | Benefit 3 | Confidence: sure | Status: done

**Problem.** `services.load_and_place` creates a new `mkdtemp()` holding a memmapped `placed.f32` (36 bytes per triangle) on every reload: open, pose edit, undo/redo, profile apply. `MainWindow` overwrites `self.scratch` and never removes the old one, and nothing cleans them up on exit. `Document.reset` also swallows `extract.cleanup()` errors silently.

**Fix.** Give `MainWindow` a single owned `TemporaryDirectory` per session, or delete the previous directory after the new placement lands and on `closeEvent`, with an `atexit` backstop. Log cleanup failures instead of dropping them.

**Where.** `src/voxelmill/gui/services.py:66`, `src/voxelmill/gui/window.py:3167`, `src/voxelmill/gui/document.py:635-638`

### VM-004 -- Wall-thickness analysis could refine past the memory budget

Ease 5 | Benefit 3 | Confidence: sure | Status: done

**Problem.** Found while fixing the VM-061 lint warnings (an unused `needed`). `analyze_wall_thickness` refines the pitch toward `threshold / 4` after `choose_hollow_voxel_size` has fitted it to the budget, and never re-checks the refined grid. A 20 mm cube with a 0.2 mm threshold asked for 67 M voxels against a 40 k ceiling, before an 8-byte-per-voxel EDT on top.

**Fix.** Refine only as far as the same ceiling allows, through a `_finest_fitting_pitch` bisection shared with `choose_hollow_voxel_size`. There is a regression test.

**Where.** `src/voxelmill/hollow.py` (`analyze_wall_thickness`, `_finest_fitting_pitch`)

## Performance

### VM-010 -- Vectorize `hollow._bottom_open`

Ease 5 | Benefit 3 | Confidence: sure | Status: done

**Problem.** A Python triple loop over every XY column and Z voxel took 1.08 s on a 200×300×300 grid. It grows with the cube of the voxel count, so fine hollowing walls cost seconds to minutes.

**Fix.** `has = core.any(0)`; `top = nz - 1 - argmax(core[::-1], 0)`; `removal = core | (occupancy & (arange(nz)[:, None, None] <= top) & has)`. This expected to cost about 50 ms. Compare against the old output on `hollow_cup`.

**Where.** `src/voxelmill/hollow.py:270-286`

### VM-011 -- Release builds ship without TBB (confirmed)

Ease 4 | Benefit 4 | Confidence: likely | Status: done

**Problem.** The release workflow installs no TBB, and `find_package(TBB QUIET)` fails silently. Released binaries then run the native 3D EDT (drainage) single-threaded and lack `_native.WorkerLimit`. Local development builds do have TBB, so benchmarks overstate what users get.

**Fix.** Check first: `python -c "import voxelmill._native as n; print(hasattr(n, 'WorkerLimit'))"` on a CI artifact. Then install oneTBB (Apache-2.0) in all three CI jobs, add `message(STATUS "TBB: ...")`, and expose `_native.HAS_TBB` in the report `resources` block. Better still, give `parallel_n` in `edt.cpp` a `std::thread` fallback so builds without TBB stay parallel.

**Where.** `CMakeLists.txt:22-26`, `native/edt.cpp:26-35`, `.github/workflows/release.yml:79-97`

### VM-012 -- Stop re-sampling downward faces for the overhang check

Ease 4 | Benefit 1 | Confidence: sure | Status: won't fix (measured)

**Problem.** `apply_overhang_check` calls `downward_contacts` again after routing already computed the identical samples. That doubles the sampling cost, including the Python-loop perimeter and boundary samplers, on every `prepare` and every GUI print check.

**Fix.** Return the samples from `plan_supports` (they already feed `contact_coverage`) and pass them into `analyze_overhangs`. Alternatively, memoize `downward_contacts` on (triangles id, relevant support keys). The comment requires the same sampler, and reuse keeps that guarantee.

**Where.** `src/voxelmill/overhangs.py:67`, `src/voxelmill/supports.py:512,551`, `src/voxelmill/pipeline.py:553`

**Measured (2026-09-23).** With default settings the sampler takes 24 ms on a 245k-triangle sphere, so the duplicate call is noise. With `contour_supports` on it took 0.57 s, nearly all of it in `_perimeter_samples`. VM-021 vectorized that (4.06 s → 0.45 s on all 245k faces, bit-identical), which removes what was worth saving here.

### VM-013 -- Spatial index for routed-capsule collision checks

Ease 3 | Benefit 3 | Confidence: sure | Status: done

**Problem.** `_hits_occupied` scans every previously routed capsule for each candidate route, so `route_contacts` is O(k²) in contacts, and the island guard repeats it for each pass. Plates with thousands of contacts will be dominated by this.

**Fix.** Keep a uniform XY bucket grid (cell ≈ 2 × max pillar radius + clearance) of capsule AABBs on `ColumnField`, and test only the capsules in overlapping cells. Vectorize the five sample points per capsule pair with NumPy. Benchmark on `pin_array` and a dense plate first.

**Where.** `src/voxelmill/supports.py:423-455`

**Measured (2026-09-23).** On pin_array (about 440 support parts, 4 passes), `_hits_occupied` is 0.32 s of about 7 s single-threaded. The union (2.5 s) and bracing (2.0 s) dominate. It grows with contacts squared, so build this when a plate with thousands of contacts is benchmarked, not before.

**Done (2026-09-23).** A plate-filling slab at 16K needs about 1,500 contacts, and there `_hits_occupied` cost 9.5 s. `CapsuleIndex` buckets capsules by XY cell. The pruning is provably conservative, output is byte-identical on four fixtures, and a randomized test checks it against a full scan. The slab's island guard went from 41.8 to 28.6 s.

### VM-014 -- Retry/hollow benchmark fixture and CI perf gate

Ease 3 | Benefit 4 | Confidence: sure | Status: deferred (post-beta)

**Problem.** The canonical bracket benchmark converges in one island pass and never hollows, so VM-010, VM-013, VM-015 and VM-020 cannot be measured. The benchmark harness exists (F10), but nothing runs it automatically.

**Fix.** Add fixtures that need ≥3 island passes and a hollow run to `scripts/benchmark.py`. Record the baselines in `reports/bench/`. Add an opt-in CI job that fails on a >15 % regression against the stored baseline.

**Where.** `scripts/benchmark.py`, `reports/bench/baseline.json`, `docs/performance.md`

**Progress (2026-09-23).** Done: `prepare_retry` (pin_array, 4 island passes) and `hollow_cube` (hex infill, 1 mm wall) are in `scripts/benchmark.py`, and the local baseline was re-recorded. The old one dated from v0.1.0. Open: a CI gate. The baseline is machine-specific and gitignored, so a runner needs an A/B of base against head on the same machine, not a stored file.

### VM-015 -- Incremental island-guard passes

Ease 1 | Benefit 4 | Confidence: sure | Status: done (residual noted)

**Problem.** Each island-guard pass re-runs `replan` over all contacts (full routing) and a full Manifold `assemble` of every support solid. Only the raster scan is cropped. On plates that retry, this is passes × (routing + boolean union). `point not in extra` is also a list scan.

**Fix.** Route only the new contacts against the existing `ColumnField`/occupied capsules, then union the new solids onto the previous union, or keep supports as a separate raster group, which the grouped raster path already supports. Use a set for `extra`. Depends on VM-013 and VM-014.

**Where.** `src/voxelmill/island_guard.py:122-203`, `src/voxelmill/pipeline.py:458-464`

**Progress (2026-09-23).** Search passes now build the grouped raster assembly only (`assemble(exact=False)`), and the exact union is built once, for the plan that is returned. The island scan never read the solid. On pin_array (4 passes) this took the run from 5.63 to 4.82 s, with byte-identical output STLs and identical island results. Still open: routing itself is redone from scratch every pass.

**Verdict (2026-12-05).** Mostly covered by other items: VM-140 (a pass that adds nothing reuses the plan, and routing is incremental), the 2026-09-23 note above (search passes use the raster union and the exact union is built once), `known` is now a set, and VM-143 (one final brace). Residual: each search pass rebuilds the whole supports-and-raft raster group (cheap next to routing), and the editor and `reslice` still route in full.

### VM-029 -- Island scan grows faster than the geometry braces add

Ease 3 | Benefit 3 | Confidence: sure | Status: explained (not a defect)

**Problem.** The bracket headline drifted from 3.15 s to 4.25 s (+35 %) with no ledger entry. Bisecting the 43 commits after `78cb860` pins the whole step on `ad1186c` (default grounded bracing, 0.5.3). With `support.auto_bracing=false`, HEAD is back to 3.23 s. Bracing adds 21 % triangles (76.8k → 93.3k) yet island_guard time rises 62 % (1.08 → 1.75 s) and reslice 22 %. Something in the scan scales with brace shape, not with triangle count: long diagonal members crossing many layers, or more components per layer for the labelers and the void forest.

**Fix.** Profile `scan_assembly_islands` with and without bracing (per-thread cProfile, as in `docs/performance.md`), then act on what it shows. Candidates include the rasterizer's active-set cost for long diagonals (VM-018) and per-layer component counts. Keep `docs/performance.md` rows current so drift like this shows up the day it happens.

**Where.** `src/voxelmill/island_guard.py`, `src/voxelmill/validation.py`, `native/raster.cpp`

**Finding (2026-09-23).** The scan grows with the raster crop's area, not with triangle count. On the bracket, a brace lands on the plate about 17.7 mm beyond the part's +X edge, so the assembly bounds, and every layer's crop, widen from 2514 to 3497 px (+39 %). The dense per-layer passes (`occupancy_mask`, `extract_runs`, the growth EDT) grow by the same 35–46 % in a single-threaded profile diff. Nothing is wrong. The lever is making dense passes proportional to occupied pixels rather than to the crop, the way VM-030 did for slicing. That is part of VM-019's 16K scale work.

### VM-030 -- Slicing cost scaled with the LCD panel, not the part

Ease 3 | Benefit 5 | Confidence: sure | Status: done

**Problem.** Found while re-recording the benchmark baseline (VM-014). `slice` of a small sphere took 24.6 s against 1.6 s for `prepare`: every layer built, scaled, mirrored, encoded, decoded and compared full 8520×4320 frames, about eight 36.8 MB passes per layer for a part covering a small crop. Mirrored printers paid a further full-frame copy (37.7 s). With 4-level antialiasing the box average ran as a float64 reduction over two short strided axes (151 s).

**Fix.** `goo_encode_placed` writes the layer from the crop and its placement, deriving dark runs arithmetically and scanning 8 bytes at a time. `goo_verify_placed` decodes the written chunk stream (sharing one bounds-checked walker with `goo_decode_layer`) and counts mismatches against the crop without materializing a frame. Mirroring moves the crop's offset instead of flipping a frame. The box average uses strided integer adds and a lookup table built with the same `rint` formula. Written layers are byte-identical in six configurations (default, each mirror, both, elephant-foot, 4-level AA), and fuzz tests pin encode identity and mismatch counts. Results: default 24.6 → 1.3 s, mirrored 37.7 → 1.6 s, elephant-foot 26.6 → 3.5 s, AA 151 → 13.2 s.

**Where.** `native/goo.cpp`, `src/voxelmill/goo.py` (`_frame_placement`, `_frame_mismatch`, `GooWriter.add_placed_layer`), `src/voxelmill/raster.py`

### VM-016 -- Keep VTK actors and update their input

Ease 3 | Benefit 3 | Confidence: likely | Status: done

**Problem.** `Scene.set_mesh` tears down and rebuilds mapper, actor and polydata (deep-copying through `numpy_to_vtk`) on the UI thread after every model, support or attachment job. It also runs `out_of_bounds_mask` over the full array before decimation. Near the 1.5M-triangle display cap this causes visible stalls after each edit.

**Fix.** Reuse the actor and mapper per key and swap `SetInputData`. Build the polydata in the worker job (pure VTK data objects are thread-safe to construct). Decimate before computing the mask.

**Where.** `src/voxelmill/gui/viewport.py:712-755`, `src/voxelmill/gui/window.py:3186-3229`

**Measured and done (2026-09-23).** At the 1.5M-triangle display cap, `set_mesh` took 160 ms. Actor and mapper creation is negligible, and decimation already happens before the mask, so the audit's premise was wrong. The measurable waste was `out_of_bounds_mask` computed twice, once for the colors and again for the count (59 ms each). It is now computed once and passed to `polydata_from_triangles`: 161 → 99 ms per update.

### VM-017 -- Optional single-raster fast path for `slice`

Ease 3 | Benefit 3 | Confidence: sure | Status: won't fix (measured)

**Problem.** `slice_stl` rasterizes the source three times: once to validate, once to write, and once to verify decoded pixels. The independence is deliberate, but at 12K-16K panels slicing is the dominant cost.

**Fix.** Keep the default. Add `--verify=independent|reuse` (in config: `slice.verification`), where `reuse` writes from the validation raster and still decodes and verifies the written file. The report must record the mode.

**Where.** `src/voxelmill/goo.py:1193` (`slice_stl`)

**Decision (2026-09-23).** After VM-030, rasterizing is 8.6 s of a 52 s single-threaded 16K plate-filling slice, so a reuse mode saves at most a sixth of it. That is not worth weakening the independent-verification guarantee, which is a product promise.

**Update (2026-09-23).** VM-030 removed the full-frame work, which was most of the cost. Slicing the small sphere now takes 1.3 s, so the value of skipping the independent raster passes is much lower. Re-measure at 16K (VM-019) before building this.

### VM-018 -- Persist the rasterizer Z-interval structure across passes (F3)

Ease 3 | Benefit 3 | Confidence: measure | Status: won't fix (measured)

**Problem.** The rasterizer rebuilds its per-triangle Z ordering each time it is constructed. The island guard and the reslice build several of them for mostly identical geometry.

**Fix.** Cache the sorted Z-interval index on the `Rasterizer` and reuse it per mesh identity. Consider an interval tree so each layer tests only its active set. Measure on a retrying fixture (VM-014) first.

**Where.** `native/raster.cpp:53-66`

**Measured (2026-09-23).** Building a `Rasterizer` takes 0.9 ms for 5k triangles and 28 ms for 245k, and a run builds a few. A 9 Mpx slice of the 245k mesh takes 1.6 ms, so the per-layer active set is already cheap. Persisting it would save milliseconds.

### VM-019 -- Scale check at 12K-16K panels

Ease 3 | Benefit 3 | Confidence: measure | Status: done

**Problem.** Validation keeps dense per-layer masks (a 15360×8640 panel is 133 MB per uint8 mask) and several label images per worker. With eight workers, peak RSS may exceed typical 16 GB desktops. The disk-backed tiled records (F6) were never built.

**Fix.** Add a synthetic 16K printer profile to the benchmark and record peak RSS against worker count. If it is over budget, make `ResourceBudget` cap in-flight layers, then consider F6.

**Where.** `src/voxelmill/validation.py:706-810`, `src/voxelmill/resources.py`

**Done (2026-09-23).** Measured on the Saturn 4 Ultra 16K geometry (15120×6230 at 0.014 mm; the GOO codec's 100 Mpx limit fits every real Elegoo panel). Small parts (bracket, pin_array) prepare in about 6 s and slice in 3.5–8.4 s, under 500 MB. The worst case is a plate-filling 190×78 mm slab. The fixes it drove:

| Slab at 16K, 8 workers | Before | After |
| --- | --- | --- |
| `prepare` | 96.5 s, 2.7 GB | 36.0 s, 2.5 GB |
| `slice` | 46.0 s, 1.8 GB | 34.4 s, 1.9 GB |

These came from drainage bisections sharing their labelings, the capsule index (VM-013), halo-sized growth tiles, and the codec intensity change. Every report was identical before and after, and every GOO layer byte-identical. Peak memory stays within a 16 GB desktop, so disk-backed layers (F6) are not needed. The remaining time is dense per-layer passes over an 84 Mpx crop (rasterizing, the growth EDT, previews); see VM-029.

### VM-020 -- Cache the support KD-tree across island passes

Ease 4 | Benefit 2 | Confidence: measure | Status: won't fix (measured)

**Problem.** Each replan rebuilds spatial structures over unchanged model geometry.

**Fix.** Build them once per `ColumnField` and pass them through `replan`.

**Where.** `src/voxelmill/supports.py`, `src/voxelmill/island_guard.py`

**Measured (2026-09-23).** KD-tree construction and queries total under 10 ms in both the pin_array retry profile and the 16K plate-filling slab profile. The trees are built over the contact set, which changes every pass, so there is nothing stable to cache anyway.

### VM-021 -- Vectorize contour/boundary sampling

Ease 3 | Benefit 2 | Confidence: likely | Status: done

**Problem.** `_perimeter_samples` builds a Python dict of rounded vertex-pair tuples one triangle at a time, which dominates `downward_contacts` when contour or boundary supports are on.

**Fix.** Use the `np.unique(..., axis=0, return_counts=True)` edge-dedup that `_open_boundary_samples` already uses.

**Where.** `src/voxelmill/supports.py:290-311`

**Done (2026-09-23).** `_perimeter_samples` and `_open_boundary_samples` now build and sample every edge in NumPy through `_sample_segments`. Output is bit-identical to the loops (pinned by a reference test), and 9× faster on 245k faces.

### VM-022 -- Cheaper per-override setting validation

Ease 4 | Benefit 2 | Confidence: likely | Status: done

**Problem.** `normalize_contact_parameters` runs a full `resolve_settings` (deepcopy of DEFAULTS plus the 249-line validator) for every per-contact override record, on every island pass.

**Fix.** Validate only the merged `support` subsection, or memoize by the canonical JSON of the override. This becomes free once the settings are typed (VM-040).

**Where.** `src/voxelmill/contact_parameters.py:51`

### VM-023 -- Cheap boolean pre-checks for added models

Ease 5 | Benefit 2 | Confidence: sure | Status: done

**Problem.** `_append_extra_models` runs an exact Manifold intersection between every pair of parts.

**Fix.** Skip pairs whose AABBs do not overlap before the exact boolean.

**Where.** `src/voxelmill/pipeline.py:188-198`

### VM-024 -- Only one of the three `analyze_layers` calls in `prepare` can be shared

Ease 3 | Benefit 2 | Confidence: likely | Status: deferred (decision)

**Problem.** Measured: the island-guard scan and the reslice analyze different data and must stay separate (see `docs/performance.md`). The third call, which runs when `repair.support_void_policy != "fail"`, analyzes the same pre-export group as the island guard.

**Fix.** Reuse the island guard's final full scan for the support-void check when the geometry is identical. Keep the reslice independent.

**Where.** `src/voxelmill/pipeline.py:556-559`

**Decision (2026-09-23).** Sharing would need the island scan to track voids and check growth, both of which it skips deliberately to stay fast. That would put a cost on the default path to speed up a non-default policy (`support_void_policy != 'fail'`). Revisit only if that policy becomes the default.

### VM-025 -- Fold `UnionLayerStream` per-group slices into one native call

Ease 3 | Benefit 2 | Confidence: measure | Status: done (earlier)

**Problem.** Each layer slices every group separately and ORs them in Python.

**Fix.** Add a native multi-rasterizer OR (`slice_into` already exists), and measure against VM-014.

**Where.** `src/voxelmill/assembly.py:239-270`

**Status (2026-09-23).** `UnionLayerStream` already ORs every binary group into one buffer through native `slice_into` (shipped with the 2.84 s headline row). What remains per layer is a `count_nonzero` for `filled_pixels`, which is noise at 9K.

### VM-026 -- Link-time optimization for `_native`

Ease 5 | Benefit 1 | Confidence: measure | Status: won't fix (measured)

**Problem.** No `INTERPROCEDURAL_OPTIMIZATION` is set. The gain is probably small, because the hot loops live inside single translation units.

**Fix.** `set_property(TARGET _native PROPERTY INTERPROCEDURAL_OPTIMIZATION TRUE)` when `check_ipo_supported` passes. Keep it only if the benchmark improves.

**Where.** `CMakeLists.txt`

**Measured (2026-09-23).** With IPO the bracket benchmark ran 4.21–4.32 s against 4.23–4.36 s without, which is noise. The hot loops already live inside single translation units. Not adopted.

### VM-027 -- x86-64-v3 kernels with runtime dispatch

Ease 2 | Benefit 2 | Confidence: measure | Status: won't fix (measured)

**Problem.** Portable wheels compile for baseline x86-64. The RLE, GOO/CTB encode and EDT loops might gain from AVX2, but the regime is memory-bound, and the ledger deprioritized SIMD (F5).

**Fix.** Use `target_clones` or a small manual dispatch for two or three kernels, only if a profile shows them compute-bound. Never ship `-march=native`.

**Where.** `native/runs.cpp`, `native/goo.cpp`, `native/edt.cpp`

**Measured (2026-09-23).** A dedicated native box-average kernel ran 4.9 ms against NumPy's 4.7 ms per 15.8 Mpx layer, and the ledger already shows the layer passes are bound by memory bandwidth. Wider SIMD does not move memory-bound loops; F5 closes with it.

### VM-028 -- Minor: CUDA morphology allocation, MST, lock polling, undo copies

Ease 3 | Benefit 1 | Confidence: sure | Status: won't fix (measured)

**Problem.** The CUDA morphology does `cudaMalloc`/`cudaMemcpy`/`cudaFree` on every call. `minimum_spanning_edges` is O(n²) (capped at 8192 feet). `LayerSlicer` polls its lock every 50 ms. Undo deep-copies the whole settings dict on every edit.

**Fix.** Handle each when a profile shows it matters: persistent device buffers; `scipy.sparse.csgraph.minimum_spanning_tree` over a k-NN graph; a condition variable; diff-based undo records.

**Where.** `native/cuda_morphology.cu:9-13`, `src/voxelmill/bases.py:22-52`, `src/voxelmill/gui/services.py:301-343`, `src/voxelmill/gui/document.py:161-194`

**Measured (2026-09-23).** `minimum_spanning_edges` takes 0.05 s at a realistic 1,500 feet and 0.55 s at its hard cap of 8,192. The `LayerSlicer` poll is deliberate: a waiting scrub must still honour cancellation while another job holds the lock, and a blocking `acquire()` cannot. Undo copies a settings dict of a few KB. The CUDA path is not built on the audit machine, so it was not measured; reopen it if a CUDA build profiles slow. None of these justified a change.

## Architecture and extensibility

### VM-040 -- Typed settings model as the single source of truth

Ease 1 | Benefit 5 | Confidence: sure | Status: done (typed access deferred)

**Problem.** Settings are a nested dict. Defaults live in `config.DEFAULTS`, and rules live in a 249-line procedural `validate_settings`. There are 157 `settings['section']['key']` accesses and separate descriptor tables for GUI help, CLI flags and legacy fill. Adding a setting touches 3–5 places, and nothing checks key names statically.

**Fix.** One frozen dataclass per section (`PrinterSettings`, `ProcessSettings`, `SupportSettings`, ...). Each field carries its default, units, bounds, help text, CLI flag, GUI tier and a `validate()` for cross-field rules. Generate DEFAULTS, the JSON schema, `--set` parsing, the GUI descriptor table, shell completion and `docs/configuration.md` from it. Use the standard library (dataclasses) with no new dependency. Migrate module by module behind a `Settings.from_dict()` adapter.

**Where.** `src/voxelmill/config.py:26-550`, `src/voxelmill/gui/settings_table.py`

**Progress (2026-09-23).** `voxelmill/settings_schema.py` declares all 130 settings once: validation rule, presentation (tier, risk, unit, range, label), CLI flag and help. `validate_settings` checks every field through `check_field` and keeps only the rules that relate fields to each other. The editor's descriptors and help read the same table. Old and new validators agree on 5,289 mutated inputs, except that a whitespace-only `scratch_dir` is now refused, and error precedence changed when two rules fail at once. Consolidating exposed real drift: the editor offered `assembly.union=raster` and `hollow.mode=outer` (both rejected by validation) and lacked `hollow.infill=hex`, and 57 generated controls allowed values validation refused. All are fixed, and tests keep the table, `DEFAULTS`, the editor ranges and the CLI flags consistent. Every dedicated flag (44) is now declared on its field, and `cli._overrides` maps flags to settings by looping over `FIELDS`; a test drives each one. Still open: the argparse definitions themselves (types, help wording, boolean pairs) remain in `build_parser`, and code reads settings as nested dicts rather than typed objects. Typed access would touch every one of the 157 `settings['section']['key']` sites for little safety beyond what validation already gives, so it is deferred until a real bug calls for it.

**Progress (2026-12-03).** Done: the dedicated setting options on the command line are now generated from `settings_schema.FIELDS` by `cli._add_setting_flags`: type (int or float), choices, help text and the `--x`/`--no-x` pair of a boolean come from the field, so `--help`, the editor and validation read one declaration (`Field.flag_kind` marks the two flags that differ from the value type: `--workers` takes text because it accepts `auto`, `--model-class` takes any name because user classes exist; `Field.flag_note` adds command-line-only help). The surface is unchanged: `tests/test_cli_surface.py` passes against an unmodified `tests/data/cli_surface.json`. Visible differences: option help now uses the settings table wording, and `--fill-voids-max-mm3` no longer shows the `MM3` metavar. Still deferred, deliberately: reading settings as typed objects instead of nested dicts. It would touch all 157 `settings[section][key]` sites for little safety beyond what validation gives; reopen it if a real bug calls for it.

### VM-041 -- One versioned envelope and migration registry for every file format

Ease 2 | Benefit 5 | Confidence: sure | Status: done

**Problem.** Profiles, presets, projects and reports each carry their own `schema_version` handling (`1` literals in `profiles.py`, `PRESET_SCHEMA_VERSION`, project `SCHEMA_VERSION`) and ad-hoc legacy shims (`fill_legacy_settings`). After the first stable release, every mismatch here becomes a compatibility promise.

**Fix.** A shared `{"kind": ..., "schema_version": N, ...}` envelope in `contracts.py`, with a `MIGRATIONS[kind][N] -> N+1` registry and a single `load_versioned(kind, data)` entry point. Reset all versions to 1 at stable and delete the pre-stable shims. Document the stability policy (what may change in a minor release) in ISSUES.md or `docs/`.

**Where.** `src/voxelmill/config.py:219-250`, `src/voxelmill/presets.py:20`, `src/voxelmill/profiles.py:245`, `src/voxelmill/project.py`

**Progress (2026-09-23).** `voxelmill/versioning.py` now owns every version decision. `CURRENT_VERSIONS` lists profile, settings, preset and project; `MIGRATIONS[kind][n]` upgrades one step; `REFUSED` records why a version is not migrated (project schema 1); and `upgrade(kind, data, code=...)` is the one check, used by the profile reader, settings validation, preset loader and project loader. Files from a newer build are refused as newer. Open: `fill_legacy_settings` still fills pre-stable schema-1 gaps outside the registry. Retire it at 1.0 (VM-049), or turn it into a real migration if the settings schema is bumped with VM-040.

**Progress (2026-12-03).** `fill_legacy_settings` is retired into the registry. Settings are now schema version 2, and `MIGRATIONS['settings'][1]` (`versioning._settings_v1_to_v2`) fills what older files omit with the values those releases had (absent `peel`/`assembly` tables from defaults, break-point and model-anchor keys as historical zeros, no voids filled, no union cleanup), followed by the named hook `_settings_v1_to_v2_base_slope`, which now converts the base slopes (VM-153). Project load, `validate_settings`, profile resolution and the CLI project paths (`prepare`, `reslice`) all go through `versioning.upgrade`; `config.upgrade_settings` is the public entry point for the editor. A profile file's own `schema_version` no longer leaks into the resolved settings tree. `config.fill_legacy_settings` remains as a deprecated wrapper for callers that fill a bare dictionary and is deleted when pre-1.0 versions are reset. Policy is in `docs/stability.md`: pre-1.0 versions may be reset at 1.0; from 1.0 every bump needs a migration step and a test. Tests: `tests/test_versioning.py`.

### VM-042 -- Split `gui/window.py` (5,200 lines) into controllers

Ease 1 | Benefit 4 | Confidence: sure | Status: deferred (post-beta)

**Problem.** One class owns menu construction, the Setup form, pose editing, paint, orientation candidates, island/print checks, project I/O, export and every job-completion handler. Adding a panel or tool means touching scattered dock and tab indices.

**Fix.** Extract `setup_page.py` (settings form, tiers, modified markers), `menus.py` (actions), `pose_controller.py` (pose, motion, arrange), `pipeline_controller.py` (reload/rebuild/assemble/attachments and the `_finish_*` handlers), `layers_controller.py` (layer/fault/GOO tabs) and `export_controller.py` (export, validate, autosave). Each takes `document`, `jobs` and `scene` and emits signals, leaving `MainWindow` to assemble them. `services.py`/`jobs.py` are already Qt-clean, so this is relocation, not redesign. Do it after VM-040 so the Setup page is generated.

**Where.** `src/voxelmill/gui/window.py`

### VM-043 -- Break up the god functions in routing and orchestration

Ease 2 | Benefit 3 | Confidence: sure | Status: deferred (post-beta)

**Problem.** `supports.route_contacts` is 515 lines, with around 15 `global_*` shadow variables saved and restored around a per-contact loop. `supports._brace` is 425 lines, `pipeline.prepare` 391, and `bases.build_base` 150. They are hard to test piecemeal and hard to extend.

**Fix.** Make a `ContactRouter` class with per-contact parameter resolution, candidate search, tip/anchor sizing and graph emission as methods. Turn `prepare` into a list of named stage functions sharing a `PrepareContext` dataclass, which also gives `stage_timing` its stage names for free. The golden reports (`scripts/equivalence.py`) guard behavior.

**Where.** `src/voxelmill/supports.py:661,1529`, `src/voxelmill/pipeline.py:304`, `src/voxelmill/bases.py:220`

**Progress (2026-09-23).** `pipeline.prepare` went from 391 lines to a 43-line stage sequence over a `PrepareRun`, with identical output on seven covering runs. In `route_contacts` (515 → 379 lines), per-contact dimensions are now a `ContactSpec`, which retired the `global_*` shadow copies, and the plate-route search and model-anchor evaluation are their own functions. A 32-scenario harness (plate branches, anchors, both small-pillar modes, trees, overrides, bracing) shows identical graphs, metrics and solids. The split fixed a latent bug: the run-level `small_pillar.mode` metric reported the last contact's override. Still open: the per-contact geometry emission and the metrics block in `route_contacts`, and `_brace` (425 lines).

### VM-044 -- Output-format registry

Ease 3 | Benefit 3 | Confidence: sure | Status: done

**Problem.** GOO and CTB are wired separately through `slice`, `*-info`, `convert`, `verify` and the GUI layer viewer. A third format means editing every one of those.

**Fix.** A `PrinterFormat` protocol (`suffixes`, `encode_layer`, `decode_layer`, `read_header`, `write`, `verify`) and a `FORMATS` registry keyed by `printer.output_formats`. Collapse `goo-info`/`ctb-info` into `info`. The CLI can break freely before stable.

**Where.** `src/voxelmill/cli.py:482-500`, `src/voxelmill/goo.py`, `src/voxelmill/ctb.py`

**Done (2026-09-23).** `voxelmill/formats.py` holds one `SliceFormat` per format (reader, writer, per-layer Z, unmirrored display frame, verify), found through `for_path()`. The CLI's `info` (with `goo-info` and `ctb-info` as aliases), `verify`, `convert` and the editor's open, scrub and verify all dispatch through it instead of testing suffixes. `slice` still writes GOO first and converts for `.ctb`, which keeps a single verified encode path.

### VM-045 -- Strategy registry for bases, tips and anchors

Ease 2 | Benefit 3 | Confidence: likely | Status: done

**Problem.** Adding a base type or tip shape needs a new tuple entry in `config.py`, an enum branch in `validate_settings`, and a branch inside `build_base`/`route_contacts`.

**Fix.** Register strategies as `{name: Strategy}` objects that declare their parameters (fed into VM-040) and a `build()` method.

**Where.** `src/voxelmill/config.py:14-24,393-411`, `src/voxelmill/bases.py:220`

**Done (2026-09-23).** `bases.BASE_BUILDERS` maps each `base_type` to a builder (`_base_none`, `_base_plate`, `_base_pads`, `_base_network`) that takes a `BaseContext`, with behaviour flags as named sets (`COMPLEXITY_CAPPED`, `MUST_CONNECT`, `EXPORT_SIMPLIFIED`) and `LATTICES` for the grid and honeycomb. Geometry, records and record key order are identical for all 14 type-and-slope combinations, and a test keeps `BASE_BUILDERS` in step with `config.BASE_TYPES`. Tips and anchors stay as two-way cone/cylinder profiles, since a registry there would be indirection without a third shape. Their validators now use `config.TIP_SHAPES` and `SMALL_PILLAR_SHAPES` instead of repeating the list.

### VM-046 -- One structured error helper

Ease 5 | Benefit 1 | Confidence: sure | Status: won't fix (typed instead)

**Problem.** `config._error`, `presets._fail`, `profiles._fail` and `project._fail` are four copies of the same helper.

**Fix.** `VoxelMillError.invalid(code, message, **detail)` in `contracts.py`.

**Where.** `src/voxelmill/config.py:253`, `src/voxelmill/presets.py:141`, `src/voxelmill/profiles.py:39`, `src/voxelmill/project.py:32`

**Decision (2026-09-23).** Each helper is a two-line binding of its module's error code, so a shared factory would save nothing. They are now typed `-> NoReturn`, which is what lets mypy follow control flow past them. The real consolidation of error handling comes with VM-041's single loader.

### VM-047 -- Deduplicate voxel-size bisection

Ease 5 | Benefit 1 | Confidence: sure | Status: done

**Problem.** `repair.choose_voxel_size` and `hollow.choose_hollow_voxel_size` share a near-identical 48-step bisection with the same budget math.

**Fix.** Extract `_bisect_pitch(bounds, budget, floor, cap)` in `repair.py`.

**Where.** `src/voxelmill/repair.py:33-83`, `src/voxelmill/hollow.py:25-65`

### VM-048 -- Consistent dtype contract at the pybind boundary

Ease 5 | Benefit 1 | Confidence: sure | Status: done

**Problem.** `inspect_intersections` accepts only float32, while `inspect_mesh` and the distance kernels also accept float64. `repair.py` works around this with a cast at the call site.

**Fix.** Accept both (convert to float32 in the binding) and document dtype and contiguity in every binding docstring.

**Where.** `native/intersections.cpp:30`, `src/voxelmill/repair.py:182`

### VM-049 -- Public-contract freeze checklist for 1.0

Ease 3 | Benefit 4 | Confidence: sure | Status: partial (tag only)

**Problem.** Pre-stable, anything can change. At stable, the CLI flags and exit codes, report schema, project and profile formats and the `--set` key paths become promises. Pinning `manifold3d==3.3.2` and `tomli==2.2.1` exactly will also block downstream packagers.

**Fix.** Before tagging 1.0: rename anything awkward (VM-040/041/044 first), freeze `schemas/voxelmill-report.schema.json` at v1, document exit codes, relax exact pins to compatible ranges, and add a test that fails when a CLI flag disappears.

**Where.** `pyproject.toml:11`, `schemas/`, `docs/cli.md`

**Progress (2026-09-23).** Done: `docs/stability.md` states what is promised from 1.0 and what guards each promise. Usage errors now exit 64 instead of argparse's 2, which read as "validation failed". `thickness` no longer returns an undocumented 1. `tests/test_cli_surface.py` fails when a recorded command or option disappears. `manifold3d` and `tomli` are pinned to compatible ranges. Left for the 1.0 tag itself: finish VM-040 renames first, freeze the report schema at v1, retire `fill_legacy_settings` (VM-041), and promote the golden CI job to blocking.

**Progress (2026-12-03).** The report schema is frozen at version 1: `schemas/voxelmill-report.schema.json` pins `schema_version` to 1 under a stable `$id` and now describes every top-level field that `prepare`, `inspect`, `slice`, `validate`, `islands` and `verify` write. `tests/test_report_schema.py` validates real reports from the cube fixture and fails when a report writes an undescribed field. The golden equivalence job in `.github/workflows/ci.yml` is blocking (no `continue-on-error`). Remaining for the 1.0 tag itself: the tag, and deciding whether to reset pre-1.0 file versions (settings 2 and project 2 become 1, the older migration steps and `fill_legacy_settings` are deleted). The `info` report gained `schema_version` and `command` in 0.7.0, so every report satisfies the envelope.

## Testing, CI and tooling

### VM-060 -- CI workflow that runs the tests

Ease 4 | Benefit 5 | Confidence: sure | Status: done

**Problem.** The only workflow is `release.yml` (manual or tag). It never runs pytest. The ~800-test suite and the golden equivalence check only run when someone remembers.

**Fix.** Add `.github/workflows/ci.yml` on push/PR: Linux, Python 3.10 and 3.12, with TBB installed. Build `_native`, run `pytest -m "not samples"` with `QT_QPA_PLATFORM=offscreen`, then `scripts/equivalence.py` against `reports/golden/`. Add a macOS/Windows smoke subset (non-GUI) weekly.

**Where.** `.github/workflows/release.yml`

### VM-061 -- Lint and type-check configuration

Ease 4 | Benefit 3 | Confidence: sure | Status: done

**Problem.** No ruff, mypy or pre-commit config exists, so style and simple bugs (unused variables, dead code like the palette line removed in this audit) go unnoticed.

**Fix.** Add `[tool.ruff]` (pyflakes, bugbear and import sort; start permissive) and `[tool.mypy]` with `check_untyped_defs` on `contracts.py`/`config.py` first, tightening per module. Run both in CI. Both tools are MIT-licensed and dev-only.

**Where.** `pyproject.toml`

### VM-062 -- Shared `tests/conftest.py`

Ease 5 | Benefit 1 | Confidence: sure | Status: done

**Problem.** Every GUI test module sets `QT_QPA_PLATFORM` itself, and the fixture paths are rebuilt per file.

**Fix.** Centralize the offscreen Qt setup, fixture paths and a `tmp_settings` fixture.

**Where.** `tests/test_gui_*.py`

### VM-063 -- Direct tests for `gui/services.py` and camera math

Ease 3 | Benefit 2 | Confidence: likely | Status: done

**Problem.** `route_attachments`, `export_and_validate` and `run_print_checks` are only exercised through window wiring tests, and `camera.py` transitions have no direct tests.

**Fix.** Add Qt-free unit tests. `services.py` is already Qt-free by design.

**Where.** `src/voxelmill/gui/services.py`, `src/voxelmill/gui/camera.py`

### VM-064 -- Goldens for the invalid-mesh fixtures

Ease 5 | Benefit 2 | Confidence: sure | Status: done

**Problem.** The five `fixtures/shapes/invalid/` meshes only have old-versus-new equivalence, with no committed goldens.

**Fix.** Record them with `scripts/equivalence.py` into `reports/golden/`.

**Where.** `fixtures/shapes/invalid/`, `reports/golden/`

### VM-065 -- Platform-honest affinity tests

Ease 4 | Benefit 2 | Confidence: sure | Status: done

**Problem.** Affinity tests assume Linux `sched_setaffinity`. On macOS/Windows they need a skip or a test double rather than passing vacuously.

**Fix.** Mark them per platform and add a Windows `EfficiencyClass` double.

**Where.** `tests/test_topology.py`, `docs/platforms.md`

**Done (2026-09-23).** The Linux-only affinity test already skipped elsewhere. The macOS and Windows detectors now have tests with doubles, and writing the Windows one found a real bug. The record parser read `GroupCount` and the affinity mask from inside `PROCESSOR_RELATIONSHIP.Reserved[20]` (offsets 12 and 16 instead of 30 and 32), so every mask read as zero and Windows always fell back to a uniform topology. The signed `c_byte` buffer would also have made `bytes()` raise on any byte above 127. The offsets now follow the SDK layout, in a pure `_windows_topology` parser tested against records built to that layout.

## Documentation

### VM-070 -- Docstrings for the largest undocumented functions

Ease 5 | Benefit 1 | Confidence: sure | Status: done

**Problem.** `bases.build_base` has no per-strategy geometric contract. `ops.cap_open_cuts` (141 lines) has no docstring. `printer.py` does not say that a dropped connection is not reconnected automatically.

**Fix.** Add the docstrings, including the reconnect contract in the `printer.py` module docstring.

**Where.** `src/voxelmill/bases.py:220`, `src/voxelmill/ops.py:386`, `src/voxelmill/printer.py:420-486`

### VM-071 -- Section-aware help for repeated field names

Ease 4 | Benefit 1 | Confidence: sure | Status: done

**Problem.** `id`, `name`, `enabled` and `voxel_size_mm` repeat across settings sections, and the help table keys them by path rather than being section-aware. This resolves itself with VM-040.

**Fix.** Fold into VM-040.

**Where.** `src/voxelmill/gui/helptext.py`

**Done (2026-09-23).** Help is now keyed by full path in `settings_schema.FIELDS` (VM-040), so repeated field names each carry their own text.

### VM-072 -- The historical `part-to-part` support example routes nothing

Ease 3 | Benefit 1 | Confidence: sure | Status: done

**Problem.** Under default settings the `part-to-part` example layout produces no routes, which is why `showcase` forces its own.

**Fix.** Fix the layout or drop the example.

**Where.** `src/voxelmill/support_example.py`

## Release and platforms

### VM-080 -- Release the line-actor fix

Ease 5 | Benefit 4 | Confidence: sure | Status: done

**Problem.** The build-volume and navigation-cube outline fix (one two-point actor per line) is verified on `master` and in the workflow's Windows build, but the published v0.5.4 assets predate it.

**Fix.** Cut v0.5.5 after VM-001-VM-003 land.

**Where.** `gotchas.md`, `reports/releases/v0.5.4.md`

**Done (2026-09-24).** Released in v0.5.5 and verified in the Windows 11 guest against the published zip; see `reports/releases/v0.5.5.md`.

### VM-081 -- Test the Apple Silicon build

Ease 3 | Benefit 3 | Confidence: sure | Status: done

**Problem.** The arm64 DMG is built but has never run. Wheel availability of `manifold3d` and VTK on arm64 is also unconfirmed.

**Fix.** Smoke-test it on an M-series host (for example a CI `macos-14` runner running `--version` and a `prepare` of a cube).

**Where.** `docs/platforms.md`

**Done (2026-09-24).** Release run 35989690340 built the arm64 DMG on `macos-14`, and the packaged app passed
the CLI smoke there: `--version`, `inspect`, a default `prepare` of the cube with no `--allow-unresolved`,
then `slice` and `verify`. The `manifold3d` and VTK arm64 wheels resolve. A GUI launch on real Apple
Silicon hardware is still unverified.

### VM-082 -- macOS signing and notarization

Ease 2 | Benefit 3 | Confidence: sure | Status: deferred (post-beta)

**Problem.** The DMGs are unsigned, so users must bypass Gatekeeper by hand.

**Fix.** Get a Developer ID, then run `codesign` and `notarytool` in `release.yml`.

**Where.** `docs/platforms.md`, `docs/packaging.md`

### VM-083 -- Memory ceiling on macOS and Windows

Ease 3 | Benefit 2 | Confidence: sure | Status: deferred (post-beta)

**Problem.** `RLIMIT_AS` does not exist there. Windows could use a Job-object commit limit, which is not wired; macOS has no equivalent.

**Fix.** Implement a Windows Job object. On macOS, make the budget advisory and have the report say so.

**Where.** `src/voxelmill/resources.py`, `docs/platforms.md`

### VM-084 -- Windows topology on real hybrid hardware

Ease 4 | Benefit 1 | Confidence: sure | Status: open

**Problem.** The `EfficiencyClass` detection is untested on a real P/E-core Windows machine.

**Fix.** On one, run `python -c "from voxelmill import topology; print(topology.detect())"` and record the P/E split it reports.

**Where.** `src/voxelmill/topology.py`

**Update (2026-09-23).** The parser was wrong until VM-065 (it always fell back). A real hybrid Windows machine should now report `source='win32-efficiency-class'` with P-cores in `perf_cpus`. If it reports `fallback`, the layout assumption in `topology._windows_topology` is what to check.

### VM-085 -- PyPI wheels / Flatpak (H5)

Ease 3 | Benefit 2 | Confidence: sure | Status: deferred (post-beta)

**Problem.** Distribution is the AppImage, DMGs and zip only. There are no `pip install voxelmill` wheels.

**Fix.** cibuildwheel for Linux, macOS and Windows (with TBB via VM-011). Flatpak is optional.

**Where.** `pyproject.toml`, `docs/packaging.md`

## Beta readiness

Items opened for the v0.6.0 beta push: closing the multi-part collision gap, matching CHITUBOX Light's
support look and bracing, and the release/test hardening needed before tagging.

### VM-090 -- Multi-part support collision audit

Ease 3 | Benefit 5 | Confidence: sure | Status: done

**Problem.** There is no explicit measure proving supports do not intrude into any part beyond the
tip/anchor penetration, or overlap each other except at graph junctions. Multi-part plates are merged
into one mesh before routing, so nothing checks per-part intrusion after the fact.

**Fix.** Add `validation.support_model_intrusion(support_solid, part_solids, contact_allowance)`: the
exact Manifold intersection of the support union against each part, minus the allowed tip/anchor
penetration spheres. Report it per part under `support.collisions` (volume, count, worst location), and
count support-to-support capsule overlaps that are not graph junctions. Reuse `CapsuleIndex` /
`_hits_occupied` and the `_append_extra_models` boolean pattern. This is also the troubleshooting tool.
Tests land in `tests/test_multipart_plates.py`.

**Where.** `src/voxelmill/collisions.py`, `src/voxelmill/pipeline.py` (`_collision_audit`),
`tests/test_default_printability.py`

**Done (2026-09-24).** Every `prepare` reports `validation.metrics.support_collisions` and a warning
check. It found three real defects on the default fixtures. Brace feet landed inside neighbouring pillars
(32–105 per fixture), because only centrelines were checked. Tip exclusion spheres skipped whole columns,
so a vertical pillar on a part's edge stood inside the wall below for 30 mm. `_hits_occupied` sampled only
the middle half of a shaft, so branches overlapped near elbows. All three are fixed: braces use a capsule
check, exclusions cover only their chord, and occupancy uses the exact segment distance with only true
joints exempt. The multi-part plate tests are VM-094.

### VM-091 -- Default supports that look like CHITUBOX Light

Ease 3 | Benefit 5 | Confidence: sure | Status: done

**Problem.** Our current support defaults are our own engineered values, not matched against any
reference look. The reference is CHITUBOX Light (0.3/0.8 mm tip, 0.8 mm pillar, skate base), already
transcribed as the `chitubox-mars5` preset.

**Fix.** Move `config.DEFAULTS["support"]` toward the Light look while keeping our own engineered
values: thinner tips (~0.3–0.35 mm contact, 0.8 mm tip base), about 0.8–1.0 mm pillars, a skate or thin
base with a slope. Keep `medium`/`heavy`/`light` presets coherent. Update `settings_schema.FIELDS` help,
`docs/support-presets.md` and `docs/configuration.md`.

**Where.** `src/voxelmill/config.py` (`DEFAULTS["support"]`), `src/voxelmill/presets.py`,
`docs/support-presets.md`, `docs/configuration.md`

**Done (2026-09-24).** CHITUBOX Basic 2.3 was run on the bracket with Light, and the export was measured
(`reports/beta/chitubox-light.md`): 0.8 mm pillars, 0.8 mm cross braces between neighbouring pillars
only, about three per pillar from 3.8 mm up, and a 1 mm cross-grid raft. The defaults now use a 0.35 mm
contact, 0.2 mm penetration and 0.9 mm pillars. Braces go between supports only, alternating every
5 mm from 3 mm up, and are 0.6 mm thick. The `light` and `heavy` presets were rescaled around them.
Shafts must also keep `support_clearance_mm` from each other, which broke up a fused comb of branched
pillars 0.9 mm apart along the bracket's side.

### VM-092 -- CHITUBOX-style cross bracing

Ease 2 | Benefit 5 | Confidence: likely | Status: done (the remainder moved to VM-162)

**Problem.** The user is unsure pillars are braced enough. CHITUBOX Light's cross-bracing parameters
are enabled, diameter 0.8 mm, width 4.0, min Z spacing 2.0 mm, max XY spacing 30 mm, start height
3.0 mm, not bidirectional; our `_brace` semantics have never been mapped against that reference.

**Fix.** Map CHITUBOX's cross semantics onto `_brace`: `brace_min_height_mm=3.0`, brace diameter 0.8,
Z spacing (≥2.0), XY reach ≤30, and the cross "width". Add a `brace_pattern` such as `cross` if its
zig-zag layout differs from `single`/`alternating`/`x`. Add a report metric for the longest unbraced
pillar length and its slenderness, so the user can judge bracing.

**Where.** `src/voxelmill/supports.py` (`_brace`, ~1642)

**Progress (2026-09-24).** The defaults now reproduce the Light pattern (see VM-091), and every plan
reports `supports.unbraced`: the longest unbraced run and its slenderness, for plate-standing and
model-standing pillars separately. On the default fixtures the median unbraced run is 3 mm. Still open:
(1) pillars standing on the model are never braced, because grounding requires a support-only path to
the plate; on the bracket they reach 22.6 mm unbraced (slenderness 25). (2) A few tall plate pillars in
dense rows stay unbraced when every candidate diagonal fails clearance (25.9 mm on the bracket). Decide
whether braces may join model-standing pillars, add a fallback for crowded rows, and set a slenderness
target (for example 15) with a test.

**Moved (2026-12-05).** What remains of this item (model-standing pillars braced only on request, no slenderness target for them, crowded-row coverage) is VM-162.

**Done (2026-09-24).** `support.brace_model_pillars` (off by default; a Setup checkbox and
`--brace-model-pillars`) grounds a model-standing pillar at the top of its own bottom connector and
measures its minimum brace height from there. On the bracket that braces 16 of 17 model pillars and
takes their worst run from 22.6 mm to 9.9 mm. The crowded-row case was not clearance: each neighbour
spent its one connection per interval on its own origins and the alternating rule forbade the rest. A
rescue pass now retries any run longer than two intervals with those two rules relaxed and every
clearance check kept, taking the bracket's worst plate pillar from 25.9 mm (slenderness 28.8) to
10.0 mm (11.1). `tests/test_bracing_model_pillars.py` holds plate slenderness at or under 15 on every
default fixture.

**Done (0.6.4, branched pillars).** With `chitubox-mars5` (branching on), a cube lifted 10 mm got 0
braces (66 with branching off), 8 at 15 mm and 86 at 25 mm. A branch joint splits its receiving trunk
into two graph edges, each its own brace owner, so the minimum brace height was measured from the joint
(about 4 mm above the plate) and a pillar 8 mm tall never reached 6 mm. A brace beside the pillar's own
branch link also failed the support-collision test (50 of 94 rejections at 10 mm). `_brace` now treats
vertical edges that share a node as one pillar and skips a pillar's branch links and their receiving trunk
in the collision test. The preset sets `brace_spacing_mm` 7 and `brace_max_distance_mm` 6 (trunks with
branching are about 5 mm apart, beyond the 1.5 x `spacing_mm` default reach). Cross joints per pillar per
10 mm: cube 10 mm 0 to 2.31 (24 of 26 pillars braced), cube 25 mm 2.27 to 2.48 (Light 1.89), bracket 4 mm
3.87 to 1.85 per tall pillar (Light 1.16), bracket 10 mm 3.81 to 2.12. See `reports/beta/chitubox-light.md`.

### VM-093 -- `release.yml` platform selector

Ease 5 | Benefit 3 | Confidence: sure | Status: done

**Problem.** A `release.yml` re-run always rebuilds every platform, so debugging a single failing
mac or Windows job means rebuilding Linux too.

**Fix.** Add a `platforms` (`all|linux|mac|windows|mac+windows`) `workflow_dispatch` input that filters
the build matrix, so mac/win reruns don't rebuild Linux.

**Where.** `.github/workflows/release.yml`

**Done (2026-09-24).** A `plan` job turns the `platforms` dispatch input into the build matrix. A tag push
still builds all four targets. The CLI smoke now prepares the cube without `--allow-unresolved`, then
slices and verifies it, on every target including the arm64 runner.

### VM-094 -- Edge-case test matrix

Ease 3 | Benefit 4 | Confidence: sure | Status: done

**Problem.** Multi-part plates, branching supports between adjacent parts, the settings-schema bounds,
degenerate meshes, determinism and output-format round trips have no dedicated coverage, so regressions
in those areas would only surface once a beta user hits them.

**Fix.** Add a test module covering: two/three adjacent parts with branching/tree supports crossing
part boundaries; overhang-onto-lower-part anchoring; touching/overlapping parts (must be refused);
per-part support overrides; mixed hollowed/solid parts; rotated and edge-of-plate parts; a part partly
out of the build volume; no-overhang and all-overhang extremes; a model taller than Z max; degenerate or
invalid meshes; a generated walk of `settings_schema.FIELDS` min/max per support field requiring a clean
prepare or a structured error, never a traceback; determinism (same plate twice gives the same hash, and
part order doesn't change the support graph beyond relabeling); mirrored/AA slice and CTB round trips.

**Where.** `tests/test_multipart_plates.py`, `scripts/make_test_shapes.py`

**Done (2026-09-24).** `tests/test_multipart_plates.py` has 10 plate scenarios: adjacent, tree, overhanging,
touching, per-part overrides, hollow plus solid, rotated or out of bounds, determinism, and three in a
row. `tests/test_edge_cases.py` has 27 cases: a flush part, a part taller than the printer, a
sub-layer feature, the range walk of every support field, mirrored AA slices and a CTB round trip.
They found two bugs, both fixed. In tree mode a candidate's vertical was never reserved, and trunks
were never checked against other shafts, so pillars overlapped (9 on the bracket). The collision audit
checked a hollowed multi-part plate against the parts as they were before hollowing.

### VM-095 -- Default settings fail validation on simple shapes

Ease 4 | Benefit 5 | Confidence: sure | Status: done

**Problem.** With default settings, 14 of the 18 golden fixtures fail validation, which withholds the
export. A new user's first print would be blocked. The failures come in four kinds:
`growth_span` (cone, cylinder, tetrahedron, hollow_cup, bracket: the span limit and the contact spacing
disagree), `enclosed_voids` (sphere, torus: single-pixel pockets at the tip/model interface, 1.6e-5 mm³
each), `drainage_bottlenecks` (sphere, torus: small chambers between tips under a solid part), and
`support_coverage` or unresolved `raster_island`s (bracket, pin_array).

**Fix.** Find the root cause of each kind. Fix the geometry where it is wrong. Where a default
threshold is stricter than anything printable, make it consistent with the other defaults and document
why. Done when a default `prepare` of every valid fixture passes, and a test keeps it that way.

**Where.** `src/voxelmill/config.py`, `src/voxelmill/validation.py`, `src/voxelmill/supports.py`,
`reports/golden/`

**Done (2026-09-24).** 17 of 18 goldens now pass; the exception is `nonmanifold_edge`, an invalid mesh.
`tests/test_default_printability.py` requires every valid fixture to pass with zero failed contacts and
zero collisions. The root causes, in order:

- *growth_span*: one contact per XY spacing cell left gaps up to about twice the spacing. Contacts now sit
  on a hexagonal lattice, and a repair pass adds contacts until every downward sample is within the reach
  (`contact_reach_mm`). Downward faces are sampled at an eighth of the spacing.
- *voids*: the tip/model crevices of a solid part were single-voxel pockets. `support_void_policy` now
  defaults to `ignore`, which records them as support-class warnings; model cavities still fail.
  `validate` cannot attribute a neck in one STL, so under `ignore` it warns and says why.
- *routes*: model anchors refused any sloped landing, because the whole connector height was tested at
  full width. The check now follows the taper and lets the landing surface rise up to 60°.
  `allow_part_to_part` is on by default, as in CHITUBOX. A contact within a pillar's reach of a wall
  counts as attached. The column field reaches past the part so edge contacts can branch outward.

### VM-096 -- Exact-union exports can hold zero-volume folds

Ease 2 | Benefit 2 | Confidence: sure | Status: partial

**Problem.** The exact Manifold union is epsilon-valid. Where a brace grazes a pillar's shoulder rim, or a
tip cone enters a curved surface near tangency, it can emit coplanar folds or zero-area triangles.
Reopening the exported STL through the strict importer then reports `self_intersections` or
`degenerate_triangles`. This affects the default torus (14 pairs) and bracket, and HEAD had the torus too.
Slicing, `prepare`'s reslice and `validate` are unaffected, because they rasterize. Only a strict
re-import (`inspect`, or `prepare` of our own output) notices.

**Fix.** Avoid the tangencies when generating geometry, or clean folds after the union and re-verify.
Neither `simplify` nor `set_tolerance` (up to 3 µm) removes them all. Keeping brace ends off shoulders
removed the sphere's folds but broke the brace schedule, and was reverted.

**Findings (0.6.2).** The folds are mostly a float32 artifact. The float64 union holds slivers of 1e-11 to
1e-9 mm² near the tangencies; the STL stores float32, which collapses them to zero-area triangles
(torus 3, bracket 56), opens 7 / 6 boundary edges and folds neighbouring faces (22 / 386 self-intersections).
`union_cleanup.clean_union` runs after the union in `prepare`: it collapses edges under 10 nm
(`Manifold.simplify`), snaps every vertex to float32 and rebuilds, up to three passes, and keeps the result
only if the solid stays valid and its volume moves by less than 1e-6 relative. Measured on a strict re-import:
torus 3 / 7 / 22 becomes 0 / 0 / 0 (degenerate / boundary edges / self-intersections); overhang_bracket
56 / 6 / 386 becomes 0 / 0 / 22 with 4 non-manifold edges left (5 before). The remaining bracket folds are real
near-tangent geometry (a brace grazing a shoulder rim) that 10 nm collapsing cannot merge; raising the
tolerance to 100 nm or 1 µm leaves more folds, not fewer. The cleanup costs two to four times the union on
multi-million-face solids (61 s on a 16 s union at 10 M faces, 12.2 GiB), so unions above
`assembly.union_cleanup_max_faces` (default 3 000 000; 0 never cleans) skip it and
`stages.union_cleanup` says so; a skipped union can still hold folds. Status: partial. (Since the
2026-12-03 rewrite below the limit is 100 M faces and the cleanup is fast enough to run at any size.)

**Progress (2026-12-03).** `clean_union` was rewritten. It no longer calls `Manifold.simplify` (4.5 microseconds
and about 1 GiB per 10 M faces over the union; was 61 s and 12.2 GiB at 10 M), so
`assembly.union_cleanup_max_faces` now defaults to 100 M and the cleanup runs at any size. A fold is defined as
what the strict re-import counts: zero-area triangles, boundary or non-manifold edges, crossing triangles
(`_native.inspect_intersections`, exact), detected globally (hash weld, one edge sort, the importer's scan tiled
by space) and repaired locally with collinear-needle flips, vertex clustering up to `max_collapse_mm` (50 um),
coplanar-sheet removal with rim zipping, and moving two sheets a few float32 steps apart; every repair is checked
for edge validity, flips and new crossings. Measured on a strict re-import: torus 3 / 7 / 0 / 22
(degenerate / boundary / non-manifold / self-intersections) becomes 0 / 0 / 0 / 0; overhang bracket
56 / 6 / 5 / 349 becomes 0 / 0 / 0 / 7 (was 0 / 0 / 4 / 22 with simplify); constructed face-to-face slits and a
grazing cylinder become 0. Not done: bodies that touch along an edge after the snap (a non-manifold edge, for
example two pads 3 nm and -4 nm off the same face) and the one bracket site where a tilted sheet crosses a
sloped face stay reported as `status: partial`; the geometry-side fix (keep brace ends off shoulders) was not
attempted again. Tests: `tests/test_union_cleanup.py`.

**Remaining (still partial).** The overhang bracket keeps 7 crossing pairs (down from 349), and two bodies that touch along an edge after the float32 snap stay a non-manifold edge. `prepare` warns `union_folds_left` when any fold is left; the layer images are unaffected. A follow-up commit (`assembly.union_cleanup_max_seconds`, 16k-triangle tiles on a thread pool) cut the bracket cleanup to about 3 s and bounds it at 600 s by default (status `partial`, reason `time_budget`, when it runs out).

**Where.** `src/voxelmill/assembly.py` (`assemble`), `src/voxelmill/supports.py` (`_brace`, tip segments),
`src/voxelmill/union_cleanup.py`

### VM-097 -- A tip can touch a neighbouring model anchor's foot

Ease 3 | Benefit 2 | Confidence: sure | Status: done

**Problem.** On `floatvalveR7-cover.stl` with defaults, `prepare` warns `support_collisions`: seven
pairs where a contact tip and the bottom connector of a nearby model-anchored pillar lie 0.22–0.36 mm
apart, closer than their radii plus clearance, without a graph joint. Both sit on the model surface, so
the fused material is small, but the audit is right that the graph does not describe it.

**Fix.** When a model anchor is placed, check its bottom connector against existing tips (and a new
tip against placed anchors) with the same capsule test the collision audit uses, and move or reject
the anchor.

**Where.** `src/voxelmill/supports.py` (`_model_anchor_candidate`, `route_contacts`)

### VM-098 -- STEP import replaces the plate; Open/Import take one file

Ease 4 | Benefit 4 | Confidence: sure | Status: done

**Problem.** `import_step` tessellates to a temporary STL and calls `open_stl`, which replaces the
document, so a STEP part cannot share the plate with other parts. Open STL and Import STEP use
single-file dialogs, drops ignore `.step`/`.stp`, and "Add model" with nothing open stores parts it
never draws.

**Fix.** One open-or-add helper: with no document, open the first file and add the rest; otherwise add
every file to the plate and arrange. Multi-select dialogs; drops accept STEP.

**Where.** `src/voxelmill/gui/window.py`, `src/voxelmill/gui/objects.py`

### VM-099 -- Gizmo rotation snaps back to the import pose

Ease 4 | Benefit 5 | Confidence: sure | Status: done

**Problem.** In absolute motion mode a gizmo release rebuilt the pose from `IMPORT_POSE` plus the one
dragged axis, dropping earlier rotations, the XY offset and the lift. In both modes a world-axis delta
was added to Rz·Ry·Rx Euler angles, which is exact only when the earlier axes are zero; multi-select
`_write_pose` did the same.

**Fix.** Base every drag on the current pose and compose `R_axis(Δ)·R(base)`, converting back with an
exact inverse; absolute mode only changes what the panel shows.

**Where.** `src/voxelmill/gui/window.py`, `src/voxelmill/geometry.py`

### VM-100 -- Dock resizing is slow on the Intel Mac

Ease 3 | Benefit 3 | Confidence: likely | Status: done

**Problem.** Every separator step re-renders the full VTK scene (the macOS `singleShot(0)` defer does
not coalesce), relays out the Setup form and rebuilds the layer image with numpy.

**Fix.** Coalesce macOS renders with a restartable timer, cache the layer image, non-opaque splitter in
the settings editor, no animated docks.

**Where.** `src/voxelmill/gui/viewport.py`, `src/voxelmill/gui/layerview.py`, `src/voxelmill/gui/editors.py`

### VM-101 -- Sloped-edge islands on a STEP part cannot be routed

Ease 3 | Benefit 5 | Confidence: sure | Status: done

**Problem.** A STEP-derived part at rotation (0, 15, −35) leaves three 1-pixel islands on consecutive
sloped layers near Z 53.4–53.9. Plate, branch and model-anchor routes all fail (6 anchor candidates
rejected), island correction gives up after four passes, and export is withheld
(`raster_connectivity`, `overlap`, `support_routes`). Each contact is reported twice. Tree supports and
clearance are not the cause.

**Where.** `src/voxelmill/supports.py` (`route_contacts`), `src/voxelmill/pipeline.py` (island guard)

### VM-102 -- Support failures do not say why or what to change

Ease 4 | Benefit 4 | Confidence: sure | Status: done

**Problem.** `support_unroutable` says only "No permitted collision-free route" with empty details, although
the router knows which route failed and why. `incomplete_support_routes` gives counts only;
`support_overlap` has no position; the GUI shows no message text for support faults.

**Fix.** Reason, obstruction height and suggested settings in the details; positions and per-reason
counts in the summary; fault colours and message text in the GUI; `routing_probe.py` accepts a project.

**Where.** `src/voxelmill/supports.py`, `src/voxelmill/pipeline.py`, `src/voxelmill/gui/faults.py`, `scripts/routing_probe.py`

### VM-103 -- Tree-support trunk thicker than its branches

Ease 4 | Benefit 3 | Confidence: sure | Status: done

**Problem.** A tree trunk is as wide as its widest branch, which makes tall trees less stable than they
could be.

**Fix.** `support.trunk_diameter_mm` (default 1.2 mm, raised to the pillar diameter when smaller). The
trunk's model clearance, support collisions and feet use the trunk radius; a colliding trunk falls
back to independent pillars with a recorded reason.

**Where.** `src/voxelmill/supports.py` (`_emit_tree_supports`), `src/voxelmill/config.py`, `src/voxelmill/settings_schema.py`

### VM-104 -- Resin usage split into model, supports and total

Ease 4 | Benefit 4 | Confidence: sure | Status: done

**Problem.** Reports give one resin total, the GUI export path gives none, and the bundled resin has no
density, so no report shows grams.

**Fix.** Per-group raster pixel counts give model, supports (with raft) and total mL, which sum exactly;
grams appear when a density is configured. The Sunlu profile ships 1.10 g/mL.

**Where.** `src/voxelmill/assembly.py`, `src/voxelmill/validation.py`, `src/voxelmill/config.py`, `src/voxelmill/gui/services.py`, `src/voxelmill/report_html.py`

### VM-105 -- Plate-first support routing and model-anchor policy

Ease 2 | Benefit 5 | Confidence: sure | Status: done

**Problem.** A contact that no vertical pillar or single elbow reached was anchored on the model, which marks a display surface. CT parts need the plate or the support network tried first.

**Fix.** `support.model_anchor_policy` (`allow`, `last_resort`, `forbid`). Under the last two, deferred contacts are searched after every simple route: a multi-segment plate route on a coarse clearance grid (A*, monotone downward, at most `max_route_bends` bends), then a link to a plate-rooted trunk (`join_trunks`), and only then a model anchor (`last_resort`) or `unroutable` with `model_anchor_forbidden`. The report gains `routing_levels`, `model_anchor.reasons`, `model_anchors`, `plate_routing` and per-edge `routing_level` / `anchor_reason`. `part_to_part_avoidance` applies only under `allow`. Default (`allow`) output is unchanged and frozen by `tests/test_mechanical_regression.py`.

**Where.** `src/voxelmill/support_routing.py`, `src/voxelmill/supports.py` (`route_contacts`, `explain_unroutable`), `src/voxelmill/config.py`, `src/voxelmill/settings_schema.py`, `docs/anatomical-models.md`, `docs/algorithms.md`

### VM-106 -- Island correction honours removals, paint and thresholds

Ease 3 | Benefit 4 | Confidence: sure | Status: done

**Problem.** Island correction re-added a contact the user had removed, painted over blocked regions, and acted on every speck of a few pixels equally.

**Fix.** Removal and paint now win over island correction in every model class; a veto is listed (`islands_left_by_removal`, `islands_in_blocked`, `islands_skipped_in_blocked`) with the island's area. `support.island_policy_in_blocked` (`support`, `fine_tip`, `skip`) decides blocked regions. `island_min_area_mm2`, `island_near_base_area_mm2` and `island_near_base_mm` set which islands are actionable; `island_until_converged` stops the loop early. `report['islands']` records the residual. The editor's badge reads "islands before supports: N" until supports exist.

**Where.** `src/voxelmill/island_guard.py`, `src/voxelmill/supports.py` (`_screen_island_births`), `src/voxelmill/pipeline.py` (`_island_report`), `src/voxelmill/gui/window.py`

### VM-107 -- Keep-out meshes

Ease 3 | Benefit 4 | Confidence: sure | Status: done

**Problem.** There was no way to keep supports out of a lumen or an air space except by painting faces.

**Fix.** `--keepout-mesh PATH[:margin_mm[:mode]]` (modes `contacts`, `anchors`, `both`, `fine_tip`), stored in the project as `edits.keepouts` with hash-verified `source/keepouts/N.stl`. Distance is a KD-tree over a dense surface sampling that errs toward blocking; closed meshes also block their inside. The editor adds and removes them from the Supports menu.

**Where.** `src/voxelmill/keepout.py`, `src/voxelmill/project.py`, `src/voxelmill/cli.py` (`_keepout`), `src/voxelmill/gui/document.py`, `src/voxelmill/gui/window.py`, `src/voxelmill/gui/viewport.py`

### VM-108 -- Raft autofit and lift above raft

Ease 3 | Benefit 4 | Confidence: sure | Status: done

**Problem.** A raft overshooting the usable plate by a fraction of a millimetre forced clipping the whole export, and the gap between the raft and the model could only be set as a plate-relative lift.

**Fix.** `support.raft_autofit` (default on) trims a non-pad base back to the edge-clearance limit and keeps every foot pad; a lost foot is reported as `lost_foot_count` and `no_feasible_placement`. `process.lift_above_raft_mm` (`--lift-above-raft-mm`) places the lowest model point that far above the raft top for any base type; `stages.lift_above_raft` records the gap on the layer grid. `prepare` also measures clipped pixels by class.

**Where.** `src/voxelmill/bases.py` (`_autofit_to_envelope`), `src/voxelmill/geometry.py` (`raft_top_mm`, `effective_lift_mm`), `src/voxelmill/goo.py` (`_measure_clip`), `src/voxelmill/pipeline.py`

### VM-109 -- Island loop capped at 128 islands per pass

Ease 5 | Benefit 5 | Confidence: sure | Status: done

**Problem.** `analyze_layers` keeps 128 diagnostics unless told otherwise, and island positions came from them, so each correction pass could add at most 128 contacts however many islands there were. Islands survived into the exported file.

**Fix.** The island scan asks for up to 4000 examples (`MAX_FEEDBACK`). An island the cap did not name counts as actionable.

**Where.** `src/voxelmill/island_guard.py` (`scan_assembly_islands`)

### VM-110 -- Display-model validation profile

Ease 4 | Benefit 4 | Confidence: sure | Status: done

**Problem.** The strict validation rule fails a CT model on single-pixel voids, narrow drainage openings and a few unroutable contacts that are part of its shape.

**Fix.** `validation.profile = display_model` (`--validation-profile`) turns the enclosed-voids, drainage-bottleneck, support-route and support-coverage failures into warnings while they stay inside `validation.void_max_total_mm3`, `drainage_min_opening_mm2`, `max_unroutable` and `min_support_coverage`. Measured values and limits go in `metrics.validation_profile`. It applies in `prepare`, `validate`, `slice`, GOO verify and CTB verify. The anatomical class sets it.

**Where.** `src/voxelmill/validation_profile.py`, `src/voxelmill/goo.py`, `src/voxelmill/ctb.py`, `src/voxelmill/pipeline.py`

**Revised (0.6.4).** The rules were replaced by the ones agreed for CT parts, and the island and overlap checks were added to the profile; see VM-134.

### VM-111 -- GOO reader mirror key

Ease 4 | Benefit 3 | Confidence: sure | Status: done

**Problem.** Whether a GOO read flips frames by the header mirror bytes was a hard-coded machine-name rule.

**Fix.** `printer.goo_reader_header_mirror` (`auto`, `ignore`, `apply`). `auto` keeps the legacy rule; the Mars 5 Ultra profile sets `ignore`. It applies to every GOO read under that profile.

**Where.** `src/voxelmill/goo.py` (`pixel_mirror_flags`), `profiles/mars5-ultra.ptr`, `src/voxelmill/data/mars5-ultra.ptr`

### VM-112 -- `reslice` at another layer height

Ease 3 | Benefit 4 | Confidence: sure | Status: done

**Problem.** Changing the layer height of a prepared plate meant routing every support again.

**Fix.** `voxelmill reslice job.voxmil --layer-height-mm H -o out.goo`. `prepare --project` stores the support solids in `supports/solids.npz`. Reslice rounds the raft top up to whole layers and shifts the model and supports by the difference, so the gap is kept exactly, then redoes island correction on the new grid. Projects without a store are prepared again (`mode: rerouted`).

**Where.** `src/voxelmill/reslice.py`, `src/voxelmill/project.py`, `src/voxelmill/cli.py` (`cmd_reslice`)

### VM-113 -- Support tree export and exclusion

Ease 3 | Benefit 3 | Confidence: sure | Status: done

**Problem.** Supports could only be exported fused, so a bad route could not be removed on its own.

**Fix.** A tree is a connected group of the support graph without brace edges. `--components` writes `<stem>-trees/tree-<id>.stl`, `braces.stl` and `<stem>-graph.json`; `--graph-out` writes the graph alone; `--exclude-trees` drops trees and the braces touching them. In `prepare` island correction does not run again after the exclusion; `reslice` runs it. `slice` and `validate` refuse the flag. The `prepare --exclude-trees` help text still says "component STLs" although the union is also assembled without the trees.

**Where.** `src/voxelmill/support_export.py`, `src/voxelmill/pipeline.py` (`_export_trees`, `_write_components`), `src/voxelmill/contracts.py`

### VM-114 -- Process flag aliases

Ease 5 | Benefit 2 | Confidence: sure | Status: done

**Problem.** Exposure, bottom exposure, layer counts and rest could only be set with `--set`.

**Fix.** `--exposure-s`, `--bottom-exposure-s`, `--bottom-layers`, `--transition-layers` and `--rest-s` on every settings-taking command.

**Where.** `src/voxelmill/settings_schema.py`, `src/voxelmill/cli.py`

### VM-115 -- Calibration patterns: mirror glyph and anti-aliasing wedge

Ease 4 | Benefit 3 | Confidence: sure | Status: done

**Problem.** The header mirror flags and the anti-aliasing behaviour could only be settled by printing a real part.

**Fix.** `calibrate mirror-glyph` (F, R and an arrow on five numbered tabs) and `calibrate antialias` (a step wedge of fine bars per level, `--levels`). Each writes a `.txt` that says how to read the print. The prints themselves are VM-117 and VM-118.

**Where.** `src/voxelmill/calibrate.py`, `src/voxelmill/cli.py` (`cmd_calibrate_pattern`), `docs/calibration.md`

### VM-116 -- PySide6 6.12 corrupts the heap on `Signal.emit`

Ease 5 | Benefit 5 | Confidence: sure | Status: done

**Problem.** PySide6 6.12.0 corrupts the heap on any `Signal.emit` (about twenty emits abort the interpreter), so the editor and its tests crashed in CI.

**Fix.** The `gui` extra is `PySide6>=6.6,<6.12`; CI prints the resolved GUI versions. Lifting the cap is VM-126.

**Where.** `pyproject.toml`, `.github/workflows/ci.yml`, `docs/packaging.md`, `docs/platforms.md`

### VM-117 -- Print the mirror glyph on the Mars 5 Ultra and with SatelLite

Ease 1 | Benefit 4 | Confidence: sure | Status: open (hardware)

**Problem.** The header mirror flags are verified for the Mars 5 Ultra only through one part. The SatelLite reference stores `mirror_x=0, mirror_y=1`, which nothing explains.

**Fix.** Print `voxelmill calibrate mirror-glyph` on the Mars 5 Ultra and with the SatelLite layout, read it with the generated `.txt`, and record the result in the profiles.

**Where.** `docs/calibration.md`, `profiles/mars5-ultra.ptr`

### VM-118 -- Calibrate anti-aliasing on the Mars 5 Ultra

Ease 1 | Benefit 3 | Confidence: sure | Status: open (hardware)

**Problem.** Whether the Mars 5 Ultra honours gray values, and what dose a partial pixel gets, is unknown, so `process.antialias_levels` above 1 is unused in practice.

**Fix.** Print `voxelmill calibrate antialias` and compare the zones; set `process.antialias_levels` only if a level is clearly better.

**Where.** `docs/calibration.md`, `docs/goo-format.md`

### VM-119 -- Establish the real Mars 5 Ultra motion settings

Ease 1 | Benefit 4 | Confidence: sure | Status: open (hardware)

**Problem.** The 18 `printer.motion` fields in `mars5-ultra.ptr` (lift and retract height and speed all `0.05`) were copied from a reference GOO. Their units are unverified, and a tilt-release firmware may ignore them. The print-time estimate is built from them.

**Fix.** Establish the real values on the printer (units, whether the firmware reads them) and record them in the profile; then calibrate `PrintTime`.

**Where.** `profiles/mars5-ultra.ptr`, `docs/calibration.md`

### VM-120 -- Simple routes fence openings, leaving `collides_supports` anchors

Ease 2 | Benefit 3 | Confidence: sure | Status: done

**Problem.** Simple routes are placed before deferred ones. Single-elbow pillars about 3 mm apart can fence an opening that a plate route would have used, so some contacts end as `collides_supports` model anchors under `last_resort` (82 of 791 anchors on a CT-derived temporal-bone job).

**Fix.** Let a plate route displace a neighbour's simple route in the contested region. A replacement post-pass (route like `allow`, then swap anchors for plate routes) was measured and rejected: on the same CT-derived job it gave 861 anchors against 791 and 37 trunk joins against 92, because every anchor was already in the way. `plate_reachable_but_anchored` now counts these anchors (82 on that job).

The search resolution is not the limit. Routing the same 2295 cached contacts with `route_grid_mm` 0.2 gave 792 anchors (689 `blocked_by_model`) against 788 (678) at 0.4, at 3.8 GiB against 0.8 GiB peak RSS. A 1 mm tip gave 772 anchors (700) with 42 more unroutable contacts. Of the lattice routes, 357 to 493 per run fail the full-resolution model check, which a coarse reachability estimate does not make.

**Measured (0.6.4).** `support.unfence_plate_routes` (advanced, off by default, not in the anatomical overlay) adds local rip-up and reroute: a fenced deferred contact is searched again with every vertical and single-elbow shaft taken out of the lattice (at four times their cost); if the route crosses at most three such routes, they are taken out, the route is checked at full resolution, and each neighbour is routed again (vertical, elbow, then a lattice route). The swap is kept only if every neighbour still reaches the plate; otherwise everything is restored. It is sequential and does not depend on the worker count. On the 2295-contact slab cache, on top of VM-138, it made 129 attempts and kept 4 (1 anchor and 3 unroutable contacts recovered, 6 neighbours moved, 4 of them onto multi-segment routes): anchors 787 → 788 and unroutable 454 → 451, since a moved neighbour changes what later contacts find; 45 s more routing on a quiet machine, 175 to 250 s on a loaded one. 68 attempts failed the full-resolution check and 36 found no route even through the shafts, so the fences are rarely the only obstacle. The support-overlap audit finds 21 overlaps with it and 23 without; a moved island contact's vertical is checked against the new route, which the main loop does not do for islands. The setting stays: it is off by default and changes nothing then. The issue stays open. Tests in `tests/test_plate_routing.py`.

**Progress (2026-12-03).** Measured `unfence_plate_routes` off/on (`chitubox-mars5`, `last_resort`, `join_trunks`, mechanical, 4 workers, shared machine so times are rough): open-sided dome 36 x 16 x 16 mm (147 contacts): model anchors 37 -> 29, `collides_supports` 4 -> 0, trunk joins 9 -> 16, 5 of 6 attempts kept, 20.9 -> 25.3 s, unroutable 2 -> 2, validation passes both. Dome 30 x 20 x 24 (165 contacts): anchors 5 -> 4 (`collides_supports` stays 2, `too_many_bends` 3 -> 2), 14 attempts, 1 kept, 70.9 -> 81.5 s, unroutable 21, passes both. `overhang_bracket`: anchors 1 -> 0 (`too_many_bends`), 119 -> 153 s, 1 of 1 kept, validation fails both ways. Dome 20 x 16 x 30, `drained_cup`, `torus`: no anchor to recover, 6, 0 and 0 attempts, 0 kept, +1 s. No fixture got worse; routed counts and unroutable are unchanged everywhere. The setting stays off; the decision to turn it on is the maintainers'.

**Progress (2026-12-03, 0.7.0).** Done: `support.unfence_plate_routes` is now on by default, since the measurements above show no fixture got worse and anchors fell where a fence was the cause. The anatomical model class keeps it off (`config.py` model-class overlay), because on CT parts it rarely helps and costs routing time (129 attempts, 4 kept on the slab). A file that stored the key keeps its value (a 0.6.4 or later project stores it as off); a file with no stored key takes the new default. Tests in `tests/test_plate_routing.py`.

**Where.** `src/voxelmill/supports.py` (`route_contacts`), `src/voxelmill/support_routing.py`

### VM-121 -- Plate-route A* is GIL-bound

Ease 2 | Benefit 2 | Confidence: sure | Status: open

**Problem.** The multi-segment A* runs in threads but is bound by the GIL, so extra workers do not speed it up. `last_resort` took 82 to 89 s against 47 s for `allow` on a 131 k face model with 1752 contacts (about 30 s of it the full-resolution commit).

**Fix.** Measure a native A* or process-based search before changing it; results must stay identical regardless of worker count.

**Where.** `src/voxelmill/support_routing.py` (`search_all`), `docs/performance.md`

### VM-122 -- The exact union of a 20 M face part needs 23 GiB

Ease 2 | Benefit 3 | Confidence: sure | Status: done

**Problem.** A 19.9 M face valid solid builds the exact union and peaks at 22.7 GiB (547 s `prepare`), while the real half-skulls, which use far less memory, probably take the raster union path (not checked).

**Fix.** Measure where the union's memory goes, or fall back to the raster union above a face count. A 32 GiB machine is the practical limit today.

**Where.** `src/voxelmill/assembly.py`, `tests/test_samples.py`, `docs/performance.md`

**Done (0.6.4).** New setting `assembly.exact_union_max_faces` (advanced, default 0 = no limit, so default output is unchanged). An assembly (model plus supports plus raft) above it takes the raster union; `stages.assembly.exact_union_skipped` records the reason, face count, limit and what was skipped, and the validation carries the `exact_union_unavailable` warning. With `assembly.union = exact` it is refused instead. `seal_voids` still runs (on the model solid); `support_void_policy = fill` and the post-union cleanup do not; `supported.stl` is a triangle soup; `--components` STLs are unaffected. Measured whole `prepare`, exact against raster, peak RSS: 0.5 M faces 1.75 / 1.05 GiB, 1 M 2.04 / 1.23, 2 M 3.15 / 1.58, raster only 3 M 1.93 and 4 M 2.27 GiB. Fits: exact 0.9 GiB + 1.11 GiB per M faces (20 M: 23 GiB, so the 22.7 GiB figure is on the curve), raster 0.88 GiB + 0.345 GiB per M (20 M: 7.7 GiB). Recommended for a 32 GiB machine: 12 000 000 (documented, not set by the anatomical class). The CT half skulls already take the raster union (`stages.assembly.union = raster` on the 23.9 M triangle pre-op half skull). Confirmation run: the raster path at 20.3 M faces peaked at 9.23 GiB (374 s), 20 % above the extrapolated 7.7 GiB. Tests: `tests/test_assembly.py`, `tests/test_settings_schema.py`.

### VM-123 -- A GUI re-save drops the supports store

Ease 3 | Benefit 3 | Confidence: sure | Status: done

**Problem.** The editor does not carry the support store, so saving a project from it drops `supports/solids.npz`, and `reslice` then prepares the plate again instead of reusing the supports.

**Fix.** Keep the store in the editor's document, or write it from the last `prepare` result.

**Where.** `src/voxelmill/gui/document.py`, `src/voxelmill/project.py`

**Done (0.6.4).** The editor keeps the support store (arrays, metadata, the saved support graph and the saved placement) of an opened project and writes it back on save. Any edit that invalidates supports drops it, so a stale store is never saved; setting changes drop it too, since the editor cannot tell which settings matter. The editor does not write a store from its own plan, which lacks the raft top and model bottom and differs from `prepare`'s. `tests/test_document_support_store.py` covers it.

### VM-124 -- `reslice` skips the advisory checks `prepare` runs

Ease 4 | Benefit 2 | Confidence: sure | Status: done

**Problem.** `reslice` does not run the advisory checks `prepare` runs (peel, overhang and the like), so a resliced file has fewer warnings than the original.

**Fix.** Run `pipeline._advisory_checks` on the resliced plate and put the result in the report.

**Where.** `src/voxelmill/reslice.py`, `src/voxelmill/pipeline.py`

**Done (0.6.4).** `reslice` now runs `pipeline._advisory_checks` (after `apply_support_validation`) on the resliced plate, through a new `advisory` callback in `goo.slice_stl` that replaces the slice's own unattributed drainage pass. Both `_from_stored` and `_reroute` use it; `prepare` gained an `on_run` hook so the rerouted path can reach its plan and assembly. The report's `validation` now carries the support, overhang, drainage, collision and void-attribution checks, diagnostics and metrics, plus `support_graph` and `stages`, and `warned` and the exit code follow the same pass/fail rule as `prepare`. A stored-supports reslice takes the routing metrics and plan diagnostics from the project, because the correction plan only measures its own contacts. `reslice` takes `overhang_check`, `drainage` and `track_voids`, and the CLI gained `--no-drainage`, `--no-void-analysis` and `--no-overhang-check`. GOO and STL bytes are unchanged for a plate that passes. Tests: `tests/test_reslice_advisory.py`.

### VM-125 -- No hover tooltip on a model anchor

Ease 4 | Benefit 1 | Confidence: sure | Status: done

**Problem.** The anchor-colouring overlay shows a reason by colour only; the viewport can find the reason of the nearest anchor but no tooltip uses it.

**Fix.** Show the reason, the contact and the failure of each routing level on hover.

**Where.** `src/voxelmill/gui/viewport.py`, `src/voxelmill/gui/window.py`

**Done (0.6.4).** With the anchor overlay on, hovering within 12 pixels of an anchor ball shows a tooltip with the reason in words, the contact id and its X, Y, Z in mm, and each routing level that failed and why (multi-segment route, trunk join, tip), read from the plan's `model_anchors` metric. The metric is capped, so an anchor past the cap shows no level lines. The hover projects the anchor points with the camera matrix instead of picking, and is throttled to one lookup per 30 ms. The tooltip hides when the cursor leaves the view or the overlay is switched off. `tests/test_gui_keepouts_anchors.py` covers the text and the hover handler.

### VM-126 -- Lift the PySide6 `<6.12` cap

Ease 5 | Benefit 3 | Confidence: sure | Status: done

**Problem.** The `gui` extra excluded every PySide6 release from 6.12.0 on, so the editor could not take upstream fixes or security releases.

**Fix.** Lift the cap when a release newer than 6.12.0 survives a repro of 300 emits of a bare `Signal(int)` and the GUI tests.

**Done (0.7.1).** PySide6 6.12.1 passes the 9000-emit repro and the GUI suite. The `gui` extra is `PySide6>=6.6,!=6.12.0,<7`; `docs/packaging.md`, `docs/platforms.md` and `docs/troubleshooting.md` follow.

**Where.** `pyproject.toml`, `.github/workflows/ci.yml`

### VM-127 -- `plate_reachable_but_anchored` is always 0

Ease 3 | Benefit 2 | Confidence: sure | Status: done

**Problem.** `metrics.supports.plate_reachable_but_anchored` exists when the policy is not `allow`, but the router never sets it, so it is always 0 and reads as evidence that no anchor could have been avoided.

**Fix.** It now counts the anchors with reason `collides_supports` or `budget`, the two reasons for which a plate route past the model exists (`tests/test_plate_routing.py`).

**Where.** `src/voxelmill/supports.py` (`route_contacts` metrics)

### VM-128 -- Plate routes whose pillars cross the edge clearance fail the plate fit

Ease 4 | Benefit 4 | Confidence: sure | Status: done

**Problem.** The multi-segment search accepted a plate foot whose centre lay inside the build area minus `edge_clearance_mm` while its pillar crossed that limit. Raft autofit never trims a foot circle, so the CT-derived pilot (edge clearance 0.5 mm) failed `plate_fit` with `no_feasible_placement`: three feet at |y| = 38.32 mm against a 38.38 mm limit, and elbows higher up stood in the band at |y| = 38.88 mm, because the lattice spanned the whole build area. Found after the v0.6.2 tag; fixed in 0.6.3.

**Fix.** The lattice is clipped to the build area minus the edge clearance minus the pillar radius, and `verify_route` refuses any route point whose own pillar crosses the limit (`out_of_lcd`), which triggers the re-search. Braces already checked their feet this way. Tested in `tests/test_plate_routing.py`.

**Where.** `src/voxelmill/support_routing.py` (`RouteLattice`), `src/voxelmill/supports.py` (`verify_route`)

### VM-129 -- Plate routes landing on a diagonal push the union below the plate

Ease 4 | Benefit 4 | Confidence: sure | Status: done

**Problem.** A multi-segment route could reach the plate on an inclined leg. Its cylinder's tilted end disc reached up to the pillar radius below z = 0, so the supported union left the build volume and `plate_fit` failed with `no_feasible_placement` even on a small part: the overhang bracket under `--model-class anatomical` reached z = -0.318 mm in the published v0.6.2 assets on Linux and macOS. Found after the v0.6.2 tag; fixed in 0.6.3.

**Fix.** `support_routing.plant_foot` ends every plate route on a vertical foot: the inclined leg stops one pillar radius above the plate. It is applied before verification. The bracket now exports. Tested in `tests/test_plate_routing.py`.

**Where.** `src/voxelmill/support_routing.py` (`plant_foot`), `src/voxelmill/supports.py` (plate-route commit)

### VM-131 -- Clear paint from the command line and across the whole plate

Ease 4 | Benefit 4 | Confidence: sure | Status: done

**Problem.** Blocked paint keeps contacts and model anchors off the painted faces in every model class. Paint stored in a `.voxmil` project was reused by every later `prepare`, and the command line had no way to drop it short of writing an empty paint file. The editor cleared paint only one part at a time.

**Fix.** `prepare --clear-paint {all,blocked,enforced}` drops that kind from the project's paint or the `--paint` file before preparing, and `--project` saves the cleared result. The kind is a required value, so a flag written before the input path cannot take the path as its value. The editor has **Clear all paint on the plate**, one undo step. Paint keeps applying in every model class (a decision made for 0.6.3). Tested in `tests/test_paint_clear.py` and `tests/test_gui_paint.py`.

**Where.** `src/voxelmill/paint.py` (`without_paint`), `src/voxelmill/cli.py` (`prepare`), `src/voxelmill/gui/window.py`

### VM-134 -- display_model thresholds agreed for CT parts

Ease 4 | Benefit 4 | Confidence: sure | Status: done

**Problem.** `--model-class anatomical` runs exited 2 on findings the print-job pipeline accepts for CT-derived parts. The profile did not cover the island check at all, nor `overlap`, which failed on every job with an island. Drainage failed whenever the sealed volume at the coarse drainage pitch (22.9 mm3 on the ear slab) passed `void_max_total_mm3`, although the printer-pitch enclosed volume was 0.03 mm3. A fixed count of 25 unroutable contacts failed parts whose final raster had no actionable island.

**Fix.** Under `display_model`: `raster_connectivity` fails only on an island of at least `support.island_min_area_mm2`, or of at least `island_near_base_area_mm2` within `island_near_base_mm` of the model base, outside blocked paint and contact keep-outs, the thresholds and exemptions island correction uses. Two more exemptions were agreed afterwards: an island within the removal radius of a removed contact (`removed_contact`), and an island whose correction contact was unroutable only because blocked paint or a keep-out refused a route that fit (`route_blocked_by_protection`). The second reads `metrics.supports.unroutable_records`, a new per-contact list (reason, and the refusing region where there is one) that `route_contacts` keeps only under `display_model`; today a model anchor that fit but lands in a protected region (`anchor_rejected:keepout`) is the recorded case. Only blocked paint and keep-outs in mode `anchors` or `both` refuse routes, so a `contacts` or `fine_tip` keep-out (pillars beside it allowed) never triggers it; no new region flag was needed. Smaller and exempt islands become warnings. Every named island is listed with position, layer, area and tag, with counts per tag and of any omitted. An island the analysis did not name still fails, and the layer analysis keeps 4000 island diagnostics instead of 128 under this profile. `prepare` and `reslice` flag islands in paint or keep-outs and give the lowest model point as the base (`metrics.island_exemptions`); a plain file uses the lowest lit layer. `overlap` is the same per-layer test as `raster_connectivity` (a component with fewer than `min_overlap_pixels` on the layer below), not a part or component overlap, so it takes the island result. Drainage fails only if `drainage_min_opening_mm2` is above 0; pockets are listed with position, opening and volume. `support_routes` passes while the island check passes; `max_unroutable` adds a count limit, and the new value -1 means none. The anatomical overlay adds `void_max_total_mm3 = 5`, `drainage_min_opening_mm2 = 0`, `max_unroutable = -1` and `min_support_coverage = 0`. Strict and the mechanical class are unchanged.

**Done (0.6.4).** Re-applied to the saved `prepare` reports of the pipeline's `_005` jobs (run with `--model-class mechanical`, so island correction ran with the mechanical thresholds): the seven 0.6.2 lab plates go from exit 2 to 0. The 0.6.2 ear slab stays at 2 on 6 islands of 0.030 to 0.227 mm2, 1.6 to 17 mm from the nearest blocked paint mark and at least 5 mm from every removed contact; 55 of its 63 islands are in paint and 2 are below the thresholds. Each of the 6 has an unroutable island contact on it, but the 0.6.2 report keeps only reason counts, so whether paint refused their anchors needs a fresh run. A ray cast down the saved model lands in blocked paint for 5 of them; the sixth (0.030 mm2) lands 24 mm from any mark. On a synthetic shelf over a block whose top is painted blocked, a fresh `prepare` records 23 contacts refused by the paint and passes with the shelf island tagged `route_blocked_by_protection`; strict still fails it. Of the 0.6.1 jobs, `labplate_1x_1`, `3x_2` and `5x_2` go to 0; the rest stay at 2 on `plate_fit` (0.6.1 raft overshoot), on 1 to 4 actionable islands, or, on the four half skulls, on 450 to 1607 islands the 0.6.1 report never named. Tests in `tests/test_display_model_rules.py`.

**Fresh run (2026-11-30).** A 0.6.4 `prepare` of the ear slab with `--model-class anatomical`, the pipeline's paint and removed contacts (22.5 min, 5.8 GiB): 218 islands named, 54 `in_blocked`, 162 `below_threshold`, 2 actionable (0.037 mm2 at (21.30, -9.91, 35.43) and 0.030 mm2 at (23.71, -11.60, 38.53)), down from 6. It also failed `enclosed_voids` at 5.81 mm3 against the 5 mm3 limit first set here, so the anatomical class now sets `validation.void_max_total_mm3 = -1` (no limit), as the pipeline asked: sealed cells are listed, never a failure. Routing on that run: 2362 contacts, 91 failed, `anchorable_but_unroutable` 0.

**Where.** `src/voxelmill/validation_profile.py` (`mark_island_exemptions`, evaluators), `src/voxelmill/validation.py` (`analyze_layers`), `src/voxelmill/pipeline.py` (`_mark_island_exemptions`), `src/voxelmill/reslice.py`, `src/voxelmill/config.py`, `docs/anatomical-models.md`

### VM-142 -- GOO files bind the plate: per-layer motion with 0.05 mm placeholders

Ease 5 | Benefit 5 | Confidence: sure | Status: done

**Problem.** Every GOO from 0.6.4 and older wrote `per_layer_settings = 1`, the format's advanced mode in which the firmware obeys each layer record's motion, and every record said lift = retract = 0.05 mm at 0.05 mm/min (CHITUBOX's placeholders, copied into `mars5-ultra.ptr`). On the Mars 5 Ultra the vat tilted and the plate never lifted clear of the film. CHITUBOX 2.3.1 writes 0 and the printer runs its own tilt release (fast or slow mode, set on its touchscreen). Smaller differences from CHITUBOX: `grayscale_level` was 0 at antialias level 1 (CHITUBOX 1), and the transition exposures ramped linearly instead of by CHITUBOX's step.

**Fix.** `printer.goo_motion_mode` (`printer` default writes 0; `per_layer` writes 1 and is refused with `goo_motion` unless every lift height is at least 1 mm and every lift and retract speed at least 10 mm/min). `grayscale_level` is always 1. `process.transition_curve` and `printer.transition_curve` (`linear` default, `chitubox`): the step is `(bottom - normal) / (bottom_layers + transition_layers + 1)`, and `mars5-ultra.ptr` selects `chitubox` through the printer key because a printer profile cannot set process keys. `verify` has a `goo_motion` check: fail for per-layer motion that cannot lift, warn for `grayscale_level` 0. `voxelmill goo-fix IN -o OUT` writes a repaired copy (header flag, grayscale and each `pause_position_z`; image data, checksums and exposures untouched; refuses the input and hard links to it). `scripts/goo_diff.py` is a streaming diff of two GOO files. The CTB writer has no equivalent mode flag (it always writes per-layer lift values) and is unchanged. `docs/goo-header-fix.md` explains the repair.

**Done (0.6.5).** The 0.6.4 file `half_postop_R.goo` (247 MB, 1494 layers) fails `verify` with `goo_motion` (6 header values and all 1494 layers under the limits) and warns `grayscale_level`; the check takes the file's normal verify pass (2 min 13 s with another job running, 0.6 GiB). A Mars 5 Ultra header and the first, bottom, transition and first normal layer records written by VoxelMill match a fixture taken from a CHITUBOX GOO (5 bottom, 7 transition layers: 32.558, 30.115, 27.673, 25.231, 22.788, 20.346, 17.904 s). On synthetic old-style files `goo-fix` changes only the two header bytes and the layer `pause_position_z` bytes, with identical image blobs and IoU 1.0 on every layer. Equivalence: the 18 scenarios differ from the goldens only by the three new settings keys echoed in the prepare reports; slice reports match. Tests in `tests/test_goo_fix.py`, `tests/test_config.py`.

**Where.** `src/voxelmill/goo.py` (`per_layer_flag`, `motion_problems`, `goo_motion_check`, `header_from_settings`, `verify_goo`), `src/voxelmill/goo_fix.py`, `src/voxelmill/config.py` (`layer_exposure`, `effective_transition_curve`), `src/voxelmill/settings_schema.py`, `src/voxelmill/cli.py` (`cmd_goo_fix`), `profiles/mars5-ultra.ptr`, `scripts/goo_diff.py`, `docs/goo-header-fix.md`, `docs/goo-format.md`

### VM-144 -- Raster edges sit half a pixel off CHITUBOX

Ease 4 | Benefit 2 | Confidence: likely | Status: done

**Problem.** The same supported 20 mm cube, sliced at 0.05 mm on the Mars 5 Ultra by VoxelMill and by CHITUBOX 2.3.1, gives 1112 × 1112 lit pixels against 1111 × 1111, with a constant half-pixel offset between the two masks (mean IoU 0.988). On the ear slab the lit counts agree to within about 100 pixels in 13 M per layer, and IoU is about 0.999 once shifted. That is 18 µm on one edge, well under the printer's accuracy, but it makes `goo_diff` image comparisons noisier than they need to be.

**Next.** Find which convention CHITUBOX uses (pixel centre inside the polygon, or edges on pixel boundaries with the panel centred on a pixel edge) and match it, behind a check that the mechanical goldens move only by that offset.

**Where.** `src/voxelmill/raster.py`, `native/raster.cpp`; `scripts/goo_diff.py --images` measures it.

**Progress (2026-12-03).** Done. Measured on CHITUBOX Basic 2.3.1 (Mars 5 Ultra, 0.05 mm, no anti-aliasing) with a 20 x 12.3 mm box centred on the origin (edges 555.56 and 341.67 px from the panel centre) and two sets of boxes at 20 different sub-pixel phases. CHITUBOX also samples each pixel at its centre, so `native/raster.cpp` is unchanged and needs no rebuild. What differs is the lattice: CHITUBOX lands the part's bounding box on the pixel lattice (left edge rounded down, top row edge rounded up), which moves a part by 0 to 1 px toward -x and +y of its true place, -0.5 px and +0.5 px on average. The box: CHITUBOX 1111 x 683 lit pixels (columns 3704..4814, rows 1819..2501), VoxelMill 0.6.6 1112 x 684; `goo_diff --images` (extended with a position report) gave centroid dx +0.500, dy -0.500, IoU 0.99764. New setting `printer.raster_phase_px` (default `[-0.5, 0.5]`, image axes, range -1..1) moves every grid's origin through `raster.plate_origin` (a mirrored axis flips the sign in mask axes), so supports, island scans, assembly, the clip measurement, the verification, the layer view and the written raster share one lattice. After: the box is pixel-identical to the CHITUBOX layer (0 px offset, IoU 1.0, centroid and edge shifts 0.000). The shift is the mean of CHITUBOX's per-part rounding, so a part is off CHITUBOX by a residual uniform in +-0.5 px and zero on average (the 38-box set: IoU 0.989, its bounding box rounded by -0.38 and +1.0 px). Exact per-part rounding was not done: it needs the bounding box of the final supported mesh before the first pass, and the earlier passes would then sit on a different lattice. Saved projects: a settings tree saved before the key migrates to `[0, 0]` (`versioning.fill_settings_v1_gaps`), so it re-slices and replays its truncation seeds on its old pixels; a plan carries `metrics.raster_phase_px`, and replaying one on another phase sets `raster_phase_mismatch` and `raster_phase_note` (also in `islands.truncation`). Tests: `tests/test_raster_phase.py` (symmetry, exact shift in all four mirror cases, mirror-independent image, the CHITUBOX box reference `tests/data/chitubox_box_20x12.3.npz`, migration, validation, replay notes). Docs: `docs/algorithms.md`, `docs/configuration.md`, `docs/goo-format.md`. Goldens (`scripts/equivalence.py --jobs 4`, not updated): against a run with `raster_phase_px=[0,0]` the phase changes only pixel-derived fields (layer blob hashes, raster and resin volume, exposed pixels, crop origin and grid size by 1 px, the void, drainage and peel counts computed from pixels, and the new `settings.printer.raster_phase_px`); no support, mesh or bounds field moves. The goldens were already stale from the base undercut commit, so all 18 scenarios differ with or without the phase. Suite: tests that place edges on pixel boundaries (`test_goo.py`, `test_goo_header_mirror.py`, `test_pipeline_truncation.py`, `test_support_stubs.py`) pin the exact lattice.

### VM-145 -- Islands that cannot print stay in the file: support or truncate each one

Ease 2 | Benefit 5 | Confidence: sure | Status: done (0.6.6)

**Problem.** An island never prints in resin; it sticks to the film or falls into the vat. Island correction only added supports, and whatever it could not reach stayed in the GOO (33 islands on the 0.6.5 half skull). CT parts have many tiny islands on the wavy midline interface that cannot print faithfully anyway, and keep-outs forbid supports there.

**Fix.** `island_handling` (`off` / `physical` / `keepout`) decides per island. `island_truncation.IslandTracker` follows each island upward until it joins supported material (depth, volume, footprint, thickest-point width); `IslandPolicy` classifies it; island correction withholds contacts from islands to be truncated; the final plan is applied to the raster that is validated, written and verified. Truncation STLs, a truncated mesh and the report records show what was removed. On the half skull (0.05 mm, the print job's paint and removed contacts, grid raft) 910 islands were removed (11.97 mm³), the deep keep-out islands were supported with 68 anchors on painted surfaces (`keepout_override_anchors`), and no island was left, against 33 in 0.6.5; model anchors fell from 1018 to 897.

**Where.** `src/voxelmill/island_truncation.py`, `island_guard.py`, `supports.py` (`_screen_island_births`), `goo.py` (`slice_stl`), `pipeline.py`, `reslice.py`, `truncation_mesh.py`.

### VM-146 -- User-editable presets of every kind, model classes included

Ease 3 | Benefit 4 | Confidence: sure | Status: done (0.6.6)

**Problem.** Only built-in support and process presets were listed; user presets were loose JSON files, and model classes were hard-coded.

**Fix.** `preset_store.py` layers `VOXELMILL_PROFILE_PATH`, the user folder (`~/.config/voxelmill/presets/<kind>/`), a read-only project layer and the built-ins for support, process, island and model-class presets. A user copy shadows a built-in and deleting it resets. `voxelmill preset` and Configuration > Presets... edit them; projects embed the user model class they use.

**Where.** `src/voxelmill/preset_store.py`, `presets.py`, `config.py`, `cli.py` (`cmd_preset`), `gui/presets_dialog.py`.

### VM-147 -- Show what island truncation removed

Ease 3 | Benefit 4 | Confidence: sure | Status: done (0.6.6)

**Fix.** `--truncation-stl` (blocks or smoothed, optionally one file per reason) on prepare, slice and reslice; Verification > Show Island Truncations... in the editor opens `gui/truncation_view.py`, with the original part at adjustable transparency (75 % by default).

### VM-148 -- Plain `slice` decides islands without the keep-out context

Ease 3 | Benefit 2 | Confidence: sure | Status: done

**Problem.** `slice` of a prepared STL has no paint, keep-outs or removed contacts, so it classifies keep-out islands as ordinary ones; a keep-out island over the volume cap can be kept where `prepare` removed it.

**Workaround.** `slice --truncation-plan REPORT|PROJECT` replays prepare's decisions, and `reslice` of the project decides with the full context.

**Next.** Carry the keep-out context in the prepare report, or warn when `slice` runs an active policy without a plan.

**Fix.** `prepare` records its keep-out context in the report (`islands.context`: blocked paint, mesh keep-outs with the placement matrix, removed contacts, spacing). `slice --island-context REPORT.json` decides with it under the run's `island_handling` settings (`IslandPolicy.from_context`). A plain `slice` with an active policy and no plan or context now adds the warning `island_context_missing` (report and stderr) when an island was kept, failed or truncated as `remaining`, and the record carries `keepout_context`. `--truncation-plan` and `--island-context` are exclusive.

**Progress (2026-12-03).** Done. Tests: `tests/test_slice_island_context.py`.

### VM-149 -- The editor does not restore a project's truncation plan on open

Ease 4 | Benefit 2 | Confidence: sure | Status: done

**Problem.** A project saved after validation stores `island_truncation`, but `Document.load` does not restore it, so Show Island Truncations... stays disabled until the next Validate, and a re-save before validating drops the stored plan.

**Where.** `src/voxelmill/gui/document.py`.

**Progress (2026-12-03).** `Document.load` now parses the stored plan (seeds and decisions) into `derived.truncation` with no grid; an unreadable plan is dropped. `open_project` refreshes the menu action and the summary line, so Show Island Truncations... is enabled on open, a re-save keeps the plan, and exports and reslices pass it to the existing replay path. Because a stored plan has no pixels, Show Island Truncations... first replays it by seed on the rebuilt assembly (`services.replay_truncation`, one export-and-reslice job) and then draws it. Any edit still drops the plan. Tests: `tests/test_gui_view_toggles.py`.

### VM-150 -- A keep-out override contact that finds no route has no fallback besides the volume cap

Ease 2 | Benefit 3 | Confidence: likely | Status: done

**Problem.** On half_postop_L (0.6.6, anatomical class), a 3.58 mm³ keep-out island 3.9 mm tall (z 36.1 to 39.9 mm, midline cut) got a fine-tip override contact. Every one of the 10 passes failed to route it (`branch_exhausted`). It then fell to `remaining`. Being over the 2 mm³ cap, it was kept, and `verify` failed the file. Raising `island_handling.remaining_max_volume_mm3` to 4 removed it. The ear slab shows the same case under 0.6.6 defaults: a painted keep-out island 2.1 mm deep, 2.09 mm³, kept as `over_volume_cap`.

**Ideas.** Retry the override contact at other birth pixels of the same island, or with a model anchor regardless of `model_anchor_policy`. Alternatively, report the island with a prompt to raise the cap or support it by hand.

**Where.** `src/voxelmill/island_guard.py`, `src/voxelmill/supports.py`.

**Fix.** Two settings, `island_handling.keepout_fallback_passes` (2) and `keepout_fallback_max_volume_mm3` (4.0, the value approved for half_postop_L). After the island passes, the guard gives each override island that is still there contacts at its other birth positions, up to `keepout_fallback_passes` extra full-scan passes. A still-unrouted override island is then truncated when its volume is at most `keepout_fallback_max_volume_mm3` (flag `keepout_fallback`, warning `island_keepout_fallback`), even past `remaining_max_volume_mm3`; a larger one is kept with `over_volume_cap` and `keepout_unroutable`, and the warning `island_keepout_unroutable` names the setting to raise. Settings that forbid a route are respected: `keepout_override_anchors=false` and `model_anchor_policy` are never overridden, and an ordinary remaining island is untouched. With the defaults, both cases in the Problem (3.58 mm3 and 2.09 mm3) are truncated instead of kept.

**Progress (2026-12-03).** Done on a synthetic two-prong case (anchors refused, one birth below `island_min_area_mm2`); not rerun on half_postop_L. The retry helps only islands with more than one birth that the passes did not use; the truncation within the limit is what resolves the case in the Problem. Tests: `tests/test_keepout_fallback.py`.

### VM-151 -- A reslice can end with an empty layer

Ease 4 | Benefit 1 | Confidence: sure | Status: done

**Problem.** The half skulls resliced to 0.03 mm have 2498 layers, and the last one (z 74.94 mm) has no lit pixels. CHITUBOX, slicing the same supported STL, writes 2497. The layer count comes from the mesh top rounded up to whole layers, but the raster is sampled at mid-layer, which lies above the mesh top. The printer exposes one blank layer at the end; nothing prints wrong.

**Ideas.** Drop trailing layers with no lit pixels before writing, and report the count.

**Where.** `src/voxelmill/goo.py` (layer count in `slice_stl`), `src/voxelmill/reslice.py`.

**Fix.** `raster.layers_for_top` counts the mid-layer samples at or below the mesh top (a sample on the top is kept, at least one layer for a part with height) and replaces `ceil(top / h)` in the raster stream, the assembly raster, `goo._check_export_bounds` and the clip measurement, the island scans and prepare's `layers_at_current_height`. A slice, reslice or prepare therefore ends on its last lit layer, and the GOO layer count and total height follow. The raft snap in `reslice.snap_to_grid` is unchanged (a raft top is rounded up on purpose).

**Progress (2026-12-03).** Done. Failing first: a 0.43 mm part at 0.1 mm layers wrote 5 layers, the last blank (`tests/test_slice_last_layer.py`); the `tests/test_goo.py` cube (0.4 mm) now writes 4 layers instead of 5. Not rerun on the half skulls (2498 to 2497 expected). The editor's layer slider and `gui/services.py` still count with `ceil` (preview only).

### VM-152 -- Implement the reserved repair settings and enforce output_formats

Ease 3 | Benefit 4 | Confidence: sure | Status: done

**Problem.** Three settings were declared but did nothing. `repair.remove_tiny_features` and `repair.auto_drain_holes` were reserved: settings validation rejected `true`. `printer.output_formats` was stored and documented but never read, so a printer profile could not stop an export in a format it does not take. Before 1.0 no setting may be half-implemented.

**Fix.** `printer.output_formats` is validated against the known formats (`goo`, `ctb`, no duplicates) and enforced by `formats.require_output_format` in `slice_stl` (so `slice`, `reslice` and batch), `convert_slices` (`convert`) and the editor's export: an unlisted format stops with `output_format_unsupported`, naming the printer and the allowed formats, before any work or output file. The shipped Mars 5 Ultra stays `["goo"]`: its own format is GOO and the only reference files are GOO; a printer that takes CTB lists it. `repair.remove_tiny_features` drops shells below `repair.tiny_feature_max_volume_mm3` (default 0.5 mm3; optional `tiny_feature_max_extent_mm`), never the largest, and reports each removal. `repair.auto_drain_holes` drills a drain at the lowest and a vent at the highest point of every sealed model chamber along the shortest wall path within `drain_max_angle_deg`, avoiding keep-outs and blocked paint when possible, with diameters from `repair.drain_diameter_mm` / `vent_diameter_mm` (0 = the `hollow` values); every hole is reported. Both run in `repair.prepare_repaired_model` after repair and before hollowing and support planning (pipeline `_build_model`, the editor's model build, the `hollow` command).

**Where.** `src/voxelmill/repair.py`, `src/voxelmill/formats.py`, `src/voxelmill/config.py`, `src/voxelmill/settings_schema.py`, `src/voxelmill/goo.py`, `src/voxelmill/ctb.py`, `src/voxelmill/pipeline.py`, `src/voxelmill/gui/services.py`, `src/voxelmill/gui/window.py`; docs in `docs/configuration.md`, `docs/algorithms.md`, `docs/cli.md`.

**Progress (2026-12-03).** Implemented with tests in `tests/test_repair_steps.py` (tiny shells on and off with a report check, drain and vent positions at the cavity's lowest and highest points on a cube and a sphere, void check fail then pass, slanted shortest path, blocked-paint and keep-out avoidance and fallback, `seal_voids` interplay, hollow afterwards, end-to-end `prepare`, CLI and editor format refusal); the CTB tests now use a printer that lists `ctb`. Limits: the drain direction search is a fixed 15 degree fan, not a global shortest path; `calibrate` still writes GOO without consulting `output_formats`.

### VM-153 -- Base undercut pry lip: one signed `base_edge_slope_deg`, default -30

Ease 3 | Benefit 4 | Confidence: sure | Status: done

**Problem.** A print's base could not be pried off the plate with a scraper: the default walls were vertical, the optional taper widened the base toward the plate, and the plate raft had its own separate from-plate `raft_slope_deg` that other bases refused.

**Fix.** One signed `support.base_edge_slope_deg`, measured from vertical, shapes the outer perimeter of every added base including `plate`. Negative (default -30) undercuts: the top keeps the footprint and the plate contact shrinks by `thickness * tan(|angle|)` (0.577 mm on a 1 mm base); positive chamfers as before; 0 is vertical. Only the outer contour is undercut, so lattice openings and the inner sides of struts stay vertical. `support.raft_slope_deg` is removed. `support.base_min_foot_mm` (0 derives half the strut width or half the pad touch diameter) grows the top outward where the undercut would leave a perimeter strut or pad too narrow at the plate, and the base record reports it. Edge clearance, `_fit_pad`, `_autofit_to_envelope` and the placement reserve act on the widest outline. Schema 1 files migrate through `versioning._settings_v1_to_v2_base_slope` (old from-plate theta becomes `90 - theta`; absent keys keep the old vertical wall or 30 degree plate bevel), so old projects rebuild identical geometry.

**Where.** `src/voxelmill/bases.py`, `src/voxelmill/geometry.py` (`raft_from_feet`, `foot_growth_mm`, `_reserve`), `src/voxelmill/versioning.py`, `src/voxelmill/config.py`, `src/voxelmill/settings_schema.py`, `src/voxelmill/presets.py`

**Progress (2026-12-03).** Implemented with tests in `tests/test_undercut_base.py` (every base type at -30, +30 and 0; lip size; holes identical on every layer; minimum foot; edge trimming; a prepare-and-slice run on `cube.stl` checking the validation verdicts match a vertical wall and the layer-0 outline sits 0.577 mm (plus or minus one pixel) inside the last base layer) and `tests/test_base_slope_migration.py` (volumes of migrated schema-1 bases equal the pre-change code's). Brace feet build through the same `build_base`, so they follow the setting. An undercut base costs about 20 to 30 ms per `build_base` call against under 1 ms for a vertical one; a brace search that tries many base feet pays for it.

### VM-138 -- `last_resort` leaves contacts unroutable that `allow` anchors

Ease 3 | Benefit 5 | Confidence: sure | Status: done

**Problem.** A 23.9 M-triangle half skull on 0.6.2 (mechanical class, `last_resort`, `chitubox-mars5`, 10 island passes) ended with 1059 failed contacts against 100 under 0.6.1 `allow`, and 2877 anchors against about 2429. Deferred contacts were weighed for an anchor only after every simple route, plate route and reserved tip, which then blocked their connector, tip or gap.

**Fix.** Under `last_resort` a contact with no simple route gets the anchor `allow` would give it, decided at the same point in contact order, and it is emitted at once as a provisional anchor (tip, shaft and connector in place). The plate levels run later with that anchor taken out of the indexes; a plate route, trunk link or unfenced route that verifies replaces it, and otherwise it is put back. The lattice treats the nodes only the contact's own anchor blocks as part of its tip zone. With the default `part_to_part_avoidance` of 1 the simple routes are the same as under `allow`, so no contact `allow` anchors can end unroutable. `anchorable_but_unroutable` counts any that would (0), and `plate_routing` reports `anchors_reserved`, `anchors_released` and `anchors_kept`.

**Done (0.6.4).** Slab cache (2295 contacts, anatomical settings, 8 workers), compared contact by contact with `allow` (885 anchors, 470 unroutable): HEAD `last_resort` left 12 contacts unroutable that `allow` anchors (788 anchors, 453 unroutable); now 0 (787 anchors, 454 unroutable; 540 anchors held, 37 replaced by plate levels, 503 kept). One contact is unroutable that `allow` routes: deferred stubs try a shaft join before a stub outside `allow`. Routing took 259 s against 221 s for HEAD on the same load. `allow` output is unchanged. Tests in `tests/test_plate_routing.py` (`test_last_resort_never_leaves_unroutable_a_contact_allow_anchors`).

**Half skull rerun (0.6.4, 2026-11-30).** The same job as the 0.6.2 run (23.9 M triangles, mechanical class, `last_resort`, `chitubox-mars5`, 10 passes, the ctscans paint and removed contacts): 1037 failed contacts against 1059, 2800 anchors against 2877, `anchorable_but_unroutable` 0, `plate_reachable_but_anchored` 412 against 914. Plate routing held 645 anchors, replaced 36 and kept 609; 1859 lattice routes found, 78 verified (VM-139).

**Where.** `src/voxelmill/supports.py` (`route_contacts`), `src/voxelmill/support_routing.py` (`search`, `release_nodes`)

### VM-139 -- Few lattice routes pass the full-resolution check

Ease 2 | Benefit 3 | Confidence: sure | Status: partial

**Problem.** On the half skull's last pass 1575 of 4727 deferred contacts got a lattice route and only 86 verified (1821 `blocked_by_model` and 541 `collides_supports` verification failures). On the slab cache it is 299 found and 33 verified.

**Measured (0.6.4).** A model margin on the lattice (`support_routing.MODEL_MARGIN_CELLS`, extra clearance in cells before a node counts as free) makes it more conservative but finds fewer routes that verify. Slab cache, found / verified / anchors: margin 0: 299 / 33 / 787; 0.5: 244 / 25 / 791; 1: 144 / 19 / 794; 2: 59 / 11 / 799. The margin stays 0. Where the check fails: on the slab all 438 `blocked_by_model` verification failures are on the first segment, the one leaving the tip base, and 351 of them pass with zero clearance. The lattice lets a route start inside the contact's tip zone, where it does not test the model, so the first segment can run closer than `support_clearance_mm` to the surface it supports. Next: test the model along the first segment on the lattice too (outside the tip column itself), or repair that segment locally, for example with a short vertical drop before it, instead of re-searching.

**Further finding (2026-11-30, unfinished).** Some first-segment failures are contacts whose full plate tip itself crosses a shelf of the model under the contact: the column between the contact and its tip base holds material, which neither the lattice nor the route check sees, because both treat the tip column as the contact's own. A started fix (skip the plate search for those contacts, and test the first segment against what the tip base touches instead of excluding the tip column) was not finished or measured. Confirmed on a fresh ear-slab run of 0.6.4: 1325 deferred, 348 found, 39 verified.

**Done (0.6.5).** Two of the started changes, finished. A deferred contact whose column holds model material between the contact and its full plate tip base is not searched (`plate_routing.plate_tip_in_model`): no plate level can build that tip, and a route found for it either failed its first segment or passed with the tip through the shelf. It goes on to its anchor, and its trunk link and unfencing are skipped with the reason `plate_tip_in_model`. The route check tests the first segment, the one leaving the tip base, without the tip column's exclusion: it fails only where a model cell within the shaft radius plus clearance of the segment is closer to the segment than to the tip base (`_leaves_tip_clear`), so the segment may leave a wall the tip base already stands beside but not run along or into one. Ear slab, first routing of the 0.6.5 measurement job (2295 contacts, mechanical class, `last_resort`, `chitubox-mars5`, the pipeline's paint and removed contacts), against the same code without the change: found 316 → 143 (683 contacts skipped as `plate_tip_in_model`), verified 33 → 50, `multi_segment` 33 → 50, model anchors 584 → 575, unroutable 669 → 659, `plate_reachable_but_anchored` 49 → 34 (15 of the 49 were these shelf contacts, now counted under `blocked_by_model`). The skip alone verifies 32; the first-segment rule gives the rest. `blocked_by_model` verification failures go 456 → 96. `allow` output is byte-identical (same graph hash on the slab; plate routes are checked only outside `allow`). Tried and not kept: cutting the lattice's tip zone off one cell under the tip base, so the lattice tests the model there too. It verified 52 on the slab but lost a route on a synthetic dome that the check accepts, because the lattice's squashed vertical clearance is stricter than the check. `tests/test_plate_routing.py` moves the pin of `test_a_plate_route_whose_full_tip_is_blocked_falls_back_to_the_anchor` out of the tip column, where the old test had the plate tip pass through it, and adds tests for both rules.

**Where.** `src/voxelmill/support_routing.py` (`RouteLattice`), `src/voxelmill/supports.py` (`verify_route`, `_leaves_tip_clear`)

### VM-141 -- A large project manifest loses the whole `prepare` report

Ease 5 | Benefit 4 | Confidence: sure | Status: done

**Problem.** A 23.9 M triangle CT half skull (8500 contacts) ran `prepare --project` for 1 h 55 min, wrote every STL, and then failed with `invalid_project: Project manifest exceeds 16 MiB limit`. The error ended the command before the report was written, so the run's evidence was lost. The manifest was indented JSON holding the support graph, the paint and the validation evidence.

**Fix (0.6.4).** The manifest is written as compact JSON, and readers accept up to 256 MiB. A project that still cannot be saved no longer discards the run: `prepare` writes its report with `project_error` (code, message) and exits 3. Tests: `tests/test_project.py` (an 18 MiB compact manifest saves and reopens; a refused save keeps the report and exits 3).

**Where.** `src/voxelmill/project.py` (`_encode`, `MAX_MANIFEST_BYTES`), `src/voxelmill/pipeline.py` (`prepare`), `src/voxelmill/cli.py` (`cmd_prepare`)

### VM-140 -- Island passes route the whole plate again

Ease 2 | Benefit 4 | Confidence: sure | Status: done

**Problem.** The half skull's `island_guard` stage took 18,004 s, of which the 9 scans took about 780 s: every pass routes all 7000 to 8500 contacts again, even a pass that adds one contact or none (passes 7 to 9 added 1, 0 and 0).

**Fix.** A pass that added no contact now reuses the previous plan and assembly instead of routing the same contacts again; routing is deterministic in its contacts, so the result is byte-identical. On the half skull that skips 2 of 9 routings (passes 8 and 9). Routing only the added contacts and their neighbours is not done: `route_contacts` keeps its state in the closure of one call, contact selection can re-thin the automatic contacts around new ones, and under `last_resort` the deferred phase runs after every simple route, so a pass is not a prefix of the next. It needs a resumable router, behind a setting, measured against a full re-route. Test in `tests/test_island_guard.py`.

**Measured (0.6.4, 2026-11-30).** The half skull rerun took 2 h 20 min against 5 h 21 min on 0.6.2: `island_guard` 7594 s against 18,004 s, `collision_audit` 263 s against 430 s. Peak RSS rose from 21.5 GiB to 24.6 GiB.

**Done (0.6.5).** `route_contacts` is now `SupportRouter.route_all` plus `finish`, with its state kept open; the plan is byte-identical (84 scene and settings combinations compared graph, solids, feet, raft, diagnostics and metrics, with and without tracking). With `support.island_incremental` (default on; false is the 0.6.4 full routing) `prepare`'s passes after the first call `IncrementalPlanner.extend`: the new contacts are screened as island contacts always were, an automatic contact within half a spacing of one is removed, each new contact is routed before the supports a full routing would place after it (everything but island births and earlier island contacts' simple routes), the set-aside supports within clearance of its new vertical, elbow or branch are routed again (up to 2 levels deep), contacts hanging from a moved host move with it, and the plate levels and stubs run for the contacts that need them. Trees, braces, base and report are built again from the routed state. A failed consistency check or an error falls back to a full routing of that pass and is listed. Per-pass `routing` records and `islands.routing` totals report contacts added, removed, moved, cascade depth and seconds. The editor and `reslice` still route in full.

Ear slab (`postop_R_slab_005`, mechanical class, `chitubox-mars5`, `last_resort`, 10 passes, the pipeline's paint and removed contacts, raster union; one run each, shared machine):

| | full (`false`) | incremental (default) |
| --- | --- | --- |
| wall time | 26 min 05 s | 21 min 35 s |
| `island_guard` | 1043 s | 732 s |
| routing passes (s) | 184, 204, 230, 261 | 243 (full), 189, 156 |
| contacts added / removed / moved | 251 / -- / -- | 200 / 50 / 25 (cascade depth 1) |
| contacts, unroutable | 2456, 661 | 2445, 665 |
| model anchors, `plate_reachable_but_anchored` | 712, 62 | 700, 82 |
| residual actionable islands | 61 | 65 |
| peak RSS | 15.1 GiB | 15.3 GiB |

An incremental pass routes its new contacts in under a second of routing on this plate (one added contact: 0.3 s, 5 supports moved); almost all of a pass is `_brace` on the whole plate, about 126 s on the slab's first routing (VM-143). The exact union of this assembly crashed manifold3d twice with the setting off (segmentation fault in `batch_boolean`, after the island search), so both runs used `assembly.exact_union_max_faces = 1000000`; `--memory-gib 16` ran out of address space in the raster union, so both used `--no-memory-limit`. Tests in `tests/test_island_incremental.py`.

**Where.** `src/voxelmill/island_guard.py` (`route_without_islands`)

### VM-143 -- Bracing dominates an island pass that routes only new contacts

Ease 3 | Benefit 3 | Confidence: sure | Status: done

**Problem.** With incremental island passes (VM-140) a pass on the ear slab routes its new contacts in under a second, but `SupportRouter.finish` braces the whole plate again: `_brace` took 126 s after the first routing of the 2295-contact slab cache against 103 s for the routing itself, and it runs again on every pass (`chitubox-mars5`, 4 mm brace spacing). It is now most of every pass. Profiled (with profiler overhead) after adding one contact: `drain` 213 s, of which `near_other` 68 s, `reciprocal` 63 s and 7.6 M `_cone_intersections` calls 53 s.

**Next.** Brace only around what changed and keep the rest (braces are deterministic in the pillars, but their order and pattern couple neighbours), or skip braces on the middle passes and brace once for the last scan, which must still see the braced plan.

**Progress (2026-12-03).** Done as the second option: `support.island_defer_bracing` (advanced, default on). Incremental passes build the plan with `SupportRouter.finish(brace=False)` (metric `braces_deferred`), and `route_without_islands` braces the final routed state once (`IncrementalPlanner.finish_bracing`) before a last full scan that reads the braced plan (pass record `braced: true`, `islands.routing.bracing_seconds`). Bracing is a greedy, order-coupled pass, so the final braces are exactly what bracing after every pass gives: STL byte-identical on three synthetic raised slabs with hanging cones (`chitubox-mars5`), same brace counts, candidates examined and feet in the test. Measured: one brace of a 1709-contact, 1990-brace raised slab (100 x 70 x 30 mm) takes 130 s; the first pass still braces (it is the plan `replan` returns), so a run with N incremental passes now braces 2 times instead of N + 1 (that slab had N = 1, so no saving: island guard 306 s eager against 301 s deferred); the ear slab with about 10 passes at about 126 s each should save the other N - 1). Costs one extra full island scan after a deferred run. Tests: `tests/test_island_defer_bracing.py`.

**Where.** `src/voxelmill/supports.py` (`_brace`, `SupportRouter.finish`)

### VM-137 -- Golden reports differ across CI runners

Ease 4 | Benefit 4 | Confidence: sure | Status: done

**Problem.** The `golden reports` CI job failed on every run the same way, so it stayed advisory. On ci run 46315108967 (0.6.3, Python 3.10.22, numpy 2.2.6, scipy 1.15.3, manifold3d 3.3.2, no TBB) `brace_candidates_examined` was 155 against 156 in `reports/golden` for both cups (`pattern_rejected` 70 against 71), and the prepared STL sha256 differed for the bracket and torus. The goldens matched on the Linux development machine.

**Cause.** Small dot products in bracing go through BLAS. A 3-element `u @ v`, `np.dot` or a 1-D `np.linalg.norm` is an OpenBLAS `ddot`, and OpenBLAS picks its kernel from the CPU when it loads. On the development machine (i9-13900HX) the OpenBLAS in numpy 1.26.4 picks Prescott, because the CPU is too new for it, and the one in numpy 2.2.6 picks Haswell; a runner picks its own. The kernels round differently by an ulp. Two places in `supports.py` turn that ulp into a different result:

- `_cone_intersections` computes `c = t²(ox² + oy²) - oz²` with `@`. It cancels near the cone, so the ulp moves a root and a brace end. This changes the bracket and torus STLs.
- `_brace` orders origins on raw `(-level, x, y)` floats and candidates on the raw distance. Pillars on one lattice tie exactly in level, in X or Y and in distance, so an ulp anywhere upstream reorders them. With the alternating pattern, the order decides whether a candidate is pattern-rejected before the other one is accepted. This changes the counters on the cups.

Reproduced locally: a throwaway venv with the CI versions and no TBB gave the CI bracket and torus hashes exactly. `OPENBLAS_CORETYPE=Prescott` brought back the golden hashes, and Haswell gave the CI ones. Nudging every distinct node coordinate by 0 to 2 ulps before `_brace` gave 151 to 157 candidates on `drained_cup` over 10 seeds; two seeds gave exactly the CI 155/70. Worker count (`--workers 4` and 2, `taskset` to 4 CPUs), TBB, scipy 1.12 against 1.15, and numpy's AVX2/FMA3 dispatch had no effect.

**Fix.** Prepared as `brace-determinism.patch`, not yet applied, because `_brace` was being changed for VM-136 at the same time. `_cone_intersections` computes `a`, `b` and `c` as plain float sums. A new `_origin_entry` orders the origin heap on `(level, x, y)` rounded to 1e-6 mm, then owner. The candidate sort uses the distance rounded to 1e-7 mm, then the segment index. `tests/test_brace_determinism.py` braces a 4 × 4 lattice with every coordinate nudged by one ulp and checks the braces and counters are unchanged. It fails 6 of 6 seeds before the fix and passes after. The golden job now blocks. It prints the runner CPU and the OpenBLAS kernel, and runs the comparison a second time with `OPENBLAS_CORETYPE=Prescott`.

**Measured (0.6.4).** With the patch on the 0.6.4 start tree, all 18 scenarios gave byte-identical normalized reports on the Prescott kernel, the Haswell kernel, and with a different summation order in `np.linalg.norm`. Four scenarios also matched on a TBB build with numpy 1.26.4, scipy 1.12.0 and `--workers 2`. On `drained_cup`, 10 seeds of 1 to 2 ulps and 6 seeds of up to 64 ulps all gave 153 candidates. Without the patch, the 64-ulp seeds gave 152 and 157. The patch changes the goldens for cone, drained_cup, hollow_cup, overhang_bracket, self_intersecting and torus. The cone and cup braces and STLs change, because their exact ties now resolve by index and not by rounding noise. The bracket and torus STLs become the hashes CI produced. Re-record after the patch lands, and keep the job blocking only once a CI run shows both comparisons matching.

**Done (0.6.4).** The patch is applied (`_cone_intersections` uses plain float sums; the brace origin heap and candidate sort use rounded keys with an index tie-break), the goldens were regenerated, and CI run 46456502751 on `66601c9` passed the now-blocking golden job, including its re-run with `OPENBLAS_CORETYPE=Prescott`. The bracket and torus golden hashes are now the ones CI produced before the fix.

**Where.** `src/voxelmill/supports.py` (`_cone_intersections`, `_brace`), `.github/workflows/ci.yml` (`golden`), `CONTRIBUTING.md`, `gotchas.md`

### VM-136 -- Bracing sparser than CHITUBOX Light; resin selects its support preset

Ease 4 | Benefit 4 | Confidence: sure | Status: done

**Problem.** Cross bracing from the `chitubox-mars5` preset was much sparser than CHITUBOX Light on tall pillars ("too few braces"). The preset had `brace_spacing_mm = 15`. Choosing the Sunlu ABS-like resin also gave no Light-like supports unless `--support-preset chitubox-mars5` was passed every time.

**Measured (2026-11-29).** CHITUBOX Basic 2.3, Mars 5 Ultra, Light, exported and split into shells, against VoxelMill's `--graph-out` graph with the Sunlu resin and `chitubox-mars5`. On a 20 mm cube lifted 25 mm Light has 31 pillars to the plate under 76 contacts, 77 crosses at 45°, 4.55 cross joints per pillar, 1.89 per 10 mm, the lowest cross 3.1 mm above the base it stands on, braced neighbours 3.3 mm apart (median). VoxelMill had 67 pillars, 66 braces, 1.97 joints per pillar, 0.86 per 10 mm, with 15 mm between joints. On `overhang_bracket.stl` (4 mm lift) Light has 1.16 joints per tall pillar per 10 mm (1.58 on the braced ones; it leaves 21 leaning edge pillars unbraced) and VoxelMill had 0.57, its lowest brace at 13.6 mm. Light also hangs 45 of the 76 cube contacts from a neighbour: a vertical post about 4 mm long under the tip, then a 45° link about 3.3 mm long, 1 to 4 branches per receiving pillar. Full tables: `docs/support-presets.md` and `reports/beta/chitubox-light.md`.

**Fix.** Preset values only; `_brace` is unchanged. `chitubox-mars5` now has `brace_spacing_mm = 4`, `brace_min_height_mm = 6` (the origin is the upper end, so the lower end of a 45° brace to a 3 mm neighbour starts at Light's 3 mm) and `brace_diameter_mm = 0.8` (Light's cross diameter). A resin process can name its support preset with `support_preset = "NAME"` in `[processes.<printer>]`: a built-in or one of its own `support_presets`, never a path. It takes the preset slot (after the resin's support table, before the model-class overlay); `--support-preset` replaces it and `--set` beats both. Both copies of `sunlu-abs-like-gray.res` name `chitubox-mars5` for `mars5-ultra`. The GUI profile library, configuration editor and wizard resolve through `resolve_settings`, so they apply it with no GUI change. `resin bind` now writes the scalar key into the `[processes.<printer>]` table instead of failing on it.

**Done (0.6.4).** Raised cube: 166 braces, 4.96 joints per pillar, 2.15 per 10 mm (Light 1.89), lowest brace end 3.9 mm above the plate on a 0.8 mm skate, joint gap median 4.0 mm. Bracket: 225 braces, 2.13 joints per tall pillar per 10 mm, none unbraced, lowest brace end 4.7 mm. Support volume 1.46 → 1.65 ml (cube) and 2.53 → 2.73 ml (bracket). Not reproduced: Light's mix of X pairs and zigzags (VoxelMill draws zigzags), and its branching. Branching needs a routing change in `route_contacts`: try a short vertical drop then a 45° link into a neighbouring plate pillar (at most `max_contacts_per_trunk`, within about 1.5 × `spacing_mm`) as a first choice for plate contacts, not only for deferred contacts under a plate-first policy as `join_trunks` does now. Tests in `tests/test_resin_support_preset.py`. Output changes for anyone using the Sunlu resin on the Mars 5 Ultra or `chitubox-mars5`; the `mars5` cases of `tests/data/mechanical_baseline.json` were re-pinned and the default cases are unchanged. Routing counts are the same in every re-pinned case; brace edges go 89 → 189 (bracket), 30 → 67 (pedestal), 28 → 60 (pedestal part-to-part), and the cone, stepped pyramid and sphere-on-stilts scenes (5 mm lift, pillars under 6 mm) lose their 12, 11 and 6 braces, as Light adds no cross to pillars that short.

**Branching (0.6.4).** `support.branch_to_neighbours` (off by default, on in `chitubox-mars5`) lets a contact that would stand on its own plate pillar hang from a neighbouring plate pillar: a `branch_post_length_mm` (2 mm) post under the tip, then a link at `branch_angle_deg` (45°) within 1.5 × `spacing_mm` across, at most `max_contacts_per_trunk` contacts per pillar, with the usual model, support, tip and keep-out checks; otherwise the own pillar as before. Routing level `neighbour_branch`. Raised cube: 33 pillars to the plate under 67 contacts (Light 31 under 76), 34 contacts branched (Light 45), 1 to 2 branches per receiving pillar (Light 1 to 4, at most 6), link 4.8 mm median (Light 3.3), joint 7.8 mm below the contact (Light 6.2). Bracket: 140 pillars against 165, 25 branch links (Light 27), joint 7.9 mm below the contact (Light 6.4 below the shelf). With half the pillars the cube gets fewer crosses: 1.00 joints per pillar per 10 mm against 2.15 without branching (Light 1.89). The `mars5` cases `overhang_bracket`, `pedestal`, `pedestal:part_to_part` and `sphere_on_stilts` of `tests/data/mechanical_baseline.json` were re-pinned for it: contacts move from their own pillar to a branch (vertical 122 → 107, 72 → 39, 73 → 42, 13 → 8; feet 151 → 127, 88 → 55, 79 → 48, 13 → 8); anchors and unroutable are unchanged, and the cone, stepped-pyramid and slabs cases are too low for a post. `tests/test_resin_support_preset.py::test_tall_pillars_get_at_least_the_light_cross_density` expects at least 15 feet on its raised slab and now finds 13. Test in `tests/test_plate_routing.py`.

**Re-tuned with branching on (0.6.4, 2026-11-30).** Branching halved the pillars and the zigzag at 4 mm fell to 1.00 joints per pillar per 10 mm on the cube. Preset values only: `brace_pattern = x`, `brace_spacing_mm = 3.5`, `branch_post_length_mm = 1` (was zigzag, 4 mm, 2 mm). Raised cube: 2.27 joints per pillar per 10 mm (Light 1.89), lowest cross 4.8 mm, 33 pillars under 67 contacts, links 4.5 mm (Light 3.3), joint 6.6 mm below the contact (Light 6.2; was 7.8), support volume 1.20 ml (was 1.17). Bracket: 26 branch links (Light 27), joint 6.8 mm below the contact (Light 6.4), 3.87 joints per tall pillar per 10 mm (Light 1.16), 2.34 ml (was 2.29). Not reachable with values: the bracket density (the cube-to-bracket ratio is 0.65, Light's is 1.6), a 3.3 mm link (pillars are at least `spacing_mm` apart) and 3 to 4 branches per pillar; the last needs `find_trunk_link` to prefer a pillar that already carries a branch. `test_tall_pillars_get_at_least_the_light_cross_density` now measures cross density per pillar length on a 20 mm slab, requires most pillars to carry two crosses, none below 1 mm, and a median branch joint depth of at most 7 mm, instead of a foot count. The four `mars5` baseline cases that carry plate pillars were re-pinned again; default cases are unchanged. Sweep in `reports/beta/chitubox-light.md`.

**Where.** `src/voxelmill/presets.py`, `src/voxelmill/config.py` (`_validate_resin_support_preset`, `resolve_settings`), `src/voxelmill/profiles.py` (`dumps_resin_profile`), `profiles/sunlu-abs-like-gray.res`, `src/voxelmill/data/sunlu-abs-like-gray.res`, `docs/support-presets.md`, `docs/configuration.md`, `src/voxelmill/supports.py` (`route_contacts`, `find_trunk_link`, `emit_link`)

### VM-135 -- Fill small enclosed voids

Ease 3 | Benefit 4 | Confidence: sure | Status: done

**Problem.** CT parts carry hundreds of sealed cells of a few voxels. `repair.seal_voids` fills cavities only on the exact model solid, and big CT parts take the raster union path, where it reports `not_run`. There was no way to fill only the small ones.

**Fix.** `repair.fill_voids_max_mm3` (`--fill-voids-max-mm3`, simple tier, default 0 = off, in no model-class overlay). In `slice` and `reslice`, the first layer analysis collects, per layer, the pixel runs of empty components enclosed on their own layer while their union-find root is still sealed and within the limit (`validation.VoidFill`); a root that reaches the exterior or grows past the limit is dropped. After the build, the runs of the roots that ended sealed are kept. The layers are analysed again with those runs lit, and that analysis is the report's validation; the write and the decoded-pixel check use the same lit masks. `metrics.void_fill` gives the count, total volume, pixels, up to 64 locations and what was left; a `voids_filled` warning marks it. `--no-seal-voids` does not affect it.

**Done (0.6.4).** On a 6 mm cube with a 0.027 mm3 and a 1 mm3 cell and a 0.1 mm3 limit, the small cell is filled (27 pixels lit), the large one stays, and `verify` of the written GOO finds one void of 1 mm3. With 0, or a limit below both cells, the GOO is byte-identical to the default. Tests in `tests/test_fill_voids.py`. On the 0.6.2 `labplate_3x_1` supported STL (`slice --model-class anatomical --fill-voids-max-mm3 0.05`, Mars 5 Ultra, 0.05 mm layers) all 226 sealed voids (0.042 mm3, 2584 pixels over 438 layers) were filled and the report shows none left; at most 5455 runs were stored, and peak RSS was 1.58 GiB against 1.53 GiB without the fill. Wall times on the loaded machine (load 26 to 41) were 177 s with the fill and 332 s without, so they do not measure the cost of the second pass.

**Where.** `src/voxelmill/validation.py` (`VoidFill`, `analyze_layers`), `src/voxelmill/goo.py` (`slice_stl`, `_validate_filled`), `src/voxelmill/config.py`, `src/voxelmill/settings_schema.py`, `src/voxelmill/cli.py`, `docs/anatomical-models.md`

### VM-133 -- GOO layer z is half a layer low

Ease 5 | Benefit 4 | Confidence: sure | Status: done

**Problem.** The GOO writer stored the slice plane, `(index + 0.5) * layer_height`, in each layer's `position_z` (0.015, 0.045, ... mm at 0.03 mm), and the machine height (165 mm) in `pause_position_z`. A CHITUBOX 2.3.1 file for the Mars 5 Ultra (`SLAshrinkageTester.stl_0.05_2.75_2025_08_04_20_51_00.goo`) has layers 0, 1, 2 at 0.05, 0.10, 0.15 mm in both fields: the top of the layer, with the pause position equal to it. Every VoxelMill layer was half a layer low. The print-job pipeline reported this after a failed 0.03 mm print.

**Fix.** The raster is still sampled at the middle of the layer. The record now gets `position_z = (index + 1) * layer_height` and `pause_position_z = position_z` (`layer_top_z`). `_expected_record` and the post-write check use the same values. `z_convention(reader)` reads the convention from layer 0 (closer to one layer height is `top`, closer to half is `mid`), and `verify_goo` reports it as `z_convention`. Files from 0.6.1 to 0.6.3 still read and verify, and analysis positions use the slice plane for both. The CTB writer is unchanged: it stores the z it is given, so a CTB made through a GOO now carries top-of-layer z and a `total_height` equal to the model height. No CTB reference file was available to confirm that convention. Tested in `tests/test_goo_layer_z.py`.

**Done (0.6.4).** At 0.05 mm layers 0..2 read back as 0.05, 0.10, 0.15 mm with `pause_position_z` equal; at 0.03 mm layer 0 is 0.03 mm. The CHITUBOX reference file is detected as `top`. Pixels and layer blob digests are unchanged. The `position_z` and `pause_position_z` bytes of every exported GOO change.

**Where.** `src/voxelmill/goo.py` (`layer_top_z`, `z_convention`, `_layer_values`, `_expected_record`, `GooLayerStream`), `docs/goo-format.md`

### VM-132 -- Saving a project fails on Windows

Ease 5 | Benefit 4 | Confidence: sure | Status: done

**Problem.** `save_project` flushed its finished archive with `os.fsync` on a handle opened read-only. Windows refuses that with `EBADF`, so every project save there failed with `project_write: Cannot save project: [Errno 9] Bad file descriptor`. That covers `prepare --project`, `reslice --save-project` and saving from the editor. The line dates from the first import. Earlier Windows checks only opened projects, so it surfaced in the 0.6.3 Windows battery on the published zip. Linux and macOS accept the call.

**Fix.** The archive is reopened `r+b` for the flush. `tests/test_project.py` makes `fsync` refuse read-only descriptors on POSIX, as Windows does. Every other `fsync` in the package already uses a writable handle.

**Where.** `src/voxelmill/project.py` (`save_project`)

### VM-130 -- Deferred contacts reserve full plate tips

Ease 3 | Benefit 3 | Confidence: likely | Status: done

**Problem.** Under `last_resort` a deferred contact reserves its tip at the full plate tip base (`tip_base_diameter_mm`) until its plate search runs. Most deferred contacts end as model anchors with the thinner anchor tip, but while reserved the wider column blocks neighbours' tips. On a 2295-contact CT-derived slab with mechanical-class settings, routing the same contacts gave 25 `tip_blocked` failures under `last_resort` against 0 under `allow` (unroutable 684 against 683 overall, anchors 583 against 673).

**Fix.** Reserve the thinner anchor tip and check the plate tip only when a plate route is emitted, falling back to the anchor if it is blocked. Measure on the same slab.

**Measured (2026-11-29).** On a full CT-derived slab job under `last_resort` (639 anchors left after the job's own post-processing), 15 anchors failed with a blocked tip. An independent reachability check called 108 of the 639 plate-reachable. VoxelMill's own reasons for those 108: 70 `blocked_by_model`, 21 `collides_supports`, 14 `too_many_bends` and 3 blocked tips. A fix here would recover a few anchors at most.

**Done (0.6.4).** The reserved capsule was always the contact radius (`_tip_capsules` ignores the base radius), so the width never mattered; its length did. Under `last_resort` a deferred contact now holds its provisional anchor (VM-138), whose top tip can be shorter than the plate tip, and a contact with no anchor that fits reserves nothing. The full plate tip is checked when a plate route or trunk link is about to be emitted; if a support placed since crosses it, the contact keeps its anchor (`level_failures.tip = plate_tip_blocked`, counted in `plate_routing.plate_tip_blocked`). `forbid` still reserves the plate tip. On the 2295-contact slab cache (anatomical settings, `last_resort`), the anchor-tip reservation alone gave 789 anchors and 453 unroutable (HEAD 788 and 453), `tip_blocked` 24 against 28 and `collides_supports` anchors 61 against 85. In a diagnostic run, 5 of the 7 `tip_blocked` contacts in the diagnostics were blocked by the reservation of a deferred contact whose anchor tip is as long as its plate tip, so a shorter reservation could not help them. `allow` output is unchanged (`tests/test_mechanical_regression.py`). Tests in `tests/test_plate_routing.py`.

**Where.** `src/voxelmill/supports.py` (`route_contacts`, deferral)

### VM-154 -- Paint and Add point were blocked once supports existed

Ease 4 | Benefit 5 | Confidence: sure | Status: done

**Problem.** After the first support run, enforce/block paint and Add point stopped working: the support, base (raft) and contact-ball actors were pickable and sat in front of the downward faces, so the press hit them, painted nothing and fell through to the trackball style, which orbited the camera.

**Fix.** A second picker (`PickFromListOn`) sees only the model actors and serves the paint tools, Add point and Shift-click; other tools keep the general picker. A paint stroke aborts the camera's press and move handling, and a drag that starts off the model begins painting where it crosses it (a Qt-level after-move hook, because the trackball style grabs the interactor focus). Painting, clearing, undoing or redoing paint after Compute attachments marks the attachments stale. Paint undo records are diffs (only the marks a stroke added or a clear removed), not copies of the whole list.

**Where.** `src/voxelmill/gui/viewport.py`, `src/voxelmill/gui/document.py`, `src/voxelmill/gui/window.py`, `tests/test_gui_paint_picking.py`

### VM-155 -- STEP import failed from the 0.7.0 AppImage

Ease 4 | Benefit 5 | Confidence: sure | Status: done

**Problem.** `import-step` and the editor's STEP import failed with `FreeCAD STEP helper failed (exit 1)` and `GLIBCXX_3.4.31 not found`: AppRun's `LD_LIBRARY_PATH`, `PYTHONHOME`, `PYTHONPATH` and `QT_*` reached FreeCAD 26.3's `freecadcmd`, which loaded the bundled libstdc++.

**Fix.** AppRun saves the caller's values as `VOXELMILL_ORIG_<VAR>` (marker `__VOXELMILL_UNSET__`, guard `VOXELMILL_ORIG_SAVED`), and `voxelmill.childenv.clean_env` restores them for FreeCAD and post-slice hooks. Fallbacks: an older AppRun (drop the Python and Qt variables and `$APPDIR` entries) and a frozen PyInstaller build (restore `<VAR>_ORIG`, strip `_MEIPASS`). Windows needs nothing: `SetDllDirectory` is not inherited by children. `scripts/appimage_acceptance.py` imports STEP, OBJ and PLY through the built image (`--freecad`).

**Where.** `packaging/appimage/AppRun`, `src/voxelmill/childenv.py`, `src/voxelmill/importers.py`, `src/voxelmill/hooks.py`, `scripts/appimage_acceptance.py`

### VM-156 -- STEP resolution tied to the printer pixel pitch

Ease 4 | Benefit 4 | Confidence: sure | Status: done

**Problem.** STEP was tessellated at a fixed 0.1 mm linear and 15 degree angular deflection, unrelated to the printer: coarse against a 0.018 mm pixel, and not adjustable per import.

**Fix.** `repair.step_linear_deflection_mm` defaults to `"auto"`, half the smaller printer pixel pitch (0.009 mm on the Mars 5 Ultra; the iMM-6 part tessellates to about 29.9k triangles in about 1 s). New `repair.step_angular_deflection_deg` (15). `import-step --linear-deflection-mm / --angular-deflection-deg`; the report adds `linear_deflection_mm`, `linear_deflection_source`, `angular_deflection_deg`, `angular_deflection_source`, `pixel_pitch_mm` and `elapsed_s`. Settings schema 3 adds the angle to 0.7.0 files. Old projects keep their stored 0.1 (a stored default cannot be told from a choice); the dialog's "use auto" with "Apply to project settings" switches it.

**Where.** `src/voxelmill/importers.py`, `src/voxelmill/data/step_tessellate.py`, `src/voxelmill/config.py`, `src/voxelmill/settings_schema.py`, `src/voxelmill/versioning.py`, `src/voxelmill/cli.py`

### VM-157 -- STEP tessellation ran on the editor's UI thread

Ease 3 | Benefit 4 | Confidence: sure | Status: done

**Problem.** The editor tessellated a STEP file on the UI thread, so a large part froze the window with no way to stop it.

**Fix.** Tessellation runs on the job pool; Esc cancels it and kills FreeCAD. A STEP import dialog shows the pixel pitch, the linear deflection (with "use auto (half a pixel)"), the angular deflection, "Apply to project settings" and "Don't ask again"; Preferences "Ask before each STEP import" (`step_import_prompt` in `editor.json`) brings it back. There is no triangle estimate; the count appears in the status bar after the import.

**Where.** `src/voxelmill/gui/window.py`, `src/voxelmill/gui/step_import_dialog.py`, `src/voxelmill/gui/preferences.py`, `src/voxelmill/gui/appprefs.py`

### VM-158 -- The CLI ignored the editor's FreeCAD path

Ease 5 | Benefit 3 | Confidence: sure | Status: done

**Problem.** `import-step` found FreeCAD only through the environment, PATH and an AppImage search, so a path set in the editor did nothing on the command line.

**Fix.** Order: `--freecad`, `VOXELMILL_FREECAD` / `FREECAD`, the editor's `freecad_path`, PATH, install directories, AppImage search.

**Where.** `src/voxelmill/importers.py`, `src/voxelmill/cli.py`

### VM-159 -- support_coverage names its gaps and accepts gaps left by removed contacts

Ease 4 | Benefit 4 | Confidence: sure | Status: done

**Problem.** The iMM-6 project failed `support_coverage` only because of 13 contacts the user had removed (74 routed, 16 dropped as attached because material lies one layer below -- not failures -- and 0 failed). The failure named no region and gave no way to tell removals from real gaps.

**Fix.** Uncovered samples are attributed to removed contacts (a sample is explained if a valid removed contact would cover it) and clustered into regions (`uncovered_regions`: centroid_mm, bbox_mm, samples, area_mm2, area_explained_by_removals_mm2, max_gap_mm, removed_contacts_involved, removed_contact_positions_mm, explained_by_removals; capped at 20, with the totals `uncovered_area_mm2`, `uncovered_area_explained_by_removals_mm2`, `uncovered_samples_explained_by_removals`, `removed_contacts`, `removed_contacts_involved`, `uncovered_regions_total`, `uncovered_regions_truncated`). When every uncovered sample is explained the check is `warn` ("Accepted by user removals") and export passes; any other gap still fails. The diagnostic sits at the worst region with `suggested_actions`. `unsupported_overhang` gains `near_removed_contact`, `unsupported_near_removed_count`, `removed_contacts_considered` and a `region_breakdown` pointer. A coverage record saved by 0.7.0 or older still fails on `reslice`, which reuses the record, and says to run `prepare` again. A missing `--scratch-dir` is created for every command.

**Where.** `src/voxelmill/supports.py`, `src/voxelmill/overhangs.py`, `src/voxelmill/reslice.py`, `src/voxelmill/resources.py`, `tests/test_coverage_removals.py`

### VM-160 -- Settings table: auto-or-number fields

Ease 5 | Benefit 2 | Confidence: sure | Status: done

**Problem.** A field that is `"auto"` or a number (`auto_int`, `auto_float`) could not be edited in the settings table without losing one of the two forms.

**Fix.** The table edits these as text and parses the result to a number or `auto`.

**Where.** `src/voxelmill/gui/settings_table.py`

### VM-161 -- Optional Linux CUDA AppImage for slice morphology

Ease 3 | Benefit 2 | Confidence: measure | Status: open

**Problem.** Releases are CPU-only. The CUDA spike (2026-12-05, `docs/performance.md`) found no `prepare` stage that reaches a 1.5x gate (island_guard is Python-bound; raster, labeling and EDT are each at most 7%). The one CUDA path that exists, morphology in `slice` and `verify` with a tolerance or elephant-foot compensation, is byte-identical to the CPU result and 5-8x faster.

**Fix.** Build an optional Linux CUDA AppImage for that path: CUDA toolkit on the CI runner, static cudart, a `cudaMemGetInfo` check before allocating, buffer reuse across layers, and the fallback reason in the report. Also profile the CT meshes, which the spike did not.

**Where.** `native/`, `src/voxelmill/acceleration.py`, `.github/workflows/`

### VM-162 -- Brace model-standing pillars; crowded-row fallback; slenderness test

Ease 2 | Benefit 3 | Confidence: likely | Status: open

**Problem.** Moved from VM-092. Pillars standing on the model are braced only with the opt-in `support.brace_model_pillars` (off by default); without it they are never braced, because grounding needs a support-only path to the plate (22.6 mm unbraced on the bracket). The crowded-row rescue pass relaxes two rules for plate pillars but is not a general fallback, and there is no slenderness-target test for model-standing pillars.

**Fix.** Decide whether braces may join model-standing pillars by default, extend the crowded-row fallback to them, and add a test that holds their slenderness at a target (for example 15), as `tests/test_bracing_model_pillars.py` does for plate pillars.

**Where.** `src/voxelmill/supports.py` (`_brace`)

### VM-163 -- Native kernels for island_guard hot loops

Ease 3 | Benefit 3 | Confidence: sure | Status: done (0.7.1)

**Problem.** `island_guard` is 50% of a 65 s `prepare` (`floatvalveR7-body.stl`, `--max-passes 1`, 32.2 s). By cProfile self time: `supports._brace_clear` 11.6 s over 115k Python calls, `supports.drain` 6.2 s, `sorted` 4.1 s, `np.linalg.norm` 2.3 s over 2.2M calls. These are per-edge scalar loops that hold the GIL; they are not data-parallel as written, so a GPU would not help (see `docs/performance.md`, "CUDA spike").

**Fix.** Port the hot loops to `_native` kernels, with byte-identical output checked against the Python path.

**Resolution (0.7.1).** `native/supports_kernels.cpp` holds `brace_clear_scan` (the cell scan of `_brace_clear`), `cone_candidates` (the `drain` candidate loop), `cone_crossing` (the reciprocal and landing-foot crossing loops) and `owners_disjoint` (`near_other`); all release the GIL and are compiled with `-ffp-contract=off` (MSVC `/fp:precise`). `src/voxelmill/kernels.py` keeps the numpy/Python reference of each, selected with `VOXELMILL_PURE_PYTHON_KERNELS=1`, and `SegmentStore` mirrors the brace segment list in arrays. `tests/test_support_kernels.py` compares both paths bit for bit. Measured (3 runs each): `island_guard` 30.8 to 12.9 s on the float valve and 410 to 200 s on the 0.4 mm CT half skull; whole `prepare` about 1.42x faster on both; peak RSS unchanged. The supported STL, component STLs, graph, report and resliced GOO are byte-identical to the Python path. A* (under 5% of the stage) and `segment_distances` (an `einsum` whose rounding cannot be reproduced) stay in Python. The rest of a CT `prepare` is VM-164.

**Where.** `src/voxelmill/supports.py`, `src/voxelmill/kernels.py`, `native/supports_kernels.cpp`

### VM-165 -- STEP import passes invalid CAD faces through silently

Ease 5 | Benefit 2 | Confidence: sure | Status: done (0.7.1)

**Problem.** Found measuring the chord error of the iMM-6 adaptor STEP (29,892 triangles at 0.009 mm). 99% of facet sample points lie within 0.0085 mm of the CAD surface, but face 16 (a trimmed cylinder) has a self-intersecting trim wire (`Part.Shape.check`: "Self-intersecting wire"); FreeCAD's `fix()` and `removeSplitter()` do not repair it, and its triangles bridge the trimmed-away region up to 2.2 mm (centroid) to 3.3 mm (per face) off the surface at any deflection (0.1 mm did the same). That face is where the user's project mesh got its 58 self-intersecting pairs, which forced the raster union. The import said nothing.

**Fix.** `data/step_tessellate.py` checks `shape.isValid()`; for each invalid face it meshes the face alone with the same limits and records the largest centroid distance to the face (`invalid_faces`, `shape_valid` in the report). `importers.step_geometry_warnings` turns that into a `step_invalid_faces` (or `step_invalid_shape`) warning naming the faces and the deviation and asking for a CAD repair; the CLI prints it and the editor shows it as a notification. Costs nothing on a valid shape; 0.05 s on the adaptor.

**Where.** `src/voxelmill/data/step_tessellate.py`, `src/voxelmill/importers.py`, `src/voxelmill/gui/window.py`

### VM-166 -- Built-in printer defaults disagree with the verified Mars 5 Ultra profile

Ease 4 | Benefit 4 | Confidence: sure | Status: open (decision)

**Problem.** `config.DEFAULTS['printer']` is named "Elegoo Mars 5 Ultra" but differs from the shipped, hardware-verified `data/mars5-ultra.ptr` (N12): `goo_header_mirror_x/y` `auto/auto` (header bytes 0/0, copied from the image flags) instead of `on/off` (1/0, what CHITUBOX writes), `goo_reader_header_mirror` `auto` instead of `ignore`, `image_mirror_verified` false (every export warns `goo_orientation_unverified`) and `transition_curve` `linear` instead of `chitubox`. The CLI without `--printer`, and an editor session that skipped the first-run wizard, use the defaults; the user's iMM-6 project stores them. Pixels are identical either way; the header bytes and the transition exposure ramp differ.

**Fix.** The user chose to align them (2026-12-05). `config.DEFAULTS['printer']` now equals the resolved `mars5-ultra.ptr` printer section (`tests/test_config.py::test_built_in_printer_defaults_equal_the_mars5_ultra_profile`). Goldens re-recorded: across all 18 shapes the only changes are the printer settings echo, `image_orientation` warn to pass with `goo_orientation_unverified` gone, and `print_time_s` +32 s from the CHITUBOX ramp. Projects keep their stored values; `reslice --printer mars5-ultra` (checked on the iMM-6 project) or Profile library > Apply to editor takes the profile's.

**Where.** `src/voxelmill/config.py`, `reports/golden/`

### VM-167 -- Paint undo/redo does not recolour the parts

Ease 5 | Benefit 3 | Confidence: sure | Status: done (0.7.1)

**Problem.** Found by the 0.7.1 AppImage UI battery. Undo or redo of a paint stroke or a paint clear changed the document's paint but `MainWindow.undo`/`redo` only called `rebuild`, which does not redraw the model actors, so the colours kept showing the undone state until the next stroke. The paint and clear paths call `_redisplay_models` themselves; undo and redo did not (also in 0.7.0).

**Fix.** `_paint_display_changed` recolours the parts and marks attachments stale; undo and redo call it for paint commands (`_is_paint_command`). Test: `tests/test_gui_paint_picking.py::test_paint_undo_and_redo_recolour_the_parts`.

**Where.** `src/voxelmill/gui/window.py`

### VM-168 -- The brush skips a triangle larger than itself

Ease 4 | Benefit 3 | Confidence: sure | Status: done (0.7.1)

**Problem.** Found by the UI battery: block strokes on the narrow side strip of the overhang bracket's underside added "paint blocked" History entries but coloured nothing. `paint.brush_centroids` marks triangles whose centroid is inside the brush; a long two-triangle strip has its centroids far from any brush point, and the fallback took the nearest centroid anywhere on the part (often one already painted), so the stroke added nothing yet still pushed an undo entry and marked attachments stale.

**Fix.** The brush always includes the triangle under the brush point (barycentric test on the picked point); the nearest centroid stands in only when the point lies on no triangle. `Document.paint_marks` returns None and records nothing when every mark is already painted, and the window then leaves the attachments alone. Tests: `tests/test_paint.py::test_brush_paints_the_large_triangle_it_hits_not_a_nearer_centroid`, `tests/test_gui_paint.py::test_painting_marks_already_painted_adds_no_undo_entry`.

**Where.** `src/voxelmill/paint.py`, `src/voxelmill/gui/document.py`, `src/voxelmill/gui/window.py`

### VM-169 -- The move gizmo stays drawn after File > New project

Ease 5 | Benefit 1 | Confidence: likely | Status: open

**Problem.** Found by the UI battery (`output/ui-battery-071/13d`): after File > New project the move/rotate gizmo is still drawn with no model on the plate. Cosmetic.

**Fix.** Hide or reset the gizmo when the document is replaced with an empty one.

**Where.** `src/voxelmill/gui/window.py`, `src/voxelmill/gui/viewport.py`

### VM-179 -- Support generation still runs in the editor process

Ease 2 | Benefit 3 | Confidence: measure | Status: open

**Problem.** 0.7.2 moved GOO export, verify, inspect and file validation into a crash-safe child (`gui/procjobs.py`), but support generation stays in the editor because the plan holds Manifold objects, the column field and plan dataclasses that cannot be pickled. A native fault while routing still closes the editor (large booleans are already isolated by `geomsafe`).

**Fix.** Serialize the plan (solids and raft as meshes, the field as arrays). On a 393-solid proxy the mesh round trip cost 0.037 s, 4.8 % of a 0.77 s route, plus 0.5 s spawn; the plan and field serialization were not measured. Ship only if the whole round trip stays under 10 % of routing time on the ear slab.

**Measured on the ear slab (0.7.2 gate, not shipped).** 17.4 M model triangles. A spawn child that imports `voxelmill.supports` and receives the model (627 MB) and returns the supports, raft (46 MB) and graph through a `Pipe` took 3.54 s in total, against 31.8 s of routing in the same run's `supports` stage: 11 %, over the gate, so support generation stays in the editor for 0.7.2. Pieces: model pickle round trip 1.12 s, field (7.4 MB of arrays) 0.013 s, supports and raft 0.049 s, graph JSON 0.17 s; the rest is the spawn, the import and the pipe copy. The model transfer dominates: a child that reopens the memory-mapped STL (or a shared-memory copy of the placed triangles) instead of receiving it through the pipe should land near 2 s (about 6 %), which is the way to ship this. Measured while a prepare ran on the same machine.

**Where.** `gui/procjobs.py`, `gui/window.py`, `supports.py` (plan structure)

### VM-180 -- Tilt and slide are tried only when the tip itself is refused

Ease 3 | Benefit 2 | Confidence: measure | Status: open

**Problem.** A contact tilts its tip, then slides, only when the straight tip cone fails its clearance test. When the straight tip passes but everything below it fails (a model anchor whose bottom connector or shaft is blocked, a branch search that runs out), the contact is reported unroutable without trying the tilted or slid positions, whose different tip base could route. Seen in 0.7.2 on the ear slab: once tip cones were tested exactly against the triangles (fewer spurious tip refusals, so fewer tilts), routed contacts fell from 2014 to 1972 with contacts_failed unchanged at 13; anchor_rejected:connector_blocked rose from 35 to 53 and shaft_blocked from 4 to 12, and the extra unroutable contacts were dropped as attached.

**Fix.** After a routing failure with a clear straight tip, try the tilt candidates and then the slide ring with the full route, under the same per-contact budget as the tip-refusal path, and count the recoveries separately.

**Where.** `supports.py` (`_build_router`: the tilt and slide loops)

### VM-182 -- Exported STL bytes depend on the CPU's BLAS kernel

Ease 4 | Benefit 4 | Confidence: sure | Status: done (0.7.2)

**Problem.** The golden job failed on an Intel runner (CI 50412231908, Xeon Platinum 8573C, OpenBLAS SkylakeX kernel): `overhang_bracket`'s prepared STL hash differed and nothing else in the report did. Every golden run from 0.7.0 on had landed on AMD (Haswell kernel); the last SkylakeX passes were on 0.6.x. A probe on four Intel runners (diag run 50418371203) gave the CI hash by default and with numpy's AVX-512 dispatch disabled, and the golden hash with `OPENBLAS_CORETYPE=Haswell`, so the OpenBLAS kernel is the cause. The two files hold the same float32 triangles: 19 faces start at a different vertex and some faces sit elsewhere in the file. The float64 union differs by about an ulp between kernels (locally even Haswell and Prescott give different unions that round to the same file), and on SkylakeX that noise reached the face order of the result.

**Fix.** `mesh.canonical_triangles` rotates each float32 triangle to start at its lexicographically smallest vertex, which keeps its orientation, folds -0.0 to +0.0 and sorts the rows. `write_stl(..., canonical=True)` writes in that order; the prepared and resliced exports, the truncated mesh and the component exports (supports, tree shells, braces) use it. The bytes now depend on the float32 geometry only: canonicalizing the SkylakeX and Haswell files from the probe gives identical bytes. Cost on the ear slab (18.87 M faces, raster union): the write stage went from 1.5 to 13.5 s and the reslice stage from 52 to 63 s; prepare 7:58 to 8:40, reslice 6:14 to 7:01, peak RSS unchanged (11.23 against 11.32 GB), every count and verdict the same. Random coordinates are the worst case: 32 s and 2.8 GB extra for 18.9 M faces. Well under a second for the fixtures. The goldens were re-recorded: the 54 hashes change, and areas summed from the reread file move by at most 5.3e-15 relative.

**Where.** `mesh.py`, `pipeline.py`, `reslice.py`; tests in `test_mesh.py`, `test_pipeline.py`

### VM-181 -- The union cleanup time budget covers only the repair loop

Ease 4 | Benefit 2 | Confidence: sure | Status: open

**Problem.** `union_cleanup.clean_union` checks `assembly.union_cleanup_max_seconds` (600 s by default) only between region repairs. The first full fold scan, the triangle index, the rescan after a timeout and the rebuild run outside it. On the ear slab with the exact union uncapped (18.7 M triangles, 0.7.2 GOLD run) the stage reported `partial`, `time_budget`, after 1397 s. Only an exact union above the default "auto" face cap reaches this.

**Fix.** Check the deadline inside the fold scan (per tile) and before the rebuild; on a timeout before any repair return the union unchanged with `status: skipped, reason: time_budget`; report the time spent in each phase.

**Where.** `union_cleanup.py` (`clean_union`, `_find_folds`)

### VM-173 -- Collision audit skipped past 256 solids; other support booleans still uncapped

Ease 2 | Benefit 5 | Confidence: sure | Status: done (0.7.2)

**Problem.** 3b8ba16 made `support_export.batch_boolean_solids` return None past 256 solids. Every support emits at least two solids, so the collision audit is skipped on almost every real plate, and `pipeline._collision_audit` then reports "no exact part solid" and returns before raising `support_overlaps`. The call that segfaulted (`assembly.py:212`) is still uncapped, as are `truncation_mesh.py` and the two GUI support-drawing unions that run on the UI thread.

**Fix.** `geomsafe.safe_union` (clustered, chunked union with an isolated child process and a raster fallback); remove the cap; the GUI draws unfused triangles; the audit comes from the per-layer intrusion tap (VM-178) and always reports `support_overlaps`.

**Where.** `support_export.py`, `assembly.py`, `truncation_mesh.py`, `pipeline.py`, `gui/window.py`, new `geomsafe.py`, `geomworker.py`, `isolation.py`

### VM-174 -- A native crash or OOM kills the run or the editor; the memory budget is fixed

Ease 2 | Benefit 5 | Confidence: sure | Status: done (0.7.2)

**Problem.** Nothing runs in a child process, so a native segfault kills the CLI run or the editor. `ResourceBudget` checks each estimate against a fixed 32 GiB with no running total and never looks at machine RAM. `execution_limits` covers only prepare, slice and reslice. Hollow and repair estimates count 1 B/voxel (about 25 in reality); the route-lattice EDT has no budget check.

**Fix.** Native `sysmem` probe and a `MemoryLedger` checked against free memory; faulthandler crash logs; heavy work isolated in child processes with a watchdog; measured bytes-per-voxel constants; limits on every command; checkpointed partial reports.

**Where.** new `native/sysmem.cpp`, `memory.py`, `crashlog.py`, `isolation.py`; `contracts.py`, `resources.py`, `hollow.py`, `repair.py`, `validation.py`, `cli.py`, `gui/jobs.py`

### VM-175 -- Support scar: the 0.8 mm break-point ball is on by default

Ease 4 | Benefit 4 | Confidence: sure | Status: done (0.7.2)

**Problem.** The default 0.8 mm break-point ball leaves a 0.7-0.8 mm scar against a nominal 0.35 mm contact; the chitubox-mars5 preset leaves it on too, and a ball that does not fit is dropped silently although the docs say it fails the contact.

**Fix.** CHITUBOX-Light-like defaults: ball off (opt-in), contact 0.30 mm, penetration 0.25 mm, tip base 0.8 mm; settings schema 4; a ball that does not fit fails with `break_point_does_not_fit`.

**Where.** `config.py`, `presets.py`, `settings_schema.py`, `versioning.py`, `supports.py`

### VM-176 -- Supports fuse into the model: pillars tested at clearance 0, tips excluded

Ease 2 | Benefit 5 | Confidence: sure | Status: done (0.7.2)

**Problem.** Seen on the half skull. Vertical pillars are tested against the model at clearance 0, seven spheres along the tip column are excluded from model tests, the tip cone is never tested, the first route segment uses a relative rule (VM-139), stubs have no clearance, and the audit excuses anything within about 2.7 mm of any contact. Nothing moves a contact point.

**Fix.** `tip_zone.py` (one contact-zone sphere shared by router and audit); `support_clearance_mm` enforced on every element outside the zone; tip tilt up to `tip_tilt_max_deg`, then a contact slide up to `contact_shift_radius_mm`, then a reported `support_clearance` failure.

**Where.** new `tip_zone.py`; `supports.py`, `support_routing.py`

### VM-177 -- Printer link: discovery misses the LAN, typed IP refused, 5 s polling, no video

Ease 1 | Benefit 4 | Confidence: sure | Status: done (0.7.2)

**Problem.** `connect()` refuses a target without a MainboardID and the GUI never asks the typed IP for one; Discover ignores the IP field and sends one 255.255.255.255 packet, which on a host with a VPN routes out `tun0`; socket errors are uncaught and invalid replies dropped. A 5 s QTimer re-sends Cmd 0 and 1 and greys every button each tick. Video fails because the printer refuses RTSP over TCP. The macOS bundle lacks `NSLocalNetworkUsageDescription`; nothing is saved between sessions.

**Fix.** Native network core in `_native` (directed-broadcast discovery per interface, persistent WebSocket, HTTP upload/download, RTSP over UDP with runtime FFmpeg), an event-driven SDCP client, saved printers, `voxelmill printer` CLI and a non-modal printer window. `websocket-client` is dropped.

**Where.** new `native/net/`, `native/video/`, `printer_store.py`, `printer_cli.py`, `gui/printer_window.py`, `gui/printer_panels.py`; `printer.py`, `gui/printer_monitor.py`

### VM-178 -- Per-layer intrusion audit with a repair loop

Ease 2 | Benefit 4 | Confidence: sure | Status: done (0.7.2)

**Problem.** The collision audit relies on a manifold intersection that is skipped or crashes on large plates and excuses anything near a contact. There is no way to fix an intrusion once found.

**Fix.** Native `intrusion.cpp` ANDs model and support masks per layer outside each contact zone; `IntrusionTap` attributes components to supports; when `support.intrusion_repair` is on, offending supports are re-routed or dropped, the plate re-checked once, and a warning lists them.

**Where.** new `native/intrusion.cpp`, `intrusion.py`; `collisions.py`, `pipeline.py`

### VM-171 -- Scrolling the Setup panel changes spin boxes under the wheel

Ease 4 | Benefit 3 | Confidence: sure | Status: done (0.7.1)

**Problem.** Found by the 0.7.1 UI battery retest: scrolling the Setup panel with the mouse wheel changed the part's Scale to 0.40x when a spin box passed under the pointer. Any numeric field (scale, exposure, spacing) can be edited by accident while scrolling, without the person noticing.

**Fix.** `gui/wheelguard.py`: an application event filter for registered scroll areas (the Setup panel). Inside the area's content, spin boxes, combo boxes and sliders lose `Qt.WheelFocus` (they keep click and tab focus), and a wheel event over one that does not have focus is sent to the area's scroll bar instead, so the panel scrolls; a field the person clicked into still takes the wheel. Only the content counts: the area's own scroll bars are sliders too, and the first version, which guarded them, forwarded the event to itself until Python's recursion limit (caught by a real-input Xvfb check, now `test_the_panels_own_scroll_bar_keeps_the_wheel_without_recursion`). Checked with xdotool wheel clicks over the Move and Rotate fields: the panel scrolls and the values stay.

**Where.** `src/voxelmill/gui/wheelguard.py`, `src/voxelmill/gui/window.py`, `tests/test_gui_wheelguard.py`

### VM-172 -- macOS CLI prints a PyInstaller AppleEvent warning over SSH

Ease 3 | Benefit 1 | Confidence: sure | Status: open

**Problem.** Seen in the 0.7.1 battery on the Intel iMac: every command run over SSH prints `[PYI-...:WARNING] LOADER [AppleEvent]: timed out while waiting for submitted 'oapp' event to show up in queue!` on stderr (and `--version` output carries it). The macOS build sets `argv_emulation=True` (`packaging/pyinstaller.spec`, since 2026-09) so a file dropped on the app opens in the editor; with no window-server session the bootloader's wait for the open-application event times out. Exit codes and outputs are unaffected; not new in 0.7.1.

**Fix.** Check whether the bootloader can skip argv emulation when command-line arguments are present, or move drop handling to a Qt `QFileOpenEvent` and turn `argv_emulation` off. Test on the iMac from Terminal and over SSH.

**Where.** `packaging/pyinstaller.spec`, `src/voxelmill/gui/` (file-open handling)

### VM-170 -- No Help > About; the window title has no version

Ease 5 | Benefit 2 | Confidence: sure | Status: open

**Problem.** Found by the UI battery. The only way to see the version is `--version` on the command line; the editor has no Help menu and the title reads "VoxelMill" or "<project> -- VoxelMill". A bug report from the editor cannot say which build it came from.

**Fix.** Add Help > About (version, Python/Qt/VTK versions, native and CUDA status, license notice) and put the version in the title or the status bar.

**Where.** `src/voxelmill/gui/window.py`

### VM-164 -- Collision audit and drainage EDT lead the rest of a CT `prepare`

Ease 2 | Benefit 4 | Confidence: likely | Status: open

**Problem.** After VM-163, on the 0.4 mm CT half skull (`--max-passes 3`, about 490 s), the collision audit takes 109 s (`support_overlaps`, 85 s of numpy self time) and the drainage EDT 63 s, outside `island_guard`. Found while profiling VM-163 with py-spy.

**Fix.** Profile `support_overlaps` per call; candidates are a native pair test over the existing KD-tree pairs and reusing the hollowing EDT for drainage. Output must stay byte-identical (`scripts/equivalence.py`).

**Where.** `src/voxelmill/collisions.py` (`support_overlaps`), `src/voxelmill/hollow.py` (`_verify_drainage`), `src/voxelmill/validation.py` (`_distance_transform_edt`)

## Feature backlog

Open items from the Lychee/CHITUBOX gap analysis and the plan2 investigation, which were reconciled against
the code on 2026-09-23. Items marked `open (hardware)` cannot close without physical prints.

| ID | Item | Old scores | Status | Note |
| --- | --- | --- | --- | --- |
| N12 | Resolve GOO mirroring against both references | Diff 16 \| Imp 78 | done | Closed by a hardware print (2026-11). `islands/postop_R_temporal_slab_faithful.goo` was written by VoxelMill 0.6.1 with unmirrored pixels (IoU 0.975 against the STL with the identity mapping, 0.152 x-mirrored), its header patched to `mirror_x=1, mirror_y=0` (bytes `01 00` at offsets 195318/195319), and printed correctly (not mirrored) on an Elegoo Mars 5 Ultra. CHITUBOX 2.3.1 writes the same layout. So for this printer the correct output is unmirrored pixels plus that header. The profile now sets `image_mirror_x/y=false`, `goo_header_mirror_x="on"`, `goo_header_mirror_y="off"` and `image_mirror_verified=true`; the header bytes are a new setting independent of pixel mirroring. Readers no longer flip Mars 5 Ultra frames by the header flag. The SatelLite file's flags remain unexplained. |
| B3 | Printer database beyond the Mars 5 Ultra | Diff 16 \| Imp 62 | deferred (post-beta) | This is a data change. Add only machines with verified specs. |
| B5 | Print-time estimation: physical calibration | Diff 26 \| Imp 76 | open (hardware) | The schedule math is shipped. It needs E7 semantics and measured prints. |
| D4 | Raft adhesion / removal-force calibration | Diff 24 \| Imp 48 | open (hardware) | Eight base strategies shipped. Adhesion is unquantified. |
| G2 | Fuzzy, mode-aware settings search | Diff 20 \| Imp 56 | done | Ranked fuzzy search over every setting's path, label, CLI flag and help text; filters the typed pages, highlights the best match, offers a tier switch when matches are hidden. |
| A7 | GUI profile manager: dirty-state save/discard | Diff 30 \| Imp 62 | done | Applying a profile asks Save/Discard/Cancel when the editor has unsaved changes; saving over an existing profile asks first; the dialog shows a modified marker. |
| E7 | TSMC: define, validate and document all 18 motion fields | Diff 30 \| Imp 66 | partial | The retract-sum validation shipped. Units and semantics are still unverified on hardware. |
| A8 | Presets embedded in profiles | Diff 14 \| Imp 44 | deferred (post-beta) | Resins can embed support presets (resolver shipped). Saving presets into profiles from the GUI and process-preset embedding are post-beta. |
| A4 | Profile inheritance with delta storage | Diff 30 \| Imp 55 | deferred (post-beta) | Not started. Design it inside VM-041. |
| A5 | Profile compatibility conditions | Diff 26 \| Imp 48 | deferred (post-beta) | Not started. |
| B2 | CTB v4/v5 reader | Diff 34 \| Imp 55 | deferred (decision) | v3 shipped. v4/v5 are rejected by current decision. |
| B8 | 3MF / OBJ / PLY import | Diff 30 \| Imp 46 | partial (3MF open) | OBJ and PLY (ASCII and binary) shipped in 0.7.1 through `importers.read_mesh_triangles`, wherever an STL is read. 3MF is not started: it needs a stdlib zip+xml reader behind the same interface. |
| C10 | Orientation weight calibration + real per-candidate support volume | Diff 34 \| Imp 58 | deferred (post-beta) | The ranking UI shipped (2026-09-08). The weights are uncalibrated guesses. |
| F6 | Disk-backed tiled layer records | Diff 30 \| Imp 46 | won't fix (measured) | Only if VM-019 shows memory pressure. |
| G12 | Layer viewer: pixel inspection, A/B layer diff | Diff 26 \| Imp 48 | deferred (post-beta) | Hovering shows pixel coordinates, mm position, value and issue codes. A/B layer diff is deferred post-beta. |
| H4 | SDCP upload and print-control acceptance | Diff 30 \| Imp 50 | open (hardware) | Discovery, status, telemetry, history and time-lapse are verified. Upload, print and motion commands have never been sent. |
| I1 | Persist and replay analysis artifacts | Diff 26 \| Imp 52 | deferred (post-beta) | Skip the re-slice on threshold-only edits. |
| G8 | Keyboard shortcut editor (theme shipped) | Diff 22 \| Imp 34 | done | Configuration > Shortcuts edits action shortcuts with conflict checks and reset; overrides persist in editor preferences. Theme shipped earlier. |
| I3 | Print-time auto-calibration from measured prints | Diff 22 \| Imp 36 | open (hardware) | Needs B5 data. |
| C8 | Cap non-planar open cuts | Diff 40 \| Imp 72 | deferred (post-beta) | `voxelmill cap` handles near-planar loops only and refuses the rest. |
| G3 | Typed settings pages replace the raw JSON box | Diff 40 \| Imp 70 | partial | Typed pages now cover every section (hollow, peel, assembly and resources added); the JSON box remains as an Expert fallback. Retiring it is post-beta. |
| E2 | Per-Z-band / per-object slice overrides | Diff 34 \| Imp 44 | deferred (post-beta) | Needs A10. |
| E3 | Cross-sectional-area-driven exposure | Diff 30 \| Imp 30 | deferred (post-beta) | Build the mechanism with the policy off by default. |
| E6 | LED uniformity mask compensation | Diff 34 \| Imp 34 | deferred (post-beta) | Needs a measured uniformity map. |
| F5 | SIMD in the rasterizer inner loop | Diff 26 \| Imp 32 | won't fix (measured) | Deprioritized, because the rasterizer is memory-bound. See VM-027. |
| A10 | Per-Z-band overrides (per-object support overrides shipped) | Diff 42 \| Imp 50 | deferred (post-beta) | Depends on E2. |
| C5 | Suction-cup / peel force calibration | Diff 44 \| Imp 58 | open (hardware) | The advisory shipped. Force and tilt calibration need prints. |
| F4 | Incremental re-slice after a local edit | Diff 40 \| Imp 54 | deferred (post-beta) | Pairs with VM-015 and I1. |
| G13 | Direct-manipulation gizmos for supports, holes and cut planes | Diff 40 \| Imp 54 | deferred (post-beta) | The part transform gizmo shipped. Supports, holes and cut planes remain. |
| F7 | GPU orientation search (CPU fallback mandatory) | Diff 44 \| Imp 34 | deferred (post-beta) | The one GPU workload the research supports. |
| B1 | Encrypted CTB writer | Diff 62 \| Imp 70 | deferred (decision) | Unencrypted v3 shipped. Encrypted variants are rejected by current decision. |
| A9 | Import CHITUBOX / Lychee profiles | Diff 34 \| Imp 20 | deferred (post-beta) | Deliberately low priority. |
| C11 | Text / serial embossing | Diff 30 \| Imp 26 | deferred (post-beta) |  |
| D1 | Joint support type | Diff 52 \| Imp 55 | deferred (post-beta) | Branch, tree, contour, face and boundary are implemented. Joint is not. |
| D6 | Support mechanics calibration; promote anchor-load warn→fail | Diff 55 \| Imp 58 | open (hardware) | Deferred to the hardware campaign. |

## Appendix A -- closed, retired or verified during consolidation

Reconciled against the code on 2026-09-23. The old `nextsteps.md` still listed these as open:

- **Shipped** (subcommand or setting exists): B4 greyscale AA, B7 `convert`, C1 multi-part plates
  (extra models, arrange, object panel), C3 infill lattices (except the hex bug, VM-001), C4 drain/vent
  holes, C6 `boolean`, C7 `trim`/`cap`, C9 `thickness`, D2, D3, D5, D7-D9, E4 XY shrink/tolerance, E5,
  E8 `calibrate`, G1 visibility tiers, G4, G5 object panel, G6 History menu, G7 notifications, G9 wizard,
  G10 autosave/recovery, G11 dockable panels with persisted layout, H1, H2 post-slice hook, H3
  `schemas/voxelmill-report.schema.json`, H6, I2, I4 `report-html`, F10 benchmark harness, `--timing`,
  N1-N11 and N13-N20 (N19 superseded).
- **Retired by measurement** (see `docs/performance.md`): F1 layer-parallel TBB, F2 as "end-to-end RLE"
  (a narrower, validation-scoped version shipped), merging the island-guard scan with the reslice.
- **Not recommended**: F8 GPU rasterization and F9 GPU SDF repair. No evidence says they beat the CPU
  path.
- **Cancelled**: the `libvoxelmill_core` extraction, the standalone C CLI, and the dedicated CUDA kernels
  beyond morphology. The old todo item "update README/architecture for the core/binary split; tag v0.2.0"
  lapsed with them.
- **Deliberately not pursued**: automatic nesting, alignment keys and dowels, sculpting, adaptive layer height,
  multi-material, cloud profile libraries, per-pixel editing of sliced output, AI model generation.

## Appendix B -- where the retired documents went

| Retired | Content | Now |
| --- | --- | --- |
| `plan.md` | Stage gates, original interfaces and defaults, development journal to 2026-09-07 | Superseded. Contract details live in `docs/`. History: `git show 92ea91a:plan.md`, `docs/implementation-history-2026-09-09.md` |
| `plan2.md` | Tiered plan and the float-valve investigation | Open items are above. CHITUBOX reference → `docs/support-presets.md`. Voxel-union rationale → `docs/algorithms.md`. Evidence stays in `reports/plan2/` |
| `nextsteps.md` | Competitor gap analysis and scored roadmap | Open items → Feature backlog. Research → `docs/competitor-research.md`. Performance research → `docs/performance.md` |
| `platforms.md` | OS matrix, license notes, portability checklist | Moved to `docs/platforms.md`. Open items → VM-081...VM-085, VM-065 |
| `todo.md` (trimmed, kept) | Perf ledger and restart notes | Ledger → `docs/performance.md`. Open items → VM-010, VM-014, VM-018, VM-020, VM-024, VM-025. The file stays as the short in-flight ledger |
