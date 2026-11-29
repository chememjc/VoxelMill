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
| `validation.profile` | `display_model` | Single-pixel voids, tiny air cells and a few unroutable contacts are part of the shape of a CT model; see [the validation profile](#the-validation-profile). |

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
anchor, as in 0.6.1. Under `last_resort` or `forbid`, a model anchor is taken
only when no simple plate route exists, and a replacement pass then tries to
swap every anchor and every unroutable contact for a plate route, so the plate
policies never anchor more than `allow`. The router goes down this list:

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
  reason is why the plate search failed, or `joined_by_other_support` (another
  support hangs from the anchor, so it is kept): `blocked_by_model` (no plate route past
  the model, or a contact whose own tip was blocked before any plate route was
  tried), `collides_supports` (a route exists but crosses supports already
  placed), `too_long` or `too_many_bends` (the route exceeds
  `max_route_length_factor` or `max_route_bends`), `out_of_lcd` (it would leave
  the printable area) and `budget` (the search hit `route_node_budget`).
- `model_anchors` lists up to 2000 anchors with their contact, the plate foot
  position tried, the anchor point, the reason and the failure of each level.
  `model_anchors_capped_at` says where the list was cut.
- `plate_routing` records the policy and the replacement pass: `candidates`,
  `searched`, `found`, `verified`, `anchors_replaced`, `unroutable_replaced`,
  `re_searched`, `conflicts`, `trunk_links`, `kept_for_dependents`, failure
  counts and the time spent.
- `plate_reachable_but_anchored` is present when the policy is not `allow`: the
  anchors left whose plate search failed for `collides_supports` or `budget`,
  that is, where a route past the model exists but supports or the node budget
  stood in the way.

The editor can colour the anchors by reason; see
[gui.md](gui.md#keep-outs-anchor-colouring-model-class-and-validation).

`collides_supports` is the reason to look at first. It means a route exists but
neighbouring supports fenced it in: the replacement pass removes only the
candidate's own anchor, never a neighbour's simple route. It is a known
limitation, tracked in [ISSUES.md](../ISSUES.md) (VM-120).

On a CT-derived temporal-bone pilot (2295 contacts), `last_resort` cut model
anchors from 885 to 852 and unroutable contacts from 470 to 461, with
`plate_reachable_but_anchored` 0: 1305 of the 1330 anchors had no plate route
past the model at all. Expect routing to remove a few percent of anchors on
enclosed anatomy; orientation and keep-outs do more.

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
`--validation-profile display_model` on any class) downgrades four failing checks
to warnings, each only while it stays inside its threshold:

| Check | Threshold | Default |
| --- | --- | --- |
| `enclosed_voids` | `validation.void_max_total_mm3`: total enclosed volume up to this | 0.1 mm3 |
| `drainage_bottlenecks` | `validation.drainage_min_opening_mm2`: smallest chamber opening; sealed volume must also stay within `void_max_total_mm3`. `0` disables the opening check | 0 |
| `support_routes` | `validation.max_unroutable`: contacts failed plus contacts in sealed cavities | 25 |
| `support_coverage` | `validation.min_support_coverage`: covered fraction of the downward area. `0` disables | 0 |

Beyond its threshold a check still fails. Nothing is hidden: the report records
the measured value and the threshold for every check it looked at under
`validation.metrics.validation_profile`, and each downgrade adds a
`validation_profile_downgrade` warning. Because a downgraded check is a warning
and not a failure, `prepare`, `slice` and `validate` exit `0` when only
downgraded checks were outside the strict rule. The anatomical overlay sets
only the profile, so the thresholds above stay at their defaults unless you set
them.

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
Island correction runs again on the new grid and adds pillars only. The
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
with 1752 contacts). The exact-union cleanup is skipped above
`assembly.union_cleanup_max_faces` (3 M by default). Details, tables and
caveats are in [performance.md](performance.md#large-anatomical-meshes-062).
