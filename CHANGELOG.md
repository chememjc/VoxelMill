# Changelog

User-facing changes in each beta release, newest first. The release page of each version shows only that version's changes; this file keeps the history. Releases before 0.6.2 are described in `reports/releases/`.

## 0.7.2

### Behaviour changes to know about

- **New support defaults: a CHITUBOX-Light-like contact with no break-point ball.** `support.contact_diameter_mm` 0.30 (was 0.35), `support.penetration_mm` 0.25 (was 0.2), `support.tip_base_diameter_mm` 0.8 (was 0, the derived neck), `support.break_point_diameter_mm` 0 (was 0.8; the ball left a scar about twice the nominal contact) and `support.min_tip_length_mm` 0.5 (was 0.3; twice the penetration). The `chitubox-mars5` preset turns the ball off explicitly, `light` narrows its tip base to its 0.7 mm pillar, and `heavy` keeps its derived neck. A ball you switch on that does not fit now fails its contact (`break_point_does_not_fit`) instead of disappearing. Files and projects keep the values they stored; set the old numbers to reproduce 0.7.1 geometry. On the cone fixture the exported triangles went from 51 598 to 21 110 and the support raster volume from 586 to 571 mm3; no check verdict changed on any golden fixture.
- **Settings schema 4.** Adds `support.tip_tilt_max_deg` (30), `support.contact_shift_radius_mm` (1.0), `support.intrusion_repair` (true) and `assembly.isolate_booleans` (`auto`) to older files on load, keeping every stored value. Files written by 0.7.2 cannot be read by 0.7.1.
- **Supports never touch the model outside the contact tip.** 0.7.1 tested pillars at clearance 0, exempted seven spheres along the tip column and never tested the tip cone, so supports fused into the half skull. Each tip now has one contact-zone sphere (from the contact radius, the cone angle, the clearance and the local surface slope); outside it every element -- tip cone, pillar, branch, brace, trunk and the body of stub and anchor welds -- keeps `support.support_clearance_mm` (0.3 mm) from the model. A contact whose support collides first tilts its tip away from the hit cells (10, 20, then `support.tip_tilt_max_deg` degrees); an automatic or island contact that still fails slides along the surface up to `support.contact_shift_radius_mm`, landing on the nearest underside and keeping coverage. What still fails is reported as `support_clearance`, a weld refused for clearance as `stub_refused_clearance`. A mandatory contact beside an existing pillar no longer gets a second, overlapping pillar. The support report adds `contacts_tilted`, `contacts_shifted`, `shift_mm_max` and `clearance_refusals_by_kind`. On the golden fixtures the drained cup routes 108 contacts (0.7.1: 99) and the overhang bracket 185 (182), with contacts_failed 0 everywhere. On the half skull (left) 2870 of 3247 contacts route (0.6.6: 2363), 38 fail (54), 254 are unroutable (703), 194 are tilted and 360 slid (at most 2.62 mm); the audit finds 0 intrusions where 0.6.6 could not run it.
- **Every layer is audited for supports inside the model, and what it finds is repaired.** The collision audit no longer intersects exact solids, no longer returns early on a plate with no exact part solid and no longer excuses anything near a contact. It rasterizes the support group on its own worker over the model window, ANDs it with the model mask of every layer above the raft, subtracts each contact's own zone sphere, merges pieces across layers (specks under 2 px are ignored) and ties each intrusion to its edge, tree and contact. It always runs, so `support_collisions` is never `not_run` and support overlaps are always reported. When intrusions remain and `support.intrusion_repair` is on, `prepare` re-routes the offending contacts around them (or drops their trees when that fails or `--exclude-trees` is used), reslices and audits once more, and a `support_intrusion_repaired` warning lists what changed; what remains fails as `support_model_intrusion`. The editor's export validation runs the same audit and reports without repairing. The audit's worker took 11.0 s of the ear slab's 6:14 reslice and 20.1 s of the half skull's 10:13, alongside the layer analysis.
- **The 256-solid cap is gone: large unions are chunked and crash-safe.** 0.7.1's fix (skip the support boolean past 256 solids) turned off the collision audit on almost every real plate and left the assembly union, the truncation booleans and the component export uncapped. `geomsafe.safe_union` keeps one `batch_boolean` call for at most 256 solids and under 200 000 faces (byte-identical output) and otherwise clusters solids by overlapping bounds, unions each cluster in spatially sorted chunks and composes the clusters. With `assembly.isolate_booleans = auto` (default) that union runs in a child VoxelMill with its estimate reserved in the memory ledger, a memory cap and an RSS watchdog; `always` and `never` force the choice. A crash or out-of-memory kill falls back to the raster union with an `exact_union_unavailable` warning (signal, log tail, peak RSS); `assembly.union = exact` raises instead.
- **Memory checks use free memory.** A native probe (MemAvailable and cgroup limits on Linux, `host_statistics64` on macOS, `GlobalMemoryStatusEx` and job limits on Windows) feeds a check that fails a request when reserved plus requested bytes exceed 0.8 of `resources.memory_gib` or the request exceeds 0.9 of the memory actually free, and a process-wide ledger counts what running steps hold. Hollow and repair were priced at one byte per voxel; the constants are now 36 and 24 bytes per voxel (measured slopes 28-35 and 15-21), for the budget check and the automatic voxel size alike. Layer analysis that runs out of memory halves its workers and resumes with identical results (`analysis_workers_reduced`); at one worker it fails with `memory_budget`. `validate`, `verify` and `batch` now apply the execution limits too, and every limited command takes `--no-memory-limit`. The route lattice is priced against the budget before its distance transform and coarsened 1.5x once when it does not fit.
- **Crash logs and partial reports.** The command line and the editor point faulthandler at a per-process log under `voxelmill-faults/` in the user cache folder; only a run that died leaves one. A command that fails with `native_crash` or `memory_budget` prints the log path, a later run names an earlier crash once, and the editor offers to open the folder. Long commands write `<report>.partial.json` before each risky stage and remove it when the real report is written.
- **The editor runs export, verification and inspection in a child process.** A segfault or an out-of-memory kill comes back as a `native_crash` or `memory_budget` result instead of closing the editor. The editor no longer unions supports on the UI thread to draw them; it draws each solid's triangles unfused.
- **Isolated booleans.** The child exchanges meshes through memory-mapped VMMESH1 files (float64 by default, so the result is byte-identical to the in-process union) and is started again from the same executable, so a frozen build needs no separate Python.
- **A new printer window and command line replace the monitor.** Tasks > Printer... opens a non-modal window (and `voxelmill monitor` opens the same one); a finished GOO export offers "Send to printer" in the status bar; `voxelmill printer discover|status|ls|upload|download|delete|start|pause|resume|stop|history|timelapse|video|rename|saved|monitor` does the same from a terminal. The link is native C++ on raw sockets (`voxelmill._native.net`): discovery by directed broadcast per interface (so a VPN default route cannot swallow it) and unicast to a typed host, one persistent WebSocket whose status the printer pushes (nothing polls), HTTP upload and Range download. The `websocket-client` dependency is removed. Saved printers, history and thumbnails are kept between sessions. Connecting, reconnecting and closing never send a print command, and `start` and `delete` need an explicit confirmation (`--yes` on the command line).
- `voxelmill monitor --screenshot PNG` (and `printer monitor`) writes a PNG of the printer window once it has settled, then closes it; it captures the window itself, so it works over SSH.
- **Live video works, and no longer needs a system FFmpeg.** The Mars 5 Ultra refuses RTSP over TCP, which is all QMediaPlayer offers. A native RTSP-over-UDP client decodes H.264 with the FFmpeg libraries PySide6 already ships (loaded at run time; FFmpeg is LGPL and VoxelMill does not modify it). The Windows and macOS builds and the AppImage carry them. The old FFmpeg-fallback text is gone.
- **Hidden `voxelmill selftest [--json]`.** Checks the memory probe, a union in the isolated worker, FFmpeg decoding of a packaged test stream through the printer simulator and a simulator connection. The release workflow runs it on the frozen AppImage, macOS app and Windows build.

