# Architecture

## Overview

VoxelMill is a Linux single-part resin 3D-print preparation tool that transforms STL meshes into evidence-driven sliced output. Python orchestrates the pipeline (CLI and optional PySide6+VTK GUI), calling pybind11-bound C++ in `voxelmill._native` for expensive geometry and raster operations. A standalone C CLI was measured and cancelled: it would duplicate argument parsing, settings resolution and report contracts without shrinking the remaining Python surface. The primary product is a JSON-structured validation report documenting placement, support routing, and resliced closure. Every exported file is independently re-opened and validated at printer pitch to prove the written geometry rather than the in-memory solid.

## File Layout

| Path | Purpose |
|------|---------|
| `src/voxelmill/__init__.py` | Package entry point; exposes public API |
| `src/voxelmill/cli.py` | Command-line interface: `voxelmill prepare`, `inspect`, `validate`, `slice`, `info`, `profile`, `resin`, `gui`, `batch`, `completion`, `manpage` |
| `src/voxelmill/shellhelp.py` | Shell completion (bash, zsh, fish) and man page text, generated from the live `build_parser()`; nothing here is checked in |
| `src/voxelmill/config.py` | Profile loading and settings resolution; built-in defaults, printer/resin profiles, process overrides |
| `src/voxelmill/profiles.py` | Profile library: layered search-path discovery, path-vs-identifier resolution for `--printer`/`--resin`, provenance, settings diff, and the TOML writer behind `profile save`/`resin bind`. See [profiles.md](profiles.md) |
| `src/voxelmill/topology.py` | CPU topology detection: performance/efficiency core split, SMT siblings and the affinity mask, per OS (Linux sysfs, macOS perflevels, Windows EfficiencyClass) with a uniform fallback. Feeds `resources.execution_limits` and the derived worker count |
| `src/voxelmill/contracts.py` | Core data types: `VoxelMillError`, `CancellationToken`, `ValidationReport`, `Placement`, `SupportGraph`, `Diagnostic` |
| `src/voxelmill/mesh.py` | STL I/O: binary and ASCII parsing with memory mapping; full-resolution mesh inspection via native module |
| `src/voxelmill/geometry.py` | Rigid placement, orientation search, manifold construction; convex hull and coarse occupancy assessment |
| `src/voxelmill/supports.py` | Support detection and routing: column-field analysis, downward-face sampling, island birth detection, pillar routing, model stubs for knife-edge islands, tip capsule reservations, and the `reason`/`suggest` explanation of every unroutable contact |
| `src/voxelmill/island_guard.py` | `route_without_islands`: the shared route → assemble → scan → add-contacts-under-islands loop used by both `pipeline.prepare` and the editor's Compute attachments, so the two cannot settle for different plates. See [algorithms.md](algorithms.md#island-correction-passes) |
| `src/voxelmill/overhangs.py` | `unsupported_overhangs`: matches downward-face samples against routed contacts by `support.spacing_mm`, an advisory (warning-only) check. See [algorithms.md](algorithms.md#unsupported-overhangs) |
| `src/voxelmill/support_example.py` | Small fixed-contact fixture built by the production router for CLI illustration export and GUI parameter previews; no print validation |
| `src/voxelmill/raster.py` | Pixel-center scan conversion via native module; layer streaming with even/odd closure checks |
| `src/voxelmill/validation.py` | Layer connectivity, empty-space and drainage analysis; void tracking across the build |
| `src/voxelmill/repair.py` | Occupancy voxel repair: grid selection, well-composedness, surface extraction, deviation verification |
| `src/voxelmill/assembly.py` | Shared CLI/GUI model policy, exact/raster assembly, grouped layer stream and reopened-STL parity; `volume_tap`/`GroupVolumeTap` count model pixels inside the resliced union for the resin breakdown |
| `src/voxelmill/collisions.py` | `support_overlaps` (graph capsules that overlap without a joint, with plain-language `description` and `position_mm`) and `edge_kind_name`; the support-into-model audit moved to `intrusion.py` in 0.7.2 |
| `src/voxelmill/tip_zone.py` | Contact zones: one sphere per contact or model anchor, derived from the contact radius, cone angle, clearance and local surface slope, outside which every support element keeps `support.support_clearance_mm` from the model. Shared by the router and the audit. See [algorithms.md](algorithms.md#contact-zone-tilt-and-slide) |
| `src/voxelmill/intrusion.py` | Per-layer audit of supports inside the model (`IntrusionTap` on the reslice, `audit_assembly` standalone) and the attribution of each piece to its edge, tree and contact that the repair loop uses; kernels in `native/intrusion.cpp` |
| `src/voxelmill/memory.py` | Free-memory probe (`sample`), the process-wide `MemoryLedger` (`reserve`) and `check`, which `ResourceBudget.require` delegates to; `child_limit_bytes` |
| `src/voxelmill/crashlog.py` | `install(kind)` points faulthandler at a per-process log in `voxelmill-faults/` under the user cache folder; `previous_crashes()` |
| `src/voxelmill/selfexec.py` | The command that starts another VoxelMill process (the interpreter, or the frozen executable itself) |
| `src/voxelmill/isolation.py` | `run_child`: run heavy native work in a child VoxelMill with a memory cap and an RSS watchdog, and classify how it ended (`native_crash`, `memory_budget`) |
| `src/voxelmill/geomworker.py` | The isolated boolean worker: VMMESH1 memory-mapped mesh exchange (float64), chunked tree union, child entry (`--geomworker`) |
| `src/voxelmill/geomsafe.py` | `safe_union` / `safe_boolean`: one `batch_boolean` call for small plates, clustered and chunked unions above 256 solids or 200 000 faces, isolated per `assembly.isolate_booleans`, raster fallback on failure |
| `src/voxelmill/pipeline.py` | End-to-end orchestration: placement → ingestion/repair → exact or raster union → export → reslice → validation |
| `src/voxelmill/project.py` | Project file I/O and metadata persistence |
| `src/voxelmill/printer.py` | SDCP semantics on the native link: `discover_report`, the event-driven `SDCPClient`, the blocking `SDCPPrinterAdapter`, upload with settle, probed download, history, time-lapse, camera URL, loopback simulator |
| `src/voxelmill/printer_store.py` | `PrinterStore`: saved printers (`printers.json` in the configuration folder) and the per-printer history and thumbnail cache; atomic writes, damaged files set aside |
| `src/voxelmill/printer_cli.py` | `voxelmill printer ...` subcommands (see [cli.md](cli.md#printer)) |
| `src/voxelmill/ffmpeg_locate.py` | Finds the FFmpeg libraries PySide6 ships (development install, PyInstaller bundle, AppImage) for the native decoder; its docstring records how `data/sim_video.h264` was generated |
| `src/voxelmill/selftest.py` | The hidden `voxelmill selftest [--json]`: memory probe, isolated union, FFmpeg decode through the simulator, simulator connection; run against every frozen bundle in the release workflow |
| `src/voxelmill/versioning.py` | Schema versions of every persisted kind (profile, settings, preset, project), one-step migrations and documented refusals; `upgrade()` is the only version check. See [stability.md](stability.md) |
| `src/voxelmill/formats.py` | Printer file format registry: `for_path(path)` returns the `SliceFormat` (GOO, CTB v3) that reads, summarizes, displays and verifies that file; add a format by adding one subclass to `FORMATS`; `require_output_format(settings, target)` enforces `printer.output_formats` and raises `output_format_unsupported` |
| `src/voxelmill/settings_schema.py` | Every setting declared once (`FIELDS`: validation rule, tier, risk, unit, range, CLI flag and help); validation, the generated setting flags and the editor's descriptors read it |
| `src/voxelmill/union_cleanup.py` | `clean_union`: exact scan for zero-area triangles, bad edges and crossing triangles in the exported union, with local repairs bounded by `assembly.union_cleanup_max_collapse_mm` and `union_cleanup_max_seconds` (VM-096) |
| `src/voxelmill/island_truncation.py` | Island truncation: follows each island upward, classifies it with `IslandPolicy`, builds and replays the plan (`plan_truncation`, `replay_plan`, keep-out context and fallback) |
| `src/voxelmill/importers.py` | STEP import through headless FreeCAD (AppImage run as `freecadcmd`), version check against `MIN_FREECAD_VERSION` (26.3) and its warnings |
| `src/voxelmill/bases.py` | Support base strategies (`plate`, `pad`, `skate`, `skeleton`, `grid`, `hex`, `triangle`) built from planar footprints, including the signed-slope undercut and `base_min_foot_mm` |
| `src/voxelmill/goo.py` | GOO format layer encoding/decoding and file operations |
| `src/voxelmill/arrange.py` | Deterministic bottom-left shelf packer: `arrange_footprints(footprints, envelope, *, clearance_mm=0.0, fixed=())` returns one plate-center offset per footprint, refusing rather than returning an overlapping layout when something does not fit. Pure XY geometry; no mesh handling |
| `src/voxelmill/gui/` | Optional GUI: window, viewport, layer view, document state, job queue |
| `src/voxelmill/gui/printer_monitor.py` | Compatibility shim: the old monitor entry points (`voxelmill monitor`) open the printer window |
| `src/voxelmill/gui/printer_window.py` | The non-modal printer window and its `PrinterSession` (one link per printer, reconnect with backoff, derived control state), plus the Printer > Settings dialog |
| `src/voxelmill/gui/printer_panels.py` | The window's panels: connection bar, status, film bar, printer info, file browser, name-clash and start dialogs, job bar, history, live video |
| `src/voxelmill/gui/send_to_printer.py` | "Send to printer" after a GOO export: background upload through the window's session, then the start offer |
| `src/voxelmill/gui/procjobs.py` | Job targets that run in the spawned child of `ProcessJobRunner` (GOO export, verify, inspect); import without Qt |
| `src/voxelmill/gui/profiles.py` | `ProfileLibraryDialog`: the editor's view onto the profile library, calling the same `voxelmill.profiles` functions as `voxelmill profile`/`voxelmill resin` |
| `src/voxelmill/gui/editors.py` | Dedicated printer, resin/process and support draft editors; shared validation and portable saves, undoable Apply, cancellable VTK support examples |
| `src/voxelmill/gui/objects.py` | Object panel: the plate's part list and per-part move/rotate/scale/mirror controls with multi-select and arrow-key nudge (`ObjectPanel`), per-part attachment overrides (`AttachmentSettings`), and the 3D-view tool strip for Select/Add point/Remove point/Paint enforced/Paint blocked (`ToolSelector`) |
| `src/voxelmill/gui/gizmo.py` | `TransformGizmo`: the FreeCAD-style translate/rotate manipulator (axis arrows, rotation rings) built from plain VTK actors, replacing `vtkBoxWidget`; pick/drag math is free functions testable without a render window |
| `src/voxelmill/gui/appprefs.py` | Editor-only preferences that change nothing about the output -- the rotation snap increment, the arrow-key translate step, motion mode (relative/absolute, which changes only what the Move/Rotate fields display), and the remembered window geometry/dock layout -- persisted to `~/.config/voxelmill/editor.json`, never to a printer profile or a `.voxmil` project |
| `src/voxelmill/gui/settings_table.py` | One typed Setup-page row per leaf of `config.DEFAULTS`, built from `settings_schema.FIELDS`: tooltip, unit, numeric range and dropdown choices, grouped into per-section pages gated by visibility tier (Simple/Advanced/Expert) |
| `src/voxelmill/gui/settings_search.py` | Fuzzy, ranked search over every setting's dotted path, label, help text and CLI flag for the Setup tab's search box; pure and Qt-free, unit tested without a display |
| `native/mesh.cpp` | Exact-coordinate topology: triangle welding, edge manifold inspection |
| `native/raster.cpp` | Pixel-center even/odd and nonzero scan conversion with winding-rule tolerance |
| `native/runs.cpp` | Row-RLE occupancy kernels (`extract_runs`, CCL, overlap, border) used inside validation |
| `native/intersections.cpp` | Exact-predicate self-intersection detection over a BVH broad phase |
| `native/voxel.cpp` | Occupancy grid, well-composedness repair, surface extraction |
| `native/distance.cpp` | Adaptive triangle covering and nearest-surface distance verification |
| `native/goo.cpp` | GOO v3 layer blob encoding and decoding with checksum |
| `native/intrusion.cpp` | Per-layer support-into-model kernels: AND of the support and model masks minus the zone disks (`IntrusionZones`) |
| `native/sysmem.cpp` | Free and total memory, cgroup and job limits, process RSS, child memory caps (Linux, macOS, Windows) |
| `native/net/` | `voxelmill._native.net`: discovery, RFC 6455 WebSocket client, HTTP/1.1 client (multipart upload, Range download), `PrinterLink` with its I/O threads and event queue, MD5/SHA-1/base64; `net_sim` is the printer simulator (`sim.cpp`, `sim_rtsp.cpp`) |
| `native/video/` | `voxelmill._native.video`: RTSP-over-UDP client, RTP H.264 depacketizer with jitter buffer, and `VideoSession`, which decodes with FFmpeg libraries loaded at run time (`ffmpeg_dyn.cpp`) |
| `native/module.cpp` | pybind11 module entry point; registers all bindings |
| `native/parallel.hpp` | `parallel_n` index loops (oneTBB when found, `std::thread` otherwise) and the `WorkerLimit` ceiling |

## Data Flow

The `voxelmill prepare` command follows this sequence:

1. **Load**: `mesh.open_stl()` opens the source, detects ASCII vs. binary, computes bounds and SHA256.
2. **Place**: `geometry.placement_for_triangles()` or `geometry.auto_placement()` orients and positions the model, checking envelope fit and (for auto mode) ranking finalists on a coarse occupancy grid.
3. **Ingestion**: `assembly.prepare_model()` tries strict solid conversion under conservative policy, uses authored triangles directly under `none`, or performs explicit aggressive voxel repair. Geometric rejection falls back to raster assembly unless `assembly.union="exact"`. Cavities can be filled only when a solid exists.
4. **Support**: `supports.plan_supports()` builds a column-field raster, samples downward faces, routes contacts to the plate or model via `supports.route_contacts()`, generating a support graph and optional raft.
5. **Union**: `assembly.assemble()` tries a Manifold boolean union, or retains independent model and generated-support/raft groups for occupancy OR. GUI services call the same implementation.
6. **Stage**: `mesh.write_stl()` streams exact triangles or a sequence of soup groups to a **scratch** path, never to the caller's destination. Nothing the user already has is touched yet.
7. **Reslice**: On the raster path, `RasterParity` compares fresh grouped occupancy with the reopened carrier on its exact grid. For a grouped assembly, `assembly.volume_tap` wraps the same layer stream and records `metrics.raster_volume_by_group`, the model/support pixel split behind `resin_usage.breakdown`. `pipeline._reslice()` reopens that staged STL and validates it independently -- `validation.analyze_layers()` for layer connectivity and island births, `validation.analyze_drainage()` for void escape -- so the checks run against the written bytes rather than the in-memory solid.
8. **Correction**: When automatic contacts are enabled, `island_guard.route_without_islands` (shared with the editor's Compute attachments) repeats steps 4 to 7: route, assemble, scan for islands, and if any are found, add contacts under them and route again -- up to `max_passes` (`support.max_island_passes`, default 5) and stopping early on success or on no progress. See [algorithms.md](algorithms.md#island-correction-passes).
9. **Publish**: Only a passing validation, or an explicit `--allow-unresolved`, copies the staged file to the destination with `atomic_copy`. Otherwise the geometry is withheld and `export.written` is `false` with the failed check names. **A failing run never overwrites or deletes an existing output file.**
10. **Report**: The evidence JSON is written either way. The report is the product; the STL is the by-product. `prepare` always records a per-stage wall-time map in `report['timing']`; CLI `--timing` prints that table to stderr. Equivalence treats `timing` as volatile (alongside `seconds` and similar run-cost fields), so golden diffs stay geometry-focused.

## Python Modules

### cli.py
Command-line argument parsing and entry points. One function per subcommand.

| Name | Parameters | Returns | Purpose |
|------|-----------|---------|---------|
| `cmd_prepare(args)` | `args` from argparse | Exit code | Main entry: place, repair, support, export, validate |
| `cmd_measure(args)` | `args` | Exit code | Sizes before/after a proposed pose, scale and mirror; writes nothing |
| `cmd_inspect(args)` | `args` | Exit code | Full-resolution mesh topology and self-intersection inspection |
| `cmd_validate(args)` | `args` | Exit code | Reslice and validate a prepared STL without re-exporting |
| `cmd_slice(args)` | `args` | Exit code | Reslice and emit layer masks as PNG or GOO |
| `cmd_reslice(args)` | `args` | Exit code | Slice a project's stored supports again at another layer height |
| `cmd_calibrate_pattern(args)` | `args` | Exit code | `calibrate mirror-glyph` and `calibrate antialias` |
| `cmd_info(args)` | `args` | Exit code | Summarize a GOO or CTB file through `formats.for_path` (`goo-info`/`ctb-info` are aliases) |
| `cmd_profile(args)` | `args` | Exit code | Show resolved printer and resin profiles |
| `cmd_gui(args)` | `args` | Exit code | Launch the PySide6 viewport GUI |
| `cmd_batch(args)` | `args` | Exit code | Run one operation over many inputs (`BATCH_OUTPUTS`), one report and geometry output per item plus a manifest |
| `cmd_completion(args)` | `args` | Exit code | Print a shell completion script from `build_parser()` via `shellhelp.completion()` |
| `cmd_manpage(args)` | `args` | Exit code | Print a roff man page from `build_parser()` via `shellhelp.manpage()` |
| `build_parser()` | None | `ArgumentParser` | Construct the full argument parser |
| `main(argv=None)` | Optional command-line arguments | Exit code | Entry point; parses args and dispatches |

### config.py
Profile loading, settings merging, and validation.

| Name | Parameters | Returns | Purpose |
|------|-----------|---------|---------|
| `resolve_settings(printer_path=None, resin_path=None, overrides=None)` | Paths to printer/resin TOML files, dict of overrides | `dict` | Merge defaults, profiles, and CLI overrides into final settings |
| `validate_settings(settings)` | `dict` settings | None or raises | Check all required keys, bounds, and consistency |
| `layer_exposure(settings, index)` | Settings, layer index | `float` | Interpolate exposure time for a given layer (bottom vs. normal) |
| `resin_usage(settings, volume_mm3, *, model_mm3=None, supports_mm3=None, breakdown_unavailable=None)` | Settings, cured volumes | `dict` | Totals in mL, grams and cost (grams/cost `null` without density/price), `note`, and `breakdown` into `total`/`model`/`supports` |
| `resin_usage_from_metrics(settings, metrics, *, breakdown_unavailable=None)` | Settings, validation metrics | `dict` | `resin_usage` from `raster_volume_mm3`, split by `raster_volume_by_group` when it counted the same pixels |

### contracts.py
Core data types and exceptions.

| Name | Purpose |
|------|---------|
| `VoxelMillError(code, message, details=None)` | Structured exception with code, message, and optional detail dict |
| `CancellationToken()` | Thread-safe cancellation flag; checked by long operations |
| `ResourceBudget(memory_gib, workers, scratch_dir)` | Validates and enforces memory and worker limits |
| `MeshAsset(path, sha256, triangle_count, bounds, ...)` | Input file metadata |
| `Placement(matrix, rotation_deg, center_offset_mm, model_lift_mm, bounds, search, scale=[1,1,1], mirror=[False,False,False])` | Affine placement plus search metadata. `scale`/`mirror` are the resolved per-axis factors and flips; defaulting to the identity keeps every pre-existing caller and archive resolving unchanged |
| `ValidationReport(diagnostics, checks, metrics, ...)` | Evidence summary; `.passed` property checks all checks are run and none failed |
| `SupportNode(id, position_mm, kind)` | Support graph vertex (foot, junction, contact, elbow, model_anchor, anchor_junction, brace_junction) |
| `SupportEdge(start, end, radius_mm, kind)` | Support graph edge (default `pillar`; the router writes vertical, branched, model_anchor, tip, bottom, small_model, model_stub, tree_trunk, tree_branch, brace, brace_foot) |
| `SupportGraph(nodes, edges, overrides, diagnostics)` | Support tree and rejection list |
| `Diagnostic(code, message, severity, layer, position_mm, details)` | Single evidence finding |

### mesh.py
STL loading, hashing, and writing; full-resolution mesh queries.

| Name | Parameters | Returns | Purpose |
|------|-----------|---------|---------|
| `open_stl(path, budget=None, cancel=None, progress=no_progress)` | Path, optional budget/cancel/progress | `STLMesh` context manager | Open an STL file (auto-detects ASCII or binary; recovers count mismatch, trailing garbage, truncation with warnings) |
| `STLMesh.__init__(path, budget, cancel, progress)` | (same) | Instance | Constructor; validates file, memory-maps or converts ASCII to binary |
| `STLMesh.triangles` | -- | `ndarray` (n,3,3) float32 | Read-only memory-mapped triangle array |
| `STLMesh.asset` | -- | `MeshAsset` | File metadata (path, SHA256, count, bounds) |
| `STLMesh.diagnostics` | -- | `list[Diagnostic]` | Warning-severity load recoveries (`stl_count_mismatch`, `stl_trailing_garbage`, `stl_truncated`) |
| `inspect_mesh(mesh, budget=None, cancel=None, progress=no_progress, self_intersections=True)` | Mesh or path, optional budget/cancel/progress, bool | `dict` | Topology inspection: unique vertices, boundaries, manifold edges, component count, winding, intersections |
| `weld_mesh(triangles, budget=None, cancel=None, progress=no_progress)` | Triangles array, optional budget/cancel/progress | `(vertices, faces)` tuple | Exact-coordinate vertex deduplication; raises if invalid |
| `write_stl(path, triangles, cancel=None, progress=no_progress)` | Output path, triangles array | None | Atomic binary STL export; normals computed; raises on nonfinite |

### geometry.py
Full-resolution placement search, orientation ranking, and manifold construction.

| Name | Parameters | Returns | Purpose |
|------|-----------|---------|---------|
| `triangle_bounds(triangles, matrix=None, cancel=None)` | Triangles, optional 4×4 matrix, cancel | `(2, 3)` array | Bounding box of triangles, optionally transformed |
| `iter_transformed_triangles(triangles, matrix=None, chunk_size=CHUNK_SIZE, cancel=None)` | Triangles, optional 4×4 matrix, chunk size | Generator of float64 triangle chunks | Apply 4×4 affine transform in bounded chunks |
| `rotation_matrix(rotation_deg)` | Tuple of (x, y, z) rotation degrees | `(3, 3)` array | Compute Rz @ Ry @ Rx rotation matrix |
| `envelope_fits(bounds, settings, reserve_mm=0.0)` | Bounds (2,3) array, settings dict, reserve | `bool` | Check if bounds fit within printer build envelope minus clearance |
| `placement_for_triangles(triangles, settings, rotation_deg=(0,0,0), center_offset=(0,0), lift_mm=5.0, cancel=None, scale=(1,1,1), mirror=(False,False,False))` | Triangles, settings, rotation, offset, lift, cancel, scale, mirror | `Placement` or raises | Fixed rotation, scale and mirror; checks envelope; raises if infeasible |
| `placement_or_overflow(triangles, settings, rotation_deg=(0,0,0), center_offset=(0,0), lift_mm=5.0, cancel=None, scale=(1,1,1), mirror=(False,False,False))` | Same as `placement_for_triangles` | `(Placement, fits, overflow_mm)` | Non-raising counterpart: always places, whether or not it fits |
| `auto_placement(triangles, settings, center_offset=(0,0), lift_mm=5.0, cancel=None, directions=192, spins=12, refinements=3, assess=True, finalists=5, min_separation_deg=20.0, max_verifications=128, progress=None)` | Triangles, settings, offset, lift, cancel, plus search tuning | `Placement` or raises | Multi-resolution search over 192 directions × 12 spins, refined 3×, re-ranked on coarse grid. Does not accept scale/mirror; the search always ranks the unscaled, unmirrored part |
| `scale_matrix(scale=(1,1,1), mirror=(False,False,False))` | Per-axis scale, per-axis mirror flags | `(matrix, factors, flips)` | Linear part of the transform, mirror folded in as a negative factor; rejects a nonpositive or out-of-`[MIN_SCALE, MAX_SCALE]` factor |
| `scale_note(factors, flips)` | Resolved scale factors, mirror flags | `str` or `None` | One-line hazard summary for reports/banners; `None` at the identity |
| `matrix_to_euler_deg(rotation)` | `(3, 3)` rotation matrix | List of 3 degrees | Extrinsic X, Y, Z angles for matrix built as Rz @ Ry @ Rx; exact inverse of `rotation_matrix`, including at Y = ±90° |
| `compose_rotation_deg(delta_deg, rotation_deg)` | World-axis delta, current pose | List of 3 degrees | Pose after turning by `delta_deg` about the fixed world axes: `R(delta) @ R(rotation)`, wrapped to (-180, 180]. Used by the gizmo and multi-select rotation edits; a zero delta leaves the pose untouched |
| `_rank_finalists(triangles, accepted, settings, assess, cancel, progress)` | Triangles, feasible placements, settings, bool, cancel, progress | `Placement` | Order finalists by void terms and accessibility from coarse occupancy grid; returns best |
| `_attach_assessment(triangles, placement, settings, cancel, progress)` | Triangles, placement, settings, cancel, progress | `dict` or None | Perform occupancy-grid assessment of one placement; internal |
| `mesh_to_manifold(triangles, budget=None, repair=None, cancel=None)` | Triangles, optional budget/repair dict/cancel | `(solid, report)` tuple | Exact vertex dedup only; rejects invalid topology; raises on zero-area or self-intersections |
| `manifold_triangles(solid)` | manifold3d solid object | `ndarray` (n,3,3) float64 | Extract triangle mesh from Manifold solid |
| `cylinder_between(start, end, radius_start, radius_end=None, segments=24)` | Start and end [x,y,z], radii, segments | manifold3d solid | Create a tapered or cylindrical support pillar |
| `raft_from_feet(feet_xy, pillar_radius=0.6, expansion_mm=2.0, thickness_mm=1.0, bevel_mm=0.25)` | Feet [(x,y), ...], radius, expansion, thickness, bevel | manifold3d solid | Create a connected convex raft with top-edge bevel |
| `fill_enclosed_cavities(solid)` | manifold3d solid | `(solid, report)` tuple | Fill inward-closed shells in an already-valid solid |

### supports.py
Support detection, routing, and geometry.

| Name | Parameters | Returns | Purpose |
|------|-----------|---------|---------|
| `ColumnField` | -- | Class | CSR-style per-column run occupancy from raster analysis |
| `ColumnField.index_of(x, y)` | World X, Y coords | Column index or None | Map world coordinates to grid column |
| `ColumnField.layer_of(z)` | World Z | Layer index | Map Z to layer index |
| `ColumnField.reachable(column, layer_index)` | Column, layer index | `bool` | True if gap below layer drains to exterior |
| `ColumnField.blocked(column, lo_index, hi_index)` | Column, half-open layer range | `bool` | True if any run overlaps the span |
| `ColumnField.top_below(column, index)` | Column, layer index | Layer index or None | Highest run top at or below index; None if free to plate |
| `build_column_field(triangles, bounds, settings, pitch_mm=None, budget=None, cancel=None, progress=no_progress)` | Triangles, bounds, settings, optional pitch, budget/cancel/progress | `ColumnField` | Raster the placed model once; extract per-column occupancy and islands |
| `downward_contacts(triangles, settings, cancel=None, progress=no_progress, max_lattice_faces=200000)` | Triangles, settings, optional cancel/progress/lattice limit | `(points, area)` tuple | Sample downward faces; optional contour perimeter and open-boundary edges |
| `select_contacts(triangles, field, settings, *, cancel=None, progress=no_progress, extra_contacts=(), removed_contacts=(), removal_radius_mm=None, paint=None, object_groups=None)` | Triangles, column field, settings, optional lists/paint/groups, cancel/progress | `(contacts, metrics)` tuple | Choose contact points from downward faces and raster islands; thin by spacing; apply removals; optional per-object overlays |
| `contact_coverage(samples, contacts, settings, downward_area_mm2)` | Sample points, contact points, settings, total area | `dict` | Measure distance from every sampled point to nearest contact; check load limits |
| `route_contacts(contacts, field, settings, *, cancel=None, branch_attempts=8, max_diagnostics=256, contact_parameters=(), density_exempt=())` | Contacts array, column field, settings, optional params | `(SupportPlan, raft_or_None)` tuple | Route each contact to plate, angled branch, or model anchor, else (island and manual contacts) a model stub or a joint on an existing shaft; each routed tip's capsule is reserved so later routes cannot cross it. Builds solids and graph |
| `explain_unroutable(evidence, support, *, policy_refused=False, fit_failed=False)` | Routing evidence, support settings | `(reason, message, details)` | Why a contact has no route: `tip_blocked`, `policy_blocked`, `tip_no_fit`, `anchor_rejected:<why>`, `plate_blocked` or `branch_exhausted`, with `suggest` settings in `details` |
| `stub_reach_mm(spec, field)` | Resolved tip spec, column field | `float` | Farthest a model stub may reach: the gap a tip-and-anchor pair could not span |
| `stub_solid(foot, contact, top, radius, segments=24)` | Three points, radius | manifold3d solid | Hull of three horizontal discs forming one stub rod |
| `plan_supports(triangles, bounds, settings, *, field=None, budget=None, cancel=None, progress=no_progress, extra_contacts=(), removed_contacts=(), branch_attempts=8, max_diagnostics=256, contact_parameters=(), paint=None, object_groups=None)` | Triangles, bounds, settings, optional field/budget/cancel/progress/lists/params | `(SupportPlan, raft_or_None)` tuple | Convenience: builds field if needed, then calls select and route |
| `apply_support_validation(report, plan, settings)` | ValidationReport, SupportPlan, settings | ValidationReport | Merge support routing evidence into validation checks |
| `SupportPlan` | -- | Class | Result: graph, feet, solids, diagnostics, metrics |

### support_routing.py
Multi-segment plate routes for deferred contacts (used when `model_anchor_policy` is not `allow`).

| Name | Purpose |
|------|---------|
| `RouteLattice(field, settings, top_z, *, keepouts=None, cancel=None)` | Coarse clearance grid of the placed model, with a cost-to-go table to the plate |
| `RouteLattice.search(point, base_z, *, zone_radius, max_bends, max_length, budget, use_overlay=False, blocked=(), weight=1.0)` | A* for one contact: `{'status': 'found', 'points': ...}` or a failure `reason` from `REASONS` |
| `RouteLattice.search_all(jobs, *, workers=1)` | Search every deferred contact on the shared lattice; results in job order |
| `RouteLattice.mark(start, end, radius)` | Add a committed support to the overlay |
| `lattice_moves(tangent)`, `route_angle_deg(support)`, `lcd_bounds(settings)` | Move set, route slope, and the plate area a foot may stand in |
| `retract_capsule(index, position)` | Take a deferred contact's reserved tip out of the spatial buckets |

### keepout.py
Protected regions given as meshes.

| Name | Purpose |
|------|---------|
| `KeepOuts.load(specs, transform=None, *, budget=None, cancel=None)` | Load `{path, margin_mm, mode}` records and move them onto the plate |
| `KeepOuts.blocks_contact(points)`, `blocks_anchor(points)`, `blocks_route(points)`, `fine_tip_only(points)` | Per-mode distance queries (KD-tree over a surface sampling, plus an inside test for closed meshes) |
| `KeepOuts.from_marks(points, radius_mm, mode)`, `merged(other)`, `describe()` | Marks as regions, combination, report record |

### support_export.py
Support trees, the graph file and tree exclusion.

| Name | Purpose |
|------|---------|
| `assign_trees(graph, force=False)` | Number the trees (components without brace edges); braces record the trees they touch |
| `graph_json(graph, excluded=())`, `write_graph_json(graph, path, excluded=())` | The graph file (schema version 1) |
| `solid_owners(graph, solids)` | Assign each planner solid to the nearest edge axis, or to no tree when loose |
| `check_tree_ids(graph, ids)`, `exclude_trees(plan, ids)` | Validate ids (`unknown_tree`); a copy of the plan without those trees and their braces |
| `tree_shells(graph, solids, cancel=None)` | One unioned shell per tree, and the braces, for `--components` |

### union_cleanup.py
`clean_union(solid, max_collapse_mm=0.05)`: exact fold scan (zero-area, bad-edge and crossing triangles on the float32 arrays) and local repair, kept only when valid with under 1e-6 relative volume change (VM-096). `zero_area_after_float32(solid)` counts what would collapse on export.

### validation_profile.py
`apply_validation_profile(report, settings)`: under `validation.profile = display_model` turns failing island, overlap, void, drainage, route and coverage checks into warnings within their rules (`mark_island_exemptions` gives the island check the blocked paint, keep-outs and model base in `prepare` and `reslice`), recording measured values under `metrics.validation_profile`. Called wherever a report is finished (`prepare`, `validate_stl`, `verify_goo`, `slice_stl`, CTB verify).

### reslice.py
Slice a project's stored supports again at another layer height.

| Name | Purpose |
|------|---------|
| `reslice(project, settings, *, output, exclude_trees=(), save_project=None, allow_unresolved=False, print_time_s=0, ...)` | Entry point behind `voxelmill reslice`; stored supports (`mode: stored_supports`) or a full re-prepare (`mode: rerouted`) |
| `snap_to_grid(top_mm, layer_height_mm)` | Raft top rounded up to whole layers |
| `build_support_store(plan, settings, *, raft_top_mm, model_bottom_mm)` | The arrays and metadata stored as `supports/solids.npz` |
| `stored_solids(arrays, delta)`, `graph_from_dict(data)` | Rebuild the solids and graph, shifted by the raft growth |

### calibrate.py
Offline calibration GOO generators. `write_calibration(kind, settings, output, ...)` serves `exposure` and `tolerance`; `mirror_glyph(settings, output)` and `antialias_wedge(settings, output, *, levels=(1, 2, 4, 8))` write the orientation glyph and the anti-aliasing step wedge, and `glyph_instructions` / `antialias_instructions` produce the how-to-read text written beside each file.

### raster.py
Pixel-center scan conversion.

| Name | Parameters | Returns | Purpose |
|------|-----------|---------|---------|
| `RasterGrid(width, height, x0, y0, dx, dy, column_offset=0, row_offset=0)` | Grid dimensions and origin, cell size, optional crop offset | Instance | Frozen dataclass; pixel and world coordinate mapping |
| `RasterGrid.xy(row, column)` | Row, column integers | `[x, y]` list | Center of a pixel in world coordinates |
| `RasterGrid.for_bounds(bounds, settings, crop=True)` | Bounds (2,3) array, settings, crop bool | `RasterGrid` | Construct grid aligned to printer pixels, optionally cropped to model bounds |
| `MeshLayerStream(triangles, bounds, settings, budget=None, cancel=None, progress=no_progress, crop=True, rule='nonzero', strict=False)` | Triangles, bounds, settings, optional params | Instance | Construct a layer iterator |
| `MeshLayerStream.__iter__()` | -- | Generator of `Layer` objects | Slice the mesh at each layer height; yields (index, z, mask) |
| `MeshLayerStream.diagnostics()` | -- | List of `Diagnostic` | Empty unless open contours were found |

### validation.py
Layer connectivity, void analysis, and drainage checking.

Layer i depends only on layer i-1, never on the whole prefix, so `_analyze_layer`
carries almost all the work and runs concurrently across layers; only the
accumulators, the bounded diagnostics and the `VoidForest` union-find stay in
order. Worker count comes from `resources.workers` (0 derives it) and is capped
by `_layer_worker_cap` so the in-flight full-panel buffers fit the memory budget.

Per-layer analysis may take a row-RLE path through `_native.extract_runs` and
the other `runs.cpp` kernels when density clears `RUN_DENSITY_FLOOR` and
`VOXELMILL_NATIVE_RUNS` is not off. That path is internal: `Layer.mask` stays a
dense occupancy panel, and `VoidForest.add` still consumes dense empty-space
labels for callers such as support routing.

| Name | Parameters | Returns | Purpose |
|------|-----------|---------|---------|
| `block_any(mask, factor)` | Boolean mask, decimation factor | Boolean mask | Block-maximum decimate (never stride) to keep features |
| `VoidForest` | -- | Class | Union-find over per-layer empty components; tracks volume, exterior reach, birth layer |
| `void_components(occupied)` | Occupancy mask | `(labels, total, counts, outside)` | Label one layer's empty space. Pure, so it runs on a worker thread; the ordered merge is separate |
| `VoidForest.add(mask, index, cancel)` | Empty-space mask, layer index, cancel | `(labels, ids)` tuple | Label and merge in one step; the entry point for callers outside `analyze_layers` |
| `VoidForest.merge(components, index, cancel)` | `void_components` result, layer index, cancel | `(labels, ids)` tuple | Union one layer's components into the forest. Order-dependent: void identity is temporal |
| `VoidForest.finish(min_volume_mm3=0.0)` | Min volume threshold | `dict` | Finalize and return void summary (count, volume, examples, peak trapped) |
| `_analyze_layer(previous, mask, grid, settings, decimate, min_overlap, track_voids, cancel)` | Previous and current occupancy, plus context | evidence tuple | Everything about one layer that does not depend on layer order: both labelings, the overlap bincount, the growth transform. Runs on the worker pool |
| `analyze_layers(layers, grid, settings, cancel=None, budget=None, progress=no_progress, growth_decimation=8, max_examples=128, track_voids=True)` | Layer stream, raster grid, settings, optional params | `ValidationReport` | Check per-layer connectivity (islands, overlaps, growth), and optionally track enclosed voids and transient traps |
| `analyze_drainage(triangles, bounds, settings, budget=None, cancel=None, progress=no_progress, voxels_per_radius=3.0)` | Triangles, bounds, settings, optional params | `dict` | Erosion-based effective-drainage check on a fine analysis grid; reports bottlenecks |
| `drainage_check(result)` | Drainage analysis dict | `'pass'`, `'fail'`, or `'not_run'` | Map drainage result to check state |
| `orientation_assessment(triangles, bounds, settings, pitch_mm=1.0, cancel=None, progress=no_progress)` | Triangles, bounds, settings, coarse pitch, cancel/progress | `dict` | Coarse occupancy assessment: trapped resin, cavities, accessibility, stability (used by auto-placement) |

### repair.py
Occupancy voxel repair pipeline.

| Name | Parameters | Returns | Purpose |
|------|-----------|---------|---------|
| `choose_voxel_size(bounds, settings, budget)` | Bounds, settings, ResourceBudget | `(size, dims, bytes)` tuple | Select largest voxel size within memory budget that meets deviation tolerance |
| `voxel_repair(triangles, bounds, settings, budget=None, cancel=None, progress=no_progress, source_volume_mm3=None)` | Triangles, bounds, settings, optional budget/cancel/progress/source volume | `(solid, report)` tuple | Rasterize, well-compose, extract surface, optionally smooth, verify deviation, return Manifold solid |

### pipeline.py
End-to-end orchestration.

| Name | Parameters | Returns | Purpose |
|------|-----------|---------|---------|
| `prepare(source, settings, rotate=None, center_offset=(0.0, 0.0), lift_mm=5.0, output=None, components=False, budget=None, cancel=None, progress=no_progress, allow_unresolved=False, max_passes=None, drainage=True, track_voids=True, overhang_check=True, project=None, manual_contacts=(), removed_contacts=(), scale=(1.0,1.0,1.0), mirror=(False,False,False), candidates=None, candidate_rank=None, contact_parameters=(), paint=None, extra_models=())` | Source STL path, settings dict, optional placement/output/component flags/budget/cancel/progress/policy flags/correction limit/void tracking/overhang-check flag/project path/manual and removed contacts/scale/mirror/orientation candidates/per-contact parameters/paint/extra models | `dict` | Main entry point; orchestrates place → repair → support → union → export → reslice → validation; returns JSON-serializable evidence report. `max_passes=None` defaults to `support.max_island_passes` (default 5, range 1-10) and drives the shared `island_guard.route_without_islands` loop. Refuses `rotate='auto'` combined with a nonidentity scale/mirror. A saved `--project` records `extra_models`, and `save_project` embeds each added mesh as `source/models/N.stl` |
| `measure_stl(source, settings, rotate=None, center_offset=(0.0, 0.0), lift_mm=5.0, scale=(1.0,1.0,1.0), mirror=(False,False,False), target_mm=None, budget=None, cancel=None, progress=no_progress)` | Source STL path, settings dict, optional pose/scale/mirror, optional target size, budget/cancel/progress | `dict` | Sizes a part has and would have under a proposed pose; writes nothing. Refuses `rotate='auto'`. `target_mm` solves in reverse for the scale factor(s) that reach a wanted size |
| `validate_stl(source, settings, *, budget=None, cancel=None, progress=no_progress, drainage=True, track_voids=True)` | Source STL path, settings dict, optional budget/cancel/progress/drainage/void tracking | `ValidationReport` | Reslice an existing STL and check it, with no placement and no export. Shared by `cli.cmd_validate` and `gui/services.validate_file` so the CLI and the editor cannot answer the same question about the same file differently |
| `inspect_stl(source, settings, *, budget=None, cancel=None, progress=no_progress, self_intersections=True)` | Source STL path, settings dict, optional budget/cancel/progress/self-intersection flag | `dict` | Full-resolution mesh inventory via `mesh.inspect_mesh`. Shared by `cli.cmd_inspect` and `gui/services.inspect_file` for the same reason |
| `atomic_copy(source, destination, cancel=None)` | Source and destination paths, optional cancel | None | Copy via temporary file and atomic rename; safe against partial writes |

### project.py
`.voxmil` project I/O. A project is a **version 2 ZIP** holding `manifest.json`
and optionally `source/original.stl` -- not a bespoke binary format. Limits and
the reader's rejection rules are in [configuration.md](configuration.md).

Schema 2 moved paint from plate-coordinate centroids to one record per plate
object, each in that object's own mesh frame, so paint travels with the part
instead of staying where the part used to be. A schema-1 project is **refused,
not converted**: its marks carry no part attribution, so calling them the
primary's would be a guess presented as a fact. `SCHEMA_VERSION` in
`project.py` is the single source of the number; both the pipeline and
`Document.manifest` import it.

| Name | Parameters | Returns | Purpose |
|------|-----------|---------|---------|
| `save_project(path, manifest, source_path=None)` | Destination, JSON-able manifest dict, optional source STL to embed | `dict` | Write the archive atomically. Embeds the source bytes unmodified, hashes in 1 MiB chunks, and accepts dataclasses and `Path` values. Returns the normalized manifest. |
| `load_project(path, extract_dir=None)` | Archive path, optional extraction directory | `dict` | Verify the archive and embedded hash on every load. Without `extract_dir` it returns state without following external source paths; with it, writes a hash-named STL atomically and adds `source.extracted_path`. Symlinked directories and destinations are rejected. |

Reopening a project returns its stored validation **as history**. It does not
establish that the geometry still passes; revalidate before exporting.

### printer.py
SDCP V3 layer on the native link (`voxelmill._native.net`); see [sdcp.md](sdcp.md). Constructing an adapter has no device traffic; discovery is an explicit operation.

| Name | Parameters | Returns | Purpose |
|------|-----------|---------|---------|
| `discover_report(*, hosts=(), timeout=2.0, retries=3, ...)` / `discover(...)` | Typed hosts, window, rounds | `DiscoveryReport` / `list[Discovery]` | Directed broadcast per interface, `255.255.255.255` and unicast to the hosts; the report lists invalid replies and send errors and `explain()`s an empty result. |
| `Discovery` | -- | Dataclass | One discovered machine: address, id, attributes. |
| `SDCPClient` | host, port, ... | Class | Event-driven client over one `PrinterLink`: pushed status and attributes, `RequestID` futures, `rehydrate()` (Cmd 1 and 0 only), `start_upload`, `start_download`, named control helpers. |
| `SDCPPrinterAdapter` | -- | Class | Blocking facade; methods below. |
| `SDCPPrinterAdapter.connect(target=None)` | `Discovery`, mapping, address string, or `None` | `dict` | Open the link and read attributes. A bare host is resolved by unicast discovery. |
| `SDCPPrinterAdapter.status(*, refresh=True)` | Refresh flag | `dict` | Machine status; `refresh` waits for a new push generation. |
| `SDCPPrinterAdapter.upload(path, cancel=None, progress=None, *, check=True, on_conflict='error', ...)` | File path, options | `str` | Chunked upload; returns the remote name after the printer has finished taking the file (the post-upload settle). |
| `SDCPPrinterAdapter.download_supported()` / `.download_file(...)` | -- | `bool\|None` / `Path` | Per-firmware probe of stored-file download, then the Range download. |
| `SDCPPrinterAdapter.start(...)` / `.pause()` / `.resume()` / `.cancel()` | -- | `None` | Job control, each a separate explicit command. |
| `SDCPPrinterAdapter.close()` | -- | `None` | Close the link. |
| `LoopbackPrinterSimulator`, `create_loopback_adapter(**kwargs)` | -- | Class, `(SDCPPrinterAdapter, LoopbackPrinterSimulator)` | In-memory firmware stand-in with no sockets. The native `net_sim.PrinterSim` serves a full simulator on loopback. |

### goo.py
GOO v3 writing, reading and verification. Behavior is in [algorithms.md](algorithms.md)
and the format itself in [goo-format.md](goo-format.md).

| Name | Parameters | Returns | Purpose |
|------|-----------|---------|---------|
| `slice_stl(source, output, settings, *, allow_unresolved=False, cancel=None, progress=no_progress, scratch_dir=None, previews=None, print_time_s=0)` | Prepared STL path, output path, resolved settings | `dict` report | The whole stage-4 entry point: validate the source, stream a candidate, then reopen it and compare every decoded LCD pixel and per-layer timing against a freshly sliced source before the final rename. `allow_unresolved` permits only a warned *source* validation; it never bypasses framing, timing or pixel checks. |
| `GooWriter(path, settings, layer_count, *, volume_mm3=0.0, print_time_s=0, previews=None, cancel=None, progress=no_progress)` | Destination, settings, layer count | Context manager | Streams to a scratch path and renames atomically, so a failed write never destroys an existing file. |
| `GooReader(path)` | GOO path | Instance | Bounded reader; every framing rule is checked before any data is trusted. |
| `GooLayer` | -- | Dataclass | `index`, `offset`, `values`, `data_length`, `blob_offset`. |
| `GooLayerStream(reader, *, cancel=None, budget=None, progress=no_progress, crop=None)` | GOO reader, optional cancel/budget/progress, optional `(r0, r1, c0, c1)` crop window | Instance | Decoded GOO frames as `Layer` records, unmirrored to plate orientation. `crop=None` builds the grid on the full LCD lattice; a crop window builds a `RasterGrid` over just that window (origin moved, pitch unchanged) and every yielded frame is decoded then sliced to it. |
| `occupied_crop(reader, *, cancel=None, progress=no_progress, margin=1)` | GOO reader, optional cancel/progress, border width in pixels | `(r0, r1, c0, c1)` tuple or `None` | One extra decode pass to find the window every exposed pixel falls inside across every layer, plus a `margin`-pixel border. Returns `None` if the file exposes nothing anywhere. Used by `verify_goo` to crop the analysis window unless `full_panel=True`. |
| `header_from_settings(settings, layer_count, *, volume_mm3=0.0, print_time_s=0, ...)` | Resolved settings, layer count | `dict` | Build the header. Requires all 18 `printer.motion` values; raises `goo_motion` rather than inventing one. |
| `preview_from_heightmap(heights, size)` | Heightmap, size | Image array | Preview thumbnail. |
| `rgb565(image)` / `unpack_rgb565(data, width, height)` | Image / bytes | bytes / image | Preview pixel packing. |

### gui/window.py, gui/viewport.py, gui/gizmo.py, gui/layerview.py, gui/document.py, gui/services.py, gui/jobs.py
Optional PySide6 GUI components: the main window and its menus/docks, the VTK
viewport and translate/rotate gizmo, the layer scrubber with per-issue-code
markers, document state and undo, background jobs, and `services.py`'s
Qt-free wrappers around the same core the CLI calls (including
`run_print_checks` behind the Verification menu and `route_attachments` behind
Parts → Compute attachments).

`MainWindow._open_or_add` is the one route by which Open STL, Import STEP, Add
model and drops reach the plate: STEP files are tessellated first, a loaded
plate gains every file and is re-arranged, and an empty editor opens the first
file and adds the rest once its placement lands (Open STL alone replaces a
loaded plate). The gizmo's rotation commits go through
`geometry.compose_rotation_deg`, so a ring drag turns the part about the world
axis from its current pose; only the drag delta is snapped. After Compute
attachments, the Report tab lists the router's own support diagnostics
(`_report_island_guard`). On macOS, `viewport.defers_paint_renders()` keeps VTK
renders out of `paintEvent` and coalesces them to one per 40 ms; see
[platforms.md](platforms.md#macos-notes).

`viewport.line_actors` is the only way lines are drawn: one actor per
*segment*, each a two-point cell, because under a virtual machine's generic
OpenGL a polydata holding several cells renders only its first and a polyline
of more than three segments renders not at all. It backs both the build volume
and the navigation cube's facet outlines. `gui/helptext.py` is the single table of
per-field explanations that the generated Setup rows and the dedicated
editors both read, looked up through `help_for('section.field')`.

### gui/profiles.py
`ProfileLibraryDialog`, opened from **Configuration → Profile library...** in
`gui/window.py`. Lists every profile `voxelmill.profiles.discover` finds, and
puts `config.resolve_settings`, `profiles.diff_settings`,
`profiles.provenance`, `profiles.save_printer_profile`, and
`profiles.bind_resin_process` behind buttons, so the editor and the CLI
cannot resolve the same printer/resin reference to different settings. See
[profiles.md](profiles.md).

## Native Extension Module: voxelmill._native

All functions are bound via pybind11 in `native/module.cpp` and called from Python. The module provides:

| Symbol | Signature | Returns | Purpose |
|--------|-----------|---------|---------|
| `inspect_mesh(triangles, callback=None)` | `(n,3,3)` float32/float64 array, optional callback | `dict` | Topology: unique_vertices, valid/nonfinite/degenerate counts, boundary/nonmanifold/winding edges, components, bounds, signed_volume_mm3 |
| `weld_mesh(triangles, callback=None)` | Triangles array, optional callback | `(vertices, faces)` tuple | Exact-coordinate deduplication; vertices (m,3) float64, faces (n,3) uint32 |
| `inspect_intersections(triangles, callback=None)` | `(n,3,3)` native float32 or float64 array (evaluated as stored), optional callback | `dict` | Self-intersections: count, candidate pairs, examples (list of (i,j) tuples), method ("exact double-double predicates") |
| `Rasterizer(triangles, callback)` | Triangles array, callback function | Instance | Scan-conversion rasterizer for a triangle mesh |
| `Rasterizer.slice(z, width, height, x0, y0, dx, dy, callback=None, rule='nonzero')` | Z height, grid dimensions/origin/pitch, optional callback, rule ('nonzero' or 'evenodd') | `dict` with keys `mask` (uint8 [height,width]), `odd_rows`, `segments`, `active_triangles`, `filled_pixels`, `spans`, `negative_winding_crossings`, `rule`, `crossings` | Scan-convert at height z. `odd_rows` counts rows whose winding never closed, which means the mask has holes; callers must not treat such a mask as solid evidence. |
| `VoxelVolume(nx, ny, nz, x0, y0, z0, dx, dy, dz)` | Grid dimensions and origin, cell size | Instance | Occupancy grid for repair |
| `VoxelVolume.set_slice(index, mask)` | Layer index, uint8 mask array | None | Set occupancy for one Z layer |
| `VoxelVolume.occupied()` | -- | uint8 occupancy array | Full 3D occupancy grid |
| `VoxelVolume.voxel_count` | -- | Integer (read-only) | Total number of voxels |
| `VoxelVolume.make_well_composed(max_passes=64, callback=None)` | Max iterations, optional callback | `dict` (added_voxels, passes, boundary_blocked, converged) | Apply well-composedness repair |
| `VoxelVolume.extract_surface(callback=None)` | Optional callback | `(vertices, faces)` tuple | Extract triangulated surface from repaired occupancy |
| `verify_surface_deviation(original, repaired, tolerance_mm, callback=None)` | Original triangles (n,3,3), repaired triangles (m,3,3), tolerance float, optional callback | `dict` with `passed`, `status`, `certified_upper_bound_mm`, `sampled_lower_bound_mm`, `distance_queries`, `target_degenerate_triangles_skipped`, `method` | Bidirectional surface-distance check. A triangle's center distance plus its covering radius bounds every point on it, so `certified_upper_bound_mm` is a proof, not a sample. Failing to certify counts as failing. |
| `goo_encode_layer(image)` | uint8 (height,width) image | `bytes` | GOO v3 layer blob with magic and checksum |
| `goo_decode_layer(blob, width, height)` | GOO v3 blob bytes, width, height integers | uint8 (height,width) image | Decode layer; raises on checksum or framing error |
| `extract_runs(mask, want=1, cap=RUN_TABLE_CAP)` | uint8 occupancy panel, want 0/1, optional cap | `(starts, ends, row_offsets)` | Row-RLE of a binary panel; raises when the run table would exceed the cap. Dense fallback is the caller's decision |
| `WorkerLimit(n)` | Worker count (1–32) | Instance | Ceiling on native parallel loops while the object lives: `tbb::global_control` with TBB, the `std::thread` fallback's limit without |
| `HAS_TBB` | -- | `bool` | Whether this build links oneTBB (otherwise `native/parallel.hpp` uses `std::thread`) |

## Where to Change What

| Task | File(s) | Notes |
|------|---------|-------|
| Add a CLI option | `cli.py` `config.py` | Register argument in `build_parser()`, add to `_overrides()`, add to `DEFAULTS` and validation |
| Change a validation rule | `validation.py` | Modify `analyze_layers()` check thresholds, diagnostic criteria; update test expectations |
| Change scan conversion algorithm | `native/raster.cpp` | Rasterizer fill rule or contour handling; requires rebuild via `scripts/rebuild.sh` |
| Add a new repair mode | `repair.py` | Implement a function returning `(solid, report)` tuple; wire into `pipeline._solid_from()` |
| Change support routing logic | `supports.py` | Modify `route_contacts()`, `_free_to_plate()`, branching attempt limits, or bracing heuristic |
| Change orientation search strategy | `geometry.py` | Adjust `auto_placement()` direction count, refinement iterations, separator distances, or scoring weights |
| Change drainage analysis grid | `validation.py` | Modify `analyze_drainage()` pitch calculation or `voxels_per_radius` parameter |
| Expose a new native function | `native/*.cpp` + `native/module.cpp` | Write C++ function, bind via pybind11 in `bind_*()`, call from Python; rebuild |
| Add a GUI panel | `gui/` | Create new `.py` file in `gui/`, register in `gui/window.py` |
| Change printer profiles | `profiles/` and `src/voxelmill/data/` | `profiles/` holds the editable examples; `src/voxelmill/data/` holds the copies that ship in the package. Keep both in step, and remember `config.DEFAULTS` is a third source. |
| Add a new check to reports | `contracts.py` `validation.py` | Add key to `ValidationReport.checks` dict; populate in analysis functions |


## CLI/GUI operation and project parity (2026-09-07)

`gui/operations.py` builds forms from the CLI parser and invokes
`python -m voxelmill.cli` through `QProcess` with an argument vector. This exposes
all noninteractive command options without duplicating preparation, correction,
profile or analysis logic, and isolates CLI affinity/address-space limits from
the editor. Per-field overrides take precedence over applied document defaults.

The CLI accepts `.voxmil` preparation inputs via the Qt-free `project` module;
temporary source extraction is verified and cleaned up, while authored settings,
pose and contact lists provide defaults. `pipeline.prepare` records those same
decisions in newly written projects, including suppression edits and zero lift.

`presets.py` owns versioned support-only preset validation, built-ins and atomic
portable JSON writes. CLI and GUI share this module. Preset values remain
geometric starting points; process presets and profile discovery are separate
unfinished features.

`gui.services.LayerSlicer` retains native indices for one assembly, serializes
sweeps and resets on reverse seeks or interrupted slices. `DerivedState` drops
it when the union changes. `JobRunner` tracks both document generation and
individual request identity. The visible layer additionally checks source and
index, since a cache hit supersedes an in-flight request without submitting a
new job. Native builds require pybind11 3.0.4 to avoid a stale Python thread state
when a Qt worker performs the first import.
