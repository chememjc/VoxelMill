# Profiles and projects

STL coordinates are millimeters unless explicitly converted by the caller. Physical printer dimensions belong exclusively to the printer profile. Profile version 1 is UTF-8 TOML; unknown fields, nonfinite values, incorrect types, and incompatible pixel pitch/build dimensions are errors. Python 3.10 uses `tomli`; Python 3.11+ uses `tomllib`.

The editable examples are `profiles/mars5-ultra.ptr` and `profiles/sunlu-abs-like-gray.res`. Copies under `voxelmill/data` ship in the package. Defaults are also built into `voxelmill.config`, so installed commands do not depend on the working directory. Resolution is built-in defaults → supplied printer profile → supplied resin's matching printer process → the support preset (`--support-preset`, or else the one the resin process names) → explicit nested overrides. Each call returns independent mutable settings. Resin profiles may contain only resin identity and printer-specific process/support sections; they cannot redefine physical printer dimensions, including through an unmatched printer entry. An explicitly supplied resin without a matching printer ID is rejected.

```python
from voxelmill.config import resolve_settings, layer_exposure
settings = resolve_settings(
    'profiles/mars5-ultra.ptr',
    'profiles/sunlu-abs-like-gray.res',
    {'process': {'normal_exposure_s': 3.8},
     'resources': {'memory_gib': 16, 'workers': 2}},
)
print(layer_exposure(settings, 4))  # first intermediate layer; indices start at zero
```

Resolved settings contain `schema_version` (4; older trees are upgraded on load, newer ones refused), `printer`, `resin`, `process`, `support`, `repair`, `assembly`, `validation`, `island_handling`, and `resources`. `validate_settings` checks a complete resolved dictionary. The profile files show the complete printer and resin process syntax. A printer profile can additionally provide `[process]`, `[support]`, `[repair]`, `[assembly]`, and `[resources]` defaults. CLI overrides use the same section and key names.