### Supports

- **Slides are screened cheaply.** A slide candidate is tested first with the check that queued the contact (zone and cone clearance of a straight tip, ball fit) using column-field lookups only; the full route runs on the survivors and on the rest only when none routes. A slide therefore prefers a straight tip anywhere within the radius over a nearer tilted one. The support stage takes 2.5x the 0.7.1 time on the drained cup (0.92 s against 0.37 s) and 3.0x on the overhang bracket (2.84 s against 0.95 s), most of it in slide probes; the whole `prepare` takes 1.22x and 1.18x.
- **A leaning tip is buried along its own axis**, so it reaches the contact on its own layer and leaves no floating cone point.

### Printer

- **Firmware V1.4.3 facts the client now follows.** An upload of a small GOO returns in about 0.6 s, but the printer then reports "file transferring" for about 10 s and refuses a start, a delete or another upload; `upload()` waits for the status pushes to clear it, and the window offers the start only once a push shows the printer idle. Stored GOO files download from `/media/mmcblk0p3/<name>` and time-lapse videos from `/media/mmcblk0p2/`. Cmd 258 on `/local/` returns names with a doubled slash. The camera's RTSP server needs `RTP/AVP/UDP` in SETUP, and its RTP payloads carry Annex-B start codes (FU-A headers say type 0); both are handled.
- **`printer history --limit N` keeps the newest tasks.** Tasks are sorted by BeginTime, newest first, before the limit.
- **The window.** Connection bar with saved printers and Discover (which says why nothing answered), machine and print status, a release-film bar that turns amber at 90 % and red past 100 %, a `/local/` and `/usb/` file browser with upload progress, a skip/overwrite/rename choice on a name clash, delete and (when the firmware allows) download, a start dialog with pre-flight checks, an always-visible pause/resume/stop bar, history with cached thumbnails, error text and time-lapse download, rename, the time-lapse switch and live video (off by default, paused while the window is hidden). Closing it turns video off and never pauses or stops a print. Reconnect, video, chunk and verification values are editable under Printer > Settings.
- **macOS.** The app declares its local network use (`NSLocalNetworkUsageDescription`) so the system asks once for permission.

