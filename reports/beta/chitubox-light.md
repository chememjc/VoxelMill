# CHITUBOX Light reference (2026-09-24)

CHITUBOX Basic 2.3, ELEGOO Mars 5 Ultra machine profile, support preset **Light**
(`~/.local/share/chitubox2_0/Conf/MachineConfig/ELEGOO/*.cfgx`, `support[0]`), auto support
`+All` at detection accuracy Middle, on `fixtures/shapes/overhang_bracket.stl`. The supported
model was exported as STL and split into its separate shells. CHITUBOX exports each support
primitive as its own shell, not a union.

## Preset values

| Part | Setting | Light |
| --- | --- | --- |
| Top | contact (tip upper) diameter / depth | 0.30 / 0.30 mm |
| Top | tip lower diameter / length | 0.80 / 2.00 mm |
| Middle | pillar diameter / max connect angle | 0.80 mm / 70° |
| Middle | small pillar diameter | 0.40 mm |
| Bottom | model contact diameter / depth | 0.40 / 0.20 mm |
| Raft | shape / thickness / slope | cross grid / 1.0 mm / 30° |
| General | touch tip distance (spacing) / density | 3.0 mm / 50 % |
| Cross | enabled / diameter | yes / 0.8 mm |
| Cross | initial crossing height | 3.0 mm (supports shorter than this get no crosses) |
| Cross | min Z spacing / max XY distance | 2.0 mm / 30 mm |
| Cross | bidirectional | no (single diagonals, not X pairs) |

The binary's help strings define the cross parameters: *"Set the minimum height value of the
added cross structure. Only when the height value of the added support exceeds the set value
will the cross structure be added with the adjacent support"* and *"When the distance between
adjacent supports exceeds this value, the cross structure is not added."*

## Measured on the bracket

- 855 shells in total, including the model and a raft of 1,234 mm³, 1 mm thick.
- About 80 main pillars, 30–35 mm long, effective diameter 0.8 mm. Many lean 15–30° from
  vertical, within the 70° connect angle.
- About 230 cross members at about 45°, effective diameter 0.8 mm (the same as the pillars),
  mostly 1–6 mm long. They join adjacent pillars only, and run from about 3.8 mm up to just below
  the tips, roughly three per pillar.
- Support volume 3.51 ml for a 15.0 ml part.

![CHITUBOX Light on the bracket](chitubox-light-bracket.png)

## What VoxelMill takes from it

The look: thin 0.3–0.4 mm contacts on a short cone, pillars under 1 mm, and cross braces
between neighbouring pillars only, as dense zigzags that start a few millimetres above the
base. VoxelMill keeps its own values where it has a reason to (see `docs/support-presets.md`).

## Bracing and branching measured again (2026-11-29)

CHITUBOX Basic 2.3, ELEGOO Mars 5 Ultra machine profile, preset Light, auto support `+All` at
Middle accuracy. The panel showed the resin as ABS-like; CHITUBOX keeps its support presets per
machine, not per resin, and the profile lists only a `Default` material. Two parts:
`overhang_bracket.stl` at CHITUBOX's default 4 mm lift (3.51 ml of supports, as before), and
`fixtures/shapes/cube.stl` (20 mm) lifted 25 mm (Z Lift Height in the support panel; 1.80 ml of
supports on an 8.0 ml part). Both exports were split into shells. Shells were classed by size and
axis: posts (vertical, 0.8 mm), trunks (posts that start on the raft or on a 1 mm boss), branch
posts (posts that start in the air), 45° cylinders of 0.8 mm (crosses, or branch links when their
upper end is the foot of a branch post), joint balls and bosses. Each cross end was matched to the
nearest post axis.

VoxelMill was run on the same parts and lifts with `--resin sunlu-abs-like-gray --support-preset
chitubox-mars5 --graph-out`, and the graph was measured the same way: pillars are the
support components standing on the plate, braces are `brace` edges merged across their split
points.

