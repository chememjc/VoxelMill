# Troubleshooting

Every failure below is a reported outcome, not a crash. Exit code `2` means the
command ran and the answer was no; the report is still written and is the thing
to read. Exit `3` is a structured error on stderr with a stable `code`.

## `stl_count_mismatch`, `stl_trailing_garbage`, `stl_truncated`

These are **warning**-severity load diagnostics from `mesh.open_stl`, not
refusals. They mean the binary STL was usable after a mechanical recovery:

| code | what happened |
| --- | --- |
| `stl_count_mismatch` | File length is exactly `84 + 50n` but the header count is not `n`. The reader uses `n`. |
| `stl_trailing_garbage` | Bytes remain after the declared `84 + 50 * count` prefix. The tail is ignored; the declared triangles are kept. |
| `stl_truncated` | The file is shorter than `84 + 50 * declared`. Complete 50-byte records are kept; a partial final record is dropped. |

Zero complete triangles after truncation still raise `empty_stl`. ASCII inputs
and nonfinite export coordinates are unchanged. Details carry `bytes`,
`declared_triangles`, and either `used_triangles` or `trailing_bytes`. See
[geometry.md](geometry.md#stl-loading).

## `exact_union_unavailable` and `union_raster_parity`

A warning means ingestion selected grouped raster assembly. Inspect
`stages.assembly.exact_union_blocked_by` for all available findings and skipped
checks. `--repair none` deliberately takes this path without a solid scan.
`--set assembly.union=exact` makes this a structured refusal instead.

A raster export is a triangle soup, not a certified boolean solid. Its reopened
pixels must match the fresh grouped union. `union_raster_parity: fail` records
mismatched pixel counts and positions; reversed overlapping shells can cancel
against supports in the STL. Preserve that failure rather than treating a zero
negative-crossing count as proof of equivalence.

On this path `seal_voids` is explicitly `not_run`: there is no solid to decompose.
Enclosed voids still fail the layer checks. Use an accepted exact model or an
explicit aggressive repair that passes the requested deviation check when
filling is required. Turning parity off also records `not_run`; it does not
certify an export.

Successful ingestion does not imply supports can be routed. The float-valve
body's original pose still has hundreds of unreachable contacts with the
current planner; its report remains a failed validation. See the reproducible
measurements in `reports/plan2/routing-summary.md`; the open routing work is tracked in [ISSUES.md](../ISSUES.md).

## `no_feasible_placement`

The finite orientation search found nothing that fits. The details carry
`smallest_overflow_mm` and the available envelope.

The four skull quadrants overflow by about 13.6 mm and the full slab by 51 mm in
every orientation the search evaluated, against an available 144.2 × 68.6 ×
165 mm. That margin is far larger than search error, so those parts genuinely do
not fit the Mars 5 Ultra. A small overflow is a different matter: the search is
finite and is **not** an impossibility proof. Try an explicit `--rotate`, or
raise `finalists` and lower `min_separation_deg` if you are calling the API.

Nothing is ever scaled to make a part fit. Cutting is possible, but only when
explicitly requested: with `assembly.clip_to_build_volume` at its default
`false`, this is a refusal like any other, not a silent trim. With it `true`,
`prepare` still searches for a fitting orientation first; only when the search
finds nothing does it keep the unrotated pose and record
`stages.build_volume.mode: auto_search_exhausted` rather than raising. See
`goo_envelope` and `clipped_geometry` below for what happens at export.

## `invalid_scale` and `invalid_mirror`

`geometry.scale_matrix` rejects a `--scale`/`--mirror` request before any
triangle is transformed. `invalid_scale` covers a nonpositive factor (use
`--mirror` to flip an axis, never a negative scale), a factor outside
`[MIN_SCALE, MAX_SCALE]` (0.01 to 100.0 -- see
[geometry.md](geometry.md#scale-and-mirror) for why that range and not
"finite"), or a value that is not one or three finite numbers.
`invalid_mirror` covers anything other than three booleans, one per axis;
the CLI's own `--mirror {x,y,z}` choices make an unparseable value
unreachable from the command line, so this is mostly an API-caller concern.

A factor outside the guardrail is nearly always a units mistake -- a
meter-to-millimeter slip most commonly -- rather than a genuine intention to
resize a part 200-fold. A caller that actually wants that scales twice.

## `invalid_placement`: `--rotate auto` with a transform

`prepare` refuses to combine `--rotate auto` with a nonidentity
`--scale`/`--mirror`. The automatic orientation search (see
[geometry.md](geometry.md)) ranks candidates on the unscaled, unmirrored
part; running it while quietly applying a different scale or mirror would
search on a shape that is not the one being exported. This is reported as a
current limitation, not silently worked around: give explicit `--rotate RX
RY RZ` angles when resizing or mirroring a part.

## `goo_envelope`

`slice_stl` raises this when the placed mesh's bounds fall outside the usable
build envelope and `assembly.clip_to_build_volume` is `false` (the default).
The error's details carry `overflow_mm` -- the per-axis millimeters by which
the bounds exceed the envelope, from `geometry.envelope_overflow_mm` -- and an
`enable_with` hint pointing at `assembly.clip_to_build_volume = true`. Turning
that setting on does not make the part fit; it makes the export proceed
against the geometry the printer can actually reach, discarding the rest. See
`clipped_geometry`.

## `clipped_geometry`

Appears only when `assembly.clip_to_build_volume` is `true` and the mesh does
not fit. It is an **error**-severity diagnostic, so `slice_stl`'s
`build_volume_clip` check is `fail` and the export is still withheld unless
`--allow-unresolved` (or the GUI's **Allow warned export**) is also given --
enabling clipping makes an oversized export possible, not automatic.

The diagnostic's details are the report's `metrics.clipped` object:
`overflow_mm` and `clipped_to` state what was measured against -- the
overflow is against the smaller *usable* envelope (which additionally
reserves `printer.edge_clearance_mm`), while what is actually clipped is the
physical LCD panel and machine height, and `clipped_to` records that
distinction in words. `clipped_triangles` counts source triangles with any
vertex outside the usable envelope. `clipped_layers`, `source_pixels`,
`retained_pixels`, `clipped_pixels`, and `clipped_pixels_above_machine_z` come
from one extra raster pass on a grid extended past the panel; see
[algorithms.md](algorithms.md) for exactly how that pass is measured. Nothing
is scaled or repositioned to reduce these numbers -- they describe what was
left out, not a target to hit.

## `goo_elephant_foot`

`slice_stl` raises this when `process.elephant_foot_compensation_mm` shrinks
a bottom layer's mask down to nothing -- the erosion radius removed every
pixel of a layer that had material before compensation. The error's details
carry `layer`, `radius_px`, and `pixels_before`. No file is written: the
staged export is discarded and, unlike a validation-failure export, this is
not something `--allow-unresolved` can override -- it is raised while writing
the layers, not returned as a warned report. Any previous file at the output
path is left exactly as it was.

This means the compensation radius is larger than the bottom layer's own
footprint at that point in the ramp. Reduce
`process.elephant_foot_compensation_mm`, shorten `process.elephant_foot_layers`
so the full radius applies to fewer layers, or check whether the bottom
layer in question is meant to be that thin -- a raft or a small contact point
can be eroded away well before a 1.0 mm compensation request would be.
`validate_settings` already refuses any `elephant_foot_compensation_mm`
above 1.0 mm for the same reason, before a single triangle is rasterized;
this error is the case where a smaller, in-range request still erases a
layer that happens to be narrower than the radius. See
[algorithms.md](algorithms.md#elephant-foot-first-layer-compensation) for how
the ramp and the erosion are computed.

## `goo_orientation_unverified`

The built-in `mars5-ultra` profile, and since 0.7.1 the built-in defaults, no longer raise this: its orientation was
settled by a printed part in 2026-11 (unmirrored pixels, header `mirror_x=1,
mirror_y=0`, via `printer.goo_header_mirror_x/y`) and it sets
`image_mirror_verified = true`. It still applies to other profiles, and to a project saved before 0.7.1 that
stored the old defaults (`reslice --printer mars5-ultra`, or Configuration >
Profile library... > mars5-ultra > Apply to editor, takes the profile's values).

Every `slice_stl` export appends this diagnostic while
`printer.image_mirror_verified` is `false`, and `voxelmill slice`
also prints a one-line stderr banner. It is **warning**-severity, so
`validation.checks['image_orientation']` reads `warn` and the export is not
blocked -- the report cannot judge which physical orientation is correct, so it
states the uncertainty instead of refusing. Its details carry the profile's
own `image_mirror_x`/`image_mirror_y`, plus `REFERENCE_MIRRORS`, the two
reference GOO files' own flags, which disagree: CHITUBOX Basic v2.3.1
(`mirror_x=1, mirror_y=0`) and ELEGOO SatelLite (`mirror_x=0, mirror_y=1`). A
mirrored threaded or keyed part is scrap and looks correct until it is
assembled.

It clears only by setting `printer.image_mirror_verified = true` after
checking a printed part against the profile's mirror flags; there is no
automatic check that can set it.

`scripts/goo_orientation_check.py GOO STL --output REPORT.json` was run
against both reference files, using each one's own source STL
(`right_temporal_bone_mars5_oriented.stl`), and came back **inconclusive**
(`conclusive: false` in both reports). The source mesh is shared, but each
slicer posed the model itself, and the check has no way to recover an unknown
rotation about Z -- centroid alignment removes translation only. Best mean IoU
across the four sampled layers was 0.21 for the CHITUBOX file and 0.13 for the
SatelLite file; the four layers picked three different flips in each file, and
widening the Z search window from 1 mm to 3 mm changed the CHITUBOX winner.
Our slices held 1.0–2.1 M candidate pixels against references of 1.1–5.3 M, so
real material was being sliced in every case -- the shapes just do not align,
which is a pose mismatch, not a small Z error. See
`reports/plan2/mirror-chitubox.json` and `reports/plan2/mirror-satellite.json`
for the full per-layer results. That offline check is superseded for the
Mars 5 Ultra by the 2026-11 print described above.

## `drainage_bottlenecks: not_run`

The occupancy grid could not be closed, so drainage cannot be certified. Check
`unclosed_rows` and `unclosed_slices` in `metrics.drainage`, and
`checks.closed_surface`.

This is the expected result for an open surface. Four of the seven supplied
originals are open, with 5,500 to 9,400 boundary edges, and they produce roughly
90,000 unclosed scanline rows each. They are not printable until a repair closes
their cut faces -- `--repair aggressive` with an explicit `--max-deviation-mm`.

A `not_run` is never upgraded to a pass by rerunning.

## `drainage_bottlenecks: fail` on a part with no cavities

Look at `bottleneck_examples`. Volumes in the hundredths of a cubic millimeter
with roughly 0.67 mm² of clearance are tip/model crevices (or, on dense real
parts, base-dependent pockets), not a defect in the solid model alone. Options:

- `--support-void-policy ignore` (the default) -- records support-class
  bottlenecks under `ignored_support_bottlenecks` and does not fail that check;
  model-class findings still fail. `validate`, `slice` and `verify` cannot
  classify a single file, so under this policy they warn
  (`unattributed_drainage_bottleneck`) unless a sealed chamber is larger than
  one drainage-grid cell.
- Change tip geometry -- on the synthetic sphere, `contact_diameter_mm=0.9` or
  `tip_base_diameter_mm=0.4` (equal to contact, no taper) closed the crevice;
  longer tips were not proven.
- Set `repair.min_void_volume_mm3` deliberately -- the ignored population is
  reported as `ignored_bottlenecked_components` rather than dropped. Do not
  raise it silently to obtain a pass.

`--support-void-policy fill` seals enclosed shells after an exact union; it does
**not** fill drainage necks. A raster union reports `support_cavity_fill` as
`not_run` and must not be read as a successful seal.

A bore sized at exactly `min_orifice_area_mm2` also fails: sampling a round bore
at cell centers understates it by about 11% at the default resolution. Widen the
bore by roughly 15%, or raise `voxels_per_radius` when calling the API directly.
Do not widen the threshold to obtain a pass.

## `support_unroutable` and `incomplete_support_routes`

`support_unroutable` is the diagnostic on one contact `route_contacts` could
not route; `incomplete_support_routes` is the export-blocking summary
(`support_routes: fail`) once any contact failed or landed in a sealed cavity.
The summary's message counts the failures by reason, its `details.by_reason`
holds those counts, `details.positions_mm` lists the first 16 positions, and
its `position_mm` is the first one, so the Faults view can jump to it.

Each `support_unroutable` says in its message why the contact has no route,
and `details` carries the same as data:

- `reason` -- the decision that ended the search (table below).
- `plate` -- why the contact's own column was not a vertical pillar:
  `model_below` (with `material_from_z_mm` and `material_top_z_mm`),
  `contact_inside_material` (the 0.15 mm analysis cell is already solid at the
  contact's height: it sits on a wall or edge), or `wall_beside_pillar`.
- `branch` -- the angled search: `tip_base_z_mm` (where a branch would start,
  one `tip_length_mm` below the contact), `search_radius_mm` (twice
  `spacing_mm`), how many columns were free to the plate, how many were
  reachable at `pillar_angle_deg`, and how many were tested and blocked.
- `anchor` -- the model-anchor attempt: `gap_mm` and `surface_z_mm` of the
  material below, `min_gap_mm`, and `why` it was refused.
- `stub` -- for island births and manual or correction contacts only, why no
  stub fitted (see below).
- `obstruction_z_mm` -- the top of the material that blocked the contact.
- `suggest` -- `support` settings worth changing, in order.

| `reason` | What it means | Try |
| --- | --- | --- |
| `plate_blocked` | No vertical pillar fits and no free column lies within the branch search. | `spacing_mm` (widens the search), `pillar_angle_deg`, rotate the part |
| `branch_exhausted` | Free columns exist, but every angled branch hits the model or another support; often the tip base is already inside the part. | `pillar_angle_deg`, `support_clearance_mm`, `spacing_mm` |
| `anchor_rejected:gap_too_short` | Material below is closer than a top tip plus a bottom connector need (`2 * min_tip_length_mm`, or `min_tip_length_mm` with `model_anchor_length_mm = 0`). | `min_tip_length_mm`, `model_anchor_length_mm` |
| `anchor_rejected:tip_no_fit` / `tip_no_fit` | The gap cannot hold both tips at their minimum length. | `min_tip_length_mm`, `model_anchor_length_mm`, `tip_length_mm` |
| `anchor_rejected:connector_blocked` | The bottom connector would hit a wall beside the landing. | `model_anchor_diameter_mm`, `model_anchor_length_mm`, `support_clearance_mm` |
| `anchor_rejected:penetration_exceeds_material` | The material below is thinner than `model_anchor_penetration_mm`. | `model_anchor_penetration_mm` |
| `anchor_rejected:shaft_blocked` | The shaft down to the material below passes through the model. | `support_clearance_mm`, `pillar_diameter_mm`, `small_pillar_diameter_mm` |
| `anchor_rejected:existing_support` | That shaft would cross a support already routed. | `spacing_mm`, `support_clearance_mm` |
| `anchor_rejected:existing_tip` | The anchor's shaft or bottom connector would pass through another contact's tip (routed tips are reserved; see [algorithms.md](algorithms.md#supports)). | `spacing_mm`, `model_anchor_diameter_mm`, `tip_base_diameter_mm` |
| `tip_blocked` | The contact's own tip would pass through a support or tip routed before it. The tip stands on the contact, so no other route moves it. | `spacing_mm`, `tip_base_diameter_mm`, `tip_length_mm` |
| `anchor_rejected:small_pillar_no_fit` | The small model pillar does not fit its depths or clearance. | `small_pillar_*` |
| `policy_blocked` | Only a support standing on the model fits, and `allow_part_to_part` is off. | `allow_part_to_part` |

A contact anchors on already-printed model material through a shortened tip
whenever the gap to the material below allows it, which is what routes most of
what used to fail on the float-valve parts -- see
[algorithms.md](algorithms.md#supports) for the measured before/after counts.

**Knife-edge islands and stubs.** Where a slightly overhanging wall meets a
sloped face at an edge that is not aligned with the pixel grid, the printer
raster can leave a one-pixel island that touches the layer below only at a
corner. `raster_connectivity` rightly calls it unsupported, but material lies
beside it or a fraction of a millimetre below: the tip base would be inside the
part (`branch_exhausted`) and the gap is too short for an anchor
(`anchor_rejected:gap_too_short`). Island births, manual contacts and
correction contacts that nothing else can route therefore get a **stub**: one
rod of `contact_diameter_mm` from inside the nearest material printed before the
contact, through the contact, up by `penetration_mm`. It reaches no farther
than a tip-and-anchor gap (`2 * min_tip_length_mm`, at least two analysis
cells), is sunk `max(model_anchor_penetration_mm, penetration_mm)` into that
material, and obeys `allow_part_to_part`. Stubs are counted in
`metrics.supports.model_anchor.stubs` and appear in the support graph as
`model_stub` edges; a stub that would overlap an earlier stub or another
contact's tip joins it at a graph junction instead. A stub leaves a small nub on
the part's edge, like a tip. When none fits, `details.stub.why` says
`no_material_within_reach`, `stub_depth` or `stub_crosses_support`.

Face-sampled contacts on near-vertical walls that fail are a different class:
the contact lands in a column the 0.15 mm analysis grid reports as solid at that
layer. At printer pitch nearly every one has material within its own 3x3 pixel
neighbourhood one layer below, and `support.drop_attached_unroutable` drops
those as `support_dropped_attached`. Island births and manual contacts are never
dropped.

Run `scripts/routing_probe.py SOURCE --output REPORT.json` to classify why each
contact failed. SOURCE may be an STL (default settings) or a `.voxmil` project,
which is probed with its own settings, pose and edits and through the same
island-correction loop `prepare` runs. Each failed contact carries the router's
own `router_reason`, `router_message` and `router_details` next to the probe's
reconstruction of the decision (gap to material below, tip length required,
branch search radius, nearest free neighbour). It exports nothing and changes nothing.

Two reasons are new in 0.6.2: `model_anchor_forbidden` and
`anchor_rejected:keepout` (see below).

## Model anchors and their reasons

Every support that stands on the model instead of the plate is a *model anchor*,
and it leaves a mark. `validation.metrics.supports.model_anchor.reasons` counts
them by why they exist, and `model_anchors` lists up to 2000 with the contact,
the anchor point, the `reason` and what each routing level failed on.

| Reason | Meaning | Try |
| --- | --- | --- |
| `policy_allow` | `model_anchor_policy = allow` anchors by choice, where the model is the shorter route. | `--model-anchor-policy last_resort`, or `--model-class anatomical` |
| `blocked_by_model` | No plate route past the model exists, or the contact's own tip was blocked before any plate route was tried. | Rotate the part, or lift it with `--lift-above-raft-mm` to leave the router room under it |
| `collides_supports` | A route exists but crosses supports already placed. Simple routes are placed first and can fence an opening; `unfence_plate_routes` (on by default, off in the anatomical class) moves up to three fencing routes (VM-120). | `join_trunks`, `unfence_plate_routes`, `spacing_mm`, or accept it |
| `too_long` | The route is longer than `max_route_length_factor` times the vertical drop. | `max_route_length_factor` |
| `too_many_bends` | More than `max_route_bends` bends after simplification. | `max_route_bends` |
| `out_of_lcd` | The route would leave the printable area. | Move the part with `--center-offset`, or shrink the base |
| `budget` | The search spent `route_node_budget` cells. | `route_node_budget`, `route_grid_mm` (coarser) |

`plate_reachable_but_anchored` is present when the policy is not `allow`. It
counts the anchors with reason `collides_supports` or `budget`, where a plate
route past the model exists; the rest had none.

**`model_anchor_forbidden`.** Under `--model-anchor-policy forbid` a contact that
neither a vertical, an elbow, a multi-segment route nor a trunk join reaches is
`unroutable`, with this reason, and the message names why the last plate level
failed. It blocks export through `incomplete_support_routes`, unless
`validation.profile = display_model`, the island check passes and the count is
within `validation.max_unroutable` (-1, the anatomical value, sets no count
limit). Switch to `last_resort` to accept an anchor, or
change the settings its `suggest` list names (`max_route_bends`,
`max_route_length_factor`, `min_route_angle_deg`, `join_trunks`).

**`anchor_rejected:keepout`.** The material below lies in a keep-out whose mode
forbids anchors, so the anchor was refused. Move the contact, shrink the margin
or change the mode to `contacts`.

## Residual islands

`report['islands']` says what island correction left. `residual.actionable` is
the count that still fails; `residual.non_actionable` is below
`island_min_area_mm2` (and outside the near-base exception) and was deliberately
not corrected. `passes` and `stopped` say why the loop ended: `no_progress` means
a pass did not lower the actionable count, `max_passes` means it ran out.

- `islands_left_by_removal` (warning): islands whose contacts you removed. The
  loop never re-adds a removed contact. Bring the contact back, or accept the
  island. `report['islands']['left_by_removal']` lists them with area.
- `islands_skipped_in_blocked` (warning): islands inside a painted blocker or a
  contact keep-out, left because `island_policy_in_blocked = skip`. `support`
  or `fine_tip` places something anyway.
- `correction_incomplete` (warning): the loop stopped with islands left. Raise
  `--max-passes` (up to 10) or turn on `island_until_converged`.

## Islands remain with island truncation on

With `island_handling.mode` `keepout` or `physical` the validation reads the
raster with the truncated islands removed, so a `raster_island` diagnostic
there is an island the final plan kept. Find it in
`report['islands']['truncation']['records']` (`prepare`) or
`report['island_truncation']['records']` (`slice`, `reslice`) by its
`birth_positions_mm`; its `action` and `flags` say why:

- `keep` with `over_volume_cap`: see [`island_over_volume_cap`](#island_over_volume_cap).
- `keep` without flags: `remaining = keep`, so islands left by correction stay.
- `truncate` with `pixels_unavailable`: the region was decided after its
  pixels had been released. Report it; it should not happen with the shipped
  policies.
- `support` with `not_in_saved_plan`: `slice --truncation-plan` replayed a plan
  that does not name this region. The plan came from another file, another
  layer height or another pixel grid, or the file changed since. Slice the file
  the plan was made for, or drop `--truncation-plan` and let `slice` decide.
  `unmatched_seeds` lists the saved regions that were not found.

A GOO sliced without `--truncation-plan` from a `prepare` output is decided
without paint, keep-outs or removed contacts, so a keepout island deeper than
`small_max_depth_mm` and larger than `remaining_max_volume_mm3` is kept there
although `prepare` removed it. Pass the `prepare` report or project to `slice`.

`verify` on a GOO counts the islands in the file. A GOO written with a plan
contains none of the truncated ones.

## `islands_remaining`

An error: `island_handling.remaining = fail` and at least one island is still
unsupported after island correction. `prepare` reports it and withholds
`--output` and `--truncated-mesh` unless `--allow-unresolved` is given;
`slice` raises it as a structured error (exit 3) and writes nothing unless
`--allow-unresolved` is given. `details.islands` lists up to 20 records with
position, depth and volume. Add contacts there, raise `--max-passes`, or choose
`remaining = truncate` (remove them) or `keep` (print them as they are).

## `island_over_volume_cap`

A warning: a remaining island was kept, not removed, because its volume
exceeds `island_handling.remaining_max_volume_mm3` (2 mm3 by default). The
island is still in the raster, so `raster_connectivity` fails too. Truncation
removes material silently from the print, and a large removal is more likely a
missing support than a speck, so the cap stops it. Look at the island (the
record's `bbox_mm` and `birth_positions_mm`); support it, or raise the cap
(`--set island_handling.remaining_max_volume_mm3=5`, or `0` for no cap) if the
material really should go.

## `island_keepout_fallback` and `island_keepout_unroutable`

Both are warnings about an island supported despite its keep-out (a
keep-out override) whose contact found no route.

- `island_keepout_fallback`: the island was retried at its other birth pixels
  and still found no route, so it was truncated. That is allowed only when its
  volume is at most `island_handling.keepout_fallback_max_volume_mm3` (4 mm3 by
  default). `details.islands` lists each id, volume and birth position.
- `island_keepout_unroutable`: the same retries failed and the island is larger
  than that cap, so it is kept and still prints unsupported. Raise
  `keepout_fallback_max_volume_mm3` (the message names the largest volume) to
  remove it, or add a contact by hand. `keepout_fallback_passes` (default 2) is
  the number of retries; `0` turns the fallback off, which older project files
  get.

## `island_context_missing`

A warning from `slice` or `reslice` with island handling active: some islands
were kept, failed or truncated as `remaining` without the keep-out context
(blocked paint, keep-out meshes, removed contacts) that `prepare` had, so
`prepare` may have decided them differently. An STL carries none of that.
Pass `--truncation-plan REPORT.json` to replay the `prepare` decisions exactly,
or `--island-context REPORT.json` to decide again with the same context under
new `island_handling` settings. A report without a context (mode `off`) fails
`--island-context` with the error `island_context` (exit 3).

## `union_folds_left`

A warning from `prepare`: the union cleanup could not repair every fold
(crossing triangles, zero-area triangles or bad edges) in the exported STL, so
a strict importer may read it as non-manifold. The layer images and the GOO are
unaffected. `details` gives the cleanup `status` (`partial`, `unresolved` or
`rejected`) and the folds left. The overhang bracket still leaves 7 crossing
pairs (VM-096). Raise `assembly.union_cleanup_max_collapse_mm` (0.05) or
`union_cleanup_max_seconds` (600; the status is `partial` with reason
`time_budget` when it runs out), or repair the STL in another tool.

## `output_format_unsupported`

An error (exit 3) from `slice`, `reslice`, `convert`, calibration files and the
editor's export, raised before any work or output file: the printer profile
does not list the requested format in `printer.output_formats`. The message
names the printer and the allowed formats. The Mars 5 Ultra profile lists
`goo` only, so a `.ctb` output needs a profile that lists `ctb` or
`--set printer.output_formats='["goo","ctb"]'`. Reading, `info` and `verify`
are not affected.

## `freecad_version_old` and `freecad_version_unknown`

Warnings in the `import-step` report (`warnings`) and on stderr as a plain
`WARNING` line. VoxelMill supports FreeCAD 26.3 and later. `freecad_version_old`
means the FreeCAD found is older, `freecad_version_unknown` that its version
could not be read. The import still runs and may fail or give different
results. Point `--freecad` at a 26.3 AppImage (the path is kept as given, so
repointing a `FreeCAD.AppImage` symlink upgrades it).

## STEP import fails with `GLIBCXX_3.4.31 not found`

In the 0.7.0 AppImage, `import-step` (and the editor's STEP import) failed with
`FreeCAD STEP helper failed (exit 1)` and `version 'GLIBCXX_3.4.31' not found`.
AppRun's `LD_LIBRARY_PATH`, `PYTHONHOME`, `PYTHONPATH` and `QT_*` variables
reached FreeCAD 26.3's `freecadcmd`, which then loaded the bundled libstdc++.
0.7.1 fixes it: AppRun saves the caller's values and FreeCAD (and post-slice
hooks) get them back. Upgrade to 0.7.1; before that, import the STEP from a
source install and open the STL.

The command line also reads the editor's FreeCAD path (`freecad_path` in
`editor.json`) since 0.7.1. The order is `--freecad`, `VOXELMILL_FREECAD` /
`FREECAD`, that path, `PATH`, the install directories, then a `FreeCAD*.AppImage`
search.

## `step_invalid_faces` after a STEP import

FreeCAD found faces in the STEP file that fail its shape check, most often a
trim curve that crosses itself in the CAD export. Such a face still
tessellates, but its triangles can bridge the trimmed-away region, so the mesh
leaves the CAD surface there (the warning gives the face number, its surface
type and how far its triangles stray) and the part usually reports
self-intersections, which send `prepare` to the raster union. No deflection
setting fixes it, and FreeCAD's own shape fixing does not either. Repair the
face in the CAD program (re-trim or rebuild the feature) and export the STEP
again. `step_invalid_shape` is the same check failing for the solid as a whole
(a shell or orientation problem) while every face passes on its own.

## `raster_phase_mismatch`

Not a diagnostic but a metric in `island_truncation` when a saved truncation
plan is replayed (`slice --truncation-plan`, or the editor): the plan was saved
with a different `printer.raster_phase_px` than the one in use. Plans from
before 0.7.0 are on `[0, 0]`. Seeds can move by a pixel, so check
`unmatched_seeds`; `raster_phase_note` says which phase to restore with
`--set printer.raster_phase_px='[0,0]'` to replay the plan exactly.

## `truncated_mesh_parity` and `truncated_mesh_failed`

`--truncated-mesh` cuts the removed pixel boxes out of the supported mesh and
rasterizes the result again. `truncated_mesh_parity` (warning) means some
pixels differ from the truncated raster; `parity.worst_layer` and
`max_layer_pixels` say where and how many. A few pixels come from floating-point
rounding in the subtraction (cut faces lie on pixel edges, half a pixel from
every sample point, so an exact subtraction differs nowhere); many mean the mesh and the raster disagree, so print the GOO, not
the mesh. `truncated_mesh_failed` (warning) means the subtraction could not run,
most often because the `slice` input does not weld into a closed solid; nothing
is written.

## Raft autofit failures

`stages.raft_autofit` and the base record say whether the base was trimmed to the
usable plate (`applied`, `shrink_mm` per side) and whether it then fit
(`fitted`, `union_fits`). When `lost_foot_count` is present, that many feet,
counting their radius, reach past the edge-clearance limit themselves. The base
is not trimmed in that case, because it would lose the pad under the foot, and
the `no_feasible_placement` diagnostic carries the autofit record in its
details. `lost_feet` lists up to eight positions. Move or rotate the part, reduce
`support.raft_expansion_mm`, or enable `clip_to_build_volume`. `pad` and
`skate` bases are never trimmed (`reason: individual pads are not trimmed`).

## Clipped pixels by class

With `assembly.clip_to_build_volume` on and an assembly that does not fit,
`prepare` and `slice` split `clipped_pixels` by class under
`clipped_pixels_by_class` (`model`, `support`, `raft`). A pixel that two classes
cover counts once per class, so the classes can add up to more than
`clipped_pixels`. The value `unseparated` means the source was one merged STL
that cannot say which pixels are supports, as for `slice` of an STL. The clip is
to the physical panel, not the edge clearance, so a raft that overshoots only the
clearance reports zero clipped pixels.

## `validation_profile_downgrade`

Under `validation.profile = display_model` this warning says a check failed but
stayed within its threshold, and so was downgraded to `warn`. Its details give
the check and the measured value and limit; `validation.metrics.validation_profile`
lists every check looked at. If the check is still `fail`, the measure is beyond
the threshold: read the limit under `thresholds` and raise it, or fix the part.
The profile does not apply to checks it does not name (`plate_fit`,
`growth_span`, `closed_surface` and the like).

## Exit 2 under `display_model`

A `--model-class anatomical` (or `--validation-profile display_model`) run that
exits 2 has at least one check still `fail`. Find which in
`validation.checks`, then read its entry under
`validation.metrics.validation_profile.checks`:

- `raster_connectivity` and `overlap`: an actionable island is left.
  `islands_listed` gives every island with position, layer, area and tag;
  the ones tagged `actionable` fail, and `unnamed` counts islands the analysis
  could not name, which also fail. An island is actionable at or above
  `support.island_min_area_mm2` (0.03 mm2), or
  `support.island_near_base_area_mm2` (0.02 mm2) within
  `support.island_near_base_mm` (0.6 mm) of the model base, unless it is in
  blocked paint or a contact keep-out (`in_blocked`), next to a removed
  contact (`removed_contact`), or unroutable only because a protected region
  refused its route (`route_blocked_by_protection`). Add a contact there, paint the region blocked if
  the island does not matter, or raise the thresholds with `--set`. `slice`,
  `validate` and `verify` of a plain file know no paint, so an island that
  `prepare` exempted as painted fails there; use `reslice` on the project.
- `support_routes`: it fails with the island check. Once no actionable island
  is left it is a warning, unless `validation.max_unroutable` was set to a
  count limit.
- `enclosed_voids`: the sealed volume is above `validation.void_max_total_mm3`
  (5 mm3). A cavity that large is usually a real one: add a drain, or fill the
  small cells only with `--fill-voids-max-mm3`.
- `drainage_bottlenecks`: only fails when `validation.drainage_min_opening_mm2`
  was set above 0.
- A check the profile does not cover, such as `plate_fit`
  (`no_feasible_placement`) or `growth_span`, fails as under `strict`.

## The GUI fails to start with PySide6 6.12

PySide6 6.12.0 corrupts the heap on `Signal.emit` (about twenty emits of any
signal abort the interpreter with `free(): invalid pointer`), so the editor
cannot run on it. The `gui` extra excludes only that release
(`PySide6>=6.6,!=6.12.0,<7`); 6.12.1 passes the repro and the GUI tests
(VM-126). If an environment holds 6.12.0, `pip install -U PySide6`.

## `support_overlap` and `support_model_intrusion`

Both are warnings from the collision audit (`support_collisions: warn`); they
do not block an export. `support_overlap` means two support graph edges come
closer than their radii without the graph joining them. Its message names the
two kinds in plain words (for example "a contact tip ... and a vertical pillar"),
`position_mm` is the midpoint of their closest approach, and each example in
`details.examples` carries `kinds`, `position_mm`, `distance_mm`, `radii_mm` and
a `description`. Raising `support_clearance_mm` or changing `spacing_mm` moves
the routes apart. Routed tips are reserved in the router's occupancy with this
same rule, so a pair involving a contact tip should no longer appear; if one
does, the router and the audit disagree, which is a bug to report. When the
router refused a route for this reason, the contact carries
`plate.blocked_by = existing_tip`, `anchor_rejected:existing_tip` or
`tip_blocked`, and a mandatory contact (island, manual or correction) may
instead hang from the pillar beside it (`tips_joined_to_supports`). `support_model_intrusion` is support material inside a part
away from the zone of its own contact or model anchor, found by the per-layer
audit that runs on every `prepare`, `reslice` and editor export validation
(`support_collisions` is never `not_run`). Its `position_mm` is the worst piece's
centre and `details` list the offending trees and contacts. Every support element outside
a contact's zone sphere is meant to keep `support.support_clearance_mm` (0.3 mm) from the model,
so a remaining intrusion means the router and the audit disagree or a repair could
not succeed; try a larger `support_clearance_mm`, a larger
`support.contact_shift_radius_mm` or `tip_tilt_max_deg`, or `--exclude-trees` for
the tree named in the warning.

`support_intrusion_repaired` is the warning that says what the repair did. With
`support.intrusion_repair` on (the default) `prepare` re-routes the offending
contacts around the intrusion, or drops their trees when it cannot (or when
`--exclude-trees` is in use), reslices and audits once more. The message lists the
re-routed supports, the contacts left without a support, the dropped trees and how many
intrusions `remain after a fresh reslice`; `report.stages.intrusion_repair` has the same
record. Contacts left without a support can leave an overhang unsupported (check
`support_coverage`); turn the repair off with `--set support.intrusion_repair=false` to keep
what the router chose and read the audit alone. The editor reports an intrusion but does
not repair it. The Faults view colours both warnings.

## Crash logs

A native crash (a segfault inside a C++ library) cannot be caught by Python. Since 0.7.2
the command line and the editor install a fault handler that writes the Python stack of every
thread to a log named `cli-<pid>-<time>.log`, `gui-<pid>-<time>.log` or similar in the
`voxelmill-faults` folder. The log of a clean run is empty and is removed on exit, so only a
run that died leaves one.

| Platform | Folder |
| --- | --- |
| Linux | `$XDG_CACHE_HOME/voxelmill/voxelmill-faults/`, else `~/.cache/voxelmill/voxelmill-faults/` |
| macOS | `~/Library/Caches/voxelmill/voxelmill-faults/` |
| Windows | `%LOCALAPPDATA%\voxelmill\voxelmill-faults\` |

A command that fails with `native_crash` or `memory_budget` prints `crash log: <path>`, and the
first command after a crash prints `NOTE: an earlier voxelmill run crashed; crash log: <path>`
once. The editor shows an "Earlier crash" box with **Open folder**. A log with a Python stack
is usually enough to report; attach it, the `<report>.partial.json` the command left (it names the
stage in progress), and the command line. A crash in the isolated boolean worker or a
`ProcessJobRunner` job is turned into a result (`exact_union_unavailable` with the signal, log
tail and peak RSS, or a `native_crash` job result) and the run continues.

## `memory_budget` and `--no-memory-limit`

Every large step is priced before it runs and refused with `memory_budget` when it does not fit.
The check fails when the bytes already reserved by running steps plus the request exceed 0.8 of
`resources.memory_gib`, or when the request exceeds 0.9 of the memory that is free right now
(the system's available memory, limited by a container or job limit). The error details give
`estimated_bytes`, `reserved_bytes`, `available_bytes` and `budget_bytes`. What helps: close
other programs (free memory is sampled fresh on every check), raise `resources.memory_gib` if
the machine really has the memory, use a coarser `repair.voxel_size_mm` or `hollow` pitch (an
automatic pitch already picks the finest one that fits), or split the plate. Hollow costs
about 36 bytes per voxel and repair 24; see [performance.md](performance.md#memory-ledger-and-free-memory-checks).
Layer analysis that runs out of memory halves its worker count and resumes with identical
results (`analysis_workers_reduced` in the report); at one worker it fails with `memory_budget`.

`--no-memory-limit` (on `prepare`, `validate`, `slice`, `reslice`, `verify` and `batch`) drops
only the address-space ceiling the command sets on itself; it does not turn the free-memory check
off. An operating-system out-of-memory kill still ends the run, and then `<report>.partial.json`
and the crash log say how far it got.

## The printer is not found

`voxelmill printer discover` (or Discover in the window) sends UDP `M99999` to port 3000 and
waits for replies; when nothing answers, the command or the window says why. Check, in order:

- **Firewall.** Replies and the camera stream arrive as inbound UDP. On Windows allow VoxelMill
  (private networks) in Windows Defender Firewall if it asks; discovery and RTSP video fail
  silently without it. On Linux allow inbound UDP from the printer (for example in `ufw` or
  `firewalld`); the video client sends small hole-punch packets, which helps with a stateful
  firewall, but a blocked inbound UDP range still fails.
- **VPN routes.** `255.255.255.255` follows the default route, so with a VPN that takes the
  default route the plain broadcast leaves through the tunnel. VoxelMill also sends a directed
  broadcast from a socket bound to each up, non-loopback, non-point-to-point interface, which
  reaches the LAN. If the LAN interface is a point-to-point or down link, type the printer's
  address in the host field (or `--host`): that is a unicast and needs no broadcast.
- **A different subnet or VLAN.** Broadcast does not cross routers; type the IP.
- **macOS Local Network permission.** macOS 15 and later ask once whether VoxelMill may find
  devices on the local network (the app declares `NSLocalNetworkUsageDescription`). If you
  refused it, enable it under System Settings > Privacy & Security > Local Network; without it
  connections to LAN addresses are blocked by the system.
- **Wrong address.** The typed address must be the printer's, not another device on the network
  (an address that answers HTTP but not SDCP will report invalid replies).

## Live video does not play

Video is off until you press **Live video** (or `printer video on`), and only one other client
may hold the camera at a time (the Mars 5 Ultra allows two streams; the status shows
`NumberOfVideoStreamConnected`). VoxelMill decodes with the FFmpeg libraries that PySide6
ships, loaded at run time; no system FFmpeg is needed or used. The panel says why video is
unavailable:

- **FFmpeg not found.** A development install finds PySide6's copy; set `VOXELMILL_FFMPEG_DIR`
  to a folder holding `libavutil`, `libavcodec` and `libswscale` of one FFmpeg major (7, 8 or 9
  are recognized: avcodec 60-63) if yours lives elsewhere. A release build carries them; if the
  message says it did not find them, reinstall.
- **A library that FFmpeg needs is missing (Linux).** PySide6 6.12 builds FFmpeg 9 against Qt
  Multimedia, so loading it also needs the system libraries `libEGL`, `libva` (`libva2`,
  `libva-drm2`) and `libpulse`. On Debian or Ubuntu:
  `sudo apt install libegl1 libva2 libva-drm2 libpulse0` (plus `libgl1`). The error text is the
  dynamic loader's and names the first missing library (for example `libva-drm.so.2`);
  install it and try again. A desktop install usually has them; a minimal server or container
  does not.
- **Black picture or no frames.** The firewall (above): the stream is RTSP over UDP, inbound.
  The printer refuses RTSP over TCP.

## `support_coverage: fail` (or `warn`)

Downward faces sit farther from a contact than `max_contact_gap_mm`. With
`--no-auto-supports` this usually means the manual contact set has a gap; the
check still runs in manual mode precisely for this case. The
`support_coverage` diagnostic names the worst region (`position_mm`), lists
`uncovered_regions` (centroid, bounding box, area in mm2, largest gap, removed
contacts nearby, and whether removals explain it) and the totals
`uncovered_area_mm2` and `uncovered_area_explained_by_removals_mm2`; the same
totals are in `metrics.supports`.

A gap is *explained by removals* when reinstating the contacts you removed
would bring every uncovered sample within `max_contact_gap_mm` of a contact.
When removals explain all of it, the check is `warn` ("Accepted by user
removals") and the export passes; if any uncovered area is not explained by a
removal, it stays `fail`. To clear it: restore the removed contacts next to
the listed regions, paint an enforcer there, raise `support.max_contact_gap_mm`,
or use the `display_model` validation profile with
`validation.min_support_coverage`. `unsupported_overhang` warnings next to a
removed contact are marked `near_removed_contact`; the region breakdown is in
`support_coverage`.

A coverage record saved by 0.7.0 or earlier carries no region evidence, and
`reslice` reuses the stored record, so it still fails and says to run
`prepare` again (or Compute attachments and save in the editor).

## `support_anchor_load: warn`

A contact carries more downward area than `max_contact_load_mm2` under nearest
assignment. It warns rather than fails because a share of area is not a strength
result. Add contacts near the overloaded region, or reduce `spacing_mm`.

## `repair` rejects a mesh that "looks fine"

Bidirectional surface verification failed, or could not certify the limit. The
usual cause is a thin feature lost at the voxel pitch, or a hole closure that
moved the surface farther than `--max-deviation-mm`. Lower `--repair-voxel-mm`
if the budget allows. The application will not increase the pitch or the allowed
deviation on its own, and a failure to certify is treated as a failure.

## The whole test session stops with no summary

A fatal X error kills the process rather than one test: VTK opens a real X
window, and under the offscreen Qt platform the server rejects the window id.
The real-render test therefore runs in a subprocess under `xvfb-run`. If a new
GUI test drives a render window directly, do the same, or the session dies part
way through and reads like a hang.

## `SIGBUS` during a long run

The native library was replaced underneath a running process. Use
`scripts/rebuild.sh`, which writes a temporary file and renames it atomically;
never `cp` onto the installed `.so`. Existing processes keep their original
inode. This is distinct from real memory pressure.

## A code change appears to have no effect

The editable install does not rebuild C++. Run `scripts/rebuild.sh -j2` and
confirm the imported module path:

```sh
.venv/bin/python -c "from voxelmill import _native; print(_native.__file__)"
```

A stale `.so` in site-packages, not a code defect, has caused at least one
mysterious test failure in this project.

## `drainage_budget`

The analysis grid exceeds the memory budget. The error carries
`smallest_affordable_pitch_mm`. Raise `--memory-gib` or accept a coarser
analysis explicitly; the pitch is never coarsened automatically to fit.

## Plate does not lift / part binds to the film

Symptom: on a Mars 5 Ultra the vat tilts, but the build plate never rises
clear of the film, and the part stays stuck or tears off the plate. Cause: a
GOO written by VoxelMill 0.6.4 or older has `per_layer_settings = 1` with
0.05 mm lift and retract at 0.05 mm/min on every layer. The printer obeys
those numbers. CHITUBOX writes 0 and lets the printer use its own release.

Check a file:

    voxelmill verify part.goo --no-void-analysis | grep -A3 goo_motion
    voxelmill info part.goo | grep -E 'per_layer_settings|lift_height'

`verify` fails the `goo_motion` check when it finds this. Repair a copy with
`voxelmill goo-fix part.goo -o part-fixed.goo`. Files from 0.6.5 are written
correctly. Full steps, including a folder loop, are in
[goo-header-fix.md](goo-header-fix.md). The fast or slow release mode is a
printer setting on the touchscreen, not part of the file.

## `goo_settings_differ`

`voxelmill verify` (and the GUI's **Verification → Verify GOO or CTB**) read panel
resolution, physical build size, pixel pitch, mirroring, layer height,
bottom/transition layer counts and bottom/normal exposure from the file
itself, not from the `--printer`/`--resin` profile supplied on the command
line. This warning means the two disagree: the profile describes a different
machine or process than the one that actually produced the file. Read
`settings_mismatches` in the report for the specific fields and their
`profile` vs. `file` values. The file's values were used for the check either
way; supplying a matching profile only removes the warning, it does not change
the result.

## A `verify` failure is a real result

`voxelmill verify` exits `2` when the decoded layers fail the configured layer
topology rules -- an unclosed layer, an enclosed void, a transient trap. This is
not a bug in the check: it means the file that was opened has those layers.
The JSON report is written regardless (to stdout, or to `--report PATH`), and
it is the thing to read, the same as any other `2` in this project. Remember
what `verify` cannot tell you either way: it never establishes that the
decoded pixels came from a particular source mesh, so a failing `verify` on a
file produced by `voxelmill slice` is evidence about that specific file, not
about the STL that was sliced.

## Cancellation

`Canceled` is not an analysis warning and is never caught as a recoverable
error that lets a run continue into export. Interrupting yields exit `130`.

## Wireframes are missing in a virtual machine

The build volume shows fewer edges than it should, or the navigation cube has
no outlines around its facets, while the model itself renders normally.

A guest without 3D acceleration gives VTK Microsoft's GDI generic OpenGL 1.1.
Two things break there: a polydata holding several line cells renders only its
first, and a polyline of more than three segments does not render at all. The
editor therefore draws every line as its own two-point actor, so a current
build should be unaffected; if you see it, say which build and which hypervisor, because that
is a different context from the one this was found and fixed in.

Everything drawn with triangles, which is the model, the supports, the raft,
the layer images and the navigation cube's faces, is unaffected either way.
Enabling 3D acceleration for the guest avoids the degraded context entirely.

## Segfault on Preview → Layers

The former pybind11 3.0.1 build could retain a deleted Python thread state when
first imported in a Qt worker. The next native callback crashed while acquiring
the GIL. `Latch_fat_finger.stl` reproduced this in a fresh process; test sessions
that had imported the native extension on the main thread hid it. The build now
pins pybind11 3.0.4, including the [upstream fix](https://github.com/pybind/pybind11/pull/5870).

For an existing editable installation, rebuild, then restart the editor:

```sh
.venv/bin/python -m pip install pybind11==3.0.4
scripts/rebuild.sh -j2
```

Installing the newer headers alone does not update the compiled extension.
The rebuild script installs atomically; a running editor retains the old library
until restarted. Fresh-process and real VTK regressions cover the corrected path.

## GOO layers look half a layer low in a viewer or on the printer

Files from VoxelMill 0.6.1 to 0.6.3 stored the middle of each layer in the
layer's `PositionZ` (0.015 mm for layer 0 at 0.03 mm) and the machine height in
`PausePositionZ`. CHITUBOX 2.3.1 writes the top of the layer
(0.03 mm) in both. Slice the file again with 0.6.4 or later. `voxelmill verify`
on a GOO shows `z_convention`: `top` is correct, `mid` is an older file.