### Fixes

- **Two near pillars were never tested against each other.** A mandatory contact 0.6-0.9 mm from an existing pillar got its own overlapping pillar.
- Component export goes through the crash-safe union and always writes tree shells.
- **The exported STL no longer depends on the CPU.** Its faces are written in a canonical order, so the same input gives the same bytes on every machine; before, the OpenBLAS kernel an Intel AVX-512 CPU selects could change the face order (VM-182).

### Measured

| Run | 0.6.6 | 0.7.2 |
| --- | --- | --- |
| Ear slab `prepare` | 24:56.78, 8.62 GB | 7:57.70, 11.32 GB |
| Ear slab `reslice` | 9:33.30, 10.94 GB | 6:14.04, 13.56 GB |
| Ear slab `prepare`, exact union uncapped (`--repair conservative`) | not run | 33:52.96, 23.93 GB (the exact union in a child: 80.6 s, 18.0 GB) |
| Half skull (left) `prepare` | 41:38.80, 11.86 GB | 12:56.47, 13.14 GB |
| Half skull (left) `reslice` | 20:11.08, 14.37 GB | 10:13.39, 15.91 GB |

Wall time and peak resident memory from `/usr/bin/time -v`. Peak memory is higher than 0.6.6 on every run; the time is lower. The 0.6.6 half skull run also wrote a truncation STL.

## 0.7.1

### Behaviour changes to know about