| Section | Keys and defaults |
| --- | --- |
| `printer` | `id="mars5-ultra"`, `name="Elegoo Mars 5 Ultra"`, `build_mm=[153.36,77.76,165]`, `pixels=[8520,4320]`, `pixel_pitch_mm=[0.018,0.018]`, `edge_clearance_mm=2`, `image_mirror_x=false`, `image_mirror_y=false`, `raster_phase_px=[-0.5,0.5]`, `goo_header_mirror_x="on"`, `goo_header_mirror_y="off"`, `goo_reader_header_mirror="ignore"`, `goo_motion_mode="printer"`, `transition_curve="chitubox"`, `image_mirror_verified=true` (since 0.7.1 the printer defaults equal `mars5-ultra.ptr`), `layer_height_range_mm=[0.01,0.2]`, `output_formats=["goo"]`, and all 18 reference-observed `motion` fields shown in `mars5-ultra.ptr` |
| `resin` | `id="sunlu-abs-like-gray"`, `name="Sunlu ABS-like gray"`, `density_g_cm3=0.0`, `cost_per_liter=0.0`, `currency="$"` |
| `process` | `layer_height_mm=0.05`, `bottom_exposure_s=35`, `normal_exposure_s=3.5`, `bottom_layers=4`, `transition_layers=5` |
| `process` waits | Independent `bottom_` and `normal_` keys: `rest_after_exposure_s=1`, `settle_before_exposure_s=0.5`, `wait_after_lift_s=0` |
| `process` transition | `transition_curve="linear"` (`linear` or `chitubox`; see [goo-format.md](goo-format.md#transition-exposure-curve)) |
| `process` lift | `lift_above_raft_mm=null` (`null` keeps the placement's own model lift; a number is the gap in mm between the raft top and the lowest model point, 0 to 50) |
| `process` elephant foot | `elephant_foot_compensation_mm=0.0` (disabled), `elephant_foot_layers=0` (derives the ramp length from `bottom_layers`) |
| `process` dimensional | `shrink_percent_xy=0.0`, `shrink_percent_z=0.0`, `tolerance_offset_mm=0.0`, `bottom_tolerance_offset_mm=0.0` (all disabled and uncalibrated) |
| `process` antialiasing | `antialias_levels=1` (`1`, `2`, or `4`; 1 is binary occupancy, 2 or 4 supersample to coverage grayscale), `antialias_supports=false` (support tips stay binary unless this is set) |
| `support` | `automatic=true`, `auto_bracing=true`, `allow_part_to_part=true`, `drop_attached_unroutable=true`, `tree_supports=false`, `tree_cluster_mm=0` (derives `2 * spacing_mm`), `trunk_diameter_mm=1.2` (raised to the branch diameter when smaller; projects saved before it existed load as `0`), `contour_supports=false`, `boundary_supports=false`, `part_to_part_avoidance=1`, `spacing_mm=3`, `contact_diameter_mm=0.30`, `penetration_mm=0.25`, `tip_shape="cone"`, `break_point_diameter_mm=0` (no ball; 0.7.1 and older defaulted to 0.8), `pillar_diameter_mm=0.9`, `tip_length_mm=2`, `tip_base_diameter_mm=0.8` (0 derives `pillar_diameter_mm`), `model_anchor_shape="cone"`, `model_anchor_length_mm=2`, `model_anchor_diameter_mm=0.4`, `model_anchor_penetration_mm=0.15`, `pillar_angle_deg=45`, `small_pillar_diameter_mm=0`, `small_pillar_max_length_mm=0` (both zero disables the thin-pillar class), `brace_spacing_mm=5`, `brace_diameter_mm=0.6` (0 derives from the thinner connected pillar), `brace_max_distance_mm=0` (derives `1.5 * spacing_mm`), `brace_max_length_mm=30` (maximum complete diagonal length), `brace_destination="supports"`, `brace_pattern="alternating"`, `brace_branches_per_node=1` (integer 1-8), `brace_angle_deg=45` (strictly between 0 and 90), `brace_min_height_mm=3`, `brace_azimuth_deg=0`, `brace_model_pillars=false`, `base_type="grid"`, `base_edge_slope_deg=-30` (outer-perimeter wall angle of every base, `plate` included, from vertical: negative undercuts a pry lip, positive chamfers, 0 is vertical; unused for `none`), `base_min_foot_mm=0` (narrowest plate-contact foot when the undercut thins it; 0 derives half the strut width or half the pad touch diameter), `base_touch_diameter_mm=0`, `base_thickness_mm=0`, `base_skate_length_mm=0`, `base_rotation_deg=0`, `base_strut_width_mm=0`, `base_cell_size_mm=6`, `min_tip_length_mm=0.5`, `tip_tilt_max_deg=30` (0-60; most a tip leans away from vertical to clear the model, 0 disables), `contact_shift_radius_mm=1` (0-5; how far a contact may slide along the surface to clear a collision, 0 disables), `intrusion_repair=true` (re-route or drop supports the per-layer audit finds inside the model), `raft_thickness_mm=1`, `raft_expansion_mm=2`, `max_slenderness=40`, `max_span_mm=3`, `min_overlap_pixels=1`, `overhang_angle_deg=45`, `support_clearance_mm=0.3`, `max_island_passes=5` (integer 1-10; caps `prepare`'s and the editor's island-correction loop, see [algorithms.md](algorithms.md#island-correction-passes)), `max_contact_gap_mm=0` (derives `spacing_mm`), `max_contact_load_mm2=0` (derives `4 * spacing_mm^2`) |
| `support` routing | `model_anchor_policy="allow"` (`allow` / `last_resort` / `forbid`), `max_route_bends=3` (integer 1–8), `max_route_length_factor=3.0` (1–10, times the vertical drop), `min_route_angle_deg=0` (0 follows `pillar_angle_deg`, otherwise 30–90 from horizontal), `route_grid_mm=0.4` (0.1–2), `route_node_budget=200000` (integer, at least 1; the schema range is 1000–5000000), `join_trunks=false`, `max_contacts_per_trunk=4` (integer 1–64), `unfence_plate_routes=true`, `branch_to_neighbours=false`, `branch_post_length_mm=2` (0.5–20), `branch_angle_deg=45` (20–80 from horizontal), `short_gap_pillars=false` |
| `support` islands | `island_policy_in_blocked="support"` (`support` / `fine_tip` / `skip`), `island_min_area_mm2=0` (0 treats every island as actionable), `island_near_base_area_mm2=0`, `island_near_base_mm=0` (0 disables the near-base exception), `island_until_converged=false`, `island_incremental=true`, `island_defer_bracing=true` |
| `support` raft | `raft_autofit=true` |
| `support` small pillars | `small_pillar_mode="middle"` (`middle` / `model`), `small_pillar_shape="cone"`, `small_pillar_upper_depth_mm=0`, `small_pillar_lower_depth_mm=0` (see [Support geometry](#support-geometry-three-segments-each-with-its-own-setting)) |
| `peel` | `enabled=true`, `max_angle_deg=10.0`, `area_threshold_mm2=100.0`, `reference_lift_speed=0.05` (surface peel-risk check, see below) |
| `repair` | `seal_voids=true`, `min_orifice_area_mm2=1`, `aggressiveness="conservative"`, `max_deviation_mm=0.05`, `remove_tiny_features=false`, `tiny_feature_max_volume_mm3=0.5`, `tiny_feature_max_extent_mm=0` (no extent limit), `auto_drain_holes=false`, `drain_diameter_mm=0` / `vent_diameter_mm=0` (use `hollow.drain_diameter_mm` / `hollow.vent_diameter_mm`), `drain_max_angle_deg=75`, `step_linear_deflection_mm="auto"` (STEP tessellation: `auto` is half the smaller printer pixel pitch, or a number in mm), `step_angular_deflection_deg=15`, `weld_tolerance_mm=0` (STEP vertex weld, at most 0.05), `voxel_size_mm=0` (derived), `smooth_iterations=0`, `min_void_volume_mm3=0`, `fill_voids_max_mm3=0` (off), `support_void_policy="ignore"` (`fail` / `ignore` / `fill`) |
| `assembly` | `union="auto"` (`auto` or `exact`), `isolate_booleans="auto"` (`auto`, `always` or `never`: run large exact booleans in a child process so a crash or out-of-memory kill cannot end the application; auto isolates above 256 solids or 200 000 faces), `require_raster_parity=true`, `max_parity_examples=16` (integer 0-256), `clip_to_build_volume=false`, `model_class="mechanical"` (`mechanical` / `anatomical`), `union_cleanup_max_faces=100000000` (integer 0-100000000; 0 never cleans), `exact_union_max_faces="auto"` (`auto`, or an integer 0-1000000000; 0 is no limit; auto follows `resources.memory_gib`), `union_cleanup_max_collapse_mm=0.05` (longest edge the fold cleanup may collapse), `union_cleanup_max_seconds=600` (time budget for the cleanup; 0 is no limit) |
| `validation` | `profile="strict"` (`strict` / `display_model`), `void_max_total_mm3=0.1` (-1 = no limit), `drainage_min_opening_mm2=0` (0 disables), `max_unroutable=25` (integer; -1 = no count limit), `min_support_coverage=0` (fraction 0–1; 0 disables). The thresholds apply only under `display_model`. The section is not accepted in printer profiles and `profile save` does not write it. |
| `resources` | `memory_gib=32`, `workers=0` (0 derives one per physical core, capped at 8 where the measured speedup plateaus), `worker_policy="performance"` (`performance` / `efficiency` / `all`), `scratch_dir=null` (omit the key in TOML to use its default); `acceleration="auto"` (`auto` / `cpu` / `cuda`), `cuda_device=0`, `post_slice_hook=null`; layer analysis caps worker concurrency against full-panel mask/label/EDT scratch estimates |
| `hollow` | `enabled=false`, `wall_thickness_mm=2.0`, `voxel_size_mm=0` (derives from wall thickness), `mode="inner"` (`inner` or `bottom_open`), `min_wall_thickness_mm=1.0`, `drain_diameter_mm=2.0`, `vent_diameter_mm=2.0`, `infill="none"` (`none` / `grid` / `hex` / `gyroid`), `infill_pitch_mm=4.0` |
| `island_handling` | `mode="off"` (`off` / `physical` / `keepout`), `truncate_small=true`, `small_max_depth_mm=0.2`, `small_max_area_mm2=0`, `small_max_width_mm=0`, `in_keepout="auto"` (`auto` / `support` / `fine_tip` / `truncate`), `keepout_max_depth_mm=0.5`, `keepout_override_tip="fine_tip"` (`fine_tip` / `support`), `keepout_override_anchors=true`, `removed_contacts_as_keepouts=true`, `remaining="truncate"` (`truncate` / `keep` / `fail`), `remaining_max_volume_mm3=2.0`, `keepout_fallback_passes=2`, `keepout_fallback_max_volume_mm3=4.0`. See [Island handling](#island-handling). Not accepted in printer profiles. |

`resin.density_g_cm3` and `resin.cost_per_liter` both default to `0.0`, meaning "not supplied": `config.resin_usage` treats `0.0` (or any value `<= 0`) as absent and reports the derived `mass_g`/`cost` (and the `density_g_cm3`/`cost_per_liter` it echoes) as `null` rather than as a fabricated number computed from an unset field. With no density the report still gives mL and adds `note: "set resin density_g_cm3 to compute grams"`; it never fails. The bundled `sunlu-abs-like-gray.res` sets `density_g_cm3 = 1.10` in its `[resin]` table, so a run with `--resin sunlu-abs-like-gray` reports grams (mL × 1.10); the built-in defaults above leave it at `0.0`. `resin_usage` also carries a `breakdown` of `total`, `model` and `supports` (volume in mL and mm³, grams, cost), measured from the reslice pixels; see [cli.md](cli.md). A negative value is rejected by `validate_settings` the same as any other resin setting; only `0.0` reads as "not supplied". `resin.currency` defaults to `"$"` and must be a nonempty ASCII string of at most 8 bytes, because it is written into the GOO header's `price_currency` field, a fixed 8-byte ASCII slot -- a value that would not fit or would not encode is rejected at profile-resolution time rather than at export time. `voxelmill profile` runs `config.resin_usage(settings, 1000.0)` for its `resin_usage_per_ml`, and `pipeline.prepare` (through `config.resin_usage_from_metrics`, which adds the model/support split) and `goo.slice_stl` run it against the raster-measured cured volume for `stages.resin_usage`/the sliced payload's `resin_usage`; see [cli.md](cli.md). The same three fields also feed the GOO header directly: `header_from_settings` fills `material_grams`, `material_cost`, and `price_currency` from this computation, where every export previously wrote `0.0`, `0.0`, and `"$"` unconditionally regardless of the resin in use. See [profiles.md](profiles.md) for `voxelmill profile`/`voxelmill resin` and the profile library that resolves `--printer`/`--resin`.

The key was renamed from `resin.cost_per_litre` to `resin.cost_per_liter` (US spelling, matching the rest of this codebase). There is no migration: a `.res` profile or a `.voxmil` project written with the old key name will not load -- `validate_settings` rejects it as an unknown field -- until that one field is renamed by hand.

Five transition layers are intermediate values, excluding both endpoints. With the requested defaults, zero-based layers 0–3 receive 35 s; layers 4–8 receive 29.75, 24.5, 19.25, 14, and 8.75 s; layer 9 onward receives 3.5 s. These are the user's settings, independent of the reference GOO file.

`process.elephant_foot_compensation_mm` shrinks the exported bottom layers by
a radius, in millimeters, that ramps linearly to zero over
`process.elephant_foot_layers` layers, to correct the wider-than-model cure
those layers get from bottom-layer overexposure. `0.0` (the default)
disables it. `validate_settings` rejects any value above `1.0` mm, because a
radius that large would erase a bottom layer's geometry rather than
compensate it -- see [algorithms.md](algorithms.md) for how the ramp, the
per-axis pixel rounding, and the erasure refusal actually work.
`process.elephant_foot_layers` is the integer layer count the ramp runs
over; `0` (the default) derives it from `process.bottom_layers` instead of
naming a second number that has to be kept in sync. Both are ordinary
`process` keys, reachable through `--set section.key=value`, the dedicated
`--elephant-foot-mm`/`--elephant-foot-layers` CLI shortcuts (see
[cli.md](cli.md)), or the GUI's resolved-settings JSON, the same as any
other process setting.

`process.shrink_percent_xy` scales each exported layer about the plate
center (or the crop center when no grid origin is available) to compensate
resin cure shrinkage without resizing the source mesh. Positive values
enlarge the exposure. `process.shrink_percent_z` is accepted and reported,
but is **not applied** at slice time: a honest Z scale would change the
layer count, so the export leaves layers unchanged and records
`not_applied` with that reason. `process.tolerance_offset_mm` is a
morphological radius in millimeters -- positive erodes (compensate
over-cure / light bleed), negative dilates -- converted to pixels per axis
the same way elephant-foot is. `process.bottom_tolerance_offset_mm`, when
nonzero, replaces `tolerance_offset_mm` on the bottom layers only. All four
default to `0.0` meaning off and **uncalibrated**; a nonzero request is
flagged `uncalibrated` in the sliced payload rather than treated as a
measured resin property. Reach them with
`--set process.shrink_percent_xy=...` (and the sibling keys); see
[algorithms.md](algorithms.md#xy-shrinkage-and-tolerance-compensation) and
[cli.md](cli.md).

Support dimensions, span and slenderness limits, and maximum repair deviation are calibration starting points. `min_tip_length_mm` (default 0.5 since 0.7.2, twice `penetration_mm`; 0.3 before) is the shortest tip cone `route_contacts` may emit when anchoring a contact on already-printed model material, so a shortened tip keeps at least as much length above the surface as inside it; the older 0.3 mm is the contact depth from the known-good CHITUBOX configuration recorded in [support-presets.md](support-presets.md#the-reference-chitubox-configuration), a value observed on a working print, not a calibrated constant. Validation requires `penetration_mm < min_tip_length_mm <= tip_length_mm`. The layer-height range is a configurable software range pending firmware/profile verification. Image mirroring describes the canonical raster. `goo_header_mirror_x/y` (`"auto"`, `"on"` or `"off"`, default `"auto"`) set the GOO header mirror bytes independently of the pixel flips: `auto` copies `image_mirror_x/y`, which is the behaviour of every profile without the keys. The shipped `mars5-ultra.ptr` uses unmirrored pixels with `"on"`/`"off"` (header `mirror_x=1, mirror_y=0`) and `image_mirror_verified=true`, which a 2026-11 print confirmed; the bare defaults above stay unverified; machine-specific GOO orientation and tilt-release fields remain unverified. `image_mirror_verified` gates that specific uncertainty: it is boolean, validated the same way as `image_mirror_x`/`image_mirror_y` (`printer.image_mirror_verified must be boolean`), and defaults to `false` because the two reference GOO files for this machine disagree on the mirror flags (CHITUBOX Basic v2.3.1: `mirror_x=1, mirror_y=0`; ELEGOO SatelLite: `mirror_x=0, mirror_y=1`); the Mars 5 Ultra profile overrides it to `true`. While it is `false`, every GOO export from `slice_stl` appends a `goo_orientation_unverified` diagnostic at severity `warning` and sets `validation.checks['image_orientation'] = 'warn'`; `voxelmill slice` also prints a one-line stderr banner. It is a warning, not an error, so it does not block the export -- the report cannot judge which orientation is physically correct, so it states that instead of refusing. Setting it `true` after checking a printed part suppresses the diagnostic and the check reads `pass`. See [troubleshooting.md](troubleshooting.md#goo_orientation_unverified) for the offline check that was run against both references and came back inconclusive. `output_formats` (default `["goo"]`) lists the file formats the printer accepts, from `goo` and `ctb`, each at most once; any other name is a settings error. It is enforced: `slice`, `reslice`, `convert` and the editor's export refuse to write a format the printer does not list, with `output_format_unsupported` naming the printer and the allowed formats, before any work or output file. Reading, `info` and `verify` of any supported file are unaffected. The shipped `mars5-ultra.ptr` lists only `goo`: the Mars 5 Ultra's own format is GOO (see [goo-format.md](goo-format.md); the only reference files for it are GOO, and nothing here records a CTB print on this machine). A printer that takes CTB lists `output_formats = ["goo", "ctb"]` in its profile, or one run can use `--set printer.output_formats='["goo","ctb"]'`. It records the printer format, not hardware verification status. The default `motion` table is copied from the immutable reference GOO so exports are serializable; it is not a calibrated motion recipe. Review or override every motion field manually before a physical print. Filling defaults do not imply that a geometry implementation has successfully completed the requested analysis: validation must report any missing or failed check.

## Support geometry: three segments, each with its own setting

`route_contacts` (see [algorithms.md](algorithms.md#supports)) builds a
routed contact as three segments, each owned by different `support` keys:
a top tip (`contact_diameter_mm`, `tip_base_diameter_mm`,
`tip_length_mm`, `penetration_mm`, `tip_shape`, `break_point_diameter_mm`), a middle pillar
(`pillar_diameter_mm`, `pillar_angle_deg`, and optionally
`small_pillar_diameter_mm`/`small_pillar_max_length_mm`), and a bottom
segment -- the plate, a pad, or model material -- governed by `base_type`
and, for `pad`, `base_touch_diameter_mm`/`base_thickness_mm`.

`tip_shape` (`cone` default, or `cylinder`) is the top contact. A cone
tapers from `tip_base_diameter_mm` to `contact_diameter_mm`; a cylinder
keeps the contact diameter and ignores the tip-base diameter as a cone-only
control. `break_point_diameter_mm` defaults to `0` (no ball; the 0.8 mm ball of
0.7.1 left a scar about twice the nominal contact) and, when set, unions a sphere onto
the top contact for a controlled snap-off. A ball that does not fit a shortened tip fails
that contact (`break_point_does_not_fit`) instead of disappearing. Validation
requires a nonzero value to be at least `contact_diameter_mm` and to fit
inside `tip_length_mm + penetration_mm`. These two keys, and the other
individual geometry keys, can also be set per contact through
`--contact-parameters` / the Setup tab: global defaults stay unchanged,
lookup is exact at 1 µm rounding, and an unmatched position is a warning
rather than a silent neighbour merge.

`tip_base_diameter_mm` is the tip cone's lower diameter where it meets the
pillar. It used to come from `pillar_diameter_mm` directly. CHITUBOX calls
this dimension Tip Down Diameter and keeps it independent of the middle
segment's own diameter; the two are equal in the known-good configuration
recorded in [support-presets.md](support-presets.md#the-reference-chitubox-configuration), which is exactly why conflating them went
unnoticed. `0` (the default) still derives it from `pillar_diameter_mm`,
preserving the old behavior. Validation refuses a `contact_diameter_mm`
wider than a nonzero `tip_base_diameter_mm`.

`contour_supports` (default `false`) also samples the outer perimeter of
downward-face clusters. `boundary_supports` (default `false`) also samples
open mesh boundary edges above the plate; a closed solid adds none. Face
centroids and interior lattices remain the default sampling. Added models may
carry `overrides.support` with a subset of these keys; the plate still shares
one collision field.

`pillar_angle_deg` (default 45) replaces a hard-coded 45 degrees that used
to decide how steeply an angled branch may run. Reaching sideways by
`lateral` costs `lateral * tan(pillar_angle_deg)` of vertical drop, so a
steeper angle buys stiffness and costs reach -- and fewer contacts have
enough drop available to branch at all. The default reproduces the
previous behavior exactly.

With `small_pillar_mode="middle"` (default),
`small_pillar_diameter_mm`/`small_pillar_max_length_mm` add a second,
thinner pillar class for short runs: a run no longer than
`small_pillar_max_length_mm` is built at `small_pillar_diameter_mm`
instead of `pillar_diameter_mm`. Both default to `0`, disabling the class.
The validator requires both set or both zero, because a thin pillar with
no length limit would replace every pillar. The choice is made once, from
the run's total length, before any geometry for that run is emitted, and
the cross-brace strut connecting it scales to the thinner diameter too.

`small_pillar_mode="model"` instead sizes a complete connector between two
model surfaces. Its maximum length is the entire surface-to-surface gap, and
it never replaces a plate pillar. A zero maximum disables selection, including
when a diameter is recorded. `small_pillar_shape="cone"` (default) gives the
shaft conical buried ends; `"cylinder"` continues the same diameter into each
surface. `small_pillar_upper_depth_mm` and `small_pillar_lower_depth_mm`
(both default `0`) independently size the two penetrations. Nonzero depths
are refused in middle mode. Model mode checks the whole shaft footprint on
the column grid and refuses penetration beyond the central column's material
run. It retains ordinary routing failures and the part-to-part policy.

The ordinary model-anchor bottom is independent of the top tip. Bottom to
top, a part-to-part support is a bottom connector buried in the lower body,
then the middle pillar, then the tip at the contact; the four
`model_anchor_*` settings describe only that bottom connector:

```
                 ___/\___      tip, contact_diameter_mm at the contact
                    ||          middle pillar, pillar_diameter_mm
    junction   ____/\____      model_anchor_length_mm above the surface
  ~~~~~~~~~~~~~~~~~~~~~~~~~~~   lower model surface
                   \  /         model_anchor_penetration_mm below it,
                    \/          model_anchor_diameter_mm across
```

The lower surface height is read from the analysis column raster, not from
the mesh, so it is exact only to that pitch; `route_contacts` reports this as
`clearance_basis`. The editor's **Showcase** example analyses at the
production pitch for exactly this reason (see [examples.md](examples.md)).

| Setting | Default | Meaning |
| --- | --- | --- |
| `model_anchor_shape` | `"cone"` | Cone to the middle radius, or `"cylinder"` at the bottom diameter. |
| `model_anchor_length_mm` | `2` | Height above the lower model surface; zero keeps the direct attachment. |
| `model_anchor_diameter_mm` | `0.4` | Lower endpoint diameter; zero derives the selected middle diameter. A nonzero diameter requires positive length. |
| `model_anchor_penetration_mm` | `0.15` | Depth below the lower model surface; works with a direct attachment too. |

Part-to-part routes are point-to-point (balls at both ends). Short gaps stay
thin via `_fit_anchor_tips` and do not swell to `pillar_diameter_mm`. A
positive bottom length must fit in full along with `min_tip_length_mm`; only
the top tip can shorten. A failed bottom candidate may still use a plate
route; when no permitted route remains it fails `support_routes`. The new
bottom envelope is checked against model columns with XY clearance, and depth
must fit inside the central column's lower material run. This is sampled
clearance evidence, not exact surface intersection. The report records actual
endpoint and junction coordinates. On a cone the configured diameter is at
the buried endpoint, not at the model's surface plane. Whole small model
pillars use their own depth/shape settings instead of these bottom settings.

Settings are at schema version 4. Older trees (in `.voxmil` projects
and any stored settings) are migrated on load, one step at a time, by the steps registered in
`voxelmill/versioning.py`, which fill the keys they omit; the break-point /
model-anchor keys fill historical zeros rather than sprouting the new nonzero
defaults. Explicit zeros already stored
in a project are kept as zeros. Schema 3 (0.7.1) adds
`repair.step_angular_deflection_deg = 15`, the angle older files were imported
with; it does not touch their stored linear deflection or
`assembly.exact_union_max_faces`. A settings file stores every resolved value, so
a new default reaches an older file only through a migration: a project saved
before 0.7.1 keeps `0.1` mm and an unlimited exact union until you set `auto`.
Files written by 0.7.1 cannot be read by 0.7.0. Schema 4 (0.7.2) adds
`support.tip_tilt_max_deg = 30`, `support.contact_shift_radius_mm = 1.0`,
`support.intrusion_repair = true` and `assembly.isolate_booleans = "auto"` to older
files, and nothing else: every stored contact, penetration, ball, tip-base and
minimum-tip value is kept, so a project saved before 0.7.2 reproduces its own tip
geometry (apart from the new clearance, tilt, slide and audit behaviour) until you
set the new defaults. Files written by 0.7.2 cannot be read by 0.7.1.

**Contact clearance, tilt and slide (0.7.2).** `support.support_clearance_mm` (0.3) is
now enforced on every support element outside a contact's own zone sphere. A contact whose
support collides tilts its tip (10, 20, then `support.tip_tilt_max_deg` degrees), then
slides along the surface up to `support.contact_shift_radius_mm`; see
[algorithms.md](algorithms.md#contact-zone-tilt-and-slide). After assembly every layer is
audited for supports inside the model, and with `support.intrusion_repair` the offenders are
re-routed or dropped ([algorithms.md](algorithms.md#per-layer-support-intrusion-audit)).
`assembly.isolate_booleans` chooses where large exact unions run: `auto` in a child process
above 256 solids or 200 000 faces (below that, one in-process call as before), `always` for
every boolean, `never` in the calling process. The child is capped by `resources.memory_gib`
and watched for RSS; a crash or out-of-memory kill falls back to the raster union with an
`exact_union_unavailable` warning unless `assembly.union = "exact"`, which raises.

**Brace controls (0.5.4):** Downward braces begin at the full-width shoulder
below each tip taper and proceed at `brace_angle_deg` (45° by default) toward a
grounded support network or a valid plate landing.
`brace_spacing_mm` is their vertical origin spacing and defaults to 5 mm;
it is independent of primary `spacing_mm`. `brace_max_length_mm` limits the
complete diagonal branch to 30 mm by default. `brace_max_distance_mm` remains
the separate neighbor search limit and `0` derives `1.5 * spacing_mm`.
Candidates are processed from highest to lowest, use the shortest valid
support-only connection, and are omitted when no destination fits the length,
clearance, or build-volume rules. A model part is never a brace anchor, even
when `allow_part_to_part=true`; that flag applies only to primary support
routing. `brace_model_pillars` (default `false`) is the one exception: when
set, a model-anchored pillar that has its own bottom connector is treated as
grounded from the top of that connector, so it can send and receive braces
like a plate pillar. A model pillar with no separate bottom connector, and a
thin whole model-to-model pillar (`small_pillar_mode="model"`), are still
never braced regardless of this setting -- admitting either would ground a
brace through the same buried contact point a tip anchors on, which the
bracing walk otherwise never crosses. With `brace_model_pillars` on,
`brace_min_height_mm` is measured above each model pillar's own foot rather
than above the plate, since that foot may already stand well above Z=0.
`brace_destination` selects grounded supports, new base feet, or both;
the default `supports` joins neighbouring supports only, like CHITUBOX's cross
structures, and never lands new feet far from the part. `brace_pattern` selects single diagonals,
alternating directions by level, or paired X diagonals between reciprocal
vertical shaft spans. X rejects a pair when either diagonal is unavailable or
collides; base landings fan in every pattern. `brace_branches_per_node` defaults
to 1 and allows 1–8 connections per vertical spacing interval;
shared incoming connections count, and an X pair consumes one neighbor slot.
`brace_min_height_mm` defaults to 3 mm (CHITUBOX's initial crossing height) and `brace_azimuth_deg` to 0. The default `alternating` pattern with a 5 mm spacing and a 0.6 mm diameter gives the zigzag between neighbouring pillars that CHITUBOX Light draws; see [reports/beta/chitubox-light.md](../reports/beta/chitubox-light.md). Every plan reports `supports.unbraced`: the longest unbraced vertical run and its slenderness, split into pillars standing on the plate and on the model. These values are
ordinary `support` keys, reachable through `--set section.key=value`, the
dedicated brace CLI shortcuts, or the GUI's Bracing tab.

`support.tree_cluster_mm` (default `0`, which derives `2 * spacing_mm`) is the
radius `tree_supports` clusters nearby vertical plate supports within before
building a shared trunk; see [algorithms.md](algorithms.md#tree-supports).
`support.trunk_diameter_mm` (default `1.2`, CLI `--trunk-diameter-mm`) is that
trunk's diameter. A value below the branch (pillar) diameter is raised to it,
so `0` gives a trunk as thick as its branches, which is how trees were built
before the key existed and how a project saved without it still loads. With
`tree_supports` on, the resolved base touch diameter must exceed the resolved
trunk diameter. The built-in `heavy` preset uses `1.8` mm for its 1.3 mm pillars
(the default's 1.2 / 0.9 ratio); with the default 1.2 its trunks would simply
be raised to the pillar diameter. When the thicker trunk would hit the model or
another support the tree falls back to independent pillars;
`metrics.supports.tree.fallbacks` counts the contacts that fell back by reason,
and `trunk_diameter` there means a branch-thick trunk would have fitted.

`allow_part_to_part` controls whether a primary contact may anchor on already
printed model material and defaults to `true`, as CHITUBOX does. When enabled,
`part_to_part_avoidance` compares the model route
with the available plate route by centerline length: `0` lets both compete
equally, `1` preserves the historical preference for the plate route, and an
intermediate value accepts the model only when it is proportionally shorter
than the plate route: `model_length < plate_length * (1 - avoidance)`. A model
anchor remains a fallback when no plate route exists unless the boolean is off.
Disabling the boolean blocks model anchors and counts
those contacts in `contacts_blocked_by_policy`; unroutable contacts still
reach the existing failure gates.

`brace_diameter_mm` sets the cross-brace diameter when nonzero; `0` derives it
from the thinner of the two connected pillars. `brace_max_distance_mm` limits
which pillar neighbors can be connected and defaults to `1.5 * spacing_mm`.
`brace_spacing_mm` and `brace_max_length_mm` are strictly positive; their
defaults are 5 mm and 30 mm. These brace values are ordinary `support` keys, reachable
through `--set section.key=value` or the dedicated brace CLI shortcuts (see
[cli.md](cli.md)), or the GUI's Bracing tab. Before a brace is
emitted, its capsule is checked against occupied model columns on the support
analysis grid. A collision rejects that candidate and increments
`braces_collision_rejected`; the grid test is a clearance heuristic, not a
mechanical strength proof.

`base_type` chooses what routed supports land on: `grid` (default) is the
porous lattice; `plate` is the legacy convex hull raft, `none` emits actual
24-sided bare-foot sections,
and `pad` gives each unique foot a circular disc. `skate` gives each foot a
capsule; its total length includes the rounded ends, and zero derives the
touch diameter, so no elongation is inferred. `skeleton` connects rounded
pads with a deterministic Euclidean minimum-spanning tree. `grid` adds that
tree, clipped orthogonal strips, and an explicit perimeter rim; the grid is
rotated about its local origin and centered on the rotated foot hull.
`hex` is the same construction with a honeycomb in place of the square
lattice; at equal pitch and wall width the two open the same fraction, so the
choice is wall shape rather than resin. Prefer `grid` for less resin/suction;
keep `plate` when a solid slab is required.

`base_edge_slope_deg` is one signed angle, measured from vertical, for the
outer perimeter of every base including `plate` (`none` has no base, so it is
unused there). **Negative undercuts**: the top keeps the footprint and the
bottom shrinks by `thickness * tan(|angle|)`, a pry lip a scraper can get under
(default `-30`, 0.577 mm on a 1 mm base). Only the outer perimeter is undercut;
lattice openings and the inner sides of struts stay vertical. **Positive
chamfers**: the base is widest at the plate and the top is set back; a positive
value `x` is what a from-plate slope of `90 - x` meant before schema 2. `0` is
a vertical wall. Valid range: `-60 <= angle < 90`. The slope is quantised to
whole printed layers. `raft_slope_deg` no longer exists: it was merged into
`base_edge_slope_deg` and a schema-1 file is migrated (a plate's old
`raft_slope_deg=theta` becomes `base_edge_slope_deg=90 - theta`; a file that
never stored either key keeps its old vertical wall or 30 degree plate bevel).
`base_min_foot_mm` keeps perimeter feet from being undercut away: where the
lip would leave a perimeter strut or pad narrower than it at the plate, the
outer edge grows outward until the foot keeps the width; `0` derives half the
strut width (half the pad touch diameter for `pad`, `skate` and `plate`).
Edge clearance and plate fit are checked against the widest outline, the top.
`triangle` joins pads with Delaunay edges and a perimeter rim; degenerate foot
sets use the spanning tree. Its struts and pads share the same dimensions as
`skeleton`, and it supports the same edge slope.
`base_cell_size_mm` is lattice pitch center-to-center, while
`base_strut_width_mm=0` derives the nominal pillar diameter. All added bases
use `base_touch_diameter_mm`/`base_thickness_mm` (zero derives from raft
settings). `base_rotation_deg` applies to skate and grid geometry. Each
strategy records emitted footprint area, convex-envelope area, open area and
component count in `metrics.base`; these are geometry measurements, not
adhesion or strength claims. `base_touch_diameter_mm`/`base_thickness_mm`
remain invalid for `plate` and `none`, even though mode-specific fields are
retained when switching modes. At most 8192 unique feet and 2048 candidate
grid lines are accepted; excess work raises structured `base_complexity`.

None of this is a strength result. Slenderness, bracing, and anchor load
remain configured heuristics (see [algorithms.md](algorithms.md#supports)),
and `build_base`'s record states plainly that a base establishes its own
shape and size, not plate adhesion -- that needs a printed part.

A `.voxmil` project is a version 2 ZIP containing `manifest.json` and, optionally, `source/original.stl` plus one `source/models/N.stl` per added part, so the archive stays portable after the original paths on disk disappear. Schema 2 stores `edits.paint` as one `{blocked, enforced}` record per plate object, primary first, with every mark in that object's own mesh frame; schema 1 stored a single plate-coordinate table and is refused rather than converted, because its marks cannot be attributed to a part after the fact. `save_project(path, manifest, source_path=None)` preserves supplied JSON state such as resolved settings, placement, edits, support graph, input hashes, and validation. Dataclasses and `Path` values are accepted; NumPy arrays must be converted with `.tolist()`. It embeds source bytes without modifying them, calculates SHA-256 in 1 MiB chunks, checks an optional supplied `source.sha256`, and saves atomically. Source metadata contains the original name/path, hash, byte count, and archive member name. The returned manifest is normalized JSON data.

`load_project(path, extract_dir=None)` checks the archive and embedded hash on every load. Without extraction it returns state without following external source paths. With extraction it writes a hash-named STL atomically and adds `source.extracted_path` to the returned state. Symlink extraction directories and destinations are rejected. Callers should use an application-owned scratch directory. Geometry validation status is retained verbatim; reopening a project does not establish that its geometry passes newly implemented checks. Revalidate before export.

Keep-out meshes given with `--keepout-mesh PATH[:margin_mm[:mode]]` are stored as `edits.keepouts` (path, margin, mode) with each mesh copied to `source/keepouts/N.stl` and verified by hash on reopen. Paint, contact and contact-parameter files may be up to 64 MiB; paint (`blocked`, `enforced`) and contacts (`points`, optional `removed`) may also be `.npz` files, where paint is either n x 3 plate positions or one-dimensional face ids of the input STL. Readers allow only the manifest, the primary source, up to 1024 `source/models/N.stl` extra-model sources and the keep-out meshes, reject duplicate members and JSON keys, traversal paths, encryption, unsupported compression, nonfinite JSON, truncation, and hash/size mismatches. Limits: manifest 256 MiB (compact JSON), each source 16 GiB, entire archive 32 GiB, central directory 1 MiB across at most 1026 entries, maximum compression ratio 256. Writers store embedded STL without compression so large immutable sources remain streamable and compression-ratio rejection does not affect archives they generate. Archive checks are corruption/bounds checks, not cryptographic authentication. Projects with a source bigger than 16 GiB require a later archive-version/resource-policy extension.

### Keep-outs and stored supports

Two members of a project are new in 0.6.2. `source/keepouts/N.stl` holds each
keep-out mesh, listed in `edits.keepouts` with its path, margin and mode; each
is hash-verified on reopen. `supports/solids.npz` holds the support solids
without their raft (float32 vertices, int32 faces, counts per solid, the support
tree that owns each solid, and the plan's feet), described by
`manifest['support_store']` with its version, hash and size. The raft is rebuilt
from the feet. The member is read with a limit of 4 GiB and is what
`voxelmill reslice` loads; see [cli.md](cli.md#reslice). It holds the plan after
`--exclude-trees`. A project saved without supports (an older one, or one the
editor re-saved, because the editor does not carry the store) has no
`support_store` key.

Verification:

```sh
PYTHONPATH=src .venv/bin/python -m pytest -q tests/test_config.py tests/test_project.py
```

All resolved settings are available through `voxelmill profile` and CLI `--set section.key=value`; JSON values preserve numbers, booleans and arrays. The GUI exposes the same settings. `--no-auto-supports` keeps only supplied/manual contacts, `--no-auto-bracing` disables generated braces, and a numeric `--rotate RX RY RZ` disables orientation search. Manual contacts use final plate coordinates. Turning off automatic supports also disables corrective contact additions. `repair.remove_tiny_features` and `repair.auto_drain_holes` are implemented (VM-152) and off by default; both change the printed shape, so no model class turns them on, and they are set with `--set repair.KEY=VALUE` or on the Repair page of the editor's settings.

* `remove_tiny_features` drops disconnected model shells whose volume is below `tiny_feature_max_volume_mm3` (default 0.5 mm3, which must be positive when the option is on). A positive `tiny_feature_max_extent_mm` additionally requires the shell's longest bounding-box side to be within it, so a long thin feature is not removed on volume alone. The shell with the largest volume is never removed, and a chamber's inner shell is never a candidate. Each removed shell is listed under `stages.repair.tiny_features.removed_shells` with its centroid, volume, extent and triangle count. Paint or keep-outs on a removed shell are simply gone; island handling then sees the model without it.
* `auto_drain_holes` drills a drain hole from the lowest point and a vent hole from the highest point of every sealed chamber of the model (a chamber, not a support void), so the chamber drains and the void check passes. Holes are `drain_diameter_mm` / `vent_diameter_mm` wide; `0` takes `hollow.drain_diameter_mm` / `hollow.vent_diameter_mm`. A hole area below `min_orifice_area_mm2` is a settings error. `drain_max_angle_deg` (default 75) bounds how far a hole may tilt from straight down (drain) or up (vent); `0` allows only straight holes. Chambers under `min_void_volume_mm3` are skipped and reported. With the option on, `seal_voids` fills only the chambers left after drilling. Each hole is recorded under `stages.repair.auto_drain.holes`; see [algorithms.md](algorithms.md#removing-tiny-shells-and-draining-chambers).

The editor's Setup tab names each compact control's resolved-settings key and
CLI flag (or `--set section.key=VALUE` where no dedicated flag exists) in its
tooltip, and marks a control whose value differs from the profile stack's
resolved baseline. See
[gui.md](gui.md#setup-tab-config-keys-cli-flags-and-the-modified-baseline) for
the full set of controls covered and how the baseline is established.

The default cavity threshold is zero: every enclosed raster void is counted. A manually chosen nonzero `min_void_volume_mm3` reports both excluded count and volume. It applies to drainage bottlenecks as well as layer voids, as `ignored_bottlenecked_components` and `ignored_bottlenecked_volume_mm3`. A supported assembly needs that: support/model and base crevices can add trapped pockets, so the supported assembly can fail a check the model passes. The synthetic sphere isolates the tip/model crevice; the real nut also shows a base-dependent contribution (see `gotchas.md`). Do not raise `min_void_volume_mm3` silently to pass an export.

`repair.support_void_policy` (`fail` / `ignore` / `fill`, default `ignore`) is
the supported-assembly answer to that class of finding. `ignore` records
support-class voids and drainage bottlenecks as warnings (under
`ignored_support_voids` / `ignored_support_bottlenecks`); a hollow model cavity
still fails. It is the default because the tip/model crevices of an ordinary
solid part are single-voxel pockets that otherwise withheld the export of a
plain sphere or cylinder. `fail` fails export on any of them. `validate`,
`slice` and `verify` see one STL or slice file and cannot attribute a finding
to the supports or the model. Under `ignore` or `fill` they warn instead of
failing where the finding cannot be a model cavity: enclosed voids whose
largest component is no bigger than a sphere of `support.contact_diameter_mm`
(`unattributed_enclosed_voids`), and drainage findings whose sealed chambers,
if any, are each a single drainage-grid cell (`unattributed_drainage_bottleneck`).
A hollow part without a drain still fails. `fill` seals enclosed shells after an exact
union and re-validates; on the raster path the fill stage is `not_run` and
enclosed voids are not claimed as a pass. Fill does not close tip/model
drainage necks -- those need tip geometry (wider contact or less taper), not a
volume floor.

Drainage uses circular-equivalent path clearance; its sampled grid and bisection interval are in the report. Equality passes on that grid, which cannot certify sub-grid walls or arbitrary slot area -- and sampling a round bore at cell centers reports less clearance than it has, so a bore needs roughly 15% over the nominal diameter to clear the default grid. The error always understates the opening, so marginal parts fail rather than pass.

`max_contact_gap_mm` is the furthest a sampled downward face may sit from a contact; exceeding it fails `support_coverage` and blocks an export. `max_contact_load_mm2` is the downward area a single contact may carry under nearest-point assignment; exceeding it warns rather than fails, because a share of area is not a strength result. Both derive from `spacing_mm` when left at zero, and both are geometric reach measures awaiting calibration against real prints.

`assembly.union="auto"` tries the exact solid path, then uses grouped raster
occupancy on a geometric rejection. `exact` prohibits fallback. Repair `none`
uses authored triangles directly and therefore conflicts with exact-only
assembly. Parity compares the reopened STL against fresh group masks; disabling
it records `not_run`, which does not pass validation. Existing schema-1 printer
profiles inherit assembly defaults, and the GUI supplies them when reopening
older schema-1 projects that have no assembly section.

`clip_to_build_volume` is off by default. Off, a part outside the usable
envelope is refused (`goo_envelope`) rather than exported cut. On, `prepare`
and `slice_stl` proceed against the geometry the printer can physically reach
-- the LCD panel in X/Y, the machine height in Z -- and record exactly how much
was discarded; the export is still withheld unless `--allow-unresolved` is
also given, because the resulting `clipped_geometry` diagnostic is
error-severity. Nothing is ever scaled, on or off.

## Acceleration and resources

`resources.acceleration` (`auto` default, `cpu`, or `cuda`) chooses the raster
morphology backend. `auto` uses CUDA only after a successful runtime and
device probe at the configured `resources.cuda_device` (default `0`), and
falls back to the deterministic CPU path otherwise; an explicit `cuda` is
refused with a structured error rather than silently falling back when no
usable device is found. Both are also `--acceleration`/`--cuda-device` on the
CLI and `resources.acceleration`/`cuda_device` in the editor's Preferences
dialog. `resources.post_slice_hook` (default `null`, meaning none) is an
opt-in shell command run after a successful `slice`/GOO export, given the
output and report paths as `VOXELMILL_OUTPUT`/`VOXELMILL_REPORT` environment
variables with a 120 s timeout; it is never inherited from a printer or
resin profile -- a hook is arbitrary code, and a profile is not where arbitrary
code belongs -- and its failure never deletes an already-published GOO.

`repair.step_linear_deflection_mm` (default `"auto"`: half the smaller printer
pixel pitch, 0.009 mm on the Mars 5 Ultra; or a number in mm),
`repair.step_angular_deflection_deg` (default 15) and
`repair.weld_tolerance_mm` (default `0`, capped at `0.05` mm) govern STEP
import tessellation and near-duplicate vertex welding respectively; see
[geometry.md](geometry.md) and [cli.md](cli.md#import-step). In the settings
table these two deflection fields are typed as text, `auto` or a number. The
editor's STEP import dialog is shown before each import unless
`step_import_prompt` is false in `editor.json` (the dialog's "Don't ask again"
sets it; Preferences > "Ask before each STEP import" restores it).

## Model class

`assembly.model_class` (`--model-class`) is `mechanical` or `anatomical`. It is
an overlay, not a stored bundle: `config.MODEL_CLASS_OVERLAYS` maps each class to
a `{section.key: value}` dictionary, and `config.apply_model_class_overlay`
writes it into the resolved settings. `mechanical` is empty. `anatomical` sets
`support.model_anchor_policy="last_resort"`, `support.join_trunks=true`,
`support.short_gap_pillars=true`, `support.island_min_area_mm2=0.03`,
`support.island_near_base_area_mm2=0.02`, `support.island_near_base_mm=0.6`,
`support.max_island_passes=10`, `support.island_until_converged=true`,
`validation.profile="display_model"`, `validation.void_max_total_mm3=-1`,
`validation.drainage_min_opening_mm2=0`, `validation.max_unroutable=-1` and
`validation.min_support_coverage=0`; see
[anatomical-models.md](anatomical-models.md) for why each one is there.

Order: defaults, printer, resin, support preset, **the overlay**, then explicit
`--flags` and `--set`, so a value you give always wins. The overlay applied is
reported as `model_class_overlay` in the `prepare` and `slice` reports. For a
stored project (`prepare edited.voxmil`) the settings already carry the class's
values, including anything edited since, so the overlay is applied again only
when `--model-class` changes the class or a `--support-preset` replaces the
support table. The editor behaves the same way on **Apply**; see
[gui.md](gui.md#keep-outs-anchor-colouring-model-class-and-validation).

## Support routing and island settings

`support.model_anchor_policy` decides when a support may stand on the model.
`allow` (default) is the 0.6.1 behaviour: a vertical pillar, a single elbow, or
a model anchor, whichever is shorter, weighted by `part_to_part_avoidance`.
`last_resort` defers every contact that neither simple shape reaches, searches
multi-segment plate routes and trunk links for it, and anchors on the model only
if both fail. `forbid` never anchors: the contact is `unroutable` with
`model_anchor_forbidden`. `part_to_part_avoidance` applies only under `allow`.

`max_route_bends`, `max_route_length_factor`, `min_route_angle_deg`,
`route_grid_mm` and `route_node_budget` bound the multi-segment search (see
[algorithms.md](algorithms.md#multi-segment-plate-routing)). `join_trunks`
lets a contact link to a plate-rooted trunk, at most `max_contacts_per_trunk`
to one. `unfence_plate_routes` (advanced, on since 0.7.0) lets a deferred contact whose
plate route is blocked by its neighbours' verticals and single elbows move up
to three of them: they are routed again, and the change is kept only if every
one still reaches the plate (see
[algorithms.md](algorithms.md#unfencing)). The anatomical class does not turn
it on. All of these act only when the policy is not `allow`.

`branch_to_neighbours` (advanced, off; on in the `chitubox-mars5` preset) works
under every policy: a contact that would stand on its own plate pillar hangs
from a neighbouring plate pillar instead when it can, by a vertical post of
`branch_post_length_mm` under its tip and a link at `branch_angle_deg` from
horizontal, at most 1.5 × `spacing_mm` across. A pillar carries at most
`max_contacts_per_trunk` contacts. The report counts these contacts as routing
level `neighbour_branch`. See
[support-presets.md](support-presets.md#branching-to-neighbours).

`short_gap_pillars` spans a model-to-model gap shorter than
`2 * min_tip_length_mm` with one solid pillar fused into both surfaces. Without
it such an island is a stub or a `tip_no_fit` failure. It is off by default
because it welds the two surfaces: a slot, hinge or clearance would print shut.

`island_min_area_mm2`, `island_near_base_area_mm2` and `island_near_base_mm` set
which islands island correction acts on; `island_until_converged` lets the loop
stop early; `island_policy_in_blocked` decides what happens to an island whose
support site is painted blocked or inside a contact keep-out. A removed contact
is never re-added. With `island_incremental` (default on) the passes after the
first add their contacts to the plate already routed: an automatic contact
within half a spacing of a new one is removed, the supports a new support
clashes with are routed again, and every other support keeps its route. Off,
every pass routes every contact again, as before 0.6.5. With
`island_defer_bracing` (default on) those passes leave the cross braces out
and the plate is braced once, from the final routed state, before a last full
scan; the braced plan is the one a single bracing of that state gives, and the
scans in between do not pay for bracing. `prepare` uses it; the
editor's Compute attachments and `reslice` still route every pass in full. See
[algorithms.md](algorithms.md#island-correction-passes).

`support.raft_autofit` (default on) trims a base that overshoots the usable
plate edge back to it instead of clipping the export; see
[algorithms.md](algorithms.md#raft-autofit).

## Lift above the raft

`process.lift_above_raft_mm` (`--lift-above-raft-mm`) lives in `process`
because the placement's `model_lift_mm` is an argument, not a setting. `null`
keeps that lift. A number puts the lowest model point that far above the top of
the base, which is `raft_thickness_mm` for `plate` and `base_thickness_mm` (or
the raft thickness when it is 0) for the other types, and zero for `none`; see
[geometry.md](geometry.md#lift-above-the-raft).

## Validation profile

`validation.profile` is `strict` (default) or `display_model`. Under
`display_model` these failing checks are warnings while they stay inside their
rule:

- `raster_connectivity` and `overlap` (one per-layer test, two names): no
  island of at least `support.island_min_area_mm2`, or of at least
  `support.island_near_base_area_mm2` within `support.island_near_base_mm` of
  the model base, outside blocked paint and contact keep-outs, not left by a
  removed contact, and not unroutable only because a protected region refused
  its route. These are the island-correction thresholds, so with the
  mechanical zeros every island that no exemption covers still fails.
- `enclosed_voids`: total sealed volume up to `void_max_total_mm3`.
- `drainage_bottlenecks`: only `drainage_min_opening_mm2` above 0 can fail it.
- `support_routes`: the island check passes, and the unroutable count is at
  most `max_unroutable` unless that is -1.
- `support_coverage`: covered fraction at least `min_support_coverage`.

Each downgrade is recorded in
`validation.metrics.validation_profile` and as a
`validation_profile_downgrade` warning. The profile applies in `prepare`,
`validate`, `slice` (and the GOO `verify`) and in the CTB verify. See
[anatomical-models.md](anatomical-models.md#the-validation-profile).

## Union cleanup

The exact union is valid in float64, but where a brace or tip nearly grazes a
surface it leaves faces a few nanometres apart that the float32 STL turns into
zero-area triangles, bad edges and crossing triangles (zero-volume folds). After
the union `prepare` scans for them exactly and repairs them locally, keeping the
result only if the solid stays valid and its volume moves by less than 1e-6
relative (VM-096; [algorithms.md](algorithms.md#union-cleanup)).
`assembly.union_cleanup_max_faces` (default 100 000 000, 0 never cleans) is the
largest union that gets this pass; it costs about 4.5 microseconds per triangle
(47 s at 10 M faces). A larger union is exported unchanged and
`stages.union_cleanup` says `status: skipped` with `reason: too_large` (or
`disabled`). Otherwise `status` is `unchanged` (no fold), `cleaned`, `partial` or
`unresolved` (folds no repair could fix stay, counted under `after`) or `rejected`.
`assembly.union_cleanup_max_collapse_mm` (expert, default 0.05) is the longest
edge a repair may collapse; repairs start at 10 nm and climb to it.
`assembly.union_cleanup_max_seconds` (advanced, default 600, 0 = no limit) is the
wall-clock budget of the cleanup; the bracket takes about 3 s. When it is spent the
rest is left as it was and `stages.union_cleanup` says `status: partial` with
`reason: time_budget`. When folds
are left (`partial`, `unresolved` or `rejected`), `prepare` adds the warning
`union_folds_left`: the layer images are exact, but a strict importer may read
the exported STL as non-manifold.

`assembly.exact_union_max_faces` (advanced, default `"auto"`) is the largest
assembly, model plus supports plus raft in triangles, that gets the exact union.
`auto` estimates the exact union's peak memory as 0.9 GiB + 1.11 GiB per million
faces and allows the largest assembly whose estimate stays under 45% of
`resources.memory_gib` (rounded down to 100 000 faces, never below 100 000):

| `resources.memory_gib` | auto cap |
|---|---|
| 32 | 12.1 M faces |
| 16 | 5.6 M faces |
| 8 | 2.4 M faces |
| 4 | 0.8 M faces |

An integer is used as given and `0` means no limit (the old default). Projects and
settings saved before 0.7.1 keep the `0` they stored. The report adds
`limit_source` (`auto` or `explicit`), `estimated_exact_gib` and
`memory_budget_gib` to `exact_union_skipped`. A larger assembly takes the raster union (`stages.assembly.union = "raster"`), which
needs far less memory. `stages.assembly.exact_union_skipped` then records
`reason: face_limit`, `faces`, `max_faces` and a `skipped` list, an
`exact_union_face_limit` entry is added to `exact_union_blocked_by`, and the
validation carries the usual `exact_union_unavailable` warning with the same
numbers. What changes: `supported.stl` is a triangle soup of the model and the
supports that overlap, not a boolean-resolved solid; the post-union cleanup and
`support_void_policy = fill` do not run (the latter reports `not_run`);
`repair.seal_voids` still runs, because it acts on the model solid before the
union. `--components` still works, since the model, supports, trees and raft STLs
are written from their own solids. With `assembly.union = "exact"` a larger
assembly is refused with `exact_union_unavailable` instead of falling back.
The value is not set by `--model-class anatomical`; see
[performance.md](performance.md#capping-the-exact-union) for the measurements
behind the estimate.

## Filling small voids

`repair.fill_voids_max_mm3` (`--fill-voids-max-mm3`, simple tier, default 0 =
off) fills each sealed void of at most that volume solid when `slice` or
`reslice` writes a GOO or CTB. A sealed void is an empty component the layer
analysis finds enclosed on every side over the whole build; larger voids stay
and are still reported. It works on the raster, so the raster union path is
covered too. The first layer analysis collects the pixel runs of the voids
that qualify; the layers are then analysed again with those voids lit, and
that second analysis is the report's validation and what the decoded-pixel
check compares against. `validation.metrics.void_fill` records the count, the
total volume, the pixels lit, up to 64 locations (largest first) and the count
and volume left; a `voids_filled` warning says the print differs from the STL
there. The second analysis costs one more raster and layer pass, and only when
something is filled. Switching off void analysis (`--no-void-analysis`) leaves
nothing to fill and the record says `not_run`. `prepare` writes an STL and
does not fill.

It is separate from `repair.seal_voids`, which runs earlier, on the exact
model solid only, and fills every enclosed cavity of the model whatever its
size; on the raster union path it reports `not_run`. `--no-seal-voids` turns
that off and does not affect this setting. No model class sets it, because
filling changes the shape; see
[anatomical-models.md](anatomical-models.md#filling-small-voids).

## Raster phase against CHITUBOX

`printer.raster_phase_px` (`[x, y]`, each in -1..1, default `[-0.5, 0.5]`, in
pixels of the exported image) shifts the sampling lattice against the part. A
pixel is lit when its centre is inside the cross-section, as in CHITUBOX, which
also lands a part's bounding box on the pixel lattice and so moves it by -0.5 px
in x and +0.5 px in y on average. With the default, a VoxelMill slice of a
20 x 12.3 mm box lights the same 1111 x 683 pixels as CHITUBOX 2.3.1 instead of
1112 x 684. `[0, 0]` keeps the part exactly where the mesh puts it (releases up
to 0.6.6); a settings tree saved before the key existed loads as `[0, 0]`, so an
older project reproduces its own pixels. A mirrored image axis flips the sign in
the raster, so the image keeps the same position. Support analysis, island
seeds, assembly, the plate clip measurement and the layer view read it through
the grid. Plans saved on another phase replay with a `raster_phase_note`; see
[algorithms.md](algorithms.md#pixel-centres-and-the-chitubox-lattice-vm-144).

## Reading a GOO under a profile

`printer.goo_reader_header_mirror` (`auto` / `ignore` / `apply`, default
`auto`) says how reading a GOO back treats its header mirror bytes. `ignore`
never flips the decoded pixels by them, `apply` always does, and `auto` flips
only for the legacy machine-name set. The shipped `mars5-ultra.ptr` sets
`ignore`: that firmware takes unmirrored pixels whatever the header bytes say.
The key applies to every GOO read under the profile, not only files from that
machine; see [goo-format.md](goo-format.md#reading-the-mirror-bytes).

## GOO motion mode and the transition curve

`printer.goo_motion_mode` (`printer` / `per_layer`, default `printer`) sets the
GOO header byte `per_layer_settings`. `printer` writes 0 and the machine uses
its own lift and retract motion; the `motion` table is then ignored by the
printer. `per_layer` writes 1 and the machine obeys every layer record, so the
export stops with `goo_motion` unless every `lift_height` and
`bottom_lift_height` is at least 1 mm and every lift and retract speed
(normal and bottom) is at least 10 mm/min. The Mars 5 Ultra needs `printer`:
it has fast and slow release modes that are set on its touchscreen. Files
written by 0.6.4 and older used 1 with 0.05 mm placeholders and bind the
plate; see [goo-header-fix.md](goo-header-fix.md).

`process.transition_curve` (`linear` / `chitubox`, default `linear`) shapes the
exposure ramp over `transition_layers`. A printer profile cannot set process
keys, so `printer.transition_curve` (same values, default `chitubox`, the Mars 5
Ultra's slicer of record, since 0.7.1; `linear` before) lets a
profile choose it: the process key wins when it is not `linear`, else the
printer key applies. The built-in defaults and `mars5-ultra.ptr` set
`printer.transition_curve = "chitubox"`. To get the linear ramp on that printer, override
`printer.transition_curve` to `linear`. The formulas are in
[goo-format.md](goo-format.md#transition-exposure-curve).

## Support presets

Portable support-only presets apply after printer/resin profiles and before
explicit CLI flags and `--set`. They preserve every unrelated settings section.
Use `--support-preset light|medium|heavy|PATH` or the GUI **Parts → Support
presets** submenu. `preset save` captures the complete current support section.
See [support-presets.md](support-presets.md) for the versioned JSON format.

A resin process can name the support preset it applies on that printer:

```toml
[processes.mars5-ultra]
support_preset = "chitubox-mars5"
```

The name is a built-in preset or one embedded in the same process under
`[processes.<printer>.support_presets.<name>]`; a path is refused, because a
profile must resolve the same way from any working directory. The preset is
applied after the resin's own `[processes.<printer>.support]` table, so its
values win where both set a key. `--support-preset` replaces it (the two are
not stacked), and `--set` beats both. The GUI applies it the same way when a
resin is chosen in the profile library, the configuration editor or the
first-run wizard, because all three resolve through `resolve_settings`. The
bundled `sunlu-abs-like-gray.res` names `chitubox-mars5` for the Mars 5 Ultra.
Named process presets and presets inside printer profiles remain future work.


## Peel screening

The top-level `peel` table contains `enabled=true`, `max_angle_deg=10.0`,
`area_threshold_mm2=100.0`, and `reference_lift_speed=0.05`. Angle is in `[0,90)`;
area and reference speed must be finite and positive. These are uncalibrated
advisory settings. They do not alter the printer motion table. Reference speed
uses the same native units as the motion fields, whose physical calibration
remains unverified. Settings are retained in `.voxmil` projects and full profile
snapshots; hardware-only profiles omit this analysis policy.

Use `--set peel.area_threshold_mm2=150` or edit the resolved settings JSON in
the editor. `--no-peel-analysis` disables the check and reports `not_run`, which
cannot satisfy the all-checks-ran validation gate. See the surface peel-risk
section in [algorithms.md](algorithms.md) for the score and its limits.

## Island handling

The `island_handling` table decides what happens to an island, a region of the model that has no supported material beneath it. All numeric keys are 0 or more.

`mode` selects the behaviour. `off` (default) is the behaviour of 0.6.5 and earlier: every island is supported and nothing is removed, and `remaining` is treated as `keep`. `physical` supports every island, including one in a keepout, unless its support would collide with other supports. `keepout` respects keepouts: small islands and islands in keepouts are truncated instead of supported. The `anatomical` model class selects `keepout`; `mechanical` leaves `off`. The built-in island presets `off`, `physical`, `keepout` and `ct-anatomical` set these keys together (`voxelmill preset list --kind island`, or Supports > Island handling in the editor).

A keepout is a blocked paint region, a mesh keep-out, or, when `removed_contacts_as_keepouts` is true, a contact the user removed.

An island is small when it joins supported material within `small_max_depth_mm` of its own height, and also meets the area and width limits. `small_max_depth_mm=0` means no island is small. `small_max_area_mm2` is the largest footprint area on any layer; `small_max_width_mm` is the largest thickest-point diameter, the largest inscribed circle on any layer. For both, 0 means no cap. `truncate_small` (default true) turns truncation of small islands on or off; it applies in `keepout` mode, and `physical` mode ignores it unless a custom preset sets it true.

`in_keepout` is the action for an island born in a keepout: `support`, `fine_tip` (the thinnest tip) or `truncate`. `auto` means `support` in `physical` mode and `truncate` in `keepout` mode. `keepout_max_depth_mm` is the deepest truncation allowed for such an island; a deeper one is supported anyway, overriding the keepout, with the tip named by `keepout_override_tip`, and the override is reported. 0 allows no truncation depth.

`keepout_override_anchors` (default true) lets the support of an island supported despite its keepout (past `keepout_max_depth_mm` in `keepout` mode, or any island in a keepout in `physical` mode) also anchor on painted-blocked surfaces and mesh keep-outs, which otherwise refuse a model anchor (`anchor_rejected:keepout`). Every geometric test still applies; only the keep-out refusal at the anchor landing is lifted. Each such anchor is listed under `override_anchors_on_keepout` in the support metrics (count, and up to 64 examples with the contact, the anchor point and the region kind), and the count appears in the report's `islands.handling`. `false` refuses those anchors, so such an island may be left unsupported and handled by `remaining`.

`remaining` applies to islands still unsupported after island correction: `truncate` removes them, `keep` leaves and reports them, `fail` fails the job. A remaining island whose removal would exceed `remaining_max_volume_mm3` is not truncated; it is kept and reported with a warning. 0 means no volume cap.

`keepout_fallback_passes` (default 2) and `keepout_fallback_max_volume_mm3` (default 4.0) are the fallback for an island supported despite its keepout whose contact finds no route (`branch_exhausted`, or an anchor refused by `keepout_override_anchors=false`). First, up to `keepout_fallback_passes` extra island passes give the island a contact at its other birth pixels, the ones the ordinary passes skipped (below `support.island_min_area_mm2`, or past the examples cap); 0 turns the retry off. If the island is still there, `remaining = truncate` removes it when its volume is at most `keepout_fallback_max_volume_mm3`, even past `remaining_max_volume_mm3`, and reports it as `island_keepout_fallback`. A larger one is kept with the flags `over_volume_cap` and `keepout_unroutable` and the warning `island_keepout_unroutable`, which names the setting to raise. 0 turns the fallback truncation off. The fallback never overrides `keepout_override_anchors` or `model_anchor_policy`; it only applies to islands that were supported on purpose despite a keepout, never to an ordinary remaining island.