| Raised cube, lifted 25 mm | Light | VoxelMill, 15 mm spacing | VoxelMill, now |
| --- | --- | --- | --- |
| Contacts | 76 | 67 | 67 |
| Pillars to the plate (trunks) | 31, 24.3 mm | 67, 23.0 mm | 67, 23.0 mm |
| Branch posts merged into a neighbour | 45 | 0 | 0 |
| Cross braces | 77 | 66 | 166 |
| Cross joints per pillar | 4.55 | 1.97 | 4.96 |
| Cross joints per pillar per 10 mm | 1.89 | 0.86 | 2.15 |
| Crosses per pillar per 10 mm | 1.03 | 0.43 | 1.08 |
| Cross angle from horizontal | 45° | 45° | 45° |
| Lowest cross end above the plate | 5.1 mm (1 mm raft, 1 mm boss) | 4.8 mm | 3.9 mm (0.8 mm skate) |
| Vertical gap between joints on a pillar, 10th / 50th / 90th | 0.5 / 2.4 / 6.9 mm | 12.2 / 15.0 / 18.0 mm | 1.2 / 4.0 / 6.9 mm |
| Distance between braced pillars, 10th / 50th / 90th / max | 2.3 / 3.3 / 4.5 / 7.3 mm | 2.5 / 2.8 / 3.1 / 3.2 mm (XY span) | 2.5 / 2.8 / 3.1 / 3.2 mm (XY span) |
| Pillar pairs braced, crosses per pair | 42, 1.8 | 60, 1.1 | 60, 2.8 |
| Pattern | 14 X pairs, 21 zigzag turns | zigzag only | zigzag only |
| Unbraced pillars | 0 | 0 | 0 |
| Support volume | 1.80 ml (raft included) | 1.46 ml | 1.65 ml |

| Overhang bracket, lifted 4 mm | Light | VoxelMill, 15 mm spacing | VoxelMill, now |
| --- | --- | --- | --- |
| Contacts | 211 | 180 | 180 |
| Tall pillars (over 20 mm) | 79, 21 of them unbraced (the leaning edge pillars) | 66, none unbraced | 66, none unbraced |
| Cross braces | 154 | 62 | 225 |
| Cross joints per tall pillar | 3.81 | 1.83 | 6.82 |
| Cross joints per tall pillar per 10 mm | 1.16 (1.58 on the braced ones) | 0.57 | 2.13 |
| Lowest cross end above the plate | 4.1 mm (1 mm raft) | 13.6 mm | 4.7 mm |
| Vertical gap between joints, 10th / 50th / 90th | 0.6 / 2.2 / 8.0 mm | 11.8 / 15.0 / 17.8 mm | 1.4 / 4.0 / 6.6 mm |
| Distance between braced pillars, median / max | 1.9 / 5.6 mm | 2.6 / 4.3 mm (XY span) | 2.2 / 4.3 mm (XY span) |
| Pattern | 6 X pairs, 52 zigzag turns | zigzag | zigzag |
| Branch posts merged into a neighbour | 27 links, 23 of them landing on a trunk | 0 | 0 |
| Support volume | 3.51 ml (raft included) | 2.53 ml | 2.73 ml |

Branching on Light: a contact that does not get its own trunk keeps a short vertical post under its
tip, and a 45° link joins it to a neighbouring post. On the cube the links meet the receiving post
at 11.0 to 18.9 mm (median 18.8 mm, 6.2 mm under the model and 4.2 mm under the tip base), are
3.2 / 3.3 / 6.4 mm long (10th / 50th / 90th) and land on a trunk 46 times out of 62; a receiving
post carries 1 branch (12 posts), 2 (7), 3 (6), 4 (3) or 6 (1). On the bracket they meet at 21.1 to
31.2 mm (median 27.6 mm, 6.4 mm under the shelf). VoxelMill gives every contact its own pillar,
which is why it has more pillars to the plate than Light has trunks.

