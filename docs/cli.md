# Command reference

Every command reads the same settings stack and writes the same JSON report
shape. Reports go to stdout unless `--report PATH` is given, so `--progress`
writes to stderr instead and the two can be redirected separately.

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | The command succeeded and, where it validates, validation passed. |
| `2` | The command ran and the answer is no: validation failed, or an export was withheld or warned. The report is still written. |
| `3` | A structured `VoxelMillError`. A JSON `{"error": ...}` object goes to stderr with a stable `code` field. |
| `64` | The command line could not be parsed (unknown option, missing argument). Usage goes to stderr; nothing ran. |
| `130` | Canceled with SIGINT. |

A `2` is a result, not a crash: the evidence is the product, and it is written
whether or not the geometry file was. Under `--validation-profile display_model`
a check that failed but stays inside its threshold is a warning, not a failure,
so the exit code is `0` for it; a check beyond its threshold is still `2`. The
exit code follows `validation.passed`, which already counts the downgrade (see
[anatomical-models.md](anatomical-models.md#the-validation-profile)). Only `3` and `64` mean the question went
unanswered. These codes are part of the stable interface.

**Crash logs and partial reports.** Every command installs a crash log (see
[troubleshooting.md](troubleshooting.md#crash-logs)). When a command fails with `native_crash`
or `memory_budget` (an isolated child died or ran out of memory), it prints
`crash log: <path>` to stderr, and the first command after a run that crashed prints
`NOTE: an earlier voxelmill run crashed; crash log: <path>` once. `prepare`, `validate`, `verify`
and `batch` also write an atomic `<report>.partial.json` (for `batch`, next to the manifest)
before each risky stage -- the stage name, the elapsed stages and a memory sample -- and remove
it when the real report is written. A run that died keeps it, so the file names the stage in
progress; a failed run that raised keeps it marked `"status": "failed"` with the error. It is
written only when `--report` (or the batch manifest) names a path, and never replaces a good
report.

## Settings options

These are accepted by every command except `info`. The dedicated setting flags (types, choices, help text and the `--x`/`--no-x` pairs of the boolean ones) are generated from the settings table in `voxelmill/settings_schema.py`, so `--help` and the editor describe a setting the same way.

| Option | Effect |
| --- | --- |
| `--printer PATH_OR_ID` | Printer `.ptr` profile. Owns physical size, pixels, orientation and machine motion. Accepts an explicit path or a bare library identifier; see [profiles.md](profiles.md). |
| `--resin PATH_OR_ID` | Resin `.res` profile. Owns identity and process settings, never physical overrides. Accepts an explicit path or a bare library identifier; see [profiles.md](profiles.md). |
| `--set SECTION.KEY=VALUE` | Override any resolved setting. `VALUE` is parsed as JSON when it parses, else kept as a string. Repeatable. Dimensional compensation uses `--set process.shrink_percent_xy=...`, `process.shrink_percent_z=...`, `process.tolerance_offset_mm=...`, and `process.bottom_tolerance_offset_mm=...` (all default `0`, uncalibrated). |
| `--layer-height-mm`, `--support-spacing-mm`, `--overhang-angle-deg` | Common process shortcuts. |
| `--pillar-angle-deg DEG` | Steepest-to-shallowest angle from horizontal an angled support branch may run at, `support.pillar_angle_deg` (default 45). Reaching sideways by `lateral` costs `lateral * tan(angle)` of vertical drop, so a steeper angle buys stiffness and shrinks how many contacts have enough drop available to branch at all. |
| `--elephant-foot-mm` | Sets `process.elephant_foot_compensation_mm`: shrinks the exported bottom layers by this radius in mm, ramping linearly to zero. `0` disables it. Rejected above `1.0` mm. |
| `--elephant-foot-layers` | Sets `process.elephant_foot_layers`, the layer count the ramp runs over. `0` derives it from `process.bottom_layers`. |
| `--drop-attached-unroutable` / `--no-drop-attached-unroutable` | After routing, drop contacts that will not fit if they already have material one printer layer below. Island and manual contacts are never dropped. On by default. |
| `--support-void-policy {fail,ignore,fill}` | `fail` keeps support-generated voids as export failures. `ignore` (default) records support-class voids without failing; model-class still fails. `fill` seals enclosed shells after an exact union. |
| `--auto-supports` / `--no-auto-supports` | Automatic contact selection. Turning it off leaves only manual contacts; it does not disable supports. |
| `--tree-supports` / `--no-tree-supports` | Cluster nearby vertical plate supports onto one trunk. Off by default. |
| `--trunk-diameter-mm` | Tree trunk diameter (`support.trunk_diameter_mm`, default 1.2). A value below the pillar diameter is raised to it; `0` matches the branches. |
| `--contour-supports` / `--no-contour-supports` | Also sample the outer perimeter of downward-face clusters. Off by default. |
| `--boundary-supports` / `--no-boundary-supports` | Also sample open mesh boundary edges (crop cuts). Closed solids add none. Off by default. |
| `--auto-bracing` / `--no-auto-bracing` | Automatic bracing, switched independently of contacts. |
| `--brace-spacing-mm` | Vertical spacing between downward brace origins, measured from each support shoulder, `support.brace_spacing_mm` (default 5 mm). |
| `--brace-diameter-mm` | Cross-brace diameter, `support.brace_diameter_mm`. `0` (default) derives it from the thinner of the two connected pillars. |
| `--brace-max-distance-mm` | Farthest a pillar neighbour may be and still be braced, `support.brace_max_distance_mm`. `0` (default) derives `1.5 * spacing_mm`. |
| `--brace-max-length-mm` | Maximum complete downward diagonal brace length, `support.brace_max_length_mm` (default 30 mm). Candidates that cannot reach a valid configured destination are omitted. |
| `--brace-destination {supports,base,both}` | Restrict brace destinations to grounded supports, new base feet, or both. `supports` is the default. |
| `--brace-pattern {single,alternating,x}` | Use single diagonals, alternate direction by vertical level, or paired X diagonals between reciprocal vertical shaft spans. Base landings fan in every pattern. |
| `--brace-branches-per-node N` | Maximum distinct connections per vertical spacing interval, from 1 to 8. Shared incoming connections count; an X pair uses one neighbor slot. |
| `--brace-angle-deg DEG` | Downward branch angle from horizontal, strictly between 0° and 90°; default 45° gives equal horizontal travel and vertical drop. |
| `--brace-min-height-mm` | Minimum brace origin height above the plate, or, with `--brace-model-pillars`, above a model pillar's own foot; `support.brace_min_height_mm`, default 3 mm. |
| `--brace-azimuth-deg` | Rotate base landing fans and the alternating direction axis around Z, `support.brace_azimuth_deg`; default 0°. |
| `--brace-model-pillars` / `--no-brace-model-pillars` | Allow braces to join pillars that stand on the model, grounded from the top of their own bottom connector. Off by default. |
| `--part-to-part-supports` / `--no-part-to-part-supports` | Allow or forbid primary support anchors on model material. Braces still need a grounded support-network destination unless `--brace-model-pillars` is also set. |
| `--part-to-part-avoidance VALUE` | Route preference from `0` (equal length competition) to `1` (historical plate preference); intermediate values require a proportionally shorter model route. |
| `--model-anchor-policy {allow,last_resort,forbid}` | `support.model_anchor_policy`. `allow` (default) takes the shortest route, plate or model. `last_resort` tries the plate and the support network first and anchors on the model only when no other route exists. `forbid` never anchors on the model: a contact with no other route is reported unroutable with `model_anchor_forbidden`. `--part-to-part-avoidance` applies only under `allow`. |
| `--model-class NAME` | `assembly.model_class`. `mechanical` (default) changes nothing. `anatomical` applies the overlay of support, island and validation values for organic display models, under anything you give explicitly; see [anatomical-models.md](anatomical-models.md). `NAME` may also be a user or project model class (`voxelmill preset list --kind model-class`); an unknown name fails with the list of known classes. |
| `--validation-profile {strict,display_model}` | `validation.profile`. `strict` (default) fails on every finding. `display_model` turns the island, overlap, voids, drainage, unroutable-contact and coverage failures that stay inside their rules into warnings; see [anatomical-models.md](anatomical-models.md#the-validation-profile). |
| `--lift-above-raft-mm GAP` | `process.lift_above_raft_mm`: the lowest model point sits GAP mm above the top of the raft or base, whatever its type and thickness. Unset keeps the placement lift (`--model-lift-mm`). See [geometry.md](geometry.md#lift-above-the-raft). |
| `--exposure-s`, `--bottom-exposure-s`, `--bottom-layers`, `--transition-layers`, `--rest-s` | Process aliases for `process.normal_exposure_s`, `process.bottom_exposure_s`, `process.bottom_layers`, `process.transition_layers` and `process.normal_rest_after_exposure_s`. |
| `--peel-analysis` / `--no-peel-analysis` | Enable or skip the uncalibrated downward-surface peel advisory. Skipping reports `not_run`. Thresholds use `--set peel.KEY=VALUE`. |
| `--seal-voids` / `--no-seal-voids` | Fill enclosed cavities. On by default. |
| `--fill-voids-max-mm3 MM3` | `repair.fill_voids_max_mm3`. In `slice` and `reslice`, fill each sealed void of at most this volume solid in the written file; larger voids stay. `0` (default) fills nothing. Works on the raster union path and is independent of `--no-seal-voids`. The report lists what was filled under `validation.metrics.void_fill`; see [anatomical-models.md](anatomical-models.md#filling-small-voids). |
| `--set repair.remove_tiny_features=true`, `--set repair.auto_drain_holes=true` | Drop disconnected shells under `repair.tiny_feature_max_volume_mm3`, and drill a drain and vent into each sealed model chamber. Both off by default; details in [configuration.md](configuration.md). |
| `--min-orifice-area-mm2` | Drainage bottleneck threshold. Equality passes. `0` disables the check. |
| `--repair {none,conservative,aggressive}` | Repair strategy. `aggressive` is voxel repair and must be asked for. |
| `--max-deviation-mm` | Allowed repair deviation, verified in both directions against the original surface. |
| `--repair-voxel-mm` | Explicit voxel pitch for aggressive repair; `0` derives it from the deviation limit. |
| `--clip-to-build-volume` / `--no-clip-to-build-volume` | Sets `assembly.clip_to_build_volume`. Off by default: a part outside the usable envelope is refused. On: place and export it anyway, discarding geometry the printer cannot reach and recording exactly how much. Nothing is ever scaled. |
| `--memory-gib`, `--workers`, `--scratch-dir` | Resource budget. A `--scratch-dir` (or `resources.scratch_dir`) that does not exist is created, for every command. Exceeding the budget is an error, never a silent coarsening. `--workers auto`, or `resources.workers = 0`, derives the count from the machine: one per physical core, capped at the measured parallel plateau of 8. That is the default. |
| `--worker-policy {performance,efficiency,all}` | Which class of core to pin workers to on a hybrid CPU. `performance` (default) keeps a foreground run off the efficiency cores; `efficiency` leaves the fast cores free for an interactive session; `all` declines to pin. Workers are always spread across distinct physical cores, never stacked onto one core's SMT siblings. |
| `--acceleration {auto,cpu,cuda}` | Raster morphology backend. `auto` (default) uses CUDA after a successful runtime and device probe, otherwise CPU. `cuda` is refused when no device is available rather than silently falling back. |
| `--cuda-device N` | Zero-based CUDA device used when acceleration selects CUDA. |
| `--report PATH`, `--progress` | Report destination, and progress on stderr. |
| `--timing` | Print a per-stage wall-time table to stderr. `prepare` records the same map in `report['timing']` either way. |
| `--freecad PATH` | FreeCAD binary, AppImage, or macOS `.app` used for STEP import; sets `VOXELMILL_FREECAD` for this run, so it wins over the editor's FreeCAD path. |

Wherever a command takes an STL (`prepare`, `measure`, `islands`, `cap`, `hollow`, `thickness`, `inspect`, `validate`, `--add-model`, `--keepout-mesh`), an OBJ or PLY works too; the format follows the suffix and then the content (a project's embedded source is recognised by content). OBJ reads `v` and `f` lines (all the `i`, `i/t`, `i//n`, `i/t/n` forms, negative indices, polygons fanned, groups merged); PLY reads ASCII and binary little- or big-endian with any integer or float property types and fans polygons. 3MF is not read yet.

The destination, pattern, per-node limit, angle, minimum-height, and azimuth
brace options are additions in **0.5.4**. The 0.5.3 release record covers the
earlier shoulder-branch controls only.

Precedence runs defaults → printer → matching resin process → explicit options,
so a flag always beats a profile. `voxelmill profile` prints the result of that
resolution without touching a mesh, which is the quickest way to see what a
combination actually does.

## `import-step`

    voxelmill import-step part.step --output part.stl \
      --linear-deflection-mm 0.009 --angular-deflection-deg 15 --report output/step.json

Tessellates a STEP (`.step` / `.stp`) solid to STL through headless FreeCAD.
VoxelMill shells out to FreeCAD; it never imports FreeCAD into the
process. For an AppImage it runs the bundled console binary
(`FreeCAD.AppImage freecadcmd -c helper.py`) with `FREECAD_QT_QPA_PLATFORM=offscreen`
(AppImages ignore `QT_QPA_PLATFORM` and warn about it, so it is not set for them);
other executables run directly with `QT_QPA_PLATFORM=offscreen`. FreeCAD gets the
environment the user's shell had, not the AppImage's own loader and Python
variables (`voxelmill.childenv`).

FreeCAD is found in this order: `--freecad`, `VOXELMILL_FREECAD` / `FREECAD`
(a set but invalid path is an error), the editor's `freecad_path` from
`editor.json`, `PATH`, the platform install directories, then a
`FreeCAD*.AppImage` search.

Linear deflection is `--linear-deflection-mm`, else `repair.step_linear_deflection_mm`.
Its default is `"auto"`: half the smaller printer pixel pitch (0.009 mm on the
Mars 5 Ultra, so a surface error stays under half a pixel; the iMM-6 part gives
about 29.9k triangles in about 1 s). A number is used as given. Angular
deflection is `--angular-deflection-deg`, else `repair.step_angular_deflection_deg`
(15). Projects saved before 0.7.1 keep the `0.1` they stored; set `auto` in the
settings to change it. The JSON report records the engine path (as given:
symlinks such as `FreeCAD.AppImage` are not resolved), the version FreeCAD
reports (`freecad_version`, `freecad_version_string` such as `26.3.0`,
`freecad_python_version`), `linear_deflection_mm` and `angular_deflection_deg`
with their sources (`linear_deflection_source`, `angular_deflection_source`:
the flag, the setting or `auto`), `pixel_pitch_mm`, `elapsed_s`, triangle count
and axis-aligned bounds in millimeters. FreeCAD **26.3 is the minimum supported (and tested)
version**. An older or unreadable version never blocks the import: the report's
`warnings` list gets an entry (`freecad_version_old` / `freecad_version_unknown`)
and the same text is printed on stderr as a `FreeCADVersionWarning`. When FreeCAD finds the
solid invalid, `shape_valid` is false, `invalid_faces` lists each failing face (index, surface
type, area, and `max_deviation_mm`, the farthest a triangle of that face lies from it) and
`warnings` gets `step_invalid_faces` (or `step_invalid_shape`); see
[troubleshooting](troubleshooting.md). Failures
raise `VoxelMillError` with code `step_import`. Requires a local FreeCAD (see
`gotchas.md`).

## `inspect`

    voxelmill inspect inputstl/*.stl --report output/inventory.json

Full-resolution inventory of one or more meshes: hash, triangle count, bounds,
components, invalid triangles, boundary edges, nonmanifold regions and
self-intersections. `--no-self-intersections` skips the exact predicate pass,
which is the expensive part. Nothing is modified and nothing is written beside
the report.

## `prepare`

With automatic rotation, `--candidates 5` prints the available ranked finalists
and weighted score contributions to stderr. `--candidate-rank 2` chooses the
second candidate (ranks start at 1). Both require `--rotate auto`; count is 1–32
and defaults to 5. A finite search may find fewer distinct feasible poses;
requesting an unavailable rank is a structured error. Specifying either option
stores the exact selected angles in the `.voxmil` project so reopening preserves
that choice. JSON reports include every candidate under
`placement.search.ranked_candidates`, including its exact pose, bounds,
assessment, term values, weights and counted contributions. Weights are
uncalibrated; actual routed support volume is not measured by this ranking.


    voxelmill prepare inputstl/left_temporal_bone_mars5_oriented.stl \
      --printer profiles/mars5-ultra.ptr --resin profiles/sunlu-abs-like-gray.res \
      --rotate auto --center-offset 0 0 --seal-voids \
      --output output/left-supported.stl --report output/left.json

Places the mesh, builds supports and a raft, unions them, then reopens the
export and reslices it independently before accepting it.

| Option | Effect |
| --- | --- |
| `--rotate RX RY RZ` | Extrinsic X, Y, Z degrees about the original bounding-box center. The word `auto` runs the orientation search. Omitted preserves the incoming orientation. Refused together with a nonidentity `--scale`/`--mirror`; see below. |
| `--scale FACTOR [FACTOR FACTOR]` | One uniform factor or three per-axis factors (`X Y Z`). Must be positive -- mirroring is `--mirror`, never a negative scale -- and within `[MIN_SCALE, MAX_SCALE]` (0.01 to 100.0; see [geometry.md](geometry.md#scale-and-mirror)). A part is never scaled unless this is given. |
| `--mirror AXIS [AXIS...]` | Mirror the model on `x`, `y` and/or `z`. Reverses triangle winding on the affected axes so the part stays solid; see [geometry.md](geometry.md#scale-and-mirror) for why that matters. |
| `--center-offset X Y` | Final rotated bounding-box center relative to plate center. |
| `--model-lift-mm` | Gap between plate and the lowest model point. Defaults to 5. |
| `--contacts PATH` | JSON array of manual `[x, y, z]` contacts in final plate coordinates. |
| `--paint PATH` | JSON `{blocked, enforced}` arrays of plate-coordinate centroids. Block drops automatic contacts on those faces; enforce always places them. An island birth inside blocked paint follows `support.island_policy_in_blocked` (`support` keeps it, the default; `fine_tip` keeps it with the smallest tip; `skip` drops it and lists it as `islands_skipped_in_blocked`). Since 0.6.2 blocked paint also keeps model anchors off the painted surface: an anchor landing within `spacing_mm / 2` of a blocked mark is rejected (`anchor_rejected:keepout`), in every model class, because an anchor marks the surface as a contact does. Nothing is painted automatically. A `.voxmil` input carries paint per object in each object's own frame instead, and both forms are accepted; when `--paint` is written into a saved project its marks are recorded against the primary part, which is exact for a single part and is stated in the report when added parts are present. |
| `--clear-paint {all,blocked,enforced}` | Drop painted marks before preparing: both kinds, or only one. It applies to the paint stored in an input `.voxmil` project or given by `--paint`. With `--project` the cleared result is saved, so `voxelmill prepare old.voxmil --clear-paint all --project new.voxmil` removes the paint from a project. The kind is required. |
| `--add-model PATH` | Another STL on the same plate. Repeatable. Only model-solid intersections are collisions; support envelopes may overlap and the planner treats every part as one field. Pose is identity rotation, no XY offset, 5 mm lift. |
| `--add-model-spec JSON_FILE` | A JSON file holding an object or array of added models with `path`, `rotate [RX,RY,RZ]`, `center_offset [X,Y]`, `lift_mm`, `scale [X,Y,Z]`, `mirror [X,Y,Z]`, and optional `overrides.support` (a support-key overlay for that part only). Repeatable. The object panel's per-part controls cover rotate, offset, lift and the attachment overlay; scale and mirror per added part are set only here or in a `.voxmil` project, not from the editor. |
| `--contact-parameters PATH` | JSON array of `{position_mm, parameters}` records. `parameters` may contain only per-contact geometry keys (tip, pillar, anchor, small-pillar). Global defaults stay unchanged; unmatched positions are reported and not applied. |
| `--tip-shape {cone,cylinder}` | Top contact shape for every support that does not have its own override. |
| `--break-point-diameter-mm` | Optional ball at the top contact for a controlled snap-off. `0` disables it. |
| `--components` | Also write separate STLs: `<stem>-model.stl`, the fused `<stem>-supports.stl`, `<stem>-raft.stl`, one `<stem>-trees/tree-<id>.stl` per support tree (plus `loose.stl` for solids that belong to no tree), `<stem>-trees/braces.stl` for the braces between trees, and `<stem>-graph.json`. See [Support trees](#support-trees-and-the-graph-file). |
| `--graph-out PATH` | Write the support graph (nodes, edges, tree ids, excluded trees) as JSON, without the other components. |
| `--exclude-trees IDS` | Comma list of support tree ids to drop, with every brace that touches them; ids come from the graph file. The union is assembled again without them. An unknown id is `unknown_tree` and the message lists the real ones. Island correction does not run again after the removal in `prepare`; `reslice` does. |
| `--keepout-mesh PATH[:MARGIN_MM[:MODE]]` | An STL, in the input STL's frame, that supports must stay clear of. `MARGIN_MM` defaults to 0.5. `MODE` is `contacts`, `anchors`, `both` (default) or `fine_tip`. Repeatable. Stored in a `--project` archive. A project reopened without the flag keeps its stored keep-outs. See [anatomical-models.md](anatomical-models.md#keep-out-meshes). |
| `--project PATH` | Write a `.voxmil` archive of settings, hashes, transforms, edits and validation. With island truncation active it also holds the final truncation plan under the manifest key `island_truncation`. |
| `--truncation-stl PATH` | Write the volume [island truncation](#island-truncation) removed as a binary STL in plate coordinates. Nothing is written when nothing was removed (`stl.status` is `empty`), or when `island_handling.mode` is `off` (`not_run`). Always written when something was removed, whether or not validation passed: it is evidence. |
| `--truncation-stl-style {blocks,smoothed}` | `blocks` (default) is the exact boundary of the removed pixels; `smoothed` applies Taubin smoothing for viewing and no longer matches the pixels. |
| `--truncation-stl-per-reason` | Also write `STEM.threshold.stl`, `STEM.keepout.stl` and `STEM.remaining.stl` beside `--truncation-stl`, one per reason that removed anything. |
| `--truncated-mesh PATH` | Write the supported mesh (model, supports and base) minus the removed pixel boxes, for printing with another slicer. It is rasterized again and compared with the truncated raster pixel by pixel (`truncated_mesh.parity`). Written under the same rule as `--output`: only when validation passed or `--allow-unresolved` is given. |
| `--max-passes N` | Cap on targeted correction passes, 1 to 10; defaults to `support.max_island_passes` (default 5). Each pass adds contacts under any island the reslice found and stops early on success or on no progress; see [algorithms.md](algorithms.md#island-correction-passes). |
| `--allow-unresolved` | Keep the export even though validation failed. The report still records the failure and every diagnostic. |
| `--no-drainage`, `--no-void-analysis` | Skip a check rather than pass it. The check reports `not_run`. |
| `--no-overhang-check` | Skip the unsupported-overhang coverage check; it reports `not_run`. This check is advisory (a warning) and never blocks an export on its own; see [algorithms.md](algorithms.md#unsupported-overhangs). |
| `--drop-attached-unroutable` / `--no-drop-attached-unroutable` | After routing, drop contacts that will not fit if they already have material in a 3×3 printer-pitch neighbourhood one layer below. Island and manual contacts are never dropped. On by default. |
| `--support-void-policy {fail,ignore,fill}` | `fail` keeps support-generated voids as export failures. `ignore` (default) records support-class voids and bottlenecks without failing; model-class still fails. `fill` seals enclosed shells after an exact union; drainage necks are not shells. |
| `--no-memory-limit` | Do not set an address-space ceiling for the run. Also accepted by `validate`, `verify`, `batch`, `slice` and `reslice`. The check of each large step against free memory (`memory_budget`, see [performance.md](performance.md#memory-ledger-and-free-memory-checks)) is separate and always on. |

Scale is never changed to make a part fit. A failed search is reported as
`no_feasible_placement`, which means the finite search found nothing, not that
no orientation exists -- unless `--clip-to-build-volume` is on, in which case
`prepare` keeps the unrotated pose instead of raising and records
`stages.build_volume.mode: auto_search_exhausted`.

`--scale`/`--mirror` are model decisions, not machine settings: the resolved
factors and flips are carried on `Placement.scale`/`Placement.mirror` and
recorded in `report['placement']` and `stages.transform`, never in a `.ptr`
profile. A `--project` archive embeds that same placement as evidence, and,
like rotation, centering, lift and contacts (see [below](#prepare-an-edited-project-without-the-gui)),
reopening that archive with `voxelmill prepare edited.voxmil` restores it as
the default -- give `--scale`/`--mirror` explicitly on that command line to
override the archive's transform instead. The editor's own `.voxmil` save/load
round-trips them the same way; see [gui.md](gui.md).

Nothing is ever scaled or mirrored unless one of these flags is given,
`--rotate auto` included: the orientation search does not consider scale or
mirror at all, so combining `--rotate auto` with a
nonidentity `--scale`/`--mirror` is refused outright with `invalid_placement`
rather than silently searching on the unscaled, unmirrored part. Give
explicit `--rotate RX RY RZ` angles when resizing or mirroring a part. This
is a current limitation of the search, not a design goal.

A run that does scale or mirror the part always records `stages.transform`
(`scale`, `mirror`, a human-readable `note`, `source_size_mm`,
`placed_size_mm`) and appends a `model_transformed` diagnostic at
**warning** severity -- never blocking -- so an export the user explicitly
asked for still proceeds; `prepare` also prints a one-line `WARNING:` banner
to stderr naming the transform. See [geometry.md](geometry.md#scale-and-mirror)
for the mirror/winding correctness argument and the scale guardrails.

`stages.build_volume` is always present: `clip_to_build_volume`, `fits`,
`overflow_mm` (per-axis millimeters, from `geometry.envelope_overflow_mm`),
`build_mm`, and `edge_clearance_mm`. It reflects the placement chosen, not
whether an export followed.

`stages.resin_usage` is also always present: the output of
`config.resin_usage_from_metrics(settings, validation.metrics)`, which calls
`config.resin_usage` with `raster_volume_mm3` and, when present, the
model/support split from `raster_volume_by_group` when that counted the same
pixels (`total_pixels == exposed_pixels`). `raster_volume_mm3`
is the cured-volume figure the reslice's raster analysis measured (total
filled pixels times pixel area times layer height), which already includes
supports and any raft, not a mesh's signed volume. A soup assembly (the
raster-path fallback; see `assembly.union`) has no meaningful signed volume
at all, so the raster figure is the only physically grounded source
regardless of which assembly path ran. `resin_usage` reports `volume_mm3`,
`volume_ml`, `mass_g`, `cost`, `currency`, `density_g_cm3`, `cost_per_liter`,
`source`, `note` and `breakdown`; `mass_g`/`cost` (and the density/price fields that produced
them) are `null` when the resin profile leaves `density_g_cm3`/
`cost_per_liter` at `0.0`, meaning "not supplied" -- see
[configuration.md](configuration.md). An unset density never fails the run:
`note` then reads `"set resin density_g_cm3 to compute grams"` (it is `null`
once a density is configured). The bundled `sunlu-abs-like-gray` resin
profile ships `density_g_cm3 = 1.10`; the built-in defaults (no `--resin`)
leave it unset.

The flat fields above are the totals and keep their old meaning. Next to them,
`breakdown` splits the cured resin into model and supports:

```json
"breakdown": {
  "total":    {"volume_mm3": 18104.5, "volume_ml": 18.10, "mass_g": 19.91, "cost": null},
  "model":    {"volume_mm3": 15007.8, "volume_ml": 15.01, "mass_g": 16.51, "cost": null},
  "supports": {"volume_mm3": 3096.7,  "volume_ml": 3.10,  "mass_g": 3.41,  "cost": null},
  "method": "raster pixels on the printer lattice: ...",
  "unavailable_reason": null
}
```

All three come from the same reslice pixels. While the reslice reads the
exported STL, a helper rasterizes the model group on the same grid, at the
same antialias level, and counts the model pixels that are also filled in the
exported layer. `total` is every filled pixel, identical to
`raster_volume_mm3`. `model` is the model pixels inside it. `supports` is
`total - model`, so it includes the raft or base and the pillars, and
`model + supports == total` holds exactly in pixels. Support tips that
penetrate the model count as model, because that resin is inside the part.
The pixel counts are recorded in `validation.metrics.raster_volume_by_group`
(`model_pixels`, `supports_pixels`, `total_pixels`, and the three `*_mm3`
figures). When no split was measured, `model` and `supports` hold nulls and
`unavailable_reason` says why. `mass_g` and `cost` in every row follow the
same density/price rule as the totals.

`validation.metrics.support_collisions` audits the finished supports against the
model, independently of the router, layer by layer. The support group is rasterized on its own
worker over the model window and ANDed with the model mask of every layer above the raft, minus
each contact's and model anchor's zone sphere (where only that zone's own tip is excused); pieces
are merged across layers and specks under 2 pixels are ignored (see
[algorithms.md](algorithms.md#per-layer-support-intrusion-audit)). It always runs, so
`support_collisions` is never `not_run`, and graph capsules that overlap without the graph joining
them are always counted. Keys:

| Key | Meaning |
| --- | --- |
| `status`, `method` | `complete`, `per_layer_raster`. |
| `intrusions` | Pieces of support inside the model outside the contact zones. |
| `intrusion_volume_mm3`, `max_thickness_mm` | Their total volume and the thickest piece. |
| `worst`, `examples` | The largest piece and up to a handful of others: box, layers, edge, tree and contact. |
| `offenders` | `trees`, `contacts` and `edge_kinds` involved. |
| `layers_scanned`, `layers_with_intrusion`, `ignored_components`, `zones`, `seconds` | What the scan covered. |
| `support_overlaps`, `support_overlap_examples` | Support-into-support overlaps the graph does not join. |
| `repair` | Present only when `support.intrusion_repair` ran: `method`, `intrusions_before`, `remaining`, `offending_contacts`, `offending_trees`, `rerouted`, `dropped`, `dropped_trees`. |

Either count above zero sets `checks.support_collisions` to `warn` and adds a
`support_model_intrusion` or `support_overlap` diagnostic with the worst location. When the
repair changed anything it adds a `support_intrusion_repaired` warning listing the contacts and
trees. It is a warning, not a gate. With `--exclude-trees` the repair drops the offending trees
instead of re-routing them.

The routing metrics (next to `contacts_failed` and `unroutable_reasons`) also gain `contacts_tilted`,
`contacts_shifted`, `shift_mm_max` and `clearance_refusals_by_kind` (see
[algorithms.md](algorithms.md#contact-zone-tilt-and-slide)), and a `weld` refused for clearance
is counted there as `stub_refused_clearance`.

## `measure`

    voxelmill measure inputstl/left_temporal_bone_mars5_oriented.stl \
      --printer profiles/mars5-ultra.ptr --scale 1.2 --mirror x \
      --report output/left-measure.json

Sizes a part has, and would have under a proposed pose, scale and mirror.
Writes nothing -- no STL, no `.voxmil` -- and touches no output path; it is the
question a scale flag actually raises, answered without running a
preparation. `--rotate RX RY RZ`, `--scale`, `--mirror`, `--center-offset`
and `--model-lift-mm` take the same values as the matching `prepare` flags,
defaulting to no rotation, no scale, no mirror, plate center and a 5 mm lift.
`--rotate auto` is refused with `invalid_option`: a search result is not a
measurement of a pose the caller chose, and `measure`'s whole point is to
report the size of a pose that was actually asked for.

The payload reports, for the requested pose:

| Field | Meaning |
| --- | --- |
| `source_size_mm`, `source_center_mm` | Size and center of the untransformed mesh, from its own bounds. |
| `placed_size_mm`, `placed_bounds_mm` | Size and bounds after scale, mirror, rotation, centering and lift. |
| `diagonal_mm` | Norm of `placed_size_mm` -- one number for "will this fit through a doorway"-style checks. |
| `scale`, `mirror`, `transform_note` | The resolved per-axis factors and flips, and `scale_note`'s one-line hazard summary (`null` at the identity). |
| `fits`, `overflow_mm` | Whether the placed bounds fit the usable envelope, and by how much they don't, from the same `envelope_overflow_mm` `prepare` uses. |
| `usable_build_mm` | The clearance-reduced X/Y extents and the machine height. |
| `layers_at_current_height` | `placed` top-Z divided by `process.layer_height_mm`, rounded up. |
| `establishes`, `does_not_establish` | States the boundary directly: this establishes the size and plate fit of this pose; it does **not** establish printability -- run `prepare` and `validate` for that. |

`--target-mm X Y Z` answers the question in reverse: given a wanted size,
what scale factor reaches it. `0` on an axis leaves that axis unconstrained
rather than demanding zero size, so a part can be sized on one critical
dimension alone; all axes zero is rejected. The response adds
`per_axis_factor` (the factor each constrained axis alone would need) and
`uniform_factor`, which is the **smallest** of the per-axis factors -- scaling
up to the largest one would overshoot every other constrained axis. Neither
factor is applied; `--target-mm` only computes what `--scale` would need to
be on a follow-up `measure` or `prepare` call.

A transform recorded here is a warning, never blocking: if `transform_note`
is non-`null`, `measure` prints the same one-line `WARNING:` banner
`prepare` does. See [geometry.md](geometry.md#scale-and-mirror) for what the
guardrails and the mirror/winding correctness point actually are.

## `validate`

    voxelmill validate output/left-supported.stl --report output/left-check.json

Reslices an existing STL and checks it without preparing anything: closed
surface, plate fit, layer connectivity, voids and drainage. Use it to check a
file this tool did not produce, or to recheck one after an external edit.

## `slice`

    voxelmill slice output/left-supported.stl --output output/left.goo \
      --printer profiles/mars5-ultra.ptr --resin profiles/sunlu-abs-like-gray.res

Validates the prepared STL and writes a GOO file, then reopens it and compares
every decoded pixel and per-layer timing against a freshly sliced source before
the final rename. The destination format must be listed in the printer's `printer.output_formats` (the shipped Mars 5 Ultra lists only `goo`); otherwise the command stops with `output_format_unsupported` before slicing. A `.ctb` destination writes unencrypted CTB v3: the GOO is
verified first, then converted without resampling, and the GOO staging file is
deleted. Encrypted CTB and v4/v5 are not written. With `--print-time-s` at the default `0`, the header
`PrintTime` is filled from an uncalibrated schedule estimate (per-layer
exposure, process settle/rest/wait, and motion lift/retract travel) and the
report carries that estimate under `estimated_print_time`. A nonzero
`--print-time-s` still overrides the header and skips that estimate.

With `--clip-to-build-volume` off (the default) a part outside the usable
envelope makes `slice` fail with `goo_envelope`, whose details carry
`overflow_mm` and an `enable_with` hint. On, the export proceeds against the
physical LCD panel and machine height, and `validation.metrics.clipped`
records `overflow_mm`, `clipped_to` (panel/machine-height vs. the smaller
usable envelope the overflow is measured against), `clipped_triangles`,
`clipped_layers`, and the exact pixel counts from one extra raster pass --
`source_pixels`, `retained_pixels`, `clipped_pixels`,
`clipped_pixels_above_machine_z`; see [algorithms.md](algorithms.md). The
`clipped_geometry` diagnostic this adds is error-severity, so the export is
still withheld unless `--allow-unresolved` is also given.

The written report's `verification.layer_topology` records
`equivalent_to_source` instead of re-running the layer analysis over the
decoded frames: every decoded LCD pixel was already proved equal to the source
raster above, and that raster was analyzed in the same report, so repeating the
analysis over full-panel frames would only recompute a provably identical
answer. `voxelmill verify` is the command that runs the analysis when there is
no source raster to lean on.

The payload's `resin_usage` field is the same `config.resin_usage` output
`prepare`'s `stages.resin_usage` carries, computed from
`validation.metrics['raster_volume_mm3']` -- the raster volume measured
during this same reslice, so it already includes supports and any raft, and
is not a mesh's signed volume. It is `null`-valued the same way: `mass_g`
and `cost` are `null` whenever the resin profile leaves density or price
unsupplied. The GOO header's `material_grams`, `material_cost` and
`price_currency` fields are filled from the same computation (the totals); see
[configuration.md](configuration.md). `slice` reads one merged STL, and
nothing in it marks which pixels are supports, so its `breakdown` carries only
`total`: `model` and `supports` are null, and `unavailable_reason` points to
the `prepare` report, which has the split.

The payload's `elephant_foot` block reports what first-layer compensation
actually did to this export: `compensation_mm` and `layers_requested` echo
the resolved settings (`layers_requested` already applies the
`elephant_foot_layers=0` → `bottom_layers` fallback), `layers_compensated`
is how many layers the ramp actually shrank (`0` when compensation is off or
rounds to zero pixels), `pixels_removed` sums the removed pixels across every
compensated layer, and `per_layer` lists one record per compensated layer
with its `radius_px` and exact pixel counts. `resin_usage` and the layer
analysis in `validation` both describe the *uncompensated* raster -- see
[algorithms.md](algorithms.md#elephant-foot-first-layer-compensation) for why
that raster figure, not the smaller compensated exposure, is the one
reported. A request that would erase an entire layer raises
`goo_elephant_foot` before any file is written; see
[troubleshooting.md](troubleshooting.md#goo_elephant_foot).

The payload's `dimensional_compensation` block reports slice-time XY
shrinkage and tolerance: the resolved
`shrink_percent_xy` / `tolerance_offset_mm` /
`bottom_tolerance_offset_mm`, a `shrink_percent_z` sub-record that is
always `applied: false` when nonzero (Z would change the layer count),
`uncalibrated` whenever any of those settings is nonzero, and
`pixels_changed` / `per_layer` for layers whose occupancy actually moved.
Set them with `--set process.shrink_percent_xy=1.5` (and siblings). See
[algorithms.md](algorithms.md#xy-shrinkage-and-tolerance-compensation).

Island truncation options (see [Island truncation](#island-truncation)):

| Option | Effect |
| --- | --- |
| `--truncation-plan REPORT.json\|PROJECT.voxmil` | Remove the islands a saved plan names instead of deciding them here. The plan is read from a `prepare` report (`islands.truncation.plan`), a `slice` or `reslice` report (`island_truncation.plan`), a project saved by `prepare --project` (manifest `island_truncation`), or a file holding a bare plan. It is replayed by seed pixel, so it must come from this same file at the same layer height and pixel grid. A region the plan does not name is kept and listed with the flag `not_in_saved_plan`; a seed that matches nothing is listed in `unmatched_seeds`. It applies even with `island_handling.mode` off. A file without a plan is `truncation_plan` (exit 3). |
| `--island-context REPORT.json` | Decide the islands here, afresh, with the keep-out context a `prepare` report records under `islands.context` (blocked paint, mesh keep-outs with their placement matrix, removed contacts, support spacing), under this run's `island_handling` settings. Use it instead of `--truncation-plan` when you want to change the caps or the mode and still keep the keep-out decisions. The input must be that report's prepared STL; keep-out meshes are read again from their recorded paths (a missing file is `invalid_keepout`). A report without a context (mode `off`) is `island_context` (exit 3). Not with `--truncation-plan`. The record carries `keepout_context` and `context_source`. |
| `--truncation-stl PATH`, `--truncation-stl-style`, `--truncation-stl-per-reason` | As for `prepare`; the record is `island_truncation.stl`. |
| `--truncated-mesh PATH` | The input STL minus the removed pixel boxes, with the same pixel parity check as `prepare`, under `island_truncation.truncated_mesh`. Written only when the GOO is written. The input must weld into a closed solid; when it does not, `status` is `failed` with the reason and nothing is written. |

Without `--truncation-plan` or `--island-context`, an active `island_handling`
makes `slice` decide the islands itself on the filled raster. An STL carries no
paint, keep-outs or removed contacts, so no island is classified as `keepout`
there, and a keep-out island over the volume cap can be kept where `prepare`
removed it. When that could matter (an island is kept, failed or truncated as
`remaining`), `slice` adds the warning `island_context_missing` to the report
and prints it to stderr; pass the `prepare` report or project to print exactly
what `prepare` validated.
`remaining = fail` with an island left raises `islands_remaining` (exit 3)
unless `--allow-unresolved` is given.

`slice` and `validate` accept `--exclude-trees` only to refuse it
(`invalid_option`): an STL carries no support graph. Use it with `prepare`, or
with `reslice` on a project that stores its supports.

### Support trees and the graph file

A tree is a connected group of supports taken without the brace edges, because
braces join otherwise independent routes. Each brace lists every tree it touches
in `details.trees`, and takes the lowest as its `tree_id`. `<stem>-graph.json`
(schema version 1) holds the nodes, the edges with their `tree_id`,
`routing_level` and `anchor_reason` details, a `trees` table (id, node and edge
counts, feet) and `excluded_trees`. A solid is assigned to the edge whose axis
passes nearest the centre of its bounding box. A solid more than 1 mm from every
axis belongs to no tree and is always kept. `stages.support_trees` in the report
summarises the trees and, with `--exclude-trees`, what was removed.

## `reslice`

    voxelmill prepare in.stl --project job.voxmil -o out.stl
    voxelmill reslice job.voxmil --layer-height-mm 0.03 -o out.goo

Slices the supports stored in a project again at another layer height and
writes a GOO, without routing them again (the printer must list `goo` in `printer.output_formats`). `input` is a `.voxmil` project
(`invalid_option` for anything else) and `--output` must end in `.goo`
(`slice_format`). It accepts the settings options and the process aliases;
`--layer-height-mm` is the usual reason to run it.

| Option | Effect |
| --- | --- |
| `-o`, `--output PATH` | GOO destination. Required. |
| `--exclude-trees IDS` | Leave these support trees out. Island correction then runs on what is left. |
| `--save-project PATH` | Also save the resliced plate as a new `.voxmil` project. |
| `--allow-unresolved` | Keep the export even when validation fails; the file is marked warned. |
| `--print-time-s N` | Override `PrintTime`; `0` uses the uncalibrated estimate. |
| `--no-memory-limit` | Do not set an address-space ceiling. |
| `--truncation-stl PATH`, `--truncation-stl-style`, `--truncation-stl-per-reason` | As for `prepare`, for the plan decided on the resliced plate; the record is `island_truncation.stl`. |
| `--truncated-mesh PATH` | The resliced plate (model, stored and added supports, base) minus the removed pixel boxes, with the pixel parity check, under `island_truncation.truncated_mesh`. Written only when the GOO is written. |

`prepare --project` stores the support solids (`supports/solids.npz`). Reslice
loads them, rounds the raft top up to a whole number of new layers, moves the
model and supports up by the same amount so the gap is kept exactly, rebuilds
the raft, runs island correction on the new grid (adding pillars only; the
stored supports are fixed obstacles) and slices. It refuses a
`--lift-above-raft-mm` that differs from the stored gap, and a thinner raft that
would push stored pillars below the plate. A project with no stored supports (an
older one, or one whose supports were edited in the editor before saving) is prepared again at the new height,
with `report['reslice']['mode'] = "rerouted"` and a warning on stderr.

Reslice runs the same checks on the resliced plate that `prepare` runs: support
routes, slenderness, coverage and anchor load, unsupported overhangs, drainage
and void attribution under `repair.support_void_policy`, support collisions, and
the peel advisory. They land in `report['validation']` (checks, diagnostics and
metrics) next to the layer checks, and `report['support_graph']` and
`report['stages']` are filled as in a `prepare` report. For a project with stored
supports the routing figures (coverage, anchor load, unroutable contacts) are the
ones `prepare` stored; pillars added by island correction are not re-measured.
`--no-drainage`, `--no-void-analysis` and `--no-overhang-check` skip a check as
they do for `prepare`, and the check reports `not_run`.

Island truncation is decided again on the new raster, never replayed from the
project: a stored plan names pixels of the old raster, and at another layer
height its depths and seeds no longer apply. The guard classifies with the
project's paint, keep-out meshes and removed contacts (moved with the model),
and `slice_stl` computes the final plan on the resliced file. The result is in
`report['island_truncation']` (as for `slice`) and summarised in
`report['reslice']['island_truncation']`; `--save-project` stores the new plan
and drops the old one. A project with no stored supports is prepared again and
the GOO uses the plan that preparation decided on the same file.

Exit codes: `0` when the file was written and not warned, `2` when it was
withheld or warned (or the post-slice hook failed), `3` for errors.

## `info` (aliases `goo-info`, `ctb-info`)

    voxelmill info output/left.goo --verify --report output/goo.json
    voxelmill info output/left.ctb --verify

Reads the header and layer count of a GOO or classic unencrypted CTB v3 file;
the format comes from the suffix, and the report names it in `format`.
Encrypted CTB payloads and CTB v4/v5 are rejected at open time. `--verify`
decodes every layer and checks framing and checksums, which costs a full pass
over the file. This is not the topology analysis; use `verify` for islands
and voids. The old `goo-info` and `ctb-info` names still work, for either
format.

## `goo-fix`

    voxelmill goo-fix IN.goo -o OUT.goo [--force]

Writes a copy of a GOO file that the Mars 5 Ultra can print: header
`per_layer_settings` becomes 0, header `grayscale_level` becomes 1, and each
layer record's `pause_position_z` becomes its `position_z`. Nothing else
changes: not the image data, the per-layer checksums or the exposures. It
works on any GOO file; `IN` is never modified.

`OUT` must be a new path. The command refuses when `OUT` is `IN`, is a hard
link to it (`os.path.samefile`), or already exists; `--force` replaces an
existing `OUT` but never the input. The copy is made in chunks next to `OUT`,
patched in place, reopened, structurally checked and run through the
`goo_motion` check, then renamed into place; on any failure no `OUT` is left.
It prints a before and after table of the changed fields and the number of
patched layer records, and exits 0, or 3 with a JSON error on stderr.
There is no option to change exposures: they are never touched. See
[goo-header-fix.md](goo-header-fix.md).

## `convert`

    voxelmill convert input.goo output.ctb --report output/convert.json
    voxelmill convert input.ctb output.goo --report output/convert.json

Converts GOO v3 to unencrypted CTB v3, or the reverse, without resampling.
Source pixels and physical panel size must match the selected printer profile.
The output format must be listed in `printer.output_formats`, as for `slice` (`output_format_unsupported` otherwise; reading any supported input is always allowed). CTB output is unencrypted v3 only. A successful `.ctb` destination is
deep-checked with `verify_ctb`.

## `verify`

    voxelmill verify output/left.goo --report output/left-verify.json
    voxelmill verify output/left.ctb --report output/left-verify.json

A GOO also gets a `goo_motion` check: `fail` when `per_layer_settings` is 1 and
a lift height is under 1 mm or a lift or retract speed is under 10 mm/min
(the plate will not lift; run `goo-fix`), `warn` when `grayscale_level` is 0.

Deep-checks a finished GOO or unencrypted CTB v3 using only that file, with no reference to a source
mesh. Every layer is decoded, unmirrored back to plate coordinates, and fed as
`Layer(index, z_mm, frame)` records into the same `analyze_layers` the STL path
uses, on a grid built from the header's `resolution_x`/`resolution_y` and
`display_width`/`display_height`. `z_mm` comes from each layer's own
`position_z` field. Unmirroring matters because layer topology survives an
axis flip but a diagnostic's `position_mm` does not.

Where a setting can be read from the file -- `printer.pixels`,
`printer.build_mm`, `printer.pixel_pitch_mm`, `printer.image_mirror_x/y`,
`process.layer_height_mm`, `process.bottom_layers`, `process.transition_layers`,
`process.normal_exposure_s`, `process.bottom_exposure_s` -- it is taken from the
file, not from the supplied profile; those values appear in the payload's
`settings_from_file`. A disagreement between file and profile is listed in
`settings_mismatches`, raises a `goo_settings_differ` warning diagnostic in the
report, and prints a stderr banner. The file's values are the ones used for the
check either way.

GOO does not store the topology thresholds. `settings_from_caller` records the
resolved `support.min_overlap_pixels`, `support.max_span_mm`, and
`repair.min_void_volume_mm3`, including defaults when no override was supplied.
These values can change the verdict for identical file bytes; they are not
file/profile mismatches. `analysis_options.track_voids` records whether void
tracking ran, so a recorded void threshold does not imply that check ran.

`verify` takes `parents=[common]`, so every option in the settings table above
applies, unlike `info`. `--no-void-analysis` skips enclosed-void and
transient-trap tracking; both then report `not_run`.

By default the analysis runs on the window of the panel the file actually
exposes, plus a one-pixel border, rather than the full LCD lattice above:
`GooLayerStream` is built with a `crop` window from `occupied_crop`, which
costs one extra decode pass over the file and removes most of the labeling
cost of `analyze_layers` for any part that doesn't fill the panel. The result
is identical to the uncropped run -- same checks, same metrics, same
enclosed-void count, same diagnostic positions -- because the crop only moves
the grid's origin; `grid.xy` still returns plate millimeters. `--full-panel`
disables the crop and analyzes the whole LCD instead, at the cost of that
labeling time; a file that exposes nothing anywhere falls back to the full
panel and fails with `empty_raster` either way. `report.metrics.goo` records:

| Field | Meaning |
| --- | --- |
| `shape_px` | The file's own panel size. Not the analyzed window -- see `analysis_window_px`. |
| `analysis_window_px` | Width and height of the window actually analyzed. Equal to `shape_px` under `--full-panel`. |
| `analysis_origin_px` | The window's column/row offset into the file's panel. `[0, 0]` under `--full-panel`. |
| `decode_passes` | `2` cropped (one to find the window, one to analyze it), `1` full-panel. |
| `window_note` | Which of the two ran, in words. |

The payload's `establishes` and `does_not_establish` lists state the boundary
of what this check proves: it establishes that the file opens, frames and
decodes, and that the decoded layers satisfy the configured layer topology
rules. It does **not** establish that these pixels came from any particular
source mesh, or that the machine motion or exposure values are calibrated. That
correspondence to a source mesh is exactly what `slice`'s post-write pixel
comparison proves at export time; `verify` is for the case where only the file
is available. Exit codes match `validate` and `slice`: `0` on a passing report,
`2` on a failing one.

## `batch`

    voxelmill batch islands inputstl/*.stl --output-dir output/islands-batch \
      --printer profiles/mars5-ultra.ptr --continue-on-error \
      --extra --max-examples 32

Runs one `OPERATION` over many `INPUT` files, one after another in this
process. `OPERATION` is one of `prepare`, `slice`, `validate`, `islands`,
`measure`, `inspect`, `verify` -- the keys of `BATCH_OUTPUTS`. `info`,
`profile`, `resin`, `preset`, `completion`, `manpage`, `report-html`, `gui`
and `batch` itself cannot be batched. Each item is parsed by `build_parser()`
-- the same subparser a direct `voxelmill OPERATION ...` call would use -- and dispatched
to that operation's own `func`, so an option cannot exist for a single run
and not for a batched one. An argument that operation's parser rejects
raises `SystemExit`, which `batch` catches and records as an `invalid_option`
error on that item rather than letting argparse's own usage message end the
whole run.

Every item's report is written to `DIR/<stem>.<operation>.json`, where
`<stem>` is the input's filename without its suffix. Two inputs with the
same stem write to the same report path, and the later one silently
overwrites the earlier -- the manifest still records both runs, but only one
report survives on disk. `prepare` and `slice` also get a named geometry
output; the other five operations write only their report, since none of
them produce geometry:

| Operation | Report | Geometry output |
| --- | --- | --- |
| `prepare` | `DIR/<stem>.prepare.json` | `DIR/<stem>-supported.stl` |
| `slice` | `DIR/<stem>.slice.json` | `DIR/<stem>.goo` |
| `validate`, `islands`, `measure`, `inspect`, `verify` | `DIR/<stem>.<operation>.json` | none |

`DIR/batch-manifest.json` is (re)written after every item and records, per
item, `input`, `report` (the path above), `argv` (the exact argument vector
that item ran with), `exit_code`, and `seconds` elapsed. The manifest as a
whole carries `requested` (inputs given), `ran` (items started), `failed`
(items with a nonzero exit code), `stopped_early` (`ran < requested`), and
an `isolation` field naming the limit below in words, and `manifest_path`,
the file it was written to. The manifest is also printed to stdout on every
run. `--report PATH` names a different destination for the manifest, and the
default `batch-manifest.json` is then not written; per-item reports always go
under `--output-dir` regardless.

`--extra ...` passes everything after it to each item, to be parsed by that
operation's own parser -- an `--extra` flag an operation does not accept is
rejected the same way it would be on a direct call. `--report` and
`--output` are named by the batch for every item, so neither may appear in
`--extra`: either literal token anywhere in the pass-through list is
refused with `invalid_option` before any item runs.

`batch` re-emits its own settings for every item, so an item cannot resolve
different settings from the batch that launched it. `--printer`, `--resin`
and `--progress` are forwarded as themselves; every other settings flag is
folded into the same nested override dictionary `_overrides` builds for a
single run and re-emitted as `--set section.key=<json>` pairs. That includes
the boolean toggles (`--no-auto-supports`, `--seal-voids`,
`--clip-to-build-volume`) plus `--support-preset` / `--process-preset`, whose
section values are expanded inline. Deriving the list rather than enumerating
it is deliberate:
an enumerated table silently dropped every flag nobody remembered to add to
it, so a batch accepted a flag on its own command line and then ran every
item without it. Each item's `argv` in the manifest is the exact vector that
item ran with, so what was forwarded is a recorded fact rather than a claim.

Exit code `0` only when `failed` is `0` and `stopped_early` is false; `2`
otherwise, whether the failures were structured or the run stopped short.

Items share one process, not one process per item. A structured failure --
a `VoxelMillError`, or an operation's own nonzero exit -- is recorded on that
item's `exit_code`/`error`, and the batch continues to the next input when
`--continue-on-error` is given (default: stop there). A process-level
failure -- a crash or a killed worker in the native extension, for
instance -- takes the whole batch process down with it; there is no
per-item subprocess boundary to contain it. When that happens the batch
simply stops, and whatever `batch-manifest.json` was written for the items
that finished first is the only evidence of how far the run got before it
did. The manifest's own `isolation` field states this in words, rather than
implying a stronger guarantee than one shared process provides.

## `boolean`

    voxelmill boolean a.stl b.stl --union --output joined.stl
    voxelmill boolean model.stl box.stl --intersect --output cropped.stl
    voxelmill boolean model.stl keepout.stl --subtract --output out.stl

Exact Manifold boolean on two STLs. Exactly one of `--union`, `--intersect`,
or `--subtract` is required; `--output` is required. Each input runs through
the same `assembly.prepare_model` repair path `prepare` uses, so
`--repair` / `--seal-voids` apply. Volumes and triangle counts for A, B and
the result are in the JSON report (`added_volume_mm3` / `removed_volume_mm3`
are relative to A). An input that cannot become a closed solid under the
current repair settings fails with `invalid_solid`.

## `trim`

    voxelmill trim model.stl --point 0 0 10 --normal 0 0 1 \
      --keep positive --output upper.stl

Cuts a mesh with a plane through `--point X Y Z` with `--normal NX NY NZ`,
keeps `--keep positive` (half-space along the normal) or `negative`, and
caps the open face so the result is a closed printable solid. Uses the same
prepare repair path as `boolean`. Report fields include before/after volume
and removed volume. The input must already be a closed solid; open cut
surfaces belong on `cap` instead.

## `cap`

    voxelmill cap open_cut.stl --output closed.stl
    voxelmill cap open_cut.stl --output closed.stl \
      --set repair.max_deviation_mm=0.1 --report output/cap.json

Fills boundary loops that lie within `repair.max_deviation_mm` of a best-fit
plane (SVD; default `0.05` mm). Exact-coordinate welding finds the loops;
each planar loop is triangulated with winding opposite the directed boundary
so the cap matches neighbouring face orientation. A closed input is a no-op
success. Loops that are not planar enough are refused with `cap_incomplete`
and counts of capped versus remaining loops -- nothing is written. Does not
run voxel repair or invent a surface for a jagged hole. With the default
explicit repair policy, zero-area/non-finite input triangles are dropped and
counted as `dropped_invalid_triangles`; `--repair none` keeps strict rejection.

## `hollow`

    voxelmill hollow model.stl --output hollowed.stl \
      --set hollow.wall_thickness_mm=2.0 --report output/hollow.json

Voxel-hollows a solid: rasterize, erode inward by `hollow.wall_thickness_mm`,
then either subtract the eroded core from an exact solid or remesh the shell
occupancy. `hollow.mode` is `inner` (a closed cavity) or `bottom_open` (the
cavity is extended through the base of the part so it opens to the exterior
there instead of being sealed). By default a pair of drain/vent holes (`hollow.drain_diameter_mm`,
`hollow.vent_diameter_mm`) is added per enclosed cavity so trapped resin has
somewhere to go; `--no-holes` keeps the cavity sealed and skips them.
`hollow.infill` (`none`, `grid`, `hex`, or `gyroid`) fills the cavity with a
lattice at `hollow.infill_pitch_mm` instead of leaving it open, unioned
before the holes punch through. `hollow.voxel_size_mm` of `0` derives a pitch
from the wall thickness; `hollow.min_wall_thickness_mm` is a floor the
`thickness` command checks against, not itself a repair parameter. This is
geometry only: it does not certify that the resulting wall will survive a
print.

## `thickness`

    voxelmill thickness model.stl --report output/thickness.json

Reports minimum wall thickness from a voxel occupancy distance transform,
without modifying anything. `--threshold-mm` names a thin-region cutoff;
omitted, it defaults to `hollow.min_wall_thickness_mm`. The check reads
`pass` when every measured region clears the threshold, `warn` when a region
does not, and `not_run` when the analysis could not complete. Like every
other voxel measurement in this tool, it is a quantized distance-transform
estimate, not a certified minimum.

## `calibrate`

    voxelmill calibrate exposure --range 2:6 --steps 9 --output output/exposure.goo
    voxelmill calibrate tolerance --range -0.05:0.05 --steps 9 --output output/tolerance.goo
    voxelmill calibrate mirror-glyph --printer profiles/mars5-ultra.ptr -o output/glyph.goo
    voxelmill calibrate antialias --printer profiles/mars5-ultra.ptr -o output/aa.goo --levels 1,2,4,8

Writes an offline calibration GOO whose layers carry a spatial grid of
patches, each one a different parameter value, plus a JSON report describing
the grid so a printed result can be read back against it. Neither subcommand
contacts a printer or reads a source mesh. `exposure` varies exposure time
(a RERF-style gray-level matrix) across `--range LO:HI` in `--steps` cells;
`tolerance` instead varies a morphological offset, encoded as patch size.
`--layers` (default 2) stacks identical layers so the print has enough
thickness to handle and measure. `--output PATH` is required; `--report`
writes the accompanying JSON elsewhere than stdout. This produces a physical
test print to measure, not a calibrated result by itself; see
[calibration.md](calibration.md).

`mirror-glyph` writes an asymmetric F, R and an arrow along +X on tabs at the
four corners of the usable plate and the centre, each numbered with 1 to 5
dots, to read the GOO header mirror flags off a print. `antialias` writes a step
wedge of fine bars with one zone per anti-aliasing level (default `1,2,4,8`;
`--levels` takes a comma list of integers) to see whether the firmware honours
gray values. Both take the settings options, require `-o/--output`, write a
`.txt` beside the GOO saying how to read the print, print that text to stderr
and exit `0`.

## `islands`

    voxelmill islands output/left-supported.stl --report output/islands.json

Island-only connectivity scan of an STL: `pipeline.scan_islands` runs the same
`analyze_layers` pass `validate` does, with void tracking switched off, so it
gets `raster_connectivity`, `overlap` and `growth_span` for free and skips the
`enclosed_voids`/`transient_traps` empty-space search -- the expensive part of
a full validation. `--max-examples` (default 64) caps the `islands` list of
reported positions; `island_count` is never capped, and `truncated` says
whether positions were dropped from the list.

This is **not** a substitute for `validate`. The payload's `other_checks`
carries every check this pass ran, each stating its own status including
`not_run` -- `enclosed_voids` and `transient_traps` read `not_run` because
void tracking was off, while `overlap` and `growth_span` read a real
`pass`/`fail` from the same pass. `not_examined` is a different list: checks
this pass never attempted at all -- `drainage_bottlenecks`, `support_routes`,
`plate_fit`, `union_raster_parity` -- so it has no status to report, not even
`not_run`. `voxelmill validate` is the command that runs all of them.

Exit codes match `validate` and `slice`: `0` when `check` (raster
connectivity) and `closed_surface` both pass, `2` otherwise. When
`island_count` is nonzero, a warning goes to stderr naming the checks this
scan does not examine, so a `2` here is never mistaken for output from a full
validation. The editor's persistent island badge runs the identical
`island_summary` over the in-memory assembly instead of a file; see
[gui.md](gui.md).

With `island_handling.mode` `physical` or `keepout`, a second pass classifies
the islands as `prepare` would decide them after island correction
(`plan_truncation` with `final=True`), but on this file alone: an STL carries
no paint, keep-outs or removed contacts, so no island is in a keepout and a
region that `prepare` would have supported counts as remaining. Each entry of
`islands` gains `classification` (`id`, `action`, `reason`, `depth_mm`,
`volume_mm3`, `flags`; null when no region matches), and `island_handling`
holds `mode`, `policy`, `regions`, `counts` (records per action), `totals`
(truncated count, volume and pixels per reason), `truncated_volume_mm3`,
`islands_left` (island births in regions that would not be truncated),
`regions_left` and up to `--max-examples` `records`. A summary line goes to
stderr. The exit code still describes the raw file, before truncation.

## `profile`

    voxelmill profile --printer profiles/mars5-ultra.ptr \
      --resin profiles/sunlu-abs-like-gray.res

Prints the fully resolved settings, the exposure schedule (including the
interpolated transition layers), and `resin_usage_per_ml` -- the same
`resin_usage` computation `prepare`/`slice` write, evaluated at exactly 1 mL
so `mass_g`/`cost` read as per-milliliter figures, `null` when the resin
profile supplies no density or price. No mesh, no output file.

`profile` takes an optional action, `show` (default), `list`, `diff`, or
`save`:

| Action | Flags | Effect |
| --- | --- | --- |
| `show` | `--provenance` | Adds a `provenance` key: which resolution layer (`default`, `printer`, `resin`, `override`) last set each resolved leaf. |
| `list` | `--kind {printer,resin}` | The discoverable profile library: search path and every profile found, with shadowed files and parse errors named rather than hidden. |
| `diff` | `--against PROFILE`, `--kind {printer,resin}` | Leaf-by-leaf differences against another profile identifier/path or the literal word `defaults`. A leaf present on only one side reports as `"<absent>"`. |
| `save` | `--output PATH`, `--name NAME`, `--hardware-only` | Writes the resolved settings as a `.ptr`, stages and round-trips it before replacement, and reports omitted sections. `--hardware-only` writes only printer hardware settings; process, support, resin, repair, assembly, and resources inherit when loaded. |

`--printer`/`--resin` accept a library identifier as well as a path for
every one of these actions. Full detail, including the search-path priority
order, the path-vs-identifier rule, how provenance is computed, and the
editor equivalent, is in [profiles.md](profiles.md).

## `resin`

    voxelmill resin show sunlu-abs-like-gray
    voxelmill resin save --printer mars5-ultra --resin sunlu-abs-like-gray \
      --output profiles/my-resin.res --name "My resin"
    voxelmill resin bind sunlu-abs-like-gray --from mars5-ultra \
      --to my-other-printer --output profiles/sunlu-for-my-other-printer.res

Inspects a resin profile's bound printers, saves the resolved resin for the
current printer, or copies one printer's process block onto another printer id
within the same resin file. Action is the first positional argument: `list`
(default), `show`, `save`, or `bind`; a second
positional argument or `--resin` names the resin identifier or path.

| Action | Flags | Effect |
| --- | --- | --- |
| `list` | (none; `resin` has no `--kind` flag) | The resin subset of the profile library -- equivalent to `voxelmill profile list --kind resin`. |
| `show` | | `resin` identity, `bound_printers` (sorted printer ids its processes cover), and the full `processes` table. |
| `save` | `--printer PATH_OR_ID`, `--resin PATH_OR_ID`, `--set ...`, `--output PATH` (required), `--name NAME` | Writes a standalone `.res` containing the resolved resin metadata and the current printer's `process` and `support` blocks. The staged file is resolved again with the current printer before replacement. |
| `bind` | `--from PRINTER_ID`, `--to PRINTER_ID` (required), `--output PATH` (required) | Copies `processes[--from]` verbatim onto `processes[--to]` and writes the result to `--output`. `--from` defaults to the resin's only bound printer; omitting it when more than one is bound is an error naming the printers it does bind. |

`bind` copies the process block exactly as written -- exposures, layer
height, support geometry -- onto the new printer id. The result states this
directly: the carried-over exposure is a **starting point**, **not a
calibration for the target machine**. `bind` also refuses to write over the
resin profile it just read: `--output` resolving to the same file as the
source is an error, not an in-place update. See [profiles.md](profiles.md).

## `completion` and `manpage`

    voxelmill completion bash --output ~/.local/share/bash-completion/completions/voxelmill
    voxelmill manpage --output voxelmill.1

Both are generated from the live `build_parser()`, in `shellhelp.py` -- there
is no checked-in completion script or man page to fall out of date. A
subcommand or flag that exists in the parser appears in the next
`completion`/`manpage` output automatically.

Neither takes the settings parser common to every other command -- no
`--printer`, `--resin`, `--set`, and so on: the output depends only on the
parser's structure, not on resolved settings. Both write plain text, not
JSON, unlike every other command, and both write to stdout by default and
to `--output FILE` when given (the same shape as every other command's
`--report`, named `--output` here because the payload is something to
install or pipe onward rather than a report to read).

`completion {bash,zsh,fish}` prints a completion script for the named
shell. To install one:

| Shell | Install |
| --- | --- |
| bash | Source it (`source <(voxelmill completion bash)` in `~/.bashrc`), or drop it in a completion directory: `voxelmill completion bash --output ~/.local/share/bash-completion/completions/voxelmill` |
| zsh | Write it to a file named `_voxelmill` (the `#compdef voxelmill` line at the top is what zsh's completion system keys on) somewhere on `$fpath`, then run `compinit`: `voxelmill completion zsh --output ~/.zfunc/_voxelmill` |
| fish | Write it into fish's own completions directory: `voxelmill completion fish --output ~/.config/fish/completions/voxelmill.fish` |

`manpage` prints a roff man page. `--section N` sets the manual section
number in the `.TH` line (default `1`). Install it under a `man1`
directory and refresh the index --
`voxelmill manpage --output ~/.local/share/man/man1/voxelmill.1 && mandb` --
or render it without installing: `voxelmill manpage | groff -man -Tascii |
less`.

The man page's `NAME` line uses a fixed program summary
(`shellhelp.DEFAULT_SUMMARY`, "prepare, support, slice and verify a single
part for a masked stereolithography printer") rather than the parser's own
`description`. `build_parser()` sets `description` from
`__doc__.splitlines()[0]` -- this module's first docstring line, "Command
line entry point." -- which names the file, not the program; a man page's
`NAME` line is what `apropos`/`man -k` search, so `manpage` supplies a real
summary instead of that line.

## `report-html`

    voxelmill report-html output/left.json --output output/left.html

Renders a previously written JSON report (`prepare`, `slice`, `validate`,
`verify`, or any other command's `--report` output) as a static, readable
HTML page: a pass/fail banner, then diagnostics grouped by severity
(`error`, `warning`, `info`, `debug`), a **Resin usage** table (total, model
and supports in mL and grams, cost when priced, the density, and why the split
is unavailable when it is) wherever the report keeps a `resin_usage`, then the
scalar metrics. It reads no mesh and touches no
project state -- a report-to-report transform for skimming a result without
a JSON viewer. `--output` is required.

## `support-example`

    voxelmill support-example --height-mm 20 --layout array --output output/support-example.stl

Builds the attachment illustration used by the support editor. `--layout array`
(the default) uses four contacts; `--layout part-to-part` uses a broad lower
and upper model platform to demonstrate model anchors. Both obey the caller's
settings exactly, so a dimension edit is comparable before and after, which
also means `part-to-part` routes nothing when `allow_part_to_part` is turned
off. Its platform reaches past a branch's reach, so every contact lands on it.

`--layout showcase` exists for the opposite reason. It spreads six contacts
over five stations, each shaped to force a different route, so every kind the
router can emit is visible at once: a clear column to the plate (`vertical`),
a low blocker with a free neighbour (`branched`), a tall platform
(`model_anchor`), a post stopping just under the bar (`small_model_pillar`),
and a floating slab with nothing beneath it (raster island). The plate-route
station is a pair rather than a single contact, because two grounded pillars
close together give the brace network somewhere to land even under
`brace_destination=supports`, which accepts only an already grounded node.

To do that it forces six settings, copying the caller's settings rather than
editing them, and reports the ones that actually differed under `overrides`:
`auto_bracing=true`, `allow_part_to_part=true`, `part_to_part_avoidance=0.4`,
`small_pillar_mode="model"`, `small_pillar_diameter_mm=0.6`,
`small_pillar_max_length_mm=2.5`. Avoidance is deliberately not 0: at 0 the
shorter route always wins, a model route around any obstruction is always
shorter than branching past it, and the branch case would never appear.

Brace *geometry* is deliberately not forced, so your own destination, pattern
and angle choices stay visible in the picture. That means the five route kinds
are guaranteed while the brace count is not: a tuning that reaches nothing to
land on shows no braces, which costs no route. The showcase also analyses at
the production column pitch rather than the 0.5 mm the older layouts keep,
since the surface an anchor lands on is read from that raster.

Every layout reports a `categories` count per support kind. `--height-mm`
accepts 3–160 mm, except for `showcase`, which needs at least 8 mm and refuses
anything shorter: below that the bar is shorter than the fixed features
standing in it (a 2 mm tip and a 2 mm bottom connector), the branch station
stops branching, and the layout would quietly show four kinds instead of six.
`--output` optionally writes its illustrative STL. It uses the production router and reports routing and brace
evidence, but performs no print validation, drainage certification, or strength
proof. The output is a visual example only.
The sample accepts support spacing from 1–30 mm; larger or smaller valid project
settings are still usable by `prepare`, but this bounded fixture rejects them.
Use `--base-type plate|none|pad|skate|skeleton|grid|hex|triangle` or the equivalent
`--set support.base_type=...`. The selected base and its measured geometry
evidence are included in the JSON report. Skate, skeleton, grid and hex also
honor their `base_*` settings through `--set`, including
`support.base_edge_slope_deg` (degrees from vertical: negative, the default -30, undercuts a pry lip; positive chamfers; 0 is vertical) and `support.base_min_foot_mm`;
values are preserved in portable support presets.

Use `--layout part-to-part --part-to-part-supports --part-to-part-avoidance 0`
to select the lower/upper model-gap example and explicitly enable its primary
model anchor. The bracing controls still apply to the selected layout, and
brace destinations never use model material.

`--model-anchor-shape cone|cylinder` selects the independent bottom connector.
Defaults are `model_anchor_length_mm=2`, `model_anchor_diameter_mm=0.4`, and
`model_anchor_penetration_mm=0.15`. Override with `--set` as needed. Zero length
keeps the direct bottom; zero diameter derives the selected middle diameter.
Top-tip settings stay independent. Enable `--part-to-part-supports` explicitly,
then use `--set support.part_to_part_avoidance=0` in the example to make its
available model anchor compete with the plate route. Braces remain support-only
even when this primary-routing option is enabled.

`--small-pillar-mode middle|model` chooses a thin middle segment or an entire
short model-to-model connector. Both use `support.small_pillar_diameter_mm`
and `support.small_pillar_max_length_mm`; in model mode the latter limits the
whole gap and zero disables selection. `--small-pillar-shape cone|cylinder`
controls model-mode buried ends, with independent
`support.small_pillar_upper_depth_mm` and `support.small_pillar_lower_depth_mm`.
All these options also apply to `prepare`, `preset save`, and other commands
using the common settings stack.

## `gui`

    voxelmill gui inputstl/left_temporal_bone_mars5_oriented.stl \
      --printer profiles/mars5-ultra.ptr

Opens the editor with the same settings stack and the same core services as the
CLI. Needs the `gui` extra. See [gui.md](gui.md).

| Option | Effect |
| --- | --- |
| `--view {front,back,left,right,top,bottom,iso}` | Sets the initial camera view on startup, same views as the `View` menu. Front is the −Y face the green plate edge marks. |
| `--goo PATH` | Opens this GOO file for layer inspection on startup, as if **File → Open GOO or CTB for inspection...** were used immediately after launch. |
| `--screenshot PNG` | Writes a PNG of the editor window, 3D view included, then exits with the capture's status. |
| `--screenshot-delay-ms N` | How long to let the window settle first; default 1500. |

`--screenshot` composites two sources. `QWidget.grab` renders the Qt tree
through Qt's own painter, which needs no permission but cannot see inside the
native VTK child, so the render window is read back separately with
`vtkWindowToImageFilter` and drawn into place (scaled by the pixmap's device
pixel ratio, so a Retina window lands correctly). `QScreen.grabWindow` would
capture both at once but goes through the window server, which on macOS means
Screen Recording permission a process started over SSH cannot be granted.
Because the app captures its own window, this works over SSH on every
platform. Losing the 3D content is reported on stderr and does not fail the
capture; failing to write the PNG exits nonzero.

Empty argv (and a single existing file path) rewrites to `gui` when the binary
is frozen or PySide6 imports. On Windows VirtualBox guests, `cmd_gui` sets
`QT_OPENGL=software` before `QApplication` when the `VBoxGuest` service is
present; a real GPU and an already-set `QT_OPENGL` are left alone.

## `monitor`

Opens the printer window (the same window as **Tasks > Printer...** in the editor) without
opening a model. Supply a known host and SDCP mainboard ID, or use **Discover** in the window:

```sh
voxelmill monitor --host 192.168.1.71 --mainboard-id ba95517be2550100
voxelmill monitor --demo
```

`--demo` runs the window against the native loopback printer simulator and performs no network
operations. See [gui.md](gui.md#the-printer-window) for what the window does. `voxelmill printer
monitor` is the same command.

| Option | Effect |
| --- | --- |
| `--screenshot PNG` | Writes a PNG of the printer window once it has settled, then closes the window (closing never sends a print command) and exits with the capture's status. |
| `--screenshot-delay-ms N` | How long to let the window connect and fill in first; default 4000. |

The capture is `QWidget.grab`, so like the editor's `--screenshot` it needs no screen-recording
permission and works over SSH or from a session that does not own the console.

## `printer`

Discover and control a network resin printer (SDCP V3, built on the native link of
[sdcp.md](sdcp.md)) from a terminal. Nothing polls: status comes from the printer's pushes.
Connecting, watching and closing never send a print command; commands that delete, start or stop
need `--yes`. There is no authentication or encryption in SDCP, so use it on a trusted LAN only.

```sh
voxelmill printer discover                      # directed broadcast on every interface
voxelmill printer discover --host 192.168.1.74  # also ask one host directly
voxelmill printer status --printer mars5
voxelmill printer ls /local/ --storage
voxelmill printer upload output/part.goo --on-conflict skip
voxelmill printer start part.goo --yes
```

Options shared by every subcommand:

| Option | Meaning |
| --- | --- |
| `--host HOST` | Printer IP address or name. Skips the saved printers; the MainboardID is learned by unicast discovery. |
| `--mainboard-id ID` | SDCP MainboardID, to skip that lookup. |
| `--printer NAME` | A saved printer by name (default: the saved default). |
| `--json` | Machine-readable JSON output. |
| `--timeout S` | Request timeout in seconds (default 5). |
| `--no-save` | Do not remember printers in `printers.json`. |

Printers are saved in `printers.json` in the configuration folder, with a per-printer history and
thumbnail cache under `voxelmill/printers/<MainboardID>/` in the cache folder.

| Subcommand | Options | What it does |
| --- | --- | --- |
| `discover` | `--probe HOST` (repeatable), `--host` | Sends `M99999` to every interface's directed broadcast, `255.255.255.255` and the typed hosts. Exit 1 when nothing answered; the output says why (no route, invalid replies). |
| `status` | `--watch`, `--count N`, `--duration S` | State, job, release-film use and storage. `--watch` prints the pushed updates until interrupted, or after `N` updates or `S` seconds. States are printed as names. |
| `ls [PATH]` | `--storage` | Lists stored files (`/local/` or `/usb/`); `--storage` adds capacity. |
| `upload FILE` | `--name`, `--dir` (default `/local`), `--on-conflict {error,skip,overwrite,rename}`, `--no-check`, `--chunk-mb` (at most 1), `--start`, `--yes` | Uploads with a printer-side MD5 check (off with `--no-check`) and waits until the printer has finished taking the file (about 10 s on V1.4.3). `--start` starts the print and needs `--yes`. |
| `download REMOTE` | `-o OUTPUT` | Downloads a stored file; only if the firmware serves stored files. |
| `delete PATH...` | `--yes` | Deletes stored files. |
| `start FILE` | `--start-layer N`, `--yes` | Starts printing a stored file. |
| `pause`, `resume` | | Pause or resume the running print. |
| `stop` | `--yes` | Stops the running print. |
| `history` | `--limit N`, `--thumbnails`, `--refresh` | Print history, cached by task id; `--limit` keeps the newest `N` tasks. |
| `timelapse {on,off,download} [TASK]` | `-o OUTPUT` | Switches time-lapse recording, or downloads a task's video. |
| `video {on,off}` | | Turns the camera stream on or off and prints its RTSP URL. |
| `rename NAME` | | Changes the printer's display name. |
| `saved` | `--forget NAME`, `--default NAME` | Lists or edits the saved printers. |
| `monitor` | `--screenshot PNG`, `--screenshot-delay-ms N` | Opens the printer window; with `--screenshot`, captures it and closes. |

### Assembly policy

`prepare` defaults to `--set assembly.union=auto`: try the exact solid union,
then report a grouped raster fallback for geometric rejection. `--repair none`
skips solid conversion. `--set assembly.union=exact` refuses fallback with a
structured `exact_union_unavailable` error. Raster runs print a warning on
stderr and keep the ordinary validation exit codes (0 pass, 2 failed checks).
The report and `.voxmil` archive preserve assembly findings and reopened-STL
parity evidence. `--set assembly.max_parity_examples=16` bounds position examples;
`--set assembly.require_raster_parity=false` records a missing check, so a warned
export still needs `--allow-unresolved`.

## Island truncation

An island is a layer component with less than `support.min_overlap_pixels` of
material under it. Island truncation removes some islands from the exposed
raster instead of supporting them, under the `island_handling` settings (see
[configuration.md](configuration.md#island-handling) for every key). `mode`
`off` (the default for mechanical parts) changes nothing. `--model-class
anatomical` sets `keepout`. `--island-preset physical` (or `--set
island_handling.mode=physical`) supports islands in keepouts too.

```sh
voxelmill prepare skull.stl --model-class anatomical \
    --keepout-mesh canal.stl:0.5:contacts \
    --output skull-supported.stl --project skull.voxmil --report skull.json \
    --truncation-stl skull-removed.stl --truncation-stl-per-reason \
    --truncated-mesh skull-truncated.stl
voxelmill slice skull-supported.stl --model-class anatomical \
    --truncation-plan skull.json --output skull.goo
voxelmill reslice skull.voxmil --layer-height-mm 0.03 -o skull-30um.goo \
    --truncation-stl skull-30um-removed.stl
voxelmill islands skull-supported.stl --model-class anatomical
```

Where it is decided:

- `prepare` classifies islands while it routes (truncate-class islands get no
  contacts), then decides the final plan on the reslice of the written STL.
  Its validation reads that raster with the truncated islands removed, so
  `raster_connectivity`, the void checks and `raster_volume_mm3` describe the
  pixels that will be printed. The written STL itself is not cut.
- `slice` writes the GOO. Give it `--truncation-plan` with the `prepare`
  report or project to remove exactly the islands `prepare` validated, or
  `--island-context` with the report to decide again with its keepout context;
  without either, `slice` decides without the keepout context and warns.
- `reslice` decides again on the new raster with the project's keepout context.
- The editor validates and exports the same way; see [gui.md](gui.md).

What the reports hold:

| Where | Contents |
| --- | --- |
| `prepare`: `islands.truncation` | `mode`, `policy` (the resolved `island_handling` values, `in_keepout_resolved`), `totals` (per reason: `count`, `volume_mm3`, `pixels`), `counts` (records per action), `truncated`, `volume_mm3`, `records` (the first 4000; `records_truncated` says whether more exist), `unmatched_seeds`, `plan` (version 1, every record, no pixels), `model_scan` (the guard's scan of the model alone: `roots`, `truncate_class`, `support_class`, `truncation_reasons`), `contacts_withheld` (`count` and up to 64 island births that got no contact because they are truncate-class), `guard` (truncate-class islands of the guard's last scan), `stl` and `truncated_mesh` when asked for. |
| `prepare`: `islands.handling` | The policy summary, present only when the mode is not `off`. |
| `prepare`: `islands.context` | The keepout context `slice --island-context` reads, present only when the mode is not `off`: `version`, `frame` (`plate`), `spacing_mm`, `removal_radius_mm`, `paint`, `removed_contacts`, `keepouts` (`path`, `margin_mm`, `mode`) and the placement `matrix`. |
| `slice`, `reslice`: `island_truncation` | `mode`, `policy`, `order` (void fill first, then truncation), `totals`, `counts`, `records`, `records_truncated`, `unmatched_seeds`, `plan`, `stl`, `truncated_mesh`, and `plan_source` with `--truncation-plan`, `context_source` with `--island-context`, and `keepout_context` (whether the decisions had a keepout context). |
| `validation.metrics.island_truncation` | `mode`, `truncated`, `volume_mm3`, `totals`, `counts`, `failed`, `over_volume_cap`, `replayed`. |
| Diagnostics | `islands_truncated` (warning: the printed part differs from the STL), `islands_remaining` (error: `remaining = fail` left an island; `prepare` withholds its outputs unless `--allow-unresolved`, `slice` raises), `island_over_volume_cap` (warning: a remaining island was kept because removing it would exceed `remaining_max_volume_mm3`), `island_keepout_fallback` (warning: a keepout island no route reached was truncated within `keepout_fallback_max_volume_mm3`), `island_keepout_unroutable` (warning: such an island is too large to truncate and was kept; the message names the setting to raise), `island_context_missing` (warning, `slice` only: islands were decided without the keepout context), `truncated_mesh_parity` (warning), `truncated_mesh_failed` (warning). |
| Project manifest | `island_truncation`: the plan, for `slice --truncation-plan PROJECT.voxmil`. |

Each record describes one island region: `id`, `action` (`truncate`, `keep`
or `fail` in a final plan), `reason` (`threshold`: small enough to truncate
anywhere; `keepout`: born in a keepout and shallow enough; `remaining`: still
an island after correction), `override` and `tip` (a deep keepout island that
is supported anyway), `flags` (`over_volume_cap`, `pixels_unavailable`,
`not_in_saved_plan`), `first_layer`, `last_layer`, `depth_mm` (null means it
never joins supported material), `volume_mm3`, `pixels`, `max_area_mm2`,
`width_mm` (thickest-point diameter), `bbox_mm`, `births`,
`birth_positions_mm` (up to 16), `seed` (`[layer, row, column]` of the first
birth pixel, what a replay matches), `keepout_sources` (`paint`, `mesh`,
`removed`) and `runs_kept`. See
[algorithms.md](algorithms.md#island-truncation) for how regions and depth are
found.

Reading the truncation STL. It is in plate coordinates, the frame of the
supported STL and of the GOO, so load it with the supported STL in any viewer
and it sits where the material was removed. With `blocks` each removed pixel of
each layer is a box of one pixel pitch by one layer height, merged into one
closed shell per island, so its volume equals the pixel count times the voxel
volume (`stl.volume_mm3`). A thin sliver hanging under a surface is a small
island; a column the height of a feature means a deep region was removed and
deserves a look. The per-reason files separate what the thresholds removed from
what a keepout or `remaining` removed. `stl.islands` lists each island with its
bounding box, and `downsampled_islands` names islands too large to mesh at full
resolution. `smoothed` is for viewing only.

The truncated mesh is for another slicer. Its parity record compares its raster
with the truncated raster on the same grid: `differing_pixels`,
`differing_layers`, `max_layer_pixels`, `worst_layer`. Pixel boxes leave no
pixel centre on a cut face, so the count is expected to be zero.

## Presets: support, process, island and model classes

```sh
voxelmill preset list                       # support presets (the default kind)
voxelmill preset list --kind island --text  # plain table instead of JSON
voxelmill preset show heavy
voxelmill preset save --support-preset heavy --support-spacing-mm 2.5 --name my-heavy --output my-heavy.json
voxelmill prepare part.stl --support-preset my-heavy.json --output supported.stl

voxelmill preset create stiff --kind model-class --set support.spacing_mm=3.5 \
    --set island_handling.mode=physical --description "Stiff mechanical parts"
voxelmill prepare part.stl --model-class stiff --output supported.stl
voxelmill prepare part.stl --island-preset physical --output supported.stl
```

`--support-preset`, `--process-preset` and `--island-preset` accept a stored
name or a JSON path on every command that resolves settings (names come from
`voxelmill preset list --kind support|process|island`). Resolution order is
defaults, printer, resin process, support preset, model class overlay, island
preset, process preset and convenience flags, then `--set`. Presets are
portable version-1 JSON and reject unknown fields. Details:
[support-presets.md](support-presets.md#the-preset-store).

`voxelmill preset ACTION [ID] [NEW]` manages the layered store. `--kind` is
`support` (the default), `process`, `island` or `model-class` (`model_class`
is also accepted).

| Action | Effect |
| --- | --- |
| `list` | Every effective preset with `id`, `name`, `layer`, `read_only`, `shadows`, `notes` and `error`, as JSON with `--json` (without it the output is the legacy `{"presets": [ids]}`). `--text` prints a table; `--all-layers` also lists entries a higher layer hides. |
| `show [ID]` | The preset document; ID may also be a JSON path. Defaults: `medium`, `default`, `keepout`, `anatomical`. |
| `save --output PATH` | Write the resolved section of the current settings (printer, resin, flags, `--set`) to a portable file. Not for model classes. |
| `create ID` | New user preset. `--set KEY=VALUE` (repeatable; `SECTION.KEY=VALUE` for a model class), `--from BASE` to start from another preset, `--from-settings` to take the whole section from the resolved settings (then `--set` uses full `SECTION.KEY` paths), `--name`, `--notes`, `--description` (model class), `--overwrite`. |
| `edit ID --set KEY=VALUE` | Change values in a user preset. Editing a built-in, project or similar read-only preset writes a user copy that shadows it, and the output says so (`copied_from`, `note`). |
| `duplicate ID NEW` | Copy any preset to a new user preset. |
| `rename ID NEW` | Rename a user preset. |
| `delete ID` | Delete a user preset. Built-in and project presets are refused (`preset_read_only`); deleting a user copy that shadows a built-in restores the built-in. |
| `reset ID` | Remove the user copy of a built-in so the built-in shows again; `reset: false` when there was none. |
| `import FILE [ID]` | Copy a preset file into the user layer. |
| `export ID --output PATH` | Write the effective preset to a file. |

Errors are the usual JSON on stderr with exit code 3.

A project that uses a model class other than `mechanical` or `anatomical`
embeds that class's document, so it opens and re-slices on a machine that lacks
the class; see [support-presets.md](support-presets.md#the-preset-store).

`prepare --removed-contacts positions.json` suppresses automatic contacts near
the listed plate-coordinate positions, matching the editor's deleted contacts.
Explicit manual contacts take precedence. Both contact file options accept an
empty array. `--contact-parameters` is a third list: each record names a
position in the same plate coordinates and the geometry keys that differ from
the global `support` settings for that contact only. Positions that do not
match a routed contact stay in the report as `contact_parameters_unmatched`
and do not silently attach to a neighbour. Projects written with
`prepare --project` preserve rotation, centering, lift (including zero), both
contact lists, and the per-contact parameter records for GUI reopening.

The editor's **Tasks → Run operation (all options)...** exposes all noninteractive
commands and switches, including full correction passes and component exports.
It executes this same CLI in a separate process; see [gui.md](gui.md).

## Prepare an edited project without the GUI

```sh
voxelmill prepare edited.voxmil --output supported.stl --max-passes 5 --report prepare.json
voxelmill prepare edited.voxmil --rotate 0 0 0 --model-lift-mm 0 --support-preset heavy --output revised.stl
```

A `.voxmil` input supplies its embedded original STL, resolved settings, rotation,
centering, lift and both contact-edit lists. Each explicit pose/contact flag
replaces the corresponding saved value; a file containing `[]` clears that
contact list. Convenience flags and `--set` override saved settings. Explicit
`--printer` or `--resin` profiles resolve settings anew. The embedded STL is
verified and extracted to an application-owned temporary directory, removed
when preparation ends. `project_input` records the archive path and embedded
source hash in the report. No Qt/VTK installation is required for this command.
The input archive cannot also be the STL output or new project destination.
Scale and mirror restore the same way as rotation, centering and lift: the
archive's saved `scale_factors`/`mirror_axes` become the defaults here unless
`--scale`/`--mirror` is given explicitly on this command line, which then
overrides the saved transform -- see [above](#prepare).

Added parts restore the same way. They were the one edit this command used to
drop, so a multi-part plate saved in the editor silently prepared as a single
part; `prepare --project` now records `edits.extra_models` and reopening reads
them back. Each added mesh is embedded as `source/models/N.stl`, so the archive
still resolves after the originals move. Passing `--add-model` or
`--add-model-spec` replaces the saved parts outright rather than adding to
them, which is the same rule the other explicit overrides follow.
