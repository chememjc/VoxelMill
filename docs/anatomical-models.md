# Anatomical models

A guide to preparing CT-derived and sculpted parts: skulls, temporal-bone
slabs, organ models. They are organic, enormous (10 to 25 M triangles), full of
overhangs and have narrow channels that matter for the use of the print. The
defaults tuned for mechanical parts fit them badly. `--model-class anatomical`
changes the handful of settings that differ, and the rest of this page covers
the tools that go with it.

Everything here is geometric. Nothing on this page has been calibrated against
a printed anatomical part; see [calibration.md](calibration.md).

## What `--model-class anatomical` changes

`assembly.model_class` is `mechanical` (the default, which changes nothing) or
`anatomical`. The class is an overlay on the support and validation settings,
defined in one place, `config.MODEL_CLASS_OVERLAYS`:

| Key | Value | Why it is anatomical-only |
| --- | --- | --- |
| `support.model_anchor_policy` | `last_resort` | Anchoring a support on the model marks the surface it lands on. A mechanical part can hide that on a non-functional face; a display model shows every mark, so the plate and the support network are tried first. |
| `support.join_trunks` | `true` | Many contacts under one dome reach the plate through few shared trunks, instead of one pillar each. On a mechanical part the default routes are already short, and merging them changes the look of every default output. |
| `support.short_gap_pillars` | `true` | A model-to-model gap under `2 * min_tip_length_mm` has no room for two tips. The solid pillar fused into both surfaces holds the island, but welds the two surfaces together. That is harmless in a bone slab and wrong in a mechanical part, where the gap is a slot, hinge or clearance that would print shut. |
| `support.island_min_area_mm2` | `0.03` | A speck of a couple of pixels inside an organic surface is grid noise, not a failing feature. Mechanical parts keep every island actionable. |
| `support.island_near_base_area_mm2` | `0.02` | Smaller islands still count near the base, where one can fail the print. |
| `support.island_near_base_mm` | `0.6` | The height above the lowest model point within which that smaller area applies. |
| `support.max_island_passes` | `10` | Organic parts take more correction passes than the default 5. |
| `support.island_until_converged` | `true` | Stop early once nothing actionable is left or the count stops falling, so 10 is a ceiling, not a cost. |
| `island_handling.mode` | `keepout` | Shallow islands and islands in keepouts are removed instead of supported; see [island truncation](#island-truncation). A mechanical part keeps every island and supports it. |
| `validation.profile` | `display_model` | Single-pixel voids, tiny air cells and a few unroutable contacts are part of the shape of a CT model; see [the validation profile](#the-validation-profile). |
| `validation.void_max_total_mm3` | `-1` (no limit) | Sealed cells of the anatomy are listed as warnings, whatever their total. The 0.6.2 ear slab holds 5.8 mm3 of them. |
| `validation.drainage_min_opening_mm2` | `0` | Drainage pockets are reported for flushing, never a failure. |
| `validation.max_unroutable` | `-1` | No count limit: the island check decides whether unroutable contacts matter. |
| `validation.min_support_coverage` | `0` | Coverage is not a gate for these models. |

Order of application: the printer and resin profiles, then a support preset,
then the model-class overlay, then your explicit `--flags` and `--set` values.
Anything you give explicitly wins over the overlay. The overlay that was applied
is recorded as `model_class_overlay` (`{key: value}`) in the `prepare` and
`slice` reports. For a stored `.voxmil` project the overlay is applied again
only when the class changes or you give a support preset, so values you edited
in the project survive reopening.

## The routing hierarchy

Under the default `support.model_anchor_policy = allow`, a contact that cannot
drop straight to the plate takes the shortest of a plate route and a model
anchor, as in 0.6.1. Under `last_resort` or `forbid`, plate routes are tried
first and the router goes down this list:

1. **vertical**: a straight pillar to the plate.
2. **elbow** (reported as `branched`): one angled branch, then vertical.
3. **multi_segment**: a path of up to `support.max_route_bends` straight
   segments around the model, found on a coarse grid (see
   [algorithms.md](algorithms.md#multi-segment-plate-routing)).
4. **trunk_join**: a short link onto an already routed plate trunk
   (`support.join_trunks`), up to `support.max_contacts_per_trunk` contacts per
   trunk.
5. **model anchor**: only under `last_resort`.

Under `forbid` step 5 does not exist and the contact is reported unroutable with
reason `model_anchor_forbidden`. A contact inside a keep-out whose mode forbids
anchors is reported with reason `anchor_rejected:keepout`.

Where to look in the `prepare` report (under `validation.metrics.supports` and
the routing stage):

- `routing_levels` counts contacts per level: `vertical`, `branched`,
  `multi_segment`, `trunk_join`, `model_anchor` and `unroutable`. The older
  `routing` triple is unchanged. A healthy anatomical run has few
  `model_anchor`.
- `model_anchor.reasons` says why each model anchor exists, as a count per
  reason. Under `allow` every anchor is `policy_allow`. Under `last_resort` the
  reason is why the plate search failed: `blocked_by_model` (no plate route past
  the model, or a contact whose own tip was blocked before any plate route was
  tried), `collides_supports` (a route exists but crosses supports already
  placed), `too_long` or `too_many_bends` (the route exceeds
  `max_route_length_factor` or `max_route_bends`), `out_of_lcd` (it would leave
  the printable area) and `budget` (the search hit `route_node_budget`).
- `model_anchors` lists up to 2000 anchors with their contact, the plate foot
  position tried, the anchor point, the reason and the failure of each level.
  `model_anchors_capped_at` says where the list was cut.
- `plate_routing` records the policy and search statistics: contacts deferred,
  searched, found, verified, re-searched and the time spent.
- `anchorable_but_unroutable` is present under `last_resort`: contacts `allow`
  would have anchored that ended unroutable. Each such contact holds its anchor
  while the plate levels run, so it is 0.
- `plate_reachable_but_anchored` is present when the policy is not `allow`: the
  number of anchors with reason `collides_supports` or `budget`, where a plate
  route past the model exists but supports already placed, or the node budget,
  stood in the way.

The editor can colour the anchors by reason; see
[gui.md](gui.md#keep-outs-anchor-colouring-model-class-and-validation).

`collides_supports` is the reason to look at first. It means a route exists but
the simple routes placed earlier fenced it in, because simple routes are placed
before the deferred ones and a plate route cannot reopen the fence. It is a
known limitation, tracked in [ISSUES.md](../ISSUES.md) (VM-120).
`support.unfence_plate_routes` moves up to three of the fencing routes when that
lets the contact reach the plate; on the slab below it recovered 4 contacts in
129 attempts and added about 45 s, so the anatomical class keeps it off (it is on by default for other parts since 0.7.0).

What to expect: on a CT-derived temporal-bone slab (about 2200 contacts),
`--model-class anatomical` gave 739 vertical, 100 elbow, 30 multi-segment and
92 trunk-join routes, 791 model anchors (685 `blocked_by_model`, 82
`collides_supports`, 24 `too_many_bends`) and 458 unroutable contacts before the
attached drops. Most anchors on enclosed anatomy have no plate route past the
model at all; orientation and keep-outs do more than routing there.

## Keep-out meshes

A keep-out is a mesh the supports must stay clear of: an ear canal lumen, the
middle-ear air space, a channel a probe must pass. Give it with

    --keepout-mesh lumen.stl:0.5:both

The form is `PATH[:MARGIN_MM[:MODE]]`; the option can repeat.

- **Frame.** The keep-out is in the frame of the input STL, the same frame the
  model was authored in. VoxelMill moves it onto the plate with the matrix it
  gives the model, so it stays on the part whatever rotation `--rotate` or the
  orientation search chose.
- **Margin.** The distance from the surface, in mm, that counts as inside.
  Default 0.5, 0 or more. For a closed mesh the inside is blocked too; an open
  mesh blocks only its surface and the margin around it. Distance is a nearest
  query over a dense sampling of the surface, which errs toward blocking by up
  to about 0.3 of the margin.
- **Mode.** `contacts` keeps contact tips out. `anchors` keeps model anchors out
  and keeps routes from passing through. `both` (the default) does both.
  `fine_tip` allows contacts but gives them the smallest tip.

A keep-out changes support placement only. It does not edit the model. Contacts
removed by a keep-out are counted in `keepout_samples_blocked`, and the loaded
regions are listed under `stages.keepouts`. `prepare --project` stores each
keep-out inside the project (see [configuration.md](configuration.md#keep-outs-and-stored-supports)),
and the editor adds and removes them from the **Supports** menu.

## Islands: thresholds and convergence

After supports are placed, `prepare` re-slices and looks for islands, then adds
contacts under them and repeats; see
[algorithms.md](algorithms.md#island-correction-passes). Three things matter on
an anatomical model:

- **Thresholds.** An island is acted on if its area is at least
  `support.island_min_area_mm2`, or if it lies within
  `support.island_near_base_mm` of the lowest model point and has at least
  `support.island_near_base_area_mm2`. Both thresholds `0` (the mechanical
  default) means every island is actionable. Smaller islands are not corrected
  but are counted and listed.
- **Convergence.** With `support.island_until_converged` the loop may use all
  `support.max_island_passes` passes and stops early when the actionable count
  reaches 0 or has not fallen for two passes in a row. Without it, one pass
  that does not improve ends the search.
- **Your decisions win.** A contact you removed and a region you painted are not
  undone by island correction. An island left because of a removal is listed in
  `islands.left_by_removal`. An island in a painted blocker or a contact keep-out
  follows `support.island_policy_in_blocked`: `support` places the support
  anyway (listed under `islands.in_blocked`), `fine_tip` places the smallest
  tip, `skip` leaves the island and lists it under `islands.skipped_in_blocked`.

The report block `report['islands']` gives what is left: `residual`
(`actionable`, `non_actionable`, and up to 20 examples with position, area and
layer), the thresholds used, the number of passes and why the loop stopped.

## Island truncation

The anatomical class sets `island_handling.mode = keepout`. Two kinds of island
are then removed from the printed raster instead of being given a support:

- **Small islands** (reason `threshold`): a region that joins supported
  material within `small_max_depth_mm` (0.2 mm by default) of where it starts.
- **Islands in a keepout** (reason `keepout`): a region every birth of which
  lies in blocked paint, a keep-out mesh or near a contact you removed, at most
  `keepout_max_depth_mm` (0.5 mm) deep. A deeper one is supported anyway with
  the thinnest tip, and the report marks the override.

Whatever is still an island after correction is removed too (reason
`remaining`) when its volume is at most `remaining_max_volume_mm3` (2 mm3);
a larger one is kept and reported (`island_over_volume_cap`). The full rules
are in [configuration.md](configuration.md#island-handling) and
[algorithms.md](algorithms.md#island-truncation).

**The wavy midline interface.** A CT segmentation cut at the midline, or a slab
cut from a volume, leaves an underside made of voxel steps: shallow dips and
ridges, each a few layers deep. Every dip that hangs below its neighbours is an
island on the layer where it starts. Supporting each one covers the cut surface
with tips, which leave marks and can tear the thin shelves when they are
removed, while the dip itself joins the slab within a layer or two. Truncation
removes those dips (each is at most 0.2 mm of material) and lets the supports
hold the surface as a whole. In a region you blocked, because a tip there would
damage anatomy you need, islands up to 0.5 mm deep are removed instead of being
supported against your decision.

**Deep islands in a blocked region.** An island deeper than
`keepout_max_depth_mm` in a region you blocked is supported against your
decision, because removing it would cut away real anatomy. On a midline cut
the surface below such an island is often blocked too, and a support standing
on the model there would be refused, leaving the island unsupported. By default
(`island_handling.keepout_override_anchors = true`) that support may anchor on
the blocked surface as well; the report counts each one under
`override_anchors_on_keepout` (and in `islands.handling`) so you can check the
marks it leaves. Set it to false to keep anchors off blocked surfaces; such an
island is then handled by `remaining`.

**Judge what was removed.** Truncation changes the print, so look before you
print:

    voxelmill prepare skull.stl --model-class anatomical --keepout-mesh canal.stl \
        --output skull-supported.stl --project skull.voxmil --report skull.json \
        --truncation-stl skull-removed.stl --truncation-stl-per-reason
    voxelmill slice skull-supported.stl --model-class anatomical \
        --truncation-plan skull.json --output skull.goo

- `report['islands']['truncation']` lists the totals per reason and every
  removed region with its depth, volume, footprint, width, bounding box and
  birth positions. A region with `depth_mm: null` never joins the part: it is
  loose material that would float in the vat.
- `skull-removed.stl` is the removed volume in plate coordinates. Open it with
  `skull-supported.stl`: every removed pixel is a box one pixel wide and one
  layer high, so a thin skin under a surface is the expected result, and a tall
  column is a deep region that deserves a look. `skull-removed.keepout.stl`,
  `.threshold.stl` and `.remaining.stl` separate the reasons.
- In the editor, the Island Truncations window shows the same volume over the
  part drawn translucent, one colour per reason (threshold orange, keepout
  magenta, remaining red), with a checkbox for each reason; see
  [gui.md](gui.md).
- `voxelmill islands skull-supported.stl --model-class anatomical` classifies
  the islands of a file without preparing it. It has no keepout context, so it
  shows `threshold` and `remaining` only.

`slice --truncation-plan` makes the GOO remove exactly the islands `prepare`
validated. Without it `slice` decides again without your paint and keep-outs.
`--truncated-mesh PATH` writes the supported mesh with the removed volume cut
out, for printing with another slicer, and checks it against the truncated
raster pixel by pixel.

**Switch to physical.** To support islands rather than remove them, keep the
anatomical class and override the mode:

    voxelmill prepare skull.stl --model-class anatomical --island-preset physical ...
    voxelmill prepare skull.stl --model-class anatomical --set island_handling.mode=physical ...

`physical` supports islands in keepouts too (overriding the keepout), and the
`physical` preset turns off small-island truncation. `--set
island_handling.mode=off` restores the behaviour of 0.6.5 and earlier.
`--set island_handling.remaining=fail` stops the job instead of removing what
correction left (`islands_remaining`), and `--set
island_handling.remaining_max_volume_mm3=0` removes it whatever its volume.

## Lift above raft

`--lift-above-raft-mm GAP` (`process.lift_above_raft_mm`) sets the height of the
lowest model point above the top of the raft or base the supports stand on,
whatever the base type and thickness. Unset, the model lift is the placement's
own `--model-lift-mm` (default 5 mm above the plate). The gap you ask for is
measured from the raft top; the report records the gap measured against the
layer grid in `stages.lift_above_raft`, since the raft's last printed layer ends
on the next whole layer. A longer gap costs more support height and more resin;
See
[geometry.md](geometry.md#lift-above-the-raft) for the arithmetic.

## The validation profile

`validation.profile = display_model` (set by the anatomical class, or by
`--validation-profile display_model` on any class) turns a failing check into a
warning while it stays inside its rule. The rules below were agreed with the
print-job pipeline that prints CT-derived parts; the values are the anatomical
overlay's, and each one can be overridden with `--set`.

| Check | Accepted as a warning when | Anatomical value |
| --- | --- | --- |
| `raster_connectivity` (islands) | every island of at least `support.island_min_area_mm2`, or of at least `support.island_near_base_area_mm2` within `support.island_near_base_mm` of the model base, is exempt: in blocked paint or a contact keep-out, left by a removed contact, or unroutable only because a protected region refused its route | 0.03 mm2; 0.02 mm2 within 0.6 mm |
| `overlap` | `raster_connectivity` is accepted | |
| `enclosed_voids` | total sealed volume is at most `validation.void_max_total_mm3` (-1: no limit) | no limit |
| `drainage_bottlenecks` | always, unless `validation.drainage_min_opening_mm2` is above 0 and an opening is below it | 0 (never fails) |
| `support_routes` | the island check is accepted, and the unroutable count is at most `validation.max_unroutable` unless that is -1 | -1 (no count limit) |
| `support_coverage` | the covered fraction is at least `validation.min_support_coverage` | 0 (never fails) |

Notes on each rule:

- **Islands.** The thresholds are the ones island correction uses. Each
  island gets one tag, tried in this order:
  - `in_blocked`: within half a support spacing of a blocked paint mark, or
    inside a keep-out that forbids contacts. The same test island correction
    applies to an island birth.
  - `removed_contact`: within the removal radius (half a support spacing) of a
    contact given in `--removed-contacts` or removed in the editor. Island
    correction does not re-add a contact there, so the island is your
    decision. The listing names the removed contact.
  - `route_blocked_by_protection`: island correction placed a contact on the
    island, and the routing record of that contact shows a route that fit and
    was refused only by a protected region. Today that is a model anchor that
    fit but lands in blocked paint or in a keep-out whose mode forbids anchors
    (`anchor_rejected:keepout`). The listing names the region: `blocked paint`
    with the nearest mark, or the keep-out's index, path and mode.
  - `below_threshold`: smaller than the thresholds above.
  - `actionable`: none of these. It fails.

  Each exempt island becomes a warning with `details.display_model` set to
  its tag. The record lists every island the analysis named, with position,
  layer, area and tag, actionable ones first, and counts them per tag under
  `by_tag`. The list is cut only at 4000, the number of islands the layer
  analysis names under this profile, and `omitted_by_tag` then says how many
  of each tag were left out; an island the analysis could not name counts as
  `unnamed`, cannot be sized and still fails.

  **Which regions block routes.** Blocked paint keeps contacts off its marks
  and also keeps model anchors and support shafts away from them, within half a
  support spacing. A keep-out mesh blocks routes and anchors only in mode
  `anchors` or `both`. In mode `contacts` or `fine_tip` it keeps contact tips
  out (or thin) and lets pillars and anchors stand beside it, so it never
  refuses a route and never gives `route_blocked_by_protection`. A face that
  must carry no contact but may have pillars next to it, such as a half-skull
  midline mating face, is therefore a `contacts` keep-out, not paint. No new
  per-region flag was needed for that.

  **Evidence.** The exemption is read from `metrics.supports.unroutable_records`:
  every unroutable contact, its reason, and `protection` (the level and the
  region) where a protected region refused a route that fit. It is recorded
  only under `display_model`. A report without it says
  `routing_evidence: not_recorded`, and no island gets this tag from it. A
  multi-segment plate route refused by a keep-out is not yet attributed to a
  region, so it does not exempt an island on its own.

  The base is the lowest model point in `prepare` and `reslice`. A plain STL or
  GOO (`validate`, `slice`, `verify`) carries no paint, keep-outs, removals,
  routing record or model record, so only the sizes apply there and the base is
  the lowest lit layer, which for a supported file is the raft.
- **`overlap`** is not a part, tree or component overlap. It is set by the same
  per-layer test as `raster_connectivity`: a lit component with fewer than
  `support.min_overlap_pixels` pixels on the layer below. It was failing on
  every job with an island and adds nothing of its own, so under
  `display_model` it takes the island result. `--components` exports do not
  affect it. Under `strict` both still fail together.
- **Drainage.** Each pocket is still reported: the record lists up to 50 with
  `position_mm`, `opening_mm2` and `volume_mm3`, and all of them (up to 500)
  stay under `metrics.drainage.drainage_chambers`. The sealed volume the
  drainage grid measures (0.19 mm cells on the ear slab, 22.9 mm3 there) is no
  longer a gate; sealed volume is judged by `enclosed_voids` at printer pitch
  (0.03 mm3 on the same slab).
- **Unroutable contacts** matter only through the islands they leave. If the
  final raster has an actionable island, `support_routes` fails with it.

Nothing is hidden: the report records the measured value and the rule for
every check it looked at under `validation.metrics.validation_profile`, and
each downgrade adds a `validation_profile_downgrade` warning. Because a
downgraded check is a warning and not a failure, `prepare`, `slice` and
`validate` exit `0` when only downgraded checks were outside the strict rule.
Checks outside the profile, such as `plate_fit`, `growth_span` or
`closed_surface`, still fail as before. The strict profile and the mechanical
class are unchanged.

Measured on the pipeline's saved reports (they ran `--model-class mechanical`;
the rules were applied to the saved validation afterwards): the seven 0.6.2
lab plates go from exit 2 to 0. The 0.6.2 ear slab stays at 2 on six islands
of 0.030 to 0.227 mm2, 1.6 to 17 mm from the nearest blocked paint mark and
5 mm or more from every removed contact. Each has an unroutable island
contact on it, but that 0.6.2 report holds only reason counts (25
`anchor_rejected:keepout`, which on that job come from the paint), not the
reason per contact, so it cannot show which were refused by the paint; only a
fresh run can. A ray cast down the saved model from each island (an
indication, not routing evidence) lands in blocked paint for five of the six.
The sixth (0.030 mm2) lands 24 mm from any mark, so a fresh run would most
likely still exit 2 on it.

## Filling small voids

`--fill-voids-max-mm3 V` (`repair.fill_voids_max_mm3`, default 0 = off) fills
each sealed void of at most V mm3 solid in the file `slice` or `reslice`
writes. Larger voids are left and still reported. It is not part of the
anatomical overlay, because filling changes the anatomy: use it only when the
small cells do not matter to the use of the print.

- A void counts as sealed only when the layer analysis finds it enclosed on
  every side over the whole build, so the first analysis collects the pixel
  runs of qualifying voids and the layers are analysed again with them lit.
  The report's validation describes the written pixels, and
  `voxelmill verify out.goo` on the file shows the voids gone.
- It runs on the raster, so it works on the raster union path that big CT
  parts take. `prepare` writes an STL and does not fill; fill in the `slice`
  or `reslice` that writes the GOO.
- `validation.metrics.void_fill` records `filled_count`, `filled_volume_mm3`,
  `filled_pixels`, up to 64 locations (`filled`, largest first), and
  `left_count` / `left_volume_mm3` for the voids above the limit. A
  `voids_filled` warning says the print differs from the STL there.
- `repair.seal_voids` is a different step: on the exact model solid only, before
  supports, it fills every enclosed cavity of the model whatever its size, and
  on the raster union path it reports `not_run`. `--no-seal-voids` turns that
  off and leaves this setting alone, so `--no-seal-voids --fill-voids-max-mm3
  0.05` keeps the large cavities and fills only the small cells.
- Cost: one more raster and layer-analysis pass of the part, only when
  something is filled. The runs are kept as `(row, start, end)` lists, and a
  void's runs are dropped as soon as it reaches the outside or grows past the
  limit, so memory follows the small voids, not the panel.

Recipe, after a `prepare --project job.voxmil` with `--model-class anatomical`:

    voxelmill reslice job.voxmil --layer-height-mm 0.05 \
      --no-seal-voids --fill-voids-max-mm3 0.05 -o out.goo --report out.json

Then check `validation.metrics.void_fill` in `out.json`: the filled count and
volume, and what was left. `slice supported.stl --model-class anatomical
--fill-voids-max-mm3 0.05 -o out.goo` does the same from an STL.

## Drainage chambers

The drainage analysis lists each trapped chamber under
`validation.metrics.drainage.drainage_chambers` (at most 500, largest first;
`drainage_chambers_total` is the true count). Each entry has `position_mm`,
`volume_mm3` and `opening_mm2`. `position_mm` is the centre of the first voxel
of the chamber's eroded core, a point certainly inside the chamber, not the
centroid, which for a curved chamber may lie in the wall. Use the position to
find the chamber in a viewer and decide whether to add a drain hole or accept
it under `display_model`.

## Reslice at a finer layer height

A prepared project stores the support solids, so the same supports can be sliced
again at another layer height without routing them again:

    voxelmill reslice job.voxmil --layer-height-mm 0.03 -o out.goo

The raft top rounds up to a whole number of new layers and the model and
supports shift up by the same amount, so the gap you asked for is kept exactly.
Island correction runs again on the new grid and adds pillars only, and island
truncation is decided again on the new raster with the project's paint,
keep-outs and removed contacts; a stored plan is not reused. The
project must have been saved by `prepare --project` in this version;
older projects, and projects re-saved by the editor, have no stored supports and
are prepared again at the new height (the report says `mode: rerouted`). Reslice
does not run the advisory checks `prepare` runs, and it refuses a
`--lift-above-raft-mm` that differs from the stored gap, or a thinner raft that
would push pillars below the plate. See [cli.md](cli.md#reslice).

## Tree export and exclusion

A *tree* is a connected group of supports without the braces; the braces between
trees belong to none and are exported on their own. `prepare --components` writes
`<stem>-trees/tree-<id>.stl` for each tree, `braces.stl`, the fused
`<stem>-supports.stl`, and `<stem>-graph.json` describing every node, edge and
tree id. `--graph-out PATH` writes the graph file without the other components.
To drop supports you do not want, read the ids from the graph file and run

    voxelmill prepare in.stl ... --exclude-trees 3,7 --project job.voxmil

The listed trees and the braces touching them are removed and the union is
assembled again. In `prepare` this happens after island correction, so an island
that the removal opens is not corrected: it shows up in validation. `reslice`
runs island correction on what is left. An unknown id is refused with `unknown_tree` and the message lists the
real ids. The raft is not trimmed. `reslice` accepts `--exclude-trees` too;
`slice` and `validate` refuse it because an STL has no support graph.

## A worked recipe: a temporal-bone slab on the Mars 5 Ultra

    voxelmill prepare in.stl --model-class anatomical \
      --support-preset chitubox-mars5 --lift-above-raft-mm 10 \
      --exposure-s 3.25 --bottom-exposure-s 35 --bottom-layers 5 \
      --transition-layers 7 --rest-s 0.5 \
      --keepout-mesh lumen.stl:0.5:both --components \
      --project job.voxmil -o out.stl

    voxelmill reslice job.voxmil --layer-height-mm 0.03 -o out.goo

1. `--model-class anatomical` applies the overlay above on top of the
   `chitubox-mars5` preset; where the two differ, the overlay wins, and your own
   flags beat both.
2. `--lift-above-raft-mm 10` puts the lowest point of the bone 10 mm above the
   top of the base the preset builds (skate feet, 0.80 mm thick), which gives
   the routing room to work.
3. The five process aliases are shortcuts for `process.normal_exposure_s`,
   `bottom_exposure_s`, `bottom_layers`, `transition_layers` and
   `normal_rest_after_exposure_s`. The values here are an example, not
   calibrated for any resin.
4. `lumen.stl` is in the frame of `in.stl`. The margin is 0.5 mm and the mode is
   `both`.
5. `--components` writes the per-tree STLs and the graph for inspection.
6. `reslice` writes the GOO at 0.03 mm using the stored supports. The layer
   height is checked against the printer profile's `layer_height_range_mm` like
   any other.

Read the result as you would any other: the exit code, `validation.passed`, the
`islands.residual` block and the `model_anchor.reasons` counts.

## Performance

Anatomical meshes are the expensive case. Measured on the development machine:
a 17.4 M face half-skull took 695 to 1319 s to `prepare` and 118 to 271 s to
`slice`; a 20 M face valid solid took about 547 s and 23 GiB of memory, because
a valid solid builds the exact union. `last_resort` routing costs more than
`allow` at the same contact count (82 to 89 s against 47 s on a 131 k face model
with 1752 contacts). The exact-union fold cleanup runs at any size
(`assembly.union_cleanup_max_faces`, 100 M by default; about 4.5 microseconds per triangle). Details, tables and
caveats are in [performance.md](performance.md#large-anatomical-meshes-062).

`assembly.exact_union_max_faces` defaults to `auto` since 0.7.1: the cap follows
`resources.memory_gib` (12.1 M faces at 32 GiB; see
[configuration.md](configuration.md#assembly)). Projects saved earlier keep the
`0` (unlimited) they stored. On a 32 GiB machine the exact union costs about
14 GiB at most, and a larger assembly
takes the raster union at about 9 GiB for 20 M faces (9.23 GiB measured), instead of 23 GiB. The
price is that `supported.stl` is a triangle soup, not a boolean-resolved solid;
the report says so under `stages.assembly.exact_union_skipped`. See
[performance.md](performance.md#capping-the-exact-union).
