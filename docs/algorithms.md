# Algorithms

What each analysis actually computes, what it assumes, and what it cannot
conclude. Coordinates and placement are in [geometry.md](geometry.md); settings
are in [configuration.md](configuration.md).

## Scan conversion

`native/raster.cpp` converts one Z plane at a time. Triangles enter and leave an
active set sorted by their Z extent, so a layer costs work proportional to the
triangles crossing it rather than to the mesh. Only one `uint8` layer exists at a
time; no dense build volume is ever allocated.

A triangle contributes a crossing when an edge spans the plane under the
half-open rule `za <= z < zc`, which yields exactly zero or two points for a
closed triangle. Rows are filled between contour crossings under one of two
rules. `nonzero` accumulates the signed crossing direction and fills where the
winding is not zero; `evenodd` counts crossings. They agree exactly for a
closed, consistently oriented, non-self-intersecting solid, and `nonzero`
additionally tolerates inverted components, overlapping shells and
self-intersections -- which every supplied original contains.

Two details keep the mask honest:

- **Canonical edge interpolation.** Two triangles sharing an edge traverse it in
  opposite directions, and interpolating each way rounds to different doubles.
  When the shared crossing lands exactly on a sample row center, the half-open
  row rule can drop that row from both segments and punch a hole through solid
  material. Endpoints are therefore ordered by coordinate before interpolating,
  so both triangles produce bit-identical crossings. This assumes welded
  vertices; unwelded near-duplicates still diverge.
- **`odd_rows`.** A row whose winding never returns to zero means the
  cross-section is not closed there. The row is reported and the last span is
  never extended to the crop edge, so an open mesh underfills rather than
  inventing material. Callers must treat a nonzero count as evidence that the
  mask has holes -- see drainage below.

### Pixel centres and the CHITUBOX lattice (VM-144)

A pixel is lit when its centre is inside the cross-section; row `r` of a grid
samples `y0 + (r + 0.5) * dy` and column `c` samples `x0 + (c + 0.5) * dx`. The
C++ code has not changed, and CHITUBOX 2.3.1 uses the same pixel-centre rule
(measured on a 20 x 12.3 mm box and on 38 boxes at 20 different sub-pixel
phases, Mars 5 Ultra, 0.05 mm, no anti-aliasing). What differs is where the
lattice sits against the part. CHITUBOX lands the part's bounding box on the
pixel lattice, rounding the left edge down and the top row edge up, so a part is
moved by between 0 and 1 px toward -x and +y of its true place: -0.5 px and
+0.5 px on average, and for the 20 x 12.3 mm box (edges 555.56 and 341.67 px
from the panel centre) exactly 1111 x 683 lit pixels against VoxelMill's old
1112 x 684, which is the half-pixel offset the 0.6.6 comparison saw.

`printer.raster_phase_px` (default `[-0.5, 0.5]`, in pixels of the exported
image) is that mean shift. `raster.plate_origin` moves the panel origin of every
grid by the opposite amount, so a part is sampled as if it sat 0.5 px toward -x
and +y: a single constant, so every pass of a run (support analysis, island
scans, assembly, the clip measurement, the written raster, the verification and
the layer view) agrees on which pixel is which. A mirrored image axis flips the
sign in mask axes (`raster.pixel_phase`), so the written image keeps the
CHITUBOX position whatever `image_mirror_x/y` say. `[0, 0]` is the exact centred
panel of releases up to 0.6.6.

The shift is a mean, not CHITUBOX's per-part rounding: each part is off CHITUBOX
by a residual that is uniform in +-0.5 px (never more than half a pixel, 9 um on
the Mars 5 Ultra) and zero on average. Matching it exactly would need the
bounding box of the final supported mesh before the first pass, which the
earlier passes of a run do not have, and would give them a different lattice.
`scripts/goo_diff.py --images` reports the position of B against A (centroid and
first/last lit column and row, in pixels), which reads 0 for a slice on the same
lattice.

Saved projects: a settings tree stored before the key existed migrates to
`[0, 0]` (`versioning.fill_settings_v1_gaps`), so an older project re-slices and
replays its island truncation seeds on exactly its old pixels. A truncation plan
records the phase in `metrics.raster_phase_px`; replaying one on another phase
sets `raster_phase_mismatch` and `raster_phase_note` (also in the report's
`islands.truncation`), because a seed can then land one pixel away and show up in
`unmatched_seeds`. Setting `printer.raster_phase_px` back to the saved value
replays it exactly.

## Measuring what a build-volume clip removes

XY clipping to the panel needs no dedicated code: `RasterGrid.for_bounds`
already clamps its crop to the panel, and in `native/raster.cpp`,
`clamped_row` clamps an edge's row range and `clamped_col` clamps a crossing's
column, so a span that falls off the panel simply contributes no pixels rather
than wrapping or erroring. Only Z needed new handling, in
`goo._check_export_bounds`, because the GOO layer count is derived from the
mesh's own top bound rather than from the panel: with `clip_to_build_volume`
on, the top is clamped to the machine height before the layer count is
computed, so no layer above the reachable height is ever rasterized.

The layer count is `raster.layers_for_top`: layers are rasterized at mid-layer,
so a part ending in the lower half of its last layer would end on a layer whose
sample lies above the mesh and lights nothing. The count is the number of
mid-layer samples at or below the top (a sample exactly on the top is kept, and
a part with any height has at least one layer). Slice, reslice, prepare's
reslice, the assembly raster, the island scans and the clip measurement all use
it, so the GOO layer count, the total height and every scan agree (VM-151).