- **STEP resolution follows the printer.** `repair.step_linear_deflection_mm` defaults to `"auto"`: half the smaller printer pixel pitch (0.009 mm on the Mars 5 Ultra), where 0.7.0 used 0.1 mm. The iMM-6 part tessellates to about 29.9k triangles in about 1 s. New `repair.step_angular_deflection_deg` (15). Projects and settings saved before 0.7.1 keep their stored 0.1; set `auto` (or use the import dialog's "use auto" with "Apply to project settings") to change it.
- **`assembly.exact_union_max_faces` defaults to `"auto"`.** The cap follows `resources.memory_gib`: the exact union's peak is estimated as 0.9 GiB + 1.11 GiB per million faces and kept under 45% of the budget (12.1 M faces at 32 GiB, 5.6 M at 16, 2.4 M at 8, 0.8 M at 4; never below 100 000). An integer still wins and `0` is unlimited. Files saved before 0.7.1 keep their stored `0`. With `assembly.union = exact` a larger assembly is refused. The report adds `limit_source`, `estimated_exact_gib` and `memory_budget_gib`.
- **`support_coverage` accepts gaps that removed contacts leave.** When removed contacts explain every uncovered sample the check is a warning ("Accepted by user removals") and export passes; any other gap still fails. A project whose coverage record was saved by 0.7.0 or older still fails on `reslice` (it reuses the record) and says to run `prepare` again.
- **The built-in printer defaults are the Mars 5 Ultra profile (VM-166).** They carried that printer's name but not its verified layout: GOO header mirror bytes were 0/0 (now 1/0, as CHITUBOX writes and as a printed part confirmed), `goo_reader_header_mirror` was `auto` (now `ignore`), the transition ramp was `linear` (now `chitubox`, so transition layers are exposed longer: +32 s on the test shapes), and `image_mirror_verified` was false, so every export warned `goo_orientation_unverified`. Pixels are unchanged. This affects the command line without `--printer` and an editor session that skipped the first-run wizard. Projects keep the values they stored; `reslice --printer mars5-ultra` (or Profile library > Apply to editor) takes the profile's.
- **Settings schema 3.** Adds `repair.step_angular_deflection_deg = 15` to older files on load. Files written by 0.7.1 cannot be read by 0.7.0.

### STEP and mesh import

- **Fixed in the AppImage (VM-155).** STEP import failed from the 0.7.0 AppImage with `FreeCAD STEP helper failed (exit 1)` and `GLIBCXX_3.4.31 not found`, because AppRun's `LD_LIBRARY_PATH`, `PYTHONHOME`, `PYTHONPATH` and `QT_*` reached FreeCAD. AppRun now saves the originals as `VOXELMILL_ORIG_<VAR>`, and `voxelmill.childenv.clean_env` restores them for FreeCAD and post-slice hooks (with fallbacks for an older AppRun and for frozen PyInstaller builds).
- **Resolution (VM-156).** See above. `import-step` takes `--linear-deflection-mm` and `--angular-deflection-deg`, and its report adds `linear_deflection_mm`, `linear_deflection_source`, `angular_deflection_deg`, `angular_deflection_source`, `pixel_pitch_mm` and `elapsed_s`.
- **FreeCAD path (VM-158).** The command line now reads the editor's `freecad_path`. Order: `--freecad`, `VOXELMILL_FREECAD` / `FREECAD`, `editor.json`, `PATH`, install directories, AppImage search.
- **OBJ and PLY (B8, partial).** Read wherever an STL is: command inputs, open, add and drop, and the keep-out, measure, inspect and validate dialogs. OBJ: `v` and `f` in all index forms, negative indices, polygons fanned, groups merged. PLY: ASCII and binary (either endianness), any property types, polygons fanned. 3MF is still not read.

### Editor

- **Paint and Add point work after supports exist (VM-154).** Supports, the base and contact balls no longer take the press; the paint tools, Add point and Shift-click pick only the model, a paint stroke no longer orbits the camera, and a drag that starts off the model begins painting when it crosses it. Painting, clearing or undoing paint after Compute attachments marks the attachments stale. Paint undo steps store only the changed marks, which saves memory.
- **STEP import dialog and job pool (VM-157).** The dialog shows the pixel pitch, linear deflection ("use auto (half a pixel)"), angular deflection, "Apply to project settings" and "Don't ask again" (Preferences, "Ask before each STEP import"; `step_import_prompt` in `editor.json`). Tessellation runs on the job pool, Esc cancels it and stops FreeCAD, and the status bar shows the triangle count afterwards.
- **Settings table (VM-160).** Auto-or-number fields are edited as text and parsed to numbers.
- **Paint undo and redo recolour the parts (VM-167).** The paint data was undone, but the colours in the 3D view kept showing it until the next stroke.
- **The mouse wheel scrolls the Setup panel (VM-171).** Scrolling past a spin box, combo box or slider no longer changes it (the UI battery set a part's scale to 0.40x that way); a field you clicked into still takes the wheel.
- **The brush paints the triangle it touches (VM-168).** A triangle larger than the brush, such as a long narrow face, was skipped and the nearest triangle centroid anywhere on the part was marked instead (often one already painted). A stroke that changes nothing no longer adds a History entry or marks attachments stale.

### Validation

- **`support_coverage` names its gaps (VM-159).** `uncovered_regions` (centroid, box, samples, area, area explained by removals, largest gap, removed contacts involved; at most 20) and the totals `uncovered_area_mm2` and `uncovered_area_explained_by_removals_mm2` are reported, and the diagnostic sits at the worst region with suggested actions. `unsupported_overhang` marks samples near removed contacts (`near_removed_contact`) and points to the region breakdown. On the iMM-6 project the failure was only 13 removed contacts: 74 routed, 16 dropped as attached (material lies one layer below), 0 failed.
- A missing `--scratch-dir` (or `resources.scratch_dir`) is created for every command.

### Memory and performance

- Transient memory of triangle gathers fell: `manifold_triangles` casts before the gather (206 to 80 MiB at 2 M faces), `Assembly` holds and releases its triangle arrays, and the viewer's display meshes wrap their arrays with 32-bit cells (108 to 34 MiB per 1.5 M-triangle actor). Output is byte-identical; whole-`prepare` peak on 2 M faces is unchanged, because it sits inside the Manifold union.
- A CUDA spike measured that no `prepare` stage can reach a 1.5x gate, so no GPU path was added (VM-161 covers an optional Linux CUDA build for `slice` morphology). Details in [docs/performance.md](docs/performance.md).
- The bracing loops of `island_guard` run in native code (VM-163): the stage is 2.0x to 2.4x faster and a whole `prepare` about 1.4x faster (float valve 62.7 to 44.4 s, 0.4 mm CT half skull 694 to 487 s), with byte-identical output. `VOXELMILL_PURE_PYTHON_KERNELS=1` runs the Python reference.

### Fixes

- PySide6 6.12.1 and later are allowed again; only 6.12.0 is excluded (VM-126).
- STEP import warns (`step_invalid_faces`) when FreeCAD finds invalid faces in the file, with how far their triangles stray from the CAD surface, in the report, on the command line and in the editor (VM-165).
- `support_coverage` no longer fails a project only because of contacts the user removed (see Validation).

## 0.7.0

### Behaviour changes to know about

- **Bases carry an undercut pry lip by default.** `support.base_edge_slope_deg` is now one signed angle from vertical, `-30` by default, for every base type including `plate`. The top keeps the configured footprint and the bottom is pulled in by thickness × tan 30° (0.577 mm on a 1 mm base), so a scraper gets under the base. Positive values chamfer (widest at the plate), `0` is a vertical wall. `support.raft_slope_deg` is removed. Plate contact area is smaller and the top slightly larger, so output differs from 0.6.6. To get the old shape, set `support.base_edge_slope_deg` to `0` (the old vertical wall of every base but `plate`) or `60` (the old 30° plate bevel from the plate).
- **CTB export needs a printer profile that lists `ctb`.** `printer.output_formats` is now enforced. `slice`, `reslice`, `convert`, calibration files and the editor's export refuse a format the printer does not list, with `output_format_unsupported`, before any work. The Mars 5 Ultra profile lists `goo` only. Use `--set printer.output_formats='["goo","ctb"]'` or a profile that lists both. Reading, `info` and `verify` are unaffected.
- **`support.unfence_plate_routes` is on by default.** A deferred contact whose plate route is blocked only by simple routes may move up to three of them, so fewer contacts end as model anchors. The `anatomical` model class keeps it off.
- **Layer images land on CHITUBOX's pixels.** `printer.raster_phase_px` defaults to `[-0.5, 0.5]`. A 20 × 12.3 mm box now lights 1111 × 683 pixels, as CHITUBOX does, where 0.6.6 lit 1112 × 684. Set it to `[0, 0]` to reproduce 0.6.6. Projects and settings saved before 0.7.0 keep `[0, 0]`, so they reslice on the same pixels, and a truncation plan replayed on another phase says so.
- **A GOO can be one layer shorter.** The layer count is now the number of mid-layer samples within the part, so a slice no longer ends on a blank layer (VM-151). `reslice` and the editor use the same count.
- **Settings schema 2.** Older projects, profiles and settings upgrade automatically on load; the upgrade keeps their geometry, including converting stored base slopes. Files written by a newer VoxelMill are refused. Project schema 1 is still refused. See [docs/stability.md](docs/stability.md).
- **FreeCAD 26.3 is the minimum for STEP import.** An older or unreadable FreeCAD only warns.

### Base

- **Pry lip.** Only the outer perimeter is undercut; lattice openings and the inner sides of struts stay vertical.
- **`support.base_min_foot_mm`.** Where the undercut would leave a perimeter foot too thin at the plate, the outer edge grows outward until the foot keeps its width. `0` derives half the strut width, or half the pad touch diameter. The default grid grows 0.127 mm per side.
- **Faster brace search.** Brace feet searched against the base reuse one built base per foot radius. A cube `prepare` took 2.0 s instead of 4.3 s and the overhang bracket 23 s instead of 74 s, with identical output.

### Editor

- **High-contrast tool strip.** The active tool is a solid blue button with white text, and other buttons have an outline and a hover state, in the light, dark and system themes.
- **Supports and Base toggles.** Two toggles at the right of the tool strip, also View > Show Supports (Ctrl+Shift+U) and View > Show Base (Ctrl+Shift+B), stay in step with the Setup checkboxes. With supports off, the view shows only the attachments: magenta tip cones, yellow contact balls at the real contact diameter, and model-anchor touch points.
- **Remembered choices.** The theme and both toggles are saved in `editor.json`.
- **Truncation plan restored on open (VM-149).** Reopening a project restores its island truncation plan. Show Island Truncations replays it before drawing, and re-save, export and reslice keep it.

### STEP import

- **FreeCAD 26.3.** An AppImage is run through its bundled `freecadcmd` with `FREECAD_QT_QPA_PLATFORM=offscreen`, so the "QT_QPA_PLATFORM has no effect" warning is gone. The FreeCAD path is kept as given (symlinks are not resolved), so repointing a `FreeCAD.AppImage` symlink upgrades FreeCAD. The import report adds `freecad_version_string`, `freecad_python_version` and `warnings` (`freecad_version_old`, `freecad_version_unknown`), also printed as a plain `WARNING` line.

### Settings and files

- **Migration chain.** Every persisted kind carries a schema version and upgrades one step at a time. Resolved settings no longer pick up a profile file's own version number.
- **Generated help.** The help of every setting flag comes from the settings table, so the command line, the editor and validation read one declaration. No option was added, removed or renamed.
- **Report schema frozen at version 1.** It describes every top-level field the commands write, and the `info` report now carries `schema_version` and `command`.

### Repair

- **`repair.remove_tiny_features`.** Drops disconnected shells below `repair.tiny_feature_max_volume_mm3` (0.5 mm³ by default, optionally also `tiny_feature_max_extent_mm`). The largest shell is always kept, and every removal is reported.
- **`repair.auto_drain_holes`.** Drills a drain at the lowest point and a vent at the highest point of each sealed model chamber, along the shortest wall path that avoids keep-outs and blocked paint (`drain_diameter_mm`, `vent_diameter_mm`, `drain_max_angle_deg`). It runs before hollowing and supports, and every hole is reported.

### Islands and slicing

- **Keep-out context for `slice` (VM-148).** `prepare` records `islands.context`. `slice --island-context REPORT.json` decides islands with it under the current `island_handling` settings. A plain `slice` that decides islands without it warns `island_context_missing`.
- **Keep-out fallback (VM-150).** A keep-out island that finds no route is retried at its other birth pixels, then truncated if it is within `island_handling.keepout_fallback_max_volume_mm3` (4 mm³; `keepout_fallback_passes` 2). A larger one is kept and reported as `island_keepout_unroutable`; a truncated one as `island_keepout_fallback`. Files saved before 0.7.0 keep no fallback.
- **Faster island passes (VM-143).** Incremental passes skip cross bracing, and the plate is braced once before the final scan (`support.island_defer_bracing`, on). The output is the same.
- **Fewer anchors (VM-120).** `support.unfence_plate_routes` on by default, as above.

### Raster

- **CHITUBOX pixel placement (VM-144).** See the behaviour changes above. `scripts/goo_diff.py --images` reports the position of one file against another.

### Union cleanup

- **Rewritten (VM-096, still partial).** An exact scan finds zero-area triangles, bad edges and crossing triangles, and local repairs fix them. It runs at any union size (`assembly.union_cleanup_max_faces` is now 100 M) and takes about 3 s on the overhang bracket. New `assembly.union_cleanup_max_collapse_mm` (0.05) and `union_cleanup_max_seconds` (600; 0 is no limit). The torus exports without folds, and the overhang bracket went from 349 crossing pairs to 7. `prepare` warns `union_folds_left` when folds remain; the layer images are unaffected. The exact union differs slightly between platforms (it did in 0.6.6 too, where the old cleanup evened it out), so an exported STL's triangle count can differ by a few between Linux, macOS and Windows.
- `reslice` now honours `union_cleanup_max_faces`.

### Text

- Code comments are ASCII and the docs use `--` and `...`. `scripts/check_ascii.py` and `tests/test_ascii_source.py` guard it.

### Fixes

- `voxelmill verify` on a CTB file wrote its report, then stopped with an error (it expected a GOO-only field).

## 0.6.6

### Island support or truncation

An island, a patch of a layer with nothing under it, cannot print in resin. 0.6.6 decides for each island whether to support it or remove it (truncate it), and shows what was removed.

- **`island_handling` settings.** `mode` is `off` (support only, as before), `physical` (support every island it can reach, even in keep-outs) or `keepout`. In `keepout` mode an island that joins the part within `small_max_depth_mm` (0.2 mm) is removed instead of supported, with optional area and width caps (`small_max_area_mm2`, `small_max_width_mm`, off by default). An island in a keep-out is removed if it is at most `keepout_max_depth_mm` (0.5 mm) deep; a deeper one is supported anyway with the finest tip, and with `keepout_override_anchors` its support may anchor on painted surfaces. Removed contacts count as keep-outs (`removed_contacts_as_keepouts`). Islands still unsupported after correction are removed, kept or fail the job (`remaining`), and an island larger than `remaining_max_volume_mm3` (2 mm³) is never removed.
- **Model class default.** The `anatomical` class selects `keepout`; `mechanical` stays `off`, so mechanical parts and their goldens are unchanged.
- **What was removed.** `--truncation-stl` writes the removed volume as exact pixel blocks (or `--truncation-stl-style smoothed`), `--truncation-stl-per-reason` one file per reason, and `--truncated-mesh` a copy of the supported mesh with the removed volume cut out. Reports list every island with its reason, depth, volume and width. `slice --truncation-plan` replays a prepare report or project exactly; `reslice` decides again on its own layer height.
- **Editor.** Verification > Show Island Truncations... opens a 3D view of the removed volumes on the build plate, coloured by reason, over the original part (75 % transparent by default, adjustable). It is enabled after Validate or Export. The Setup dock has an Islands group.
- **Half skull.** On a CT half skull at 0.05 mm with its job's paint and removed contacts, the anatomical defaults removed 910 islands (11.97 mm³: 661 under the depth threshold, 231 in keep-outs, 18 left after correction, the largest 1.6 mm³), supported the deeper keep-out islands, and left no island in the file, against 33 in 0.6.5. Model anchors fell from 1018 to 897, and `prepare` passed every check.

### Presets

- **A preset store for every kind.** Support, process and island presets and model classes are listed, created, edited, duplicated, renamed, deleted and reset from `voxelmill preset ... --kind` and from Configuration > Presets... in the editor. User presets live in `~/.config/voxelmill/presets/<kind>/` and override built-ins of the same name; deleting the copy restores the built-in. `--island-preset` selects an island preset, and `--model-class` accepts user classes. A project embeds the user model class it uses.

### Fixes

- An edited user copy of the `fine` process preset kept the printer's layer height instead of its own.

## 0.6.5

### Fixes

- **The plate lifts clear on the Mars 5 Ultra.** 0.6.4 and older wrote `per_layer_settings = 1` in the GOO header, which makes the printer obey each layer's lift and retract. Those values were CHITUBOX's placeholders, a 0.05 mm lift at 0.05 mm/min. The vat tilted, but the plate rose only one layer height, and larger cross-sections bound to the film. Files now write 0, as CHITUBOX does, and the printer drives its own tilt release in the fast or slow mode chosen on its touchscreen. Grayscale is now 1, as CHITUBOX writes.
- **Repair old files.** `voxelmill goo-fix OLD.goo -o NEW.goo` copies a file and sets those header fields. Image data, exposures and layer heights stay byte-identical. It refuses to write over its input, because files may be hard links. See `docs/goo-header-fix.md`.
- **`verify` catches it.** A new `goo_motion` check fails a file that asks for per-layer motion with a lift under 1 mm or a speed under 10 mm/min.
- **CHITUBOX transition exposures.** `process.transition_curve = chitubox` steps exposures down as CHITUBOX does. The Mars 5 Ultra profile selects it, so its GOO files match a CHITUBOX slice in every motion, wait and exposure field.
- `printer.goo_motion_mode = per_layer` keeps the old behaviour for a printer profile that sets real lift values.

### Supports

- **Faster island passes.** Passes after the first add their contacts to the routed plate. Automatic contacts within half a spacing of a new one are dropped, and only supports in the way of a new one are routed again. On an ear slab, island correction took 732 s instead of 1043 s. `support.island_incremental = false` routes every contact again, as before.
- **Plate routes that verify.** Lattice routes no longer start inside model material in the tip column. On the ear slab, 50 lattice routes pass the full-resolution check instead of 33, and model anchors fell from 584 to 575.

### Tools

- `scripts/goo_diff.py A.goo B.goo` compares two GOO files field by field and layer by layer.

## 0.6.4

### Fixes

- **Saving projects on Windows.** Saving a project failed on Windows with `Bad file descriptor`. This affected `prepare --project`, `reslice --save-project` and saving from the editor. It now works.
- **GOO layer heights.** Each layer now records the top of the layer, (n+1) × layer height, as CHITUBOX does, and the pause height equals it. Earlier versions wrote the middle of the layer, half a layer low. Pixels are unchanged, and older files still read and verify.
- **Large projects.** A project manifest larger than 16 MiB (a CT part with thousands of contacts) failed to save and lost the whole `prepare` report. Manifests are now compact and may be up to 256 MiB, and a project that cannot be saved still leaves its report (exit 3).
- **Editor re-save keeps stored supports.** Saving a project from the editor dropped its stored supports, so `reslice` routed the plate again. They are now kept until an edit changes the supports.
- **`reslice` checks.** `reslice` runs the same advisory checks as `prepare` (overhangs, drainage, support routes and voids) and takes `--no-drainage`, `--no-void-analysis` and `--no-overhang-check`.
- **Same results on every machine.** Brace ordering and one cone-intersection formula depended on which BLAS kernel numpy loaded, so CI runners and desktops could differ by a brace. They no longer do, and the golden-report check in CI now blocks.

### Supports

- **`last_resort` never loses an anchor `allow` would place.** Each contact waiting for a plate route keeps the model anchor `allow` would give it until a plate route passes the full-resolution check. On a 23.9 M-triangle half skull, 0.6.2 left 1059 contacts unroutable against 100 for `allow`.
- **Faster island passes.** A correction pass that adds no contact reuses the previous plan instead of routing the plate again.
- **Branching to neighbours.** `support.branch_to_neighbours` hangs a contact from a neighbouring pillar through a short post and a 45° link, as CHITUBOX Light does. Off by default.
- **Bracing matched to CHITUBOX Light.** The `chitubox-mars5` preset branches to neighbours and braces in an X pattern. A cube gets 2.3 cross joints per pillar per 10 mm when lifted 10 mm and 2.5 when lifted 25 mm (Light: 1.9 at 25 mm). The preset used to brace only every 15 mm. A pillar that receives a branch is now braced along its whole height, so parts lifted only about 10 mm are braced too.
- **The resin picks its support preset.** A resin profile can name a support preset per printer. The Sunlu ABS-like resin selects `chitubox-mars5` on the Mars 5 Ultra. `--support-preset` and `--set` still override it.
- **Unfencing (opt-in).** `support.unfence_plate_routes` reroutes up to three neighbouring pillars that block a plate route. It rarely helps on CT parts; off by default.
- **Anchor tooltip.** With the anchor overlay on, hovering a model anchor shows why it anchors and which routing levels failed.

### Anatomical models

- **Exit 0 when nothing needs action.** Under `--model-class anatomical`, enclosed voids, drainage openings, the unroutable count and support coverage are listed as warnings. Islands fail only at 0.03 mm² or more (0.02 mm² within 0.6 mm of the base) outside blocked paint, keep-outs and removed contacts, or where routing was refused only by a protected region. Every island is listed with its reason.
- **Filling small voids.** `--fill-voids-max-mm3` fills sealed voids up to that volume while slicing. Off by default and never set by a model class, because it changes the part.
- **Large parts.** `assembly.exact_union_max_faces` sends assemblies above that face count to the raster union, which needs about 9 GiB at 20 M faces instead of 23 GiB.

Mechanical (default) exports with no resin preset route as in 0.6.3, except where an exact tie between braces now resolves the same way on every machine.

## 0.6.3

- **Plate routes stay inside the usable plate.** A route that went around the part could stand its pillar in the edge-clearance band, which then failed the plate fit with `no_feasible_placement` on anatomical exports. Routes now keep the whole pillar inside the band.
- **Plate routes land vertically.** A route whose last leg reached the plate at an angle left part of its cylinder below the plate, which also failed the plate fit. Each plate route now ends in a short vertical foot.
- **Clearing paint.** `prepare --clear-paint all` (or `blocked`, `enforced`) drops the paint stored in an input project or given by `--paint`; with `--project` the cleared project is saved. The editor has a **Clear all paint on the plate** button beside the per-part buttons, and each clear is one undo step.
- **Paint applies in every model class.** Blocked paint keeps contacts and model anchors off the painted faces for `mechanical` and `anatomical` parts alike, as in 0.6.2.

Mechanical (default) exports route exactly as in 0.6.2.

## 0.6.2

### Anatomical models

- **Model class.** `--model-class anatomical` (a dropdown on the Setup page) sets the support, island and validation values suited to CT and sculpted parts: plate-first routing, shared trunks, island thresholds with up to 10 convergent passes, short-gap pillars and the display-model validation profile. Settings you give yourself still win, and the report lists what the class applied. `mechanical` (the default) changes nothing. See `docs/anatomical-models.md`.
- **Process shortcuts.** `--exposure-s`, `--bottom-exposure-s`, `--bottom-layers`, `--transition-layers` and `--rest-s` set the matching process keys.

### Supports

- **Plate-first routing.** `--model-anchor-policy last_resort` tries a vertical pillar, an elbow, a multi-segment route around the part and a link to an existing trunk before standing a support on the model; `forbid` never anchors on the model and reports the contact unroutable. The report counts contacts per routing level and anchors by reason, and the editor can colour model anchors by reason.
- **Keep-out meshes.** `--keepout-mesh PATH[:margin_mm[:mode]]` keeps contacts, anchors or both out of a mesh such as a lumen, with a margin. Add and remove them from the editor's new Supports menu. They are saved in projects.
- **Short-gap pillars.** Where a gap is too short for two tips, one solid pillar fused into both surfaces holds the island. Off by default, because it welds narrow gaps in mechanical parts.

### Islands

- **Fewer islands survive to the print.** Island correction fed back at most 128 islands per pass however many there were; it now handles thousands. A contact you removed or a region you painted is no longer undone by island correction, and the islands it leaves are reported. Small islands can be left alone below an area threshold, except near the base, and a run can stop as soon as the count converges.
- **Badge wording.** Before any supports exist the editor's island badge reads "islands before supports: N" instead of a misleading defect count.

### Raft and plate fit

- **Lift above raft.** `--lift-above-raft-mm` sets the gap between the top of the raft or base and the lowest model point, for any base type and thickness.
- **Raft autofit.** A base that overshoots the usable plate edge by a fraction of a millimetre is trimmed to it instead of forcing the whole export to be clipped. Feet are never trimmed.
- **Clipped pixels by class.** When a part is clipped, the report splits the lost pixels into model, supports and raft.

### Validation

- **Display-model profile.** `--validation-profile display_model` turns single-pixel voids, narrow drainage openings, a few unroutable contacts and low coverage into warnings while they stay inside thresholds you can set, and records what was measured. Beyond a threshold the check still fails.
- **Drainage chambers.** The drainage report lists each trapped chamber with its position, volume and opening.
- **Exact-union cleanup.** Slivers that float32 STL storage turned into zero-area folds are removed after the union, so a strict re-import of our own output no longer fails on them. Unions above 3 million faces skip the cleanup.

### Export and reslice

- **`reslice`.** Slice a project's stored supports again at another layer height without routing them again; the raft top snaps to the new layers and the model gap is kept. Projects saved by `prepare --project` store their supports.
- **Support trees.** `--components` writes one STL per support tree, the braces and a graph file; `--graph-out` writes the graph alone; `--exclude-trees` leaves trees out of an export.
- **Reader mirror key.** `printer.goo_reader_header_mirror` (`auto`, `ignore`, `apply`) controls whether reading a GOO flips frames by their header mirror bytes. The Mars 5 Ultra profile uses `ignore`.
- **Calibration prints.** `calibrate mirror-glyph` and `calibrate antialias` write test files for reading the header mirror flags and checking gray values on a real print.

### Editor

- **Supports menu.** Add and remove keep-out meshes, and colour model anchors by reason.
- **Model class and validation.** Model class applies on Apply; the Setup page has a validation table.

### Build

- **PySide6 below 6.12.** PySide6 6.12.0 corrupts memory on any signal emit, which crashes the editor, so the `gui` extra is capped below it. CI prints the resolved GUI versions.