What changed: the `chitubox-mars5` preset had `brace_spacing_mm = 15`, which left less than half of
Light's crosses on tall pillars. It now has `brace_spacing_mm = 4`, `brace_min_height_mm = 6` (the
origin is the upper end; 6 mm puts the lower end of a 45° brace to a 3 mm neighbour at Light's
3 mm start) and `brace_diameter_mm = 0.8` (Light's cross diameter). The bracing code is
unchanged. Spacing values tried on the cube with a 6 mm minimum, in joints per pillar per 10 mm:
4 mm 2.15, 4.5 mm 1.73, 5 mm 1.71, 6 mm 1.30, 15 mm (old) 0.86. Two braces per node at 6 or 8 mm
gave 2.5, more than Light. The bundled Sunlu resin now names this preset for the Mars 5 Ultra.

Light's X pairs and its branching are not reproduced. Both comparisons ran against the 0.6.4
worktree while other routing work was in progress, so pillar counts can move slightly with it.

## Bracing re-tuned with branching on (2026-11-30)

`chitubox-mars5` now sets `branch_to_neighbours = true`. That halves the pillars (33 under 67 contacts on
the cube) and the 4 mm alternating bracing fell to 1.00 cross joints per pillar per 10 mm (Light 1.89).
Same parts, lifts and tools as above (`vmgraph` on `--graph-out`, 0.6.4 worktree). Sweep on the cube,
joints per pillar per 10 mm, with the 2 mm post unless stated:

| Change from 4 mm zigzag, 6 mm minimum height | Cube joints / 10 mm | Lowest cross | Note |
| --- | --- | --- | --- |
| none | 1.00 | 3.7 mm | |
| `brace_spacing_mm` 3 | 1.40 | 3.5 mm | |
| `brace_spacing_mm` 3, `brace_min_height_mm` 4 | 2.45 | 1.9 mm | crosses near the plate |
| `brace_max_distance_mm` 6 or 8 | 1.13 or 1.16 | 0.5 mm | |
| `brace_max_distance_mm` 6, `brace_branches_per_node` 2 | 1.96 | 0.5 mm | |
| `brace_branches_per_node` 2 | 1.53 | 3.7 mm | |
| `brace_pattern` x, 4 mm | 1.69 | 4.5 mm | |
| `brace_pattern` x, 3.5 mm | 2.27 | 3.6 mm | chosen |
| `brace_pattern` x, 3 mm | 2.27 | 5.1 mm | |
| `brace_pattern` x, 4.25 mm | 1.58 | 6.8 mm | |
| zigzag, 3 mm, `brace_branches_per_node` 2 | 2.45 | 3.3 mm | bracket 4.2 |

Branch settings (cube): `branch_post_length_mm` 2 / 1.5 / 1 / 0.5 gave joints 7.8 / 6.6 / 6.6 / 5.4 mm
below the contact (median); 1 mm kept 33 pillars, 0.5 mm gave 34. `branch_angle_deg` 35 to 60 either
lengthened the links (60: 6.7 mm) or changed nothing. `max_contacts_per_trunk` 6 and 8 gave the same
plan as 4. `spacing_mm` 2.5 / 2.7 / 2.9 / 3.3 gave 93 / 77 / 67 / 63 contacts, links 3.6 to 4.8 mm,
and 2 branches on 9 to 11 receiving pillars only at 3.3 mm.

Chosen: `brace_pattern = x`, `brace_spacing_mm = 3.5`, `branch_post_length_mm = 1`; the rest unchanged.

| | Light | Before (2 mm post, zigzag 4 mm) | After |
| --- | --- | --- | --- |
| Cube: pillars to the plate (of contacts) | 31 (76) | 33 (67) | 33 (67) |
| Cube: cross joints per pillar per 10 mm | 1.89 | 1.00 | 2.27 |
| Cube: lowest cross end above the plate | 5.1 mm | 3.7 mm | 4.8 mm |
| Cube: X pairs / zigzag turns | 14 / 21 | zigzag only | 43 / 26 |
| Cube: branch link length (median) | 3.3 mm | 4.8 mm | 4.5 mm |
| Cube: joint below the contact (median) | 6.2 mm | 7.8 mm | 6.6 mm |
| Cube: branches per receiving pillar | 1 to 4 (max 6) | 1 (28), 2 (3) | 1 (32), 2 (1) |
| Cube: unbraced pillars | 0 | 1 | 3 |
| Cube: support volume | 1.80 ml (with raft) | 1.17 ml | 1.20 ml |
| Bracket: branch links | 27 | 25 | 26 |
| Bracket: joint below the contact (median) | 6.4 mm | 7.9 mm | 6.8 mm |
| Bracket: joints per tall pillar per 10 mm | 1.16 (1.58 braced) | 2.03 | 3.87 (42 tall pillars; Light 79) |
| Bracket: lowest cross end | 4.1 mm | 4.0 mm | 2.9 mm |
| Bracket: support volume | 3.51 ml (with raft) | 2.29 ml | 2.34 ml |

Not reached with preset values: cross density on the bracket in Light's 1.2 to 1.6 range (every
setting that gives the cube 1.89 or more gives the bracket 2.5 or more; Light's cube-to-bracket ratio is
1.6, VoxelMill's about 0.65), a median link of 3.3 mm (the pillars are at least `spacing_mm` apart), and
3 to 4 branches on a receiving pillar. The last needs a change in `find_trunk_link` or in the order
contacts are tried: prefer a pillar that already carries a branch, up to `max_contacts_per_trunk`.

## Branched pillars at a low lift (2026-11-30)

The user's jobs lift parts about 10.8 mm; the Light reference above lifted them 25 mm. With the resin
preset (`chitubox-mars5`, branching on) the cube lifted 10 mm got 0 braces, 15 mm got 8 and 25 mm got 86
(66 at 10 mm with `branch_to_neighbours = false`). Light braces any pillar taller than 3 mm. Light itself
was not re-run at 10 mm; the target is the 25 mm density of 1.89 cross joints per pillar per 10 mm and no
unbraced pillar.

Cause, at 10 mm (26 pillars, 8 mm tall, branch joints at about 4 mm):

- A neighbour's branch joint splits its receiving trunk into two graph edges. `_brace` gave each edge its
  own owner and measured `brace_min_height_mm` from the lowest point of that edge, so the upper half
  (4 to 8 mm) was never 6 mm tall and the lower half had no origin. Every pillar was disqualified.
- Once that is fixed, a brace from a trunk ran beside the trunk's own branch links and posts, and
  `near_other` counted them as other supports: 50 of 94 rejections (support_collision_rejected), and
  no destination for 16 origins.
- With branching the pillars are about 5 mm apart. The default reach (1.5 x `spacing_mm`, 3.1 mm) only
  found the branch links of neighbours, and X pairs need a full parallel span on both pillars, so 12 of 26
  pillars stayed unbraced (pattern_rejected 108).

Fix (`src/voxelmill/supports.py`, `_brace`): vertical edges that share a node are one owner; a pillar's
branch links and receiving trunk are relatives and are skipped in its collision test. Preset: `brace_spacing_mm`
7 (was 3.5), `brace_max_distance_mm` 6 (new). Options weighed: bracing the lower trunk alone (no origin
at 8 mm), exclusion of own branches alone (2 braces at 10 mm, 86 at 25 mm), merge alone (0 at 10 mm), and both
at 3.5 mm spacing (14 braces at 10 mm but 150, 3.95 joints, at 25 mm). Reach 5 mm left 6 pillars unbraced
at 10 mm; 6 to 6.5 mm left 2. Spacings of 7 and 8 mm gave the same 25 mm count; 7 mm keeps the lowest cross at 3.4 mm.

Cross joints per pillar per 10 mm (`vmgraph` on `--graph-out`):

| | Light | Before | After |
| --- | --- | --- | --- |
| Cube lifted 10 mm: braces / joints | not run | 0 / 0 | 24 / 2.31 |
| Cube lifted 10 mm: unbraced pillars | not run | 26 of 26 | 2 of 26 |
| Cube lifted 10 mm: lowest cross end | | | 2.7 mm |
| Cube lifted 15 mm: braces / joints | not run | 8 / not computed | 56 / 2.97 |
| Cube lifted 25 mm: braces / joints | 1.89 | 86 / 2.27 | 94 / 2.48 |
| Cube lifted 25 mm: unbraced pillars | 0 | 3 of 33 | 1 of 33 |
| Cube lifted 25 mm: lowest cross end | 5.1 mm | 4.8 mm | 3.4 mm |
| Bracket lifted 4 mm: joints per tall pillar | 1.16 (1.58 braced) | 3.87 | 1.85 |
| Bracket lifted 4 mm: unbraced tall pillars | | 2 | 3 |
| Bracket lifted 4 mm: lowest cross end | 4.1 mm | 2.9 mm | 6.3 mm |
| Bracket lifted 10 mm: joints per tall pillar | | 3.81 | 2.12 |
| Bracket lifted 10 mm: unbraced tall pillars | | 3 | 0 |

The cube at 25 mm is still above Light (2.48 against 1.89) and the 10 mm cube leaves 2 of 26 pillars
unbraced. The bracket at 4 mm has few crosses near the plate (lowest 6.3 mm). Mechanical-class output
with default settings is unchanged: 18 of 18 equivalence scenarios match and the default cases in
`tests/test_mechanical_regression.py` pass. The three `chitubox-mars5` cases there
(`pedestal:mars5`, `pedestal:mars5:part_to_part`, `overhang_bracket:mars5`) change and are not re-pinned.