`goo._measure_clip` reports exactly how many exposed pixels that removes.
It rasterizes once more, on a grid the same pitch as the printer's own but
extended past the panel on all four sides by enough padding to cover the
mesh's full XY bounds, with cell centers aligned to the panel grid's -- so the
in-panel window is an exact contiguous sub-array (`[pad_bottom:pad_bottom +
height, pad_left:pad_left + width]`) of the extended grid rather than a
resampling of it. For every layer up to the mesh's unclamped top, it counts
total exposed pixels (`source_pixels`) and, for layers within the retained
(clamped) layer count, the pixels that fall inside that in-panel window
(`retained_pixels`); layers above the retained count contribute their whole
count to `clipped_pixels_above_machine_z`. `clipped_pixels` is
`source_pixels - retained_pixels`. The result also carries `source_layers`,
`measurement_grid` (the extended grid's width and height), and
`panel_origin_px` (`[pad_left, pad_bottom]`, where the real panel starts
inside the extended grid).

This pass runs only when clipping was explicitly requested -- losing geometry
is not something to estimate -- and it is a genuine second full rasterization
of the mesh, not a cheap derivation from the first.

`goo._clipped_triangles` separately counts source triangles with **any**
vertex outside the usable envelope (vertex-wise, not centroid-wise, so a
triangle straddling the edge counts even though part of it survives): this is
a triangle-level headline count, independent of the pixel-level measurement
above, and the two are not expected to agree numerically.

## Grouped raster assembly and parity

The model is an untrusted triangle soup; generated supports and raft are closed,
positive shells. `UnionLayerStream` rasters these two groups independently and
ORs their occupancy masks. Combining their signed crossings directly can cancel
material where a reversed model meets a positive support. A zero count of
negative crossings does not prove that cancellation is absent.

On the raster assembly path, independent STL validation additionally compares
every reopened layer against a freshly computed group OR. Both streams use the
**reopened** grid and layer count, so float32 round-trip changes to crop bounds
cannot move one stream onto a different lattice. Mismatches fail
`union_raster_parity`, with total differing pixels/layers and bounded position
examples. Open rows in either the carrier or any reference group fail
`closed_surface`, even if another group fills the missing pixels. Exact-path
reports omit the parity check because their carrier is already boolean-resolved.
Disabling parity records `not_run` and prevents an unqualified passing export.

This proves equality at the sampled printer lattice; it does not prove a valid
solid between sampled planes or eliminate cancellation within the untrusted
model group. Coarse drainage still checks the serialized soup representation.
Raw internal faces can also generate unreachable support contacts: the measured
body probe is in `reports/plan2/routing-summary.md`, and the outstanding routing work is tracked in [ISSUES.md](../ISSUES.md).

### Why the raster path is not a voxel union

Measured on the float-valve body (2026-09-07).

Union bounds are roughly 57 × 57 × 86 mm.

| pitch | grid | dense bytes | verdict |
|---|---|---|---|
| printer-matched (0.018 / 0.05) | 3167 × 3167 × 1720 | 17.2 GB | over the 12.0 GB budget fraction and over the 24 GiB cap in `native/voxel.cpp` |
| `repair` default 0.0577 | 988 × 988 × 1491 | 1.46 GB | affordable, but see below |

The only lossless pitch is the one that cannot be afforded. Worse,
`extract_surface` (`native/voxel.cpp`) emits one quad per exposed voxel face
through an `unordered_map` -- at 0.0577 mm that is ~12M triangles, a ~600 MB STL,
a deviation tree over 990k against 12M triangles, and a full-resolution
re-slice of 12M triangles. And it destroys the geometry that matters most:
`contact_diameter_mm` is 0.4, so a contact disc becomes 7 voxels across and the
0.15 mm penetration under 3. The supports are exact today; voxelizing trades
certainty for nothing.

The raster path's deviation is exactly zero -- its only quantisation is the
printer's own lattice, which the output gets regardless.

**Escalation, if ever needed:** voxel-repair the *model only*, leaving supports
exact, then union through the normal Manifold path. Confines all approximation
to geometry that was already broken. Do not implement it yet -- do not add dead
config keys; settings validation already hard-rejects unimplemented options.

## Layer analysis

`analyze_layers` walks the layer stream once and keeps only the current layer
plus label images. Connectivity and island findings are exact for the documented
binary masks; grayscale anti-aliased inputs treat every nonzero sample as
material, so low-intensity edge pixels cannot punch topology holes. Three
empty-space questions are deliberately separate because they
fail for different reasons and are fixed differently:

| Check | Question |
| --- | --- |
| `enclosed_voids` | Components that never reach the exterior over the whole build. Trapped resin. |
| `transient_traps` | Components enclosed by already-printed material at some layer that only open later. A future opening is not present drainage, so these carry the volume and the layer span over which the trap is live. |
| `drainage_bottlenecks` | Exterior-connected voids whose effective connection is narrower than the configured orifice area. |

`repair.support_void_policy` classifies those findings when the assembly still
has distinct `model` and `supports_and_raft` groups. A union finding that is
absent from a model-only analysis is support-class; findings that remain on the
model alone are model-class. Tip/model crevices are drainage necks in that
support class, not closed shells.

| Policy | Behavior |
| --- | --- |
| `fail` | Any enclosed void or drainage bottleneck fails export. |
| `ignore` (default) | Support-class findings are recorded (`ignored_support_voids`, `ignored_support_bottlenecks`) as warnings and do not fail those checks; model-class still fails. |
| `fill` | After an exact union, `fill_enclosed_cavities` seals enclosed shells on the union solid and the export is re-validated. The raster path reports `support_cavity_fill.status=not_run` and must not claim those voids passed. Drainage necks are not shells -- fill is not a crevice fix; prefer less tip taper / wider contact, then re-measure. |

Growth and span use conservative coarse upper bounds with an exact
pixel-distance fallback where the bound is inconclusive. The configured distance
rule is a printability heuristic, not a strength proof. The exact fallback is
computed in 256×256 tiles with an anisotropic threshold-sized halo, retaining
equality pixels at the configured distance. This avoids allocating a full
8520×4320 distance field while preserving the full-panel result. Empty halos
are handled explicitly rather than relying on the distance transform's implicit
outside pixel.

Layer analysis runs concurrently across layers. Layer i depends only on layer
i-1, not on the whole prefix, so both connected-component labelings, the
overlap count and this growth transform are computed on a worker pool; only
the accumulators, the bounded diagnostics and the enclosed-void union-find run
in layer order, because void identity is temporal. Results do not depend on the
worker count. Workers are capped from a conservative memory estimate that
includes previous masks, labels, void labels, EDT scratch, component counts and
in-flight copies; reducing `resources.workers` or increasing
`resources.memory_gib` is the appropriate response to a `memory_budget`
refusal. `resources.workers = 0`, the default, derives one worker per physical
core capped at the point where the ordered stage stops the speedup scaling.

## Elephant-foot (first-layer) compensation

Bottom layers are overexposed so the part sticks to the plate, and an
overexposed layer cures wider than the model that produced it.
`goo.compensation_radius_px` computes an erosion radius, in pixels, per
bottom layer to shrink the exported frame back toward the model's own
footprint; `goo.compensate_mask` applies it to one layer's mask.

The radius ramps linearly to zero over `process.elephant_foot_layers`
layers: layer 0 gets the full `process.elephant_foot_compensation_mm`
radius, and the layer at index `elephant_foot_layers` (and every layer above
it) gets none. `elephant_foot_layers=0` derives the ramp length from
`process.bottom_layers` instead. The millimeter radius is converted to
pixels separately for X and Y from `printer.pixel_pitch_mm`, each rounded
independently -- an anisotropic pitch therefore gets a different radius per
axis, not one radius applied to a square footprint.

That per-layer rounding means the ramp is quantised to whole pixels, so
adjacent layers can land on the same radius rather than a strictly
decreasing sequence: 0.2 mm compensation over three layers on a 0.1 mm pitch
rounds to 2, 1, 1 pixels, not three distinct rings -- the last two layers are
eroded by the identical footprint. A request whose millimeter radius rounds
to zero pixels at the configured pitch is reported as `applied: false` with
a `reason` naming why (`"rounds to zero pixels at this pixel pitch, so
nothing is removed"`), rather than silently doing nothing.

Erosion uses an elliptical structuring element sized `(radius_x, radius_y)`
(`goo._elliptical_footprint`) and runs on the layer's already-cropped mask
with a zero-value border, not on the full LCD frame. That is the same
answer as eroding the full frame: everything outside the crop is empty air,
which is exactly what a zero border represents, so nothing at the crop
boundary can erode differently. It is also far cheaper -- the crop is a small
fraction of the Mars 5 Ultra's 36.8 Mpx panel, and eroding the full frame on
every bottom layer would cost accordingly.

`goo.slice_stl` applies compensation in **both** the write pass and the
post-write verification pass: `add_layer` writes `compensate_mask(...)`'s
output, and the independent reopen-and-decode pass compares the decoded GOO
pixels against a freshly recomputed `compensate_mask(...)` of the same
layer, not against the uncompensated source mask. This is why
`verification.decoded_pixels` still reads `pass` on a compensated export:
that check proves the file matches the intended *exposure* -- compensated
geometry included -- not the raw uncompensated geometry the mesh describes.

If the requested radius would erase an entire bottom layer
(`pixels_after == 0` on a nonempty layer), `slice_stl` raises
`goo_elephant_foot` before that layer is written, and no file is written at
all: the staged export is discarded and any previous file at the output path
is left untouched. See
[troubleshooting.md](troubleshooting.md#goo_elephant_foot).

The layer-topology analysis (`raster_connectivity`, `overlap`, `growth_span`,
voids) and the reported cured `raster_volume_mm3`/`resin_usage` both describe
the **uncompensated** raster measured from the source mesh -- compensation is
applied afterward, only to the bottom layers actually written to the GOO
file. The sliced payload's `elephant_foot.per_layer` is the authoritative
record of exactly which pixels compensation removed from the exposure; it is
not reflected in `validation` or in `resin_usage`.

## XY shrinkage and tolerance compensation

Dimensional compensation is a slice-time correction for resin cure shrinkage
and systematic over-cure, applied to each layer mask **after** rasterization
and **before** elephant-foot erosion. It does not resize the source mesh, so
the model stays dimensionally truthful and the compensation stays attached to
the resin/process block where it belongs.

- **`process.shrink_percent_xy`** -- percentage scale about the plate center
  (crop center when the grid origin is unknown), then crop/pad back to the
  original mask shape. Positive values enlarge the exposure
  (`scale = 1 + percent/100`) so a part that would otherwise shrink lands
  closer to the designed size. `0` is a no-op.
- **`process.shrink_percent_z`** -- accepted in settings and echoed in the
  report, but **not applied**. Scaling Z honestly would change which geometry
  lands on which layer and the layer count itself; the export leaves layers
  unchanged and records `applied: false` with that reason.
- **`process.tolerance_offset_mm`** -- morphological radius in millimeters.
  Positive erodes (compensate over-cure / light bleed); negative dilates.
  Millimeters convert to per-axis pixel radii from `printer.pixel_pitch_mm`
  the same way elephant-foot does, including the "rounds to zero pixels"
  report when the request is smaller than one pixel.
- **`process.bottom_tolerance_offset_mm`** -- when nonzero, replaces
  `tolerance_offset_mm` on layers below `process.bottom_layers`; otherwise
  every layer uses `tolerance_offset_mm`.

`goo.apply_dimensional_compensation` runs shrink then tolerance;
`goo.export_mask` then applies elephant-foot. `goo.slice_stl` uses
`export_mask` in **both** the write pass and the post-write verification
pass, so `verification.decoded_pixels` still proves the file matches the
intended *compensated* exposure. A request that would erase an entire
nonempty layer raises `goo_compensation` before any file is written.

Defaults are `0.0` and uncalibrated. Any nonzero dimensional setting is
flagged `uncalibrated: true` in the sliced payload's
`dimensional_compensation` block, which also reports `pixels_changed` and
`per_layer` records. Pair with a calibration workflow before treating the
numbers as measured.

## Standalone `.goo` verification

`verify_goo` runs the same `analyze_layers` used by the STL path, over decoded
frames from an already-written file rather than over a rasterized mesh.
`GooLayerStream` decodes every layer, undoes `mirror_x`/`mirror_y`, and yields
`Layer(index, z_mm, frame)` on a grid built from the header's
`resolution_x`/`resolution_y` and `display_width`/`display_height`; `z_mm` is
each layer's own `position_z`. Unmirroring is required because layer
topology -- islands, growth spans, voids -- survives an axis flip but a
diagnostic's `position_mm` does not, and a diagnostic pointing at the wrong
side of the plate is worse than none.

The header supplies geometry and process values, but no overlap, growth-span,
or minimum-void-volume thresholds. The verification payload records these
resolved policy values under `settings_from_caller`, separately from
`settings_from_file`, and records `analysis_options.track_voids`. A verdict
therefore identifies both the file geometry and the caller's topology policy.

By default that grid is not the full panel. `occupied_crop` makes one extra
decode pass before the analysis pass, finds the window every exposed pixel
falls inside across every layer, and adds a one-pixel border -- the same
border `RasterGrid.for_bounds` leaves on the mesh path, so outside air stays
connected all the way around the geometry and the void analysis sees the same
connectivity it would on the full panel. `GooLayerStream`'s `crop` parameter
then decodes and crops every frame to that window before `analyze_layers` ever
sees it. Labeling a full 36.8-megapixel frame dominates decoding it, and no
supplied part fills the panel, so the extra decode pass is cheaper than the
labeling it removes. Measured on a 500-layer supported sphere: 450 s and
1,280 MiB on the full panel against 15.8 s and 130 MiB cropped, which is 28.5
times faster on 9.9 times less memory for an identical result
(`reports/bench/before-verify-crop.json` and `after-verify-crop.json`). The window's origin moves with the crop (`RasterGrid`'s
`column_offset`/`row_offset`), not its pixel pitch or its zero point in plate
millimeters, so `grid.xy` returns the same plate coordinates either way and
every diagnostic's `position_mm` is identical to the uncropped run -- a test
(`test_verify_crops_to_the_exposed_pixels_without_changing_the_answer`) asserts
checks, the listed metrics, the enclosed-void count and every diagnostic
position all agree between the cropped and full-panel runs on the same file.
A file that exposes nothing anywhere makes `occupied_crop` return `None`,
which falls back to the full panel and fails `empty_raster` there, since
there is no window to define. `verify_goo(..., full_panel=True)` -- and
`voxelmill verify --full-panel` -- skips `occupied_crop` and analyzes the whole
LCD lattice instead, for comparison or when the crop itself is suspected.

Settings the file itself carries -- panel resolution, physical build size, pixel
pitch, image mirroring, layer height, bottom/transition layer counts, and
bottom/normal exposure -- are taken from the file rather than from the supplied
profile, since a profile chosen on the command line may describe a different
machine than the one that produced the file. Where file and profile disagree,
the difference is recorded as a `goo_settings_differ` warning rather than
reconciled, and the file's values are the ones used for the check.

This establishes that the file opens, frames and decodes, and that the decoded
layers satisfy the configured layer topology rules. It does **not** establish
that the pixels came from any particular source mesh, or that machine motion or
exposure values are calibrated -- the former is `slice_stl`'s job, and the
latter needs a real print.

`slice_stl` never has to run this analysis on its own output. Its report
records `verification.layer_topology = 'equivalent_to_source'`: the
pixel-comparison step already proves every decoded LCD pixel equal to the
source raster, and that raster was analyzed earlier in the same report, so
repeating the analysis over full-panel decoded frames would only recompute an
answer already known to be identical. `voxelmill verify` covers the
complementary case -- holding only the file, with no source raster to lean on --
by running that same analysis there.

## Drainage

`analyze_drainage` builds its own occupancy grid at `radius / 3`, where
`pi * radius^2` is `repair.min_orifice_area_mm2`. A chamber drains when a path
with clearance `radius` reaches the exterior.

Labeling raw air is not enough: a chamber behind a narrow neck shares one label
with outside air and would read as drained. The analysis instead erodes by the
clearance radius and labels the surviving *cores*. A core that does not touch the
grid border, but whose seed lies in air that does, is a chamber behind a
constriction. Its bottleneck is then bracketed by eight bisections of the
erosion threshold, reported as `bottleneck_area_mm2` (passes) and
`bottleneck_area_upper_mm2` (fails).

Limits worth stating plainly:

- The quantity is **circular-equivalent path clearance**, not the cross-sectional
  area of an arbitrary slot. A long thin slot of ample area still fails.
- XY samples are cell centers, so sub-grid walls can be missed.
- A curved bore under-measures. At exactly the 1 mm² threshold it reads
  0.886 mm² at the default three voxels per radius, 0.938 at six and 0.969 at
  ten. The error always understates the opening, so marginal parts fail rather
  than pass.
- **An unclosed grid cannot certify drainage.** If any slice reported
  `odd_rows`, every unfilled cell inside solid material is a leak that joins a
  chamber to outside air, and the analysis then finds no bottleneck at all.
  `drainage_check` returns `not_run` rather than `pass` in that case. Four of the
  seven supplied originals are open surfaces, so this is the normal path.
- A fully enclosed chamber has no bottleneck, so `drainage_check` fails on
  `enclosed_components` too. Otherwise it would contradict `enclosed_voids`.

## Orientation ranking

Two stages, described in full in [geometry.md](geometry.md). The broad sweep
scores thousands of candidates on a sampled convex hull; the feasible finalists,
kept at least 20 degrees apart, are then measured on a coarse occupancy grid for
trapped resin, sealed cavities, support accessibility and a stability lever arm.

Reports retain all accepted finalists, including a lone feasible pose, with
exact transforms and term values, weights and contributions. Assessed poses
sort by total score. Failed or disabled assessments remain visible after them,
ordered by the cheap composite, with a null total rather than a fabricated
zero. Unreliable void terms on an open occupancy grid are explicitly excluded.
The CLI and editor can select these poses. Bounds use the full mesh; sampled
normal scores and the coarse grid are approximations, and actual support
volume and physical weight calibration remain outstanding.

Trapped resin is a gravity sweep. Gravity points toward increasing Z, so resin
leaves along a path whose Z never decreases. Drainage propagates from the far Z
boundary back: a cell inherits it from the air directly beneath it in index
order, then spreads sideways through any air component on one level, since a
level-wise step changes no height. What remains is what the part keeps.

## Supports

Contacts come from downward faces and from raster island births. Downward
faces are sampled at an eighth of `spacing_mm`. Automatic contacts sit on a
hexagonal XY lattice at `spacing_mm`: in each lattice cell and
`spacing_mm`-tall Z band the sample nearest the node is taken, and picks within
half a spacing of a lower one are dropped. A repair pass then adds a contact at
every sample still farther than the *reach* from all contacts, lowest and
farthest first. The reach is the smaller of `spacing_mm` and `max_span_mm` less
the tip radius, less the sampling uncertainty, so every downward point is
covered and the first layer of a flat underside never grows past `max_span_mm`
from a tip. Islands, manual/paint enforcers, and correction extras bypass the
density cap and count towards coverage.
`route_contacts` tries three strategies in order: a vertical pillar to the
plate, then an angled or branched route to a free column within
`2 * spacing_mm`, then a contact onto already-printed model material below it.
The column field reaches past the part's footprint by a branch's reach (capped
at 12 mm), so an edge contact over lower material can branch out beside it.
Shaft clearance is a capsule of radius plus `support_clearance_mm`, not
centerline samples; a vertical pillar is also tested at its own radius, so a
contact on a part's edge cannot stand its pillar inside the wall below. The
tip region is excluded only along each exclusion sphere's own chord, never for
a whole column. The occupancy overlay rejects a shaft that comes within the two
radii of an earlier one anywhere along its length, except at an intended joint
(an endpoint on the other axis) and only near it. Every
failed route is reported with a capped diagnostic count and reaches the export
decision: exact raster connectivity alone does not prove the planned contacts
were placed or are removable.

Each routed contact is three segments -- tip, pillar, and whatever it
lands on -- and `route_contacts` computes each one's geometry from
`support` settings described in
[configuration.md](configuration.md#support-geometry-three-segments-each-with-its-own-setting).
Per-contact records (`contact_parameters.py`) overlay a subset of those
keys onto one contact by rounded plate coordinates; unmatched records are
reported and never merged onto a neighbour. `tip_shape` is `cone` or
`cylinder`; `break_point_diameter_mm` defaults to `0` (no ball; it was `0.8` before
0.7.2) and when set unions a sphere onto the top contact so the snap-off is
one closed solid. A ball that no longer fits a shortened tip fails that
contact (`break_point_does_not_fit`) rather than clipping or dropping the
sphere.
`tip_base_r` falls back to the pillar radius only when
`tip_base_diameter_mm` is `0`; `branch_tangent` is
`tan(radians(pillar_angle_deg))`, and a candidate branch column at lateral
distance `lateral` from the contact is only usable when its computed
`drop = lateral * branch_tangent` is less than the available height above
the plate (or above the model anchor) -- a steeper angle shrinks that
usable set. Which pillar radius (`run_r`) a routed run actually gets --
`pillar_diameter_mm` or the thinner `small_pillar_diameter_mm` -- is
decided once, from that run's total length (elbow included), before any
of its cylinders or graph edges are built, so a small-pillar run is thin
along its whole length rather than only near the tip. Elbows get a union
sphere. A lower-hemisphere shoulder blend and small axial collar close the
notch where an angled or tree shaft meets the horizontal tip base; the blend
stays within the checked endpoint capsule. Downward brace origins start at the
full-width shoulder below each
tip taper and are processed from highest to lowest at `brace_spacing_mm`
(default 5 mm, from 3 mm above the plate). Each branch uses `brace_angle_deg` (strictly between 0° and
90°, default 45°) and is limited by its complete diagonal
`brace_max_length_mm` (default 30 mm); the independent
`brace_max_distance_mm` controls which neighbors are considered. The
`brace_destination` policy chooses grounded supports, new base feet, or both;
the latter tries grounded supports first. The router chooses the shortest valid
destination, merges at the first support intersection, and suppresses
duplicate connections inside the spacing interval. Model parts can never be
brace destinations, even when primary part-to-part supports are enabled.
Branches that collide with model material, leave the build volume, or cannot
reach a valid landing are rejected and reported. Base landings use fan spokes
in every pattern and are checked with the configured base footprint.

**Pattern and density controls (0.5.4):** `brace_pattern="single"` emits unpaired diagonals toward the shortest eligible neighbors.
`"alternating"` changes the direction by shoulder-derived vertical level.
`"x"` requires two reciprocal vertical shaft spans and emits paired diagonals;
if either reciprocal branch is unavailable or collides, the pair is rejected.
Single spacing uses the minimum shared-height interval. Alternating and X
patterns count shared connections in their shoulder-derived level bands;
this prevents incoming diagonal ends from suppressing every second alternating
level. An X pair
uses one neighbor slot in each touched band and overlapping endpoint bands count
once. `brace_branches_per_node` limits distinct connections per interval from
1 to 8 and counts incoming connections. `brace_min_height_mm` excludes lower
origins, and `brace_azimuth_deg` rotates base fans and the alternating axis.

**Rescue pass (0.6.0):** after the schedule, any pillar left with an unbraced run
longer than two brace intervals retries the schedule levels inside that run
once each, with the target's connection quota and the alternating direction
relaxed; every clearance and collision check still applies. In a dense row the
neighbours can spend all their connections on their own origins, and on the
bracket one pillar was left 25.9 mm unbraced (now 10 mm). With
`brace_model_pillars` on, a model-standing pillar with its own bottom
connector is grounded at the top of that connector, and its minimum brace
height is measured from there.

Each strut's radius is scaled to the thinner of the two pillars it connects,
so a small-pillar run is braced with a strut sized to itself rather than to the
nominal diameter.

A new plate landing uses a short vertical foot stem below the diagonal so the
tilted end cap stays above Z=0. The length limit applies to the diagonal axis;
the foot uses the selected base style. Full foot envelopes are checked before
acceptance. Both attempted destinations and descending origins obey the work
limit, including origins with no reachable candidate.

`route_contacts`'s `metrics` records the resolved values actually used --
`brace_spacing_mm`, `brace_max_length_mm`, `tip_base_diameter_mm`,
`pillar_angle_deg`, `small_pillars` (how many routed runs used the thin
class) -- alongside `base`, `build_base`'s own record (see below).
Branch evidence includes `braces`, `brace_new_feet`,
`brace_candidates_examined`, `brace_origins_examined`, `braces_capped`, and
`brace_rejections` by collision, bounds, foot, length, spacing, grounding and
missing destination. Accepted junctions split the support graph's edges.

Unroutable contacts are collected even when diagnostics are capped. If
`support.drop_attached_unroutable` is on (the default),
`apply_attached_unroutable_drops` rasters the printer lattice at the layer
below each failed contact and drops those whose 3×3 neighbourhood is occupied.
Those are near-vertical walls sampled on both sides of the surface; they are
reported as `support_dropped_attached` and do not fail `support_routes`.
Island births and `extra_contacts` (manual edits and correction passes) are
never dropped. A true free overhang that will not fit still fails. Coverage
is left against the original selection so the drop does not invent uncovered
samples. This does not certify that the wall will not sag.

Every `support_unroutable` diagnostic names the decision that ended its
search (`details.reason`: `plate_blocked`, `branch_exhausted`,
`anchor_rejected:<why>`, `tip_no_fit` or `policy_blocked`), with the evidence
each strategy left behind: why the contact's own column was not a vertical
(material below it and its Z range, or the cell already solid at the contact),
how far the branch search got (free columns, those reachable at
`pillar_angle_deg`, those tested, and the tip base the branches start from),
and why the model anchor was refused. `details.suggest` lists `support` keys
worth changing. `metrics.unroutable_reasons` counts every failure by reason and
`model_anchor.rejections` counts anchor refusals by cause. A contact whose
rounded plate coordinates repeat an earlier one is routed once
(`contacts_duplicate`).

**Tip reservations (0.6.1, VM-097).** Every routed tip is reserved in the
routing occupancy as its graph edge: junction to contact at
`contact_diameter_mm / 2`. Vertical pillars, angled branches, model-anchor
shafts and bottom connectors, small model pillars, stubs, tree trunks and
branches, and braces are all tested against those tips with the collision
audit's own rule (the two radii, no `support_clearance_mm`), so the router never
emits a pair the audit would report. A vertical blocked only by a tip is not a
density skip; the contact tries its branches and anchor instead
(`plate.blocked_by = existing_tip`, `anchor.why = existing_tip`). Each new tip
is also tested against every shaft and tip routed before it; since the tip's
column is fixed by the contact, no other plate or anchor route moves it, so a
face-sampled contact fails as `tip_blocked` and a mandatory one goes to the stub
phase. There, after a stub into material and a join onto another stub or tip, a
mandatory contact may **hang from a routed shaft beside it**: an angled tip from
a point on that shaft's axis, below the contact, rising at least
`pillar_angle_deg`, whose free length beyond the shaft's surface lies between
`min_tip_length_mm` and `tip_length_mm`. It must miss the model beyond the
contact, every other shaft and tip. The shaft's edge is split at a `junction`
node (`tip_joint<n>`), so the graph records the join; `tips_joined_to_supports`
counts them and they are counted as `routing.branched`. The tip's own shaft and
tip form one group, so a tip hanging from a shaft may start where that shaft's
own tip begins. The whole cone is not reserved: a neighbour grazing a tip's wide
base fuses two supports, which the audit does not report either, and reserving
the cone rejected routes that both the previous release and the audit accept.

**Stubs (0.6.1).** Island births, manual contacts and correction contacts are
never dropped, so when every route above fails for one of them, it gets a stub
after all other contacts have routed, lowest first. The stub is one rod of
`contact_diameter_mm` into the nearest material printed before the contact:
analysis cells within `max(2 * min_tip_length_mm, two cell diagonals)` (just
`min_tip_length_mm` with no bottom connector) whose column is solid on a layer
below the contact's; the contact's own column wins a tie. It is the hull of
three horizontal discs -- at the target cell sunk
`max(model_anchor_penetration_mm, penetration_mm)` into that material (the run
must be that deep), at the contact, and `penetration_mm` above it. Horizontal
caps matter: a tilted round cylinder's lowest layer is a sliver at one side of
its end cap, which can sit outside the wall and print as a new island. A stub
is tested against routed shafts and tips for overlap without
`support_clearance_mm`: it is shorter than a tip and fused to the part along
its length, and islands on one stepped edge can sit 0.15–0.2 mm apart. When a
stub would overlap an earlier stub or a routed tip it joins that support on its
axis, below the contact, at a `junction` node that splits the joined edge, and
the collision audit treats edges touching one connected cluster of `model_stub`
edges as joined. `allow_part_to_part` gates stubs like any model anchor.
The geometry that needs them is a slightly overhanging wall meeting a sloped
face at an edge not aligned with the pixel grid: the raster leaves one-pixel
islands that touch the layer below only at a corner, with material a fraction
of a millimetre below or beside them, so a tip's base would already be inside
the part and no anchor gap fits.

When a model anchor is available, `allow_part_to_part` (default on) gates it.
An anchor may land on a slope up to 60°: material that rises from the landing
point no faster than that is the surface the anchor embeds in, as a tip does,
while anything steeper within the tapered connector's reach is a wall. With the
default avoidance of `1`, the router keeps the historical plate-first choice;
at `0`, model and plate candidates compete by total centerline length. Values
between them require the model route to be shorter by the configured ratio.
Contacts blocked by this policy are counted separately, while contacts with no
permitted route remain failures and retain their export gate.

Ordinary model routes reserve a separate bottom cone or cylinder using
`model_anchor_length_mm` (default 2 mm) with matching diameter and penetration
defaults. That length and `min_tip_length_mm` must both fit; only the top tip
shortens. Part-to-part is point-to-point (balls both ends); `_fit_anchor_tips`
keeps short gaps from swelling to `pillar_diameter_mm`. A small collar buried
inside both adjoining solids joins the new bottom in volume without changing
its outer dimensions. Zero bottom length retains the direct attachment. New
bottom footprints are checked conservatively on the existing columns, and
central column depth checks prevent extending through the lower material run.

`small_pillar_mode="middle"` keeps the thin-middle rule above. In `"model"`
mode, an eligible short gap instead gets one complete connector between model
surfaces; `small_pillar_max_length_mm` limits the whole gap and zero disables
selection. `support_segments.small_model_pillar` builds a single closed mesh
with a cylindrical shaft and either conical buried ends or cylindrical
extensions. Each end has its own depth. Both central-column penetrations and
the complete shaft envelope must fit the model lattice. A rejected candidate
retains the route failure unless an available plate route can be used.
`small_model_pillars` counts this distinct geometry; `small_pillar` and
`model_anchor` metrics state dimensions, selection basis, and sampled limits.

Braces use `brace_diameter_mm` when set, otherwise the smaller radius of the
two pillars, and only connect neighbours within `brace_max_distance_mm` (zero
derives `1.5 * spacing_mm`). Before adding a candidate, `_brace_clear` samples
the analysis grid through the strut's capsule, including clearance and the
layers it spans. Occupied columns reject the candidate and increment
`braces_collision_rejected`; this bounded grid check is geometric evidence, not
a proof of mechanical strength. The 20,000-candidate cap counts rejected as
well as emitted braces (`brace_candidates_examined`, `braces_capped`), and an
interval too small to advance the floating-point height fails explicitly.

`build_base` decides what every routed foot lands on. `grid` (default) is the
porous lattice. `plate` retains the legacy `raft_from_feet` geometry
bit-for-bit. `none` unions
actual 24-sided bare-foot sections and removes overlap from its measured
area; `nominal_disc_area_mm2` preserves the ideal pi-sum for comparison.
`pad` emits circular per-foot pads. `skate` emits a capsule whose total
length includes its rounded ends; zero length derives a circle of the touch
diameter. `base_edge_slope_deg` shapes the outer wall of that capsule like
every other base (see below); slope `0` keeps the vertical capsule.
`skeleton` emits rounded pads and one deterministic Euclidean
minimum-spanning tree edge between each pair of connected feet. `grid` adds
the same tree, orthogonal strips clipped to the expanded rotated foot hull,
and a perimeter rim, leaving vertical openings. `hex` replaces those strips
with a honeycomb: hexagonal openings on the triangular lattice whose six
neighbours are all `base_cell_size_mm` apart, so pitch means the same
center-to-center distance for both lattices, and each opening is a hexagon of
flat-to-flat `base_cell_size_mm - base_strut_width_mm`. Lattice pitch is
`base_cell_size_mm` center-to-center; rotation affects the local lattice and
the layout is centered on the hull in rotated coordinates.

`triangle` emits the rounded pads, every edge in the lexicographically ordered
Delaunay triangulation, and a perimeter rim, leaving open triangular bays.
Degenerate foot sets with fewer than three unique points or collinear points
fall back to the deterministic minimum-spanning tree, so they remain one
connected base without inventing a zero-area triangle.

At equal pitch and wall width the two lattices open the same fraction of their
frame -- `((pitch - width) / pitch)^2` for both, because the honeycomb's 15.5%
higher cell density exactly cancels its 13.4% smaller cells. Choosing `hex`
over `grid` changes wall orientation and cell shape, not resin. Prefer `grid`
when less resin and less suction matter; keep `plate` when a solid slab is
required.

`plate` is the convex `raft_from_feet` slab of `raft_thickness_mm` (default
1 mm). Its outer rim follows `base_edge_slope_deg` like every other base. At `0`
the wall is vertical with the legacy top bevel of `min(0.25, thickness/4)` mm,
bit-for-bit as before. There is no separate raft-slope key (`raft_slope_deg`,
the plate's old from-plate slope, was merged into `base_edge_slope_deg` in
schema 2).

`base_edge_slope_deg` is one signed angle measured from vertical that shapes
the outer perimeter of every added base, `plate` included (`none` has no base,
so the key is unused there):

- **Negative (default -30): an undercut pry lip.** The top keeps the footprint
  the settings define and the bottom shrinks, so a scraper gets under the base
  to pry the print off the plate. The lip is `thickness * tan(|angle|)`: 0.577
  mm on a 1 mm base at -30. Only the *outer perimeter* is undercut: the outside
  contour of each connected piece (a pad, a skate, the plate hull, the lattice
  rim, a skeleton's struts). The openings of a lattice and the inner sides of its
  struts stay vertical; the hole outlines are identical on every printed layer.
  Layer `i` of `n` carries the outer contour pulled in by
  `lip * (n - 1 - i) / (n - 1)`, so the first layer is `lip` inside the top
  layer's outline and the top layer is the footprint itself.
- **Positive: a chamfer**, widest at the plate. The whole footprint is inset by
  `index * step * tan(angle)` on layer `index`; this is the old from-plate
  slope `theta` converted as `90 - theta`, with identical geometry.
- **0: a vertical wall.**

The slope is quantised to whole printed layers at the resolved
`process.layer_height_mm`, not a smooth ramp: a smooth cone in the STL would be
resampled to those same steps at slice time, so the emitted geometry is what
the machine can make and `edge_steps`, `edge_step_mm`, `edge_lip_mm` (or
`edge_setback_mm` for a chamfer) say exactly what was emitted. Positive-slope
bands are each extruded from the plate rather than from their own step, because
bands stacked face-to-face union into a solid that decomposes into several
bodies once they are thin; overlap, not contact, is what makes a union
connected. Undercut layers are slabs one layer thick that run 10% of a layer
(`SLAB_OVERLAP`) into the wider layer above, for the same reason. A base one layer
thick has no room for either shape and records `edge_note`. A chamfer that
consumes the footprint before reaching the configured thickness, or an undercut
that removes it, fails with the height it reached rather than emitting a short
base. The valid range is `-60 <= angle < 90`.

**Minimum foot.** An undercut thins the perimeter where it touches the plate. If
a perimeter strut or pad would end up narrower than `support.base_min_foot_mm`
there, the outer edge is grown outward (the *top* gets bigger) until the foot
keeps that width. `base_min_foot_mm = 0` derives it: half the strut width for
`skeleton`, `grid`, `hex` and `triangle`, half the pad touch diameter for `pad`,
`skate` and `plate`. The growth is the nominal width rule from
`geometry.foot_growth_mm`: a lattice rim (undercut on one side) grows by
`minimum + lip - width`, skeleton struts and pads (undercut on both sides) by
`(minimum + 2 * lip - width) / 2`, measured across polygon flats. The record
carries `min_foot_mm`, `min_foot_basis`, `min_foot_expansion_mm`,
`min_foot_satisfied` (false only when the plate edge stopped the growth) and
`top_area_mm2`. `contact_area_mm2` is the plate contact (the smaller bottom
outline). Two neighbouring pads that merge can leave a neck narrower than the
minimum; the rule governs struts and pads, not necks.

**Plate fit.** Edge clearance, `_fit_pad` and `_autofit_to_envelope` act on the
widest outline, the top. A pad is cut flat at the limit before extrusion, and an
undercut outline (grown by the minimum foot, if that applied) is cut back to the
limit in 2D *before* the layers are stacked, so the lip survives on the cut
side. `_reserve` adds the nominal growth so the placement reserve still covers
the base. The brace base feet build their pads through the same `build_base`
call with the same settings.

Every strategy records the emitted footprint area, convex envelope, open area
and open fraction, connected components, volume and removal description.
These establish geometry only: adhesion, removal force and print stability
require physical calibration. Geometry work checks cancellation and emits no
partial base. It refuses more than 8192 unique feet or 2048 candidate grid
lines with `base_complexity`.

In the model-anchor case, if the gap between the contact and the material below
it exceeds `tip_length_mm` the tip is a full-length cone with a cylindrical
pillar section above it, as before. If the gap is between `min_tip_length_mm`
and `tip_length_mm`, the tip cone spans the whole gap instead and no cylindrical
pillar section is emitted; `contacts_with_shortened_tip` and `min_tip_used_mm`
in the support plan's metrics record how many contacts used this and the
shortest tip actually used. A gap shorter than `min_tip_length_mm` is still an
unroutable contact.

This exists because, measured on the three float-valve parts (`reports/plan2/routing-summary.md`),
roughly half of every part's requested contacts failed to route before it, on
both the exact and raster assembly paths: the blocked contacts sat 1.39–1.48 mm
above the material below them, close enough to need a support but too far for
the router's old full-tip-only anchor. Routed counts: nut 110→195 of 229, cover
389→722 of 773, body 516→994 of 1,085. `scripts/routing_probe.py` reproduces
`route_contacts`'s own decision sequence contact by contact and records the
quantity that decided each one; its routed/failed counts match the router
exactly, and it exports nothing and changes nothing.

Widening the branch search from 8 to 64 candidates recovered **zero** of the
remaining failures on all three parts -- that was measured, not assumed, so
search breadth is ruled out as their cause. The remaining failures (nut 34,
cover 51, body 91) are a single different class: the contact lands in a column
the 0.15 mm analysis grid reports as solid at that layer, so there is neither a
vertical route nor material below to anchor on.

Asked again on the printer's own lattice
(`scripts/routing_probe.py --exact-attachment`), every one of those contacts is
already attached: all 34 of the nut's, all 91 of the body's and 50 of the
cover's 51 have occupied material within their own 3x3 pixel neighbourhood one
layer below, a 0.054 mm window. The own-pixel count varies widely between parts
(9, 54, 37) because the samples sit on near-vertical walls and fall on either
side of the surface boundary; the 3x3 count does not. Occupied material one
layer below is the same attachment `raster_connectivity` certifies, and that
check passes on all three parts, so these are not islands. What is unresolved is
mechanical -- whether a face attached along its length still sags --- and
`downward_contacts` selects on face angle alone, which cannot tell that apart
from a free-floating overhang. No sample is dropped on this evidence.

A routed contact is a geometric route, not a proof that the pillar holds or
that it can be removed. Support mechanics remain uncalibrated by this change,
and the float-valve parts still fail validation.

Two checks measure the result geometrically:

- `support_coverage` -- the distance from every sampled downward face to its
  nearest contact, against `max_contact_gap_mm`. Exceeding it fails and blocks
  an export. The downward faces are sampled even when automatic selection is
  off, because a manual-only run is exactly when an overhang gets missed.
- `support_anchor_load` -- the downward area assigned to each contact by nearest
  point, against `max_contact_load_mm2`. Exceeding it warns rather than fails: a
  share of area is not a strength result.

Slenderness, span and bracing remain mechanical heuristics keyed to configured
limits. None of them has been calibrated against a real print.

## Repair

Conservative ingestion tries an exact vertex weld and a Manifold solid.
Geometric rejection selects the reported raster assembly path by default;
`assembly.union="exact"` keeps that rejection fatal. Explicit `repair=none`
skips conversion and goes directly to raster assembly.

Aggressive repair is opt-in native voxel repair: nonzero-winding slices fill an
occupancy grid, and an additive well-composedness pass makes its boundary
manifold. Half a voxel diagonal describes only a quantisation scale, so the
result is checked against the original surface **in both directions** using BVH
nearest-surface queries with adaptive triangle subdivision. Distance to a closed
set is 1-Lipschitz, so a triangle's center distance plus its covering radius
bounds every point on it. Passing requires every covering bound within the
configured limit. Failure to certify rejects the repair; the pitch and the
deviation limit are never relaxed to make a mesh work.

### Removing tiny shells and draining chambers

Two opt-in steps (VM-152) run after the repair above, in `repair.prepare_repaired_model`, on the model in print orientation and before hollowing and support planning. Both work on connected shells found by welding exact vertex coordinates; a shell's signed volume (sum of `v0 . (v1 x v2) / 6`) is positive for an outer surface and negative for a chamber's inward-facing surface.

**Tiny shells** (`repair.remove_tiny_features`). Positive shells other than the largest are dropped when their volume is below `repair.tiny_feature_max_volume_mm3` and, when `repair.tiny_feature_max_extent_mm` is positive, their longest bounding-box side is within it. The solid is rebuilt from what is left, and each removal (centroid, volume, extent, triangle count) goes into the report.

**Drain and vent holes** (`repair.auto_drain_holes`). Each negative shell is a sealed chamber. The drain starts at the chamber's lowest point (the mean of its vertices at minimum z) and the vent at its highest. For each, candidate directions fan out from straight down (or up) in 15 degree rings of eight azimuths up to `repair.drain_max_angle_deg`; downward drains therefore never run level or uphill, so no resin pools under the hole. A Moller-Trumbore ray cast against the model finds, for each candidate, the wall length to the first exit through an outer shell, and notes any other chamber crossed on the way. Candidates are ranked by: blocked (a keep-out region on the path, or blocked paint within two hole diameters of the exit), crosses another chamber, shortest wall length, smallest angle. The best one is cut with a cylinder through Manifold. A drain is accepted only if re-analysis shows one chamber fewer; otherwise the next candidate is tried. If every candidate is blocked, the best blocked one is used and the hole is marked `blocked_fallback`. No viable path raises `auto_drain_failed`. Drilling runs before hollowing, so a hollow-created cavity is drained by hollowing's own holes and nothing is drilled twice, and before supports are planned, so supports are routed against the drilled surface. Without an exact solid (`repair.aggressiveness = none`, or a rejected conversion) the step builds one from the triangles and fails with a structured error if it cannot, rather than skipping silently.

## What none of this establishes

Every number above is geometric. Exposure, adhesion, peel force, pillar strength,
removability and print duration require calibration against real prints on the
actual machine, and none has been done. `PrintTime` stays zero unless a caller
supplies a measured estimate.


## Surface peel-risk advisory

`peel_risk` complements enclosed-void and drainage checks. It groups full-resolution
STL triangles whose oriented normals lie within `peel.max_angle_deg` of downward,
using exact shared edges; touching at a vertex does not join regions. Each region
has surface and projected area, bounds and a physical layer span. Regions whose
projected area reaches `peel.area_threshold_mm2` produce an advisory warning.
This can identify a broad flat underside even when drainage passes.

The score is a dimensionless, uncalibrated heuristic: projected area divided by
the threshold, multiplied by one plus nonnegative area-weighted mean Z divided by machine
build height, multiplied by active lift speed divided by
`peel.reference_lift_speed`. Bottom and normal lift stages are selected from the
region's physical layer span; only stages with positive travel contribute.
Speeds retain the profile's native field units. No conversion to physical force,
failure probability, or a verified Mars tilt-release model is claimed. The
reference speed and screening thresholds are starting assumptions, not a
measured safe process. A zero speed does not suppress the geometric warning.

This check assumes consistent triangle winding and shared vertices. It does not
repair open, overlapping, duplicated or nonmanifold surfaces, and independent
mesh/raster checks remain authoritative for those defects. Summed projected
surface area is not an instantaneous peel contact area. Region details are
bounded while aggregate counts and maxima include the complete scan; resource
failure reports `not_run`, never an implicit pass. No geometry, vent holes,
orientation or printer motion is changed by this advisory.

Reopened STL validation (including prepare and editor exports) and STL-to-GOO
source validation run this check. Standalone GOO verification has masks rather
than oriented surface triangles and explicitly records that the surface check
was not run; its raster checks cannot substitute for this evidence.


### Contact zone, tilt and slide

Since 0.7.2 a support touches the model only at its contact. `tip_zone.py` gives every
contact and model anchor one **zone sphere**: the part of the tip that is necessarily closer than
`support.support_clearance_mm` to the surface around the contact. For a tip of contact radius
`r0` and cone half-angle `a` hanging below a surface sloped `s` from horizontal, the cone's side
reaches the clearance `c` at the depth `h* = (c / cos s + r0 tan s) / (1 - tan a tan s)`; the zone
radius is the larger of `hypot(h*, r(h*)) + c` and the buried part `hypot(penetration, r0)`,
plus half a lattice-cell diagonal, capped at `penetration + tip_length / 2` (or the flat-surface
zone where that is larger). The slope is estimated from the model's column runs around the
contact (a least-squares plane through the nearest run boundaries). The arithmetic is plain
float math in a fixed order (VM-137).

Outside its zone every support element keeps `support.support_clearance_mm` from the model: the
tip cone (tested as stepped capsules), the pillar, branches, braces, trunks and the body of
intentional stub and anchor welds. 0.7.1 tested pillars at clearance 0, exempted seven spheres
along the tip column and never tested the cone, which is how supports fused into the half skull.
A weld refused for clearance is counted as `stub_refused_clearance`.

The router tests clearance on the column lattice, which can show the surface up to about
0.07 mm farther than it is (0.15 mm cells, 0.05 mm layers), so every model-facing test adds
`lattice_margin_mm` (`hypot(hypot(pitch, pitch / 2) - half diagonal, layer / 2)`) and the zones
are sized for the clearance plus that margin. Zone material is excused only where the support
is in a zone that owns it: the parts of an element's axis outside its own zones (the contact
zone for a tip, the landing zone for a model anchor's bottom connector) keep the clearance from
all material, as the audit attributes them. A contact or foot placed on a lattice run boundary
lies inside the fitted surface by `SurfaceFit.offset_mm`, and its zone grows by that. Cell boxes
plus the margin overshoot a convex surface (on a sphere with 0.2 mm layers they refused vertical
tips with 0.15-0.2 mm to spare), so when the lattice refuses a tip or connector cone, an exact
test of the cone's axis against the model's triangles (float64, binned by `TriangleIndex`)
decides. Shafts and branches stay on the lattice; a model feature narrower than a cell can come
closer than the clearance there (on the half skull, a sliver under 0.05 mm wide at the seating
plane came within 0.196 mm of one branch elbow), though the audit still finds no intrusion.

When a contact's support collides, the router recovers in this order:

1. **Tilt.** The tip leans away from the cells it hit, at 10 degrees, then 20, then
   `support.tip_tilt_max_deg` (30 by default; `0` disables the tilt). A leaning tip is buried
   along its own axis so it still reaches the contact on its own layer.
2. **Slide.** An automatic or island contact that still fails moves along the surface on rings at
   0.25, 0.5, 0.75 and 1 times `support.contact_shift_radius_mm` (1.0 mm by default; `0`
   disables the slide), 8 azimuths per ring, and lands on the nearest underside. Candidates are
   screened first with the test that queued the contact (zone and cone clearance of a straight tip,
   the ball fit) using column-field lookups only; the full route runs on the survivors, and on
   the rest only if none routes, so a slide prefers a straight tip anywhere in the radius over a
   nearer tilted one. A slid island contact may rise at most one layer. Manual contacts only tilt;
   they are never moved.
3. **Report.** What still fails is an unroutable contact with reason `support_clearance`
   (never overriding a keep-out or forbid reason).

`metrics` gains `contacts_tilted`, `contacts_shifted`, `shift_mm_max` and
`clearance_refusals_by_kind`; contact and model-anchor graph nodes carry their zone radius, tilt
and original position. A mandatory contact beside an existing pillar no longer gets a second,
overlapping pillar. The route lattice is priced against the memory budget before its distance
transform and coarsened 1.5x once when it does not fit.

### Per-layer support intrusion audit

`intrusion.py` (with `native/intrusion.cpp`) audits the plate that is actually sliced. On the
reslice stream, for every layer above the raft, the support group is rasterized on its own
worker over the model's window and ANDed with the model mask that the group tap already has;
each contact's and anchor's zone disk at that height is removed, and only that zone's own tip is
excused. The pieces are labelled per layer, merged across consecutive layers into 3D components,
and components under 2 pixels are ignored. Each component is attributed to the graph edge it
lies on (a k-d tree over points sampled along every edge, then the exact segment distance) and
through it to its tree and contacts. It replaces the 0.7.1 audit, which intersected exact solids
(skipped past 256 solids), returned early on a plate with no exact part solid and excused
anything within about 2.7 mm of any contact. It always runs, a stored-supports `reslice` gets the
same audit standalone, and on a 4989-solid plate it adds 11 % to the reslice; its worker took 11.0 s of the ear
slab's 6:14 reslice and 20.1 s of the half skull's 10:13.

If intrusions remain and `support.intrusion_repair` is on, `prepare` routes the offending
contacts again on the routed state it kept (rebuilt when memory did not allow keeping it) with
each intrusion's box as an extra obstacle (`IncrementalPlanner.reroute`). When that fails, or
`--exclude-trees` is in use (a new routing would renumber the trees it names), the offending
trees are dropped instead. The plate is then assembled, resliced and audited exactly once more;
what remains is reported, not repaired again. The report records `rerouted`, `dropped`,
`dropped_trees` and `remaining`, a `support_intrusion_repaired` warning lists them, and what is
left fails as `support_model_intrusion`.

### Contour, face and boundary contacts

Face sampling is the default: `downward_contacts` places a centroid on every
downward face shallower than `overhang_angle_deg`, and a lattice on faces
wider than `spacing_mm`. That is the face-support type.

`support.contour_supports` adds samples along edges that belong to only one
downward face -- the outer perimeter of an overhang cluster. Interior shared
edges are skipped.

`support.boundary_supports` adds samples along open mesh boundary edges that
sit above the plate (`z >= 0.2` mm). Closed solids have no open boundary, so
they gain nothing. This is the crop-cut case: a segmented surface whose
boundary is a cut plane still needs contacts along that rim.

Both flags default off. They change where automatic contacts are proposed;
routing, coverage and the whole-plate collision field are unchanged.

Per-object `overrides.support` on an added model samples that part with the
overlay (spacing, pillar diameter, contour flags) and then routes on the
shared field. Geometry keys in the overlay become per-contact parameters for
contacts that came from that part.

### Tree supports

`support.tree_supports` groups nearby plate routes into a shared trunk. The
trunk junction is lowered so every branch rises at least `pillar_angle_deg`
from horizontal. The trunk's radius is
`max(trunk_diameter_mm / 2, the thickest branch radius)`, so a thicker trunk
carries thinner branches and a smaller setting is raised to the branches; the
`tree_trunk` edge, the trunk solid, its top sphere, its foot radius (which the
base sizes from) and the brace candidate all carry that radius. Trunk and
branch capsules include their emitted radii plus `support_clearance_mm` when
checking the model field, the other contacts' vertical runs and the trees
already accepted, and the tree is also tested with clearance against every
other routed shaft in the occupancy index (angled branches, model anchors,
stubs); only its members' own reserved verticals, which the tree replaces, are
exempt. Insufficient height or an obstructed capsule keeps the original
independent routes, and `tree.fallbacks` counts those contacts by reason
(`trunk_too_short`, `trunk_outside_field`, `trunk_hits_model`,
`branch_hits_model`, `hits_support`, or `trunk_diameter` when a trunk only as
thick as its branches would have fitted; `trunk_limited_clusters` counts those
clusters). The exported support graph records the actual shared foot, trunk and
branches. These are conservative analysis-grid checks, not a calibrated
strength result.

## Island correction passes

`island_guard.route_without_islands` is one loop shared by `pipeline.prepare`
and the editor's Compute attachments: route contacts, assemble, scan the
assembly for islands, and -- if the scan finds any -- feed their positions back
in as extra contacts and route again. Both callers go through this same
function, so a plate prepared from the command line and the identical plate
routed in the editor cannot land on different attachments.

The first pass and the last pass always scan the whole build. A pass in
between scans only a padded crop around the pillars the previous pass just
added, because relabeling the entire panel on every pass is far more raster
work than a targeted correction needs. A cropped scan cannot tell a
component that is genuinely small and unsupported from one that simply runs
off the edge of the crop -- both look identical to a scan that cannot see
past that edge -- so any island component that touches the crop boundary is
discarded as unknown rather than counted. This is what makes the cropped
scan usable at all, and exactly why it is never allowed to be the final
word: the verdict (`islands_remaining`, `resolved`) always comes from a full
scan. If a cropped pass happens to find nothing, one more whole-build scan
confirms that before the loop reports success, rather than trusting a scan
that only looked at part of the geometry.

Island positions are compared at the contact-key resolution (rounded to a
micrometre): two scans of one island differ in float noise when a crop moves the
grid origin, and comparing them exactly added and routed the same island once
per pass.

The loop stops early, before `max_passes`, the moment a pass makes no
progress -- its island count (compared against the last scan of the same
kind, local or full, since the two are not directly comparable) does not
improve on the one before it. When that happens with islands still present,
the result reports `stopped: 'no_progress'` (or `'max_passes'` if the cap
was reached first) and `islands_remaining` with the actual count and
positions, rather than being presented as a routing that worked. Each pass
routes and assembles again (in `prepare`, only the new contacts are routed;
see below), so `support.max_island_passes` (default 5, range 1-10) is a time
limit as much as a policy; `prepare`'s `--max-passes` overrides it for that
run.

### Which islands are corrected, and which decisions win

Three things changed in 0.6.2.

**The scan no longer truncates.** `analyze_layers` keeps 128 diagnostics unless
told otherwise, and the island positions come from those diagnostics, so each
pass could add at most 128 contacts however many islands the count reported.
The island scan now keeps up to 4000 (`MAX_FEEDBACK`). An island that the cap
did not name cannot be sized, so it counts as actionable rather than being
waved through.

**Thresholds.** `island_guard.is_actionable` decides from the island's area and
height. With `support.island_min_area_mm2` and `support.island_near_base_mm`
both 0, every island is actionable (the 0.6.1 rule). Otherwise an island is
actionable when its area is at least `island_min_area_mm2`, or when it lies
within `island_near_base_mm` of the lowest model point and its area is at least
`island_near_base_area_mm2`. A speck inside an organic surface is a pixel of
grid noise; the same speck at the base can still fail a print. The rest are
counted as `non_actionable` and listed in the residual.

**Vetoes.** The loop calls the planner with the user's contacts and the contacts
it added itself; the planner (`supports._screen_island_births`) may veto the
latter:

| Rule | Effect | Reported as |
| --- | --- | --- |
| A birth within the removal radius of a removed contact | Dropped. A removal is a decision; the island it leaves is for the user to see. | `islands_left_by_removal` |
| A birth inside a painted blocker or a contact keep-out | Follows `support.island_policy_in_blocked`: `support` keeps it, `fine_tip` keeps it with the smallest tip, `skip` drops it. | `islands_in_blocked`, `islands_skipped_in_blocked`, `fine_tip_contacts` |
| A manual contact or an enforcer | Never vetoed. | |

A vetoed island is still in every scan, so the count cannot reach zero and the
loop stops on the no-progress rule; the vetoed island is listed with its area
rather than counted as a failure of the loop.

**Convergence.** With `support.island_until_converged` the loop may use all
`max_island_passes` and stops early when the actionable count is 0 or has not
fallen for two passes in a row (patience 2); otherwise one pass without
improvement ends it. The result is under `report['islands']`: `residual`
(`actionable`, `non_actionable`, up to 20 examples), the thresholds, the number
of passes and the reason the loop stopped.

### Adding island contacts to the routed plate

Up to 0.6.4 every pass routed every contact again, although a pass adds a few
contacts to thousands (VM-140). With `support.island_incremental` (default
on), `prepare` keeps the first pass's routing open: `supports.SupportRouter`
holds the state `route_contacts` used to keep in the closure of one call, and
files everything each contact emitted (solids, graph nodes and edges, shaft,
tip and trunk capsules, report entries and counts) under that contact. A pass
after the first then calls `IncrementalPlanner.extend` with its new contacts:

1. The new contacts are screened as contact selection screens island
   contacts: removed contacts and blocked regions veto them as before.
2. An automatic contact within half a spacing of a new one is removed with
   its support. That is the rule contact thinning applies around a mandatory
   contact, and the new contact sits where the island was born.
3. Each new contact is routed before the supports around it that a full
   routing would place after it: every contact except raster island births
   and earlier island contacts, whose vertical, elbow or neighbour branch
   stays put (one they got from the plate levels or a stub does not, since
   those come after every simple route). Those supports are set aside while
   the new contact's vertical, elbow or neighbour branch is chosen. If it
   gets one, the set-aside supports within clearance of it are removed and
   routed again through the whole hierarchy; the rest go back untouched.
   Otherwise the new contact is routed with every support in place.
4. A moved support may in turn move supports later in contact order, up to
   `ISLAND_CASCADE_DEPTH` (2) levels; beyond that it is routed with every
   support in place.
5. Contacts that hang from another support (a neighbour branch, a trunk
   join, a joined tip or stub) move with their host. Taking a hanging
   contact out leaves the junction it split on the host's shaft.
6. New contacts the simple routes do not reach go to the plate levels on a
   lattice built for them, then to stubs, as in a full routing.

Trees, braces, the base and the report are then built again from the routed
state, on copies, so the next pass can add to it. Bracing is a greedy pass
over every pillar whose order and pattern couple neighbours, so it cannot be
repaired locally; and an island scan does not need it, since braces keep clear
of the model and join only supports (VM-143). With
`support.island_defer_bracing` (default on) the incremental passes build the
plan without braces (`braces_deferred`), and `route_without_islands` braces the
final routed state once (`SupportRouter.finish`, `IncrementalPlanner.finish_bracing`)
before the last scan, which then reads the braced plan: it is a full scan marked
`braced` (`stopped: confirmation`), and `islands.routing` records
`bracing_seconds`. The result is the plan one bracing of the final state gives,
the same as bracing after every pass. Every other support keeps
its route, except that with `support.unfence_plate_routes` the plate levels
may move simple routes as they do in a full routing (`moved_by_unfence`). The router checks its counts after each pass (contact nodes against
routed counts, no negative count, every provisional anchor accounted for); a
failed check or an error falls back to a full routing of that pass and is
listed in `islands.routing.fallbacks`. The first pass is the same plan a full
routing gives: tracking only reads.

Each pass record has `routing` (`mode`, contacts added, `removed_superfluous`,
`supports_moved`, `cascade_depth`, `moved_by_depth`, the moved and removed
positions, `seconds`), and `report['islands']['routing']` has the totals.
The editor's Compute attachments and `reslice` still route every pass in
full.

On the ear slab (`chitubox-mars5`, `last_resort`, mechanical class) the island
search took 732 s against 1043 s routing every pass in full, with 700 model
anchors against 712 and 65 residual islands against 61. Routing one new
contact takes well under a second there; a pass is now mostly bracing the
whole plate again (VM-143).

## Island truncation

`island_handling` (see [configuration.md](configuration.md#island-handling))
lets an island be removed from the exposed raster instead of supported. The
code is `island_truncation.py`; the guard, `prepare`, `slice`, `reslice` and
the editor all call it. Mode `off` never reaches it.

### Regions: births, roots and membership

`IslandTracker` is fed by `validation.analyze_layers` itself, one layer at a
time in layer order, so its labeling (4-connected components, nonzero is
material, `support.min_overlap_pixels`) is the validation's by construction.

- A component is *unsupported* when its overlap with the previous layer's
  *kept* material is below `min_overlap_pixels`. Kept material is every pixel
  that belongs to no region. While no region is open this is exactly the
  validation's `raster_island` verdict.
- An unsupported component that touches no pixel of an open region is a
  *birth*: it starts a new region (a *root*) at its first pixel, the position
  of its `raster_island` diagnostic.
- An unsupported component that touches open regions joins them; when it
  touches several they merge into the one with the smallest id (union-find),
  which keeps numbering deterministic.
- A supported component that touches a region's pixels marks that region as
  *merged*: it joins supported material there.
- A region *closes* on the first layer that holds none of its components.

Membership depends only on the geometry, never on a decision: a component
belongs to a region when it is unsupported with respect to the pixels of no
region. Removing a region therefore changes neither its own membership nor any
other's, and once every truncated region is gone no new island appears. That is
what lets one streaming pass collect the regions, the policy decide them, and a
second pass remove them, the way `VoidFill` replays filled voids.

Each region records its pixels per layer, its volume (pixels times pixel area
times layer height), its largest footprint (`max_area_mm2`) and its width, two
times the largest in-component Euclidean distance on any layer (computed per
tile of components, and skipped when a component's area cannot beat the
region's width so far). *Depth* is
`(close_layer - birth_layer) * layer_height` for a region that closes and is
merged. A region open at the end of the build, or one that never touches
supported material from above (a free-floating cone tip, a particle), has an
infinite depth, reported as `depth_mm: null`.

The pixels of a region are stored as one block of runs per layer, with the
region id as it was then, resolved through the union-find when read. Only
regions that could still be removed keep their runs: the policy gives the
tracker a test that is monotone in the depth so far and the volume
(`can_truncate`), and once it fails for a region its runs are dropped at the
next prune (every 32 layers). The stored runs are priced against the resource
budget at 20 bytes each.

### Decisions

`IslandPolicy` holds `island_handling` and the keepout context: blocked paint
(within half a support spacing of a blocked mark), keep-out meshes (where they
forbid contacts) and, with `removed_contacts_as_keepouts`, removed contacts
(within half a spacing). These are the tests island correction applies to an
island birth (`keepout.contact_blocked`). A region is *in a keepout* when every
one of its births is.

`classify` decides each finished region:

1. In a keepout: `in_keepout` (`auto` is `truncate` in `keepout` mode and
   `support` in `physical` mode). `truncate` removes the region when its depth
   is at most `keepout_max_depth_mm` (reason `keepout`); a deeper one is
   supported anyway with `keepout_override_tip`, and `override` is set.
   `support` and `fine_tip` support it with that tip, also as an override.
   With `keepout_override_anchors` (default true) the router also lets an
   override contact's model anchor or stub land on blocked paint or a
   keep-out mesh (`override_anchors_on_keepout` in the support metrics).
2. Otherwise, with `truncate_small`, a region at most `small_max_depth_mm`
   deep whose area and width are within `small_max_area_mm2` and
   `small_max_width_mm` (0 is no cap) is removed (reason `threshold`).
3. Everything else is supported.

`final` applies to a region still classed `support` after correction:
`remaining = truncate` removes it (reason `remaining`) unless its volume
exceeds `remaining_max_volume_mm3`, in which case it is kept with the flag
`over_volume_cap`; `keep` keeps it; `fail` marks it `fail`. A region that was an
override (supported despite its keepout) and still has no route is truncated up
to `keepout_fallback_max_volume_mm3` with the flag `keepout_fallback`; past that
it is kept with `over_volume_cap` and `keepout_unroutable`. Before the final
decision the guard spends up to `keepout_fallback_passes` extra full-scan passes
giving such a region contacts at its other birth positions (VM-150).

### Guard integration

With an active policy, `island_guard.route_without_islands` first scans the
model alone, standing on its own lowest layer, and classifies its regions
(`model_scan` in the report). Every scan of the assembly classifies again. A
decision-only tracker is used there, since the guard needs decisions and never
pixels. The decisions go into an `IslandScreen` that `plan_supports` reads
while it selects contacts: a raster birth matches by position, a column-field
birth by layer span and footprint. A truncate-class birth gets no contact
(`contacts_withheld`), and a birth in a support-class region is supported even
when it also lies in a truncate-class one. Only support-class islands count as
work: `islands_remaining`, `resolved` and the no-progress rule ignore
truncate-class ones. Mode `off` publishes no screen and routes exactly as
before.

### The final plan

`prepare` decides the plan that is printed on the reslice of the written STL:
`plan_truncation(final=True)` tracks, classifies, applies `final`, and keeps
the runs of the regions to remove. The validation then reads the same raster
through `TruncatingLayerStream`, after the union parity check (which compares
the file with the assembly) and before the resin tap (which counts printed
pixels). `slice` decides on its own raster with void fill first, because
filling a sealed void changes which components are islands; the written,
verified and validated pixels are the filled raster with the plan applied.
`reslice` decides again on the new raster: a plan is never carried from one
grid to another. A record flagged `pixels_unavailable` was decided `truncate`
but its runs had been dropped; it stays in the raster and shows in the
validation.

### Replay by seed

A saved plan (`TruncationPlan.to_dict`, in reports and projects) holds the
records and no pixels. Each region is identified by its *seed*: the
`[layer, row, column]` of its earliest birth pixel on the crop grid of the file
it was decided on. `replay_plan` tracks the same stream again with nothing
pruned, matches each region to a saved record by seed and gives it that
record's decision. A region no record names is listed as `support` with the
flag `not_in_saved_plan` and is not removed; a record that matches no region is
listed in `unmatched_seeds`. Since membership does not depend on decisions, the
same file yields the same regions and seeds, so a replay removes exactly the
pixels the original plan removed. `slice --truncation-plan` uses it to print
what `prepare` validated.

### Measured

These measurements use mode `keepout` with the anatomical class defaults, and
the same flags as the 0.6.5 runs:

- **Ear slab** at 0.05 mm:
  - 453 regions truncated (397 threshold, 50 keep-out, 6 remaining), 4.07 mm³
    in all;
  - 1 painted keep-out island of 2.09 mm³ kept over the volume cap (VM-150);
  - `verify` finds 1 island, against 217 (19 actionable) with 0.6.5;
  - routing needs fewer contacts: 1569 routed and 30 failed, against 1753 and
    95.
- **Half skull** at 0.05 mm:
  - about 900 regions truncated per side, 12 mm³ in all (under 0.015 % of the
    resin);
  - no island left (on L with a 4 mm³ cap; 1 with the default), against 693
    (36 actionable) with 0.6.5 on L.

`prepare` takes a few minutes longer for the classification scan.
`reslice` times vary with machine load: 10 against 12 min on the slab, and 20
against 15 min on L.
`reports/releases/v0.6.6.md` has the tables.

## Multi-segment plate routing

When the model anchor policy is `last_resort` or `forbid`, a contact that neither
a vertical pillar nor a single elbow reaches is *deferred*: it is searched only
after every simple route is placed (`support_routing.py`,
`supports.route_contacts`). What it holds until then depends on the policy.

- Under `last_resort` the contact first gets the model anchor `allow` would give
  it, decided at the same point in contact order against the same supports. It
  is emitted at once as a *provisional* anchor, so its tip, shaft and bottom
  connector are in place and later routes keep out of them. A plate route,
  trunk link or unfenced route (below) replaces it only after that route passes
  the full-resolution check; otherwise the anchor stays. So `last_resort` never
  leaves a contact unroutable that `allow` would anchor (with the default
  `part_to_part_avoidance` of 1). `anchorable_but_unroutable` counts any that
  end otherwise and is 0 by construction; `plate_routing` reports
  `anchors_reserved`, `anchors_released` and `anchors_kept`.
- A deferred contact with no anchor that fits reserves nothing, since more
  supports only take room away.
- Under `forbid` there is no anchor to fall back on, so the plate tip is
  reserved.

A plate route or trunk link needs the full plate tip, from one `tip_length_mm`
below the contact. The provisional anchor's top tip can be shorter: in a gap to
the material below, the plate tip would reach into that material and block the
neighbours there (VM-130). So the full tip is checked when the route is about to
be emitted, and if a support routed since then crosses it, the contact keeps its
anchor; the anchor's `level_failures` then read `tip: plate_tip_blocked`, and
`plate_routing.plate_tip_blocked` counts them. On the lattice, the nodes that
only the contact's own provisional anchor blocks count as part of its own tip
zone, so the anchor does not block its own plate route.

**The grid.** `RouteLattice` builds a coarse 3-D lattice of cell size
`support.route_grid_mm` (default 0.4 mm) over the placed model, reaching 12 mm
past the column field and clipped to the build area minus `edge_clearance_mm`
minus the pillar radius: the plate fit refuses any part of the union in the
edge-clearance band, at every height. Occupancy comes from the
column field's solid runs. A Euclidean distance transform gives each cell its
clearance from the model, with Z squashed (by `1 / (1 + tan a)`, between 0.3 and
1) because the full-resolution shaft check tests the whole height an inclined
shaft spans, so a 45 degree segment needs about twice the clearance below a
ledge as beside it. A cell is free when its clearance is at least the pillar
radius plus `support_clearance_mm`. Supports already routed, and keep-out
regions that block routes, are removed from the free cells.

**Moves and cost.** Moves are monotone downward: sixteen lateral directions (every
primitive offset within two cells), each at its shallowest drop that keeps the
route angle (`min_route_angle_deg`, or `pillar_angle_deg` when 0) from
horizontal and at twice its reach, plus a vertical step, so every segment is
printable without support of its own. A move costs its length times
`1 + 0.25 / clearance` at the cell it ends in, which keeps a route off a surface
it would mark or fuse to without letting a long route beat a short one. A
cost-to-go table from every free cell to the plate is computed once; A* then
runs almost straight down it.

**Limits.** The path is pulled tight into straight segments and bends are counted
after that, because a lattice staircase is one line once simplified. A path with
more than `max_route_bends` bends is searched again with a penalty of six cells
per direction change and a 1.5 heuristic inflation; if it still has too many,
the contact fails with `too_many_bends`. A path longer than
`max_route_length_factor` times the vertical drop fails `too_long`; a search that
expands `route_node_budget` cells fails `budget`; a start or foot outside the
printable area fails `out_of_lcd`; a start with no free cell below fails
`blocked_by_model`. A foot or elbow counts as inside only when its whole pillar
is (the lattice clip above), and verification checks every route point again
with the contact's own pillar radius. Raft autofit never
trims a foot circle, so a foot whose centre is inside but whose pillar crosses
the edge clearance would make the plate fit fail with `no_feasible_placement`.

**Vertical feet.** A lattice path may reach the plate on a diagonal move. The
cylinder of an inclined last leg ends in a tilted disc that dips up to the
pillar radius below z = 0, so the union would leave the build volume
(`no_feasible_placement`). `plant_foot` cuts that leg where it is one pillar
radius above the plate and drops a vertical foot from there, before the
full-resolution check, so the check sees the geometry that is built. The extra
knee is not counted against `max_route_bends`.

**Commit and re-search.** The searches run together on the lattice as built
(`search_all`, a thread pool; results come back in job order). The routes are then
committed one contact at a time, in contact order. Each candidate segment is
checked at full resolution against the model, the supports and tips committed
since the lattice was built, and keep-outs, as the simple routes are. A route
that fails is searched once more against the overlay of what was committed in
the meantime, avoiding the lattice nodes along the segment that failed, with the
heuristic inflated by 2 (an exact heuristic floods the free volume: 2.9 M
expansions against 127 k on a 314-contact hall). A contact still without a route
goes on to trunk joins, then the policy decides between a model anchor and
`unroutable`.

**The tip column.** The lattice and the check both treat the column of the
contact's own tip as the contact's: the search starts inside a zone where it
does not test the model, and the check excludes the tip column from its shaft
test. Two rules (0.6.5, VM-139) close the gaps that left: a contact whose
column holds model material between it and its full plate tip base is not
searched at all (`plate_tip_in_model`; no plate route or trunk link can build
that tip), and the first segment, the one leaving the tip base, is checked
without the exclusion: it fails where a model cell within the pillar radius
plus clearance of it is closer to the segment than to the tip base. So a
route may leave a wall its tip base stands beside, but not run along or into
it. On the ear slab this verified 50 routes of 143 found, against 33 of 316.

**Determinism.** Everything the parallel search reads is fixed while it runs, the
lattice is built from the field in one order, and results are merged in job
order, so a result depends on the contact and the grid, never on the thread
count. The A* is bound by the GIL, so threads give no speedup.

### Trunk joins

With `support.join_trunks`, a contact whose multi-segment search failed may hang
from an already routed plate-rooted trunk instead. `find_trunk_link` samples the
trunks within two spacings of the tip base at 19 points along each shaft piece,
keeps links that fall at least the route angle from horizontal and are not
longer than two spacings, sorts them by length and returns the first of the
shortest 48 that clears the model, every other support, every tip and the
keep-outs. A trunk already carrying `max_contacts_per_trunk` contacts, or
thinner than the link, is not offered. The link is a short pillar of the
contact's own radius; a sphere fuses it into the trunk. It is reported as
routing level `trunk_join`.

### Unfencing

With `support.unfence_plate_routes` (on by default since 0.7.0; the
anatomical class sets it off), a deferred contact whose search and trunk link failed with
`collides_supports`, `too_many_bends` or `too_long` is searched once more on a
second free map built with the lattice: the same nodes with every vertical and
single-elbow shaft taken out, at four times the cost through those shafts so the
route crosses as few as it can. The cost-to-go table does not know that map, so
the search uses a copy in which a node it cannot place is estimated by its
height. When the route found crosses the shafts of at most three such routes
(`UNFENCE_MAX_MOVES`), none of them carrying a joined contact, those shafts are
taken out of the indexes, the route is checked at full resolution, and each
neighbour is routed again in contact order: its own vertical or single elbow
first, then a lattice route through its own old nodes. The swap is kept only
when every moved neighbour reaches the plate; otherwise every shaft, tip and
overlay node goes back as it was. All of this runs in the sequential commit, so
the result does not depend on the worker count. `plate_routing.unfence` records
the attempts, the swaps kept, the neighbours moved and the anchors and
unroutable contacts recovered.

It is local rip-up and reroute, unlike the replacement post-pass described
below. On the 2295-contact temporal-bone slab it kept 4 swaps out of 129
attempts (1 anchor and 3 unroutable contacts recovered, 6 neighbours moved, 4
of them onto multi-segment routes) and added 45 s on a quiet machine. Most
attempts fail the full-resolution check (68) or find no route even through the
shafts (36): the fences are rarely the only obstacle.

### Why simple routes go first

Simple routes are placed before deferred ones so that the default shape of
every supported contact is unchanged. The consequence is that single-elbow
pillars about 3 mm apart can fence an opening that a plate route would have used,
and some contacts end as `collides_supports` anchors. This is a known limitation
(VM-120); unfencing (above) recovers a few. They are counted in
`plate_reachable_but_anchored`, together with `budget` anchors: the two reasons
for which a plate route past the model exists.

A replacement post-pass was tried instead: route every contact as under `allow`
first, then swap each anchor for a plate route with its own shafts taken out. It
did worse on a full CT-derived `prepare` (2209 contacts, same job, anatomical
class):

| | deferred (shipped) | post-pass (rejected) |
| --- | --- | --- |
| multi_segment / trunk_join | 30 / 92 | 7 / 37 |
| model anchors | 791 | 861 |
| unroutable | 458 | 465 |

With every anchor already placed, the trunk links and plate routes found far
less free space. The provisional anchors of 0.6.4 (above) also stand while the
plate levels run, but each contact's own anchor is out of the way of its own
search, and no anchor is weighed after the plate routes. On the 2295-contact
slab cache that gave 787 anchors and 454 unroutable contacts, against 788 and
453 with the anchors weighed last, and no contact that `allow` anchors is left
unroutable (12 were before).

## Keep-out distance queries

`keepout.KeepOuts` holds one region per mesh: the mesh in plate coordinates (the
model's matrix applied), a margin and a mode. For a point, the question is
whether it is inside the mesh or within the margin of its surface. The surface is
sampled with a lattice no coarser than `margin / 2` (0.1 mm for a margin of 0.2 mm
or less, and coarsened by 1.5 whenever the sample count would pass 6 M), the
samples go in a KD-tree, and the query radius is the margin plus the lattice's own
reach, so a point between samples is never missed; it can be blocked up to about
0.3 of the margin early. The lattice is deterministic. Points inside a closed mesh
are found by slicing it into a raster of at most 3072 pixels a side, which is why
an open mesh blocks only its surface. `blocks_contact` serves the contact modes
(`contacts`, `both`), `blocks_anchor` the anchor modes (`anchors`, `both`),
`blocks_route` a shaft that would pass through, and `fine_tip_only` marks contacts
that may be placed only with the smallest tip.

## Raft autofit

`bases._autofit_to_envelope` runs after a base is built. It measures how far the
base alone overshoots the usable plate (the build size minus
`printer.edge_clearance_mm`) on each side. If none overshoots by more than 1e-8 mm
it does nothing. Otherwise, with `support.raft_autofit` on, it cuts the base back
to the limit minus 2e-5 mm (an STL stores float32, so a cut exactly on the limit
can round past the envelope check). The flare, skirt and rim are expendable; the
pad under each foot is not, so if a foot with its radius itself reaches past the
limit the base is left alone, the result records `lost_foot_count` and the
plate-fit check reports `no_feasible_placement`. `pad` and `skate` bases are
never trimmed (`reason: individual pads are not trimmed`) because each is the
foot's own base. The outcome is `stages.raft_autofit` and the base record's
`raft_autofit`: `enabled`, `applied`, `fitted` and `shrink_mm` per side.

## Union cleanup

The exact union is valid in float64, but where a brace or tip grazes a surface it
leaves faces 1e-11 to 1e-6 mm apart, and the STL stores float32 (a step of 4 to 8 nm
at plate coordinates). The faces land on top of each other: zero-area triangles,
coplanar sheets of opposite orientation, edges shared by four triangles, triangles
that cross. A strict re-import (`inspect`, or `prepare` of our own output) then fails.
Slicing and `validate` rasterize and never notice.

A *fold* is exactly what the strict re-import counts on the float32 triangles
(`union_cleanup` module docstring): a zero-area triangle, a boundary or non-manifold
edge (zero-area triangles excluded), or a pair of triangles that cross
(`_native.inspect_intersections`, exact predicates). `union_cleanup.clean_union`
runs after the union in `prepare` and `reslice`:

1. Snap vertices to float32 and weld equal coordinates (what the STL does).
2. Find folds: global exact edge check, and the importer's intersection scan tiled
   by space (the scan names only its first 100 pairs, so tiles split until each
   names all of theirs). A union with no fold is returned as the same object.
3. Group the triangles that touch a fold into regions and repair each locally, on
   the triangle arrays, with a tolerance climbing from 10 nm to 50 um
   (`max_collapse_mm`): flip collinear zero-area needles (nothing moves); cluster
   the fold triangles' vertices through short edges and collapse each cluster onto
   one of its own vertices; remove coplanar opposite-orientation crossing sheets
   and zip their rims; or pull the two sheets apart by 4 to 256 float32 steps along
   the plane normal (the float64 union held them a hair apart, a slit or a plate).
   Triangles that degenerate disappear and coincident opposite triangles cancel.
4. A repair is accepted only if every edge it touches is shared by exactly two
   triangles of opposite direction, no triangle flipped, and the new triangles cross
   nothing around them (the move-apart operator accepts when it leaves fewer
   crossings). Rescan; up to ten passes. Rebuild the solid; keep it only if it is
   valid and its volume moved by less than 1e-6 relative.

`Manifold.simplify` is not used (two to four times the union, 12 GiB at 10 M faces).
Measured on the default shapes after `prepare`, strict re-import
(degenerate / boundary / non-manifold / self-intersections): torus 3 / 7 / 0 / 22
becomes 0 / 0 / 0 / 0; overhang bracket 56 / 6 / 5 / 349 becomes 0 / 0 / 0 / 7
(`status: partial`, one site where a tilted sheet crosses a sloped face, see
VM-096). Constructed cases (two bodies a nanometre apart face to face, a cylinder
grazing a face) clean to 0. Two bodies that touch along an edge after the snap
(a non-manifold edge) are not yet separated; they stay as reported. Cost:
4.5 microseconds per triangle, 47 s and about 1 GiB over the union at 10 M faces
([performance.md](performance.md#post-union-cleanup-union_cleanupclean_union)).
`assembly.union_cleanup_max_faces` (default 100 000 000; 0 never cleans) still caps
the work; `stages.union_cleanup` records `status`, the folds before and after, the
regions resolved and `failed` repair attempts by reason. Triangle counts of default
mechanical output change slightly.

### Canonical face order

The float64 union differs by about an ulp from one OpenBLAS kernel to another (the
kernel is picked from the CPU when NumPy loads), and that noise can reach the face
order of the result even when every float32 vertex is the same (VM-182). The prepared
and resliced exports, the truncated mesh and the component exports are therefore
written in a canonical order (`mesh.canonical_triangles`): each float32 triangle is
rotated to start at its lexicographically smallest vertex, which keeps its
orientation, -0.0 becomes +0.0, and the rows are sorted. The file then depends on the
float32 geometry only, so the same input gives the same bytes on every machine.
On the ear slab (18.9 M faces) each canonical write costs about 12 s and no measurable peak
memory; random coordinates, the worst case, take 32 s and 2.8 GB.

## Unsupported overhangs

`overhangs.analyze_overhangs` (the `unsupported_overhangs` check,
`--no-overhang-check` on `prepare`, and **Verification → Overhangs** in the
editor) compares two things the pipeline already computes separately: the
downward-face samples `supports.downward_contacts` says need support, and
the contacts routing actually placed. A sample counts as reached when a
routed contact lies within `support.spacing_mm` of it -- the same distance
the sampler used to space those samples in the first place, so a gap here is
a gap the router itself saw and did not fill, never a difference of
definition. A sample resting within one layer height of the plate is
excluded: it is already on the build plate, and nothing can be routed under
it.

Because the match radius is the *configured* spacing rather than a fixed
distance, a sparse support field (a large `support.spacing_mm`) makes this
check more forgiving, not stricter: fewer, farther-apart contacts still
"reach" every sample within that same wider radius. This check tells the
difference between a plate that was routed and one whose overhangs were
quietly left unrouted; it does not by itself judge whether the configured
spacing was a good choice.

The finding is a **warning**, never an export gate: `unsupported_overhangs`
can read `warn` and the export still proceeds. A gap means no contact was
placed within reach of that sample -- it does not prove the part will fail
there, and a covered sample does not prove the pillar covering it is strong
enough. Both are geometry, not mechanics.
