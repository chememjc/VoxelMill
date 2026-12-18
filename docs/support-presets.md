# Support presets

`voxelmill.presets` provides small, portable support recipes. A preset contains
only support overrides, so applying one keeps the printer, resin, process,
repair, assembly, and resource settings already selected by the caller.

The built-in names are:

| Name | Starting points |
| --- | --- |
| `light` | `spacing_mm = 4.0`, `pillar_diameter_mm = 0.7`, `contact_diameter_mm = 0.3`, `tip_base_diameter_mm = 0.7` (the cone is no wider than the pillar; new in 0.7.2) |
| `medium` | The default support values from `voxelmill.config` |
| `heavy` | `spacing_mm = 2.5`, `pillar_diameter_mm = 1.3`, `contact_diameter_mm = 0.5`, `trunk_diameter_mm = 1.8`, `tip_base_diameter_mm = 0` (keeps the neck derived from the 1.3 mm pillar) |
| `chitubox-mars5` | The [reference CHITUBOX configuration](#the-reference-chitubox-configuration) below, with cross bracing [matched to CHITUBOX Light](#measured-against-chitubox-light-2026-11-29); `break_point_diameter_mm = 0` is set explicitly |

The defaults (`medium`) take their look from CHITUBOX Light. Since 0.7.2 they are a
0.30 mm contact (0.35 before), 0.25 mm penetration (0.2 before), a 0.8 mm tip base on a 2 mm
cone, **no break-point ball** (it was 0.8 mm; the ball left a scar about twice the nominal
contact), 0.9 mm pillars, a 0.5 mm shortest tip (twice the penetration) and 0.6 mm cross braces
zigzagging between neighbouring pillars from 3 mm up. The values are VoxelMill's own and close
to Light's 0.3 / 0.8 / 0.8 mm; the measured reference is in
[reports/beta/chitubox-light.md](../reports/beta/chitubox-light.md), and the exact Light
transcription is the `chitubox-mars5` preset. A ball is opt-in (`support.break_point_diameter_mm`,
at least the contact diameter); one that does not fit its tip fails the contact. Every preset
stays editable; the settings-schema 4 files of older projects keep the values they stored.

Outside the contact a support never touches the model: `support.support_clearance_mm` (0.3 mm)
holds for every element, and a contact that collides tilts its tip (`support.tip_tilt_max_deg`)
or slides (`support.contact_shift_radius_mm`) before it is reported; see
[algorithms.md](algorithms.md#contact-zone-tilt-and-slide).

## The preset a resin selects

A resin profile can name the preset it applies on one printer, with
`support_preset = "NAME"` in its `[processes.<printer>]` table. The bundled
`sunlu-abs-like-gray.res` names `chitubox-mars5` for the Mars 5 Ultra, so
choosing that resin gives the Light-matched supports with no
`--support-preset` flag. The name must be a built-in preset or one the same
process embeds under `support_presets`; paths are refused. The resin's preset
takes the preset slot in the order below: it is applied after the resin's own
support table, an explicit `--support-preset` replaces it (the two are not
stacked), and `--set` beats both. The GUI resolves a chosen resin through the
same function, so the profile library, the configuration editor and the
first-run wizard apply it too. See [configuration.md](configuration.md#support-presets).

## The preset store

Support, process, island and model-class presets share one layered store
(`voxelmill.preset_store`). Each preset is a JSON file whose file stem is its id
(lower case letters, digits, `.`, `_`, `-`); the `name` field is only a display
name. Layers, highest priority first:

1. Each directory in `VOXELMILL_PROFILE_PATH`, as `<dir>/presets/<kind>/<id>.json`.
2. The user layer, `~/.config/voxelmill/presets/<kind>/<id>.json`, or
   `$XDG_CONFIG_HOME/voxelmill/presets/<kind>/<id>.json`. This is the only layer
   the program writes.
3. The project layer: read-only presets a loaded `.voxmil` project embeds.
4. Built-ins.

`<kind>` is `support`, `process`, `island` or `model_class`. A preset in a higher
layer shadows one with the same id below it; `voxelmill preset list` shows this
in the `layer` and `shadows` columns. Editing a built-in writes a user copy that
shadows it; `preset reset ID` (or deleting the copy) makes the built-in show
again. Built-in island presets are `off`, `physical`, `keepout` and
`ct-anatomical`.

A support, process or island document is
`{"schema_version": 1, "name": ..., "notes": [...], "<section>": {...}}` with
`support`, `process` or `island_handling` as the section; omitted keys keep their
defaults. A model class document is
`{"schema_version": 1, "name": ..., "model_class": {"description": "...", "overlay": {"support.spacing_mm": 3.5, ...}}}`.
Overlay keys are `section.key` settings paths. Overlays may not set the
`printer`, `resin` or `resources` sections or `assembly.model_class`.

Select a class with `--model-class NAME` or `assembly.model_class`; any class in
the store is valid, an unknown one fails with the list of known classes. The
built-in `anatomical` class now also sets `island_handling.mode` to `keepout`
(its other island values are the defaults, which equal the `keepout` island
preset). `voxelmill preset` is documented in [cli.md](cli.md).

When a project is saved with a model class that is not built in, the class
document is stored in the manifest under `embedded_presets.model_class`. Loading
the project registers it as the project layer, so the project opens and
re-slices where the class is not installed; a user or profile-path class with
the same id still takes precedence on that machine.

## Presets and the model class

A support preset replaces only the support table. The model class
(`assembly.model_class`, `--model-class`) is applied after it: defaults, printer,
resin, preset, **class overlay**, island preset (`--island-preset`), then explicit flags. A preset therefore never
turns the anatomical settings off; where a preset and the overlay set the same
key (for example `support.max_island_passes`), the overlay wins, and a
`--set support.max_island_passes=5` beats both. The `chitubox-mars5` preset
combined with `--model-class anatomical` is the recipe used in
[anatomical-models.md](anatomical-models.md). The class is not part of a
preset's JSON. Giving a preset to a stored project applies the overlay again,
because the preset has just replaced the support table.

`support.part_to_part_avoidance` (and `--part-to-part-avoidance`) weighs a plate
route against a shorter model anchor, and it applies **only** under
`support.model_anchor_policy = allow`. Under `last_resort` and `forbid` the plate
routes are always tried first, so the value has no effect.

Light and heavy are geometric starting points. They are not printer or resin
calibration claims. Values not present in light or heavy inherit the normal
settings when the preset is applied. Heavy sets its own tree trunk because a
trunk thinner than the pillars is raised to the pillar diameter: the default
1.2 mm trunk would give heavy's 1.3 mm branches no thicker trunk at all, and
1.8 mm keeps the default's 1.2 / 0.9 trunk-to-pillar ratio.

`chitubox-mars5` is a partial transcription of the reference configuration,
not a claim of equivalent geometry or print results. `presets.CHITUBOX_UNSET`
lists the missing measurements; portable `notes` explain them and the explicit
derivations. Its base is `skate` with a 10 mm touch diameter, 0.80 mm thickness,
`base_skate_length_mm=0` (circular until elongation is measured), and
`base_edge_slope_deg=-30`, VoxelMill's default undercut pry lip, so each foot
is narrower at the plate than at the top. The grayed CHITUBOX raft Slope of 30°
(from the platform) is not mapped: it described a chamfer widest at the plate,
and the preset now follows the single signed `base_edge_slope_deg` that every
base uses. Grid remains available for less resin and suction; `plate`
remains the solid-slab option.

The parameter meanings were checked against the
[official CHITUBOX manual](https://docs.chitubox.com/en-US/chitubox-basic/v1.9.5/setting-up/configure-support-parameters).
Its middle angle is relative to the vertical top segment, so the recorded
70° maps to VoxelMill's `pillar_angle_deg=20` measured from horizontal.
Earlier versions of this preset incorrectly used 70 here.

The remaining reference rows are accounted for as follows:

| Reference | Implementation or explicit limit |
| --- | --- |
| Top: no touch shape, cone connection | Existing tip cone, with no added bead; diameter/depth/length retain the recorded values. |
| Middle: cylinder | Existing nominal cylinder. |
| Small pillar: cone, 0.40 mm, upper/lower depths 0.25 mm | `small_pillar_mode="model"`, conical buried ends and independent depths. Its maximum whole-gap length is absent from the reference, so `0` disables selection until supplied. |
| Bottom: model depth 0.20 mm | `model_anchor_penetration_mm=0.20`, independent of the top depth. |
| Bottom: no contact shape, diameter 0.40 mm | No added bead. The diameter is still unmapped: the new bottom connector needs a transition length the reference does not supply. Its default remains a direct attachment with derived diameter. |
| Bottom: one contact point | One lower model contact per routed support; no multi-point bottom is inferred. |
| Raft: None | No spanning slab. Grayed raft Thickness feeds the per-foot skate (`0.80` mm already from Bottom). The grayed Slope 30° is not mapped; `base_edge_slope_deg=-30` is VoxelMill's own pry-lip default. |
| Cross: diameter 0.80 mm, initial crossing height 3.00 mm, min Z spacing 2.00 mm, not bidirectional | `brace_diameter_mm=0.80`; `brace_spacing_mm=7`, `brace_max_distance_mm=6`, `brace_min_height_mm=6` and `brace_pattern=x` give 2.3 to 2.5 cross joints per pillar per 10 mm with branching on, at lifts from 10 to 25 mm, against Light's 1.89, with the first cross near Light's height (see [the comparison](#measured-against-chitubox-light-2026-11-29)). The 2 mm minimum spacing is not used directly: Light places far fewer crosses than one per 2 mm. |
| Missing spacing, skate elongation, small-pillar max length | Default spacing, circular skate (`base_skate_length_mm=0`), and disabled small-pillar selection are stated, not measured equivalents. |

The `min_tip_length_mm=0.60` guardrail is derived as twice the recorded top
penetration; it is not a CHITUBOX measurement. The preset therefore remains a
starting point. The independent anchor and whole small-pillar geometry can be
configured completely without claiming to reconstruct those missing values.

The support section also includes `allow_part_to_part` and
`part_to_part_avoidance`. The boolean defaults to true and permits model
anchors for primary supports when enabled; avoidance `0`
lets model and plate routes compete by length, while `1` keeps the historical
plate preference and intermediate values require a proportionally shorter
model route. `brace_spacing_mm` (5 mm by default) sets vertical origin
spacing below each shoulder, `brace_max_length_mm` (30 mm by default) limits
the complete branch, and `brace_diameter_mm` and `brace_max_distance_mm`
independently control brace thickness and neighbor reach. **New in 0.5.4:**
`brace_destination` (`supports`, `base`, or `both`), `brace_pattern`
(`single`, `alternating`, or `x`), `brace_branches_per_node` (1–8),
`brace_angle_deg` (strictly between 0° and 90°), `brace_min_height_mm`, and
`brace_azimuth_deg` add destination, pattern, density, angle, height, and
orientation controls. Brace candidates always require a support-only grounded
path; model parts are never brace anchors, even when primary part-to-part
supports are enabled, unless **`brace_model_pillars`** (off by default) is
also set, in which case a model-anchored pillar with its own bottom connector
is grounded from the top of that connector like a plate pillar. Candidates
that intersect occupied model columns on the analysis grid are rejected and
counted.

`base_type` accepts `plate`, `none`, `pad`, `skate`, `skeleton`, `grid`, and
`hex`, plus `triangle` for triangulated foot connections.
The resolve default is `grid`; `plate` remains the solid-slab option.
`base_touch_diameter_mm` and
`base_thickness_mm` apply to the added bases and zero derives them from raft
settings; they remain invalid for `plate` and `none`. `base_skate_length_mm=0`
derives a round skate, `base_rotation_deg` rotates skate/grid geometry,
`base_strut_width_mm=0` derives nominal pillar width,
`base_cell_size_mm` is lattice pitch center-to-center for both `grid` and
`hex`, `base_edge_slope_deg` is the signed outer-wall angle from vertical for
every base including `plate` (negative undercuts, the default -30; positive
chamfers; `0` is vertical), and `base_min_foot_mm` is the narrowest plate
contact the undercut may leave (`0` derives it). Presets retain all these
keys even when the current base type does not use them, so switching modes does
not silently erase a user's values. The one consequence to know: switching back
to `plate` or `none` while `base_touch_diameter_mm` or `base_thickness_mm` is
still set is refused with `invalid_profile`, because those bases cannot express
them. Zero those fields rather than expecting them to be ignored.
`base_edge_slope_deg` is accepted by every base type, so it never blocks a switch. The generated base report measures actual
footprint area, openings, volume and connectivity; it does not establish
adhesion or strength.

```python
from voxelmill.config import resolve_settings
from voxelmill.presets import apply_preset, list_presets, load_preset, save_preset

print(list_presets())    # ('light', 'medium', 'heavy', 'chitubox-mars5')
settings = apply_preset(resolve_settings(), 'heavy')
custom = load_preset('path/to/support-preset.json')
settings = apply_preset(settings, custom)
save_preset('path/to/shared.json', 'functional', {
    'spacing_mm': 2.5,
    'pillar_diameter_mm': 1.4,
})
```

`load_preset` accepts a built-in name or an explicitly supplied JSON path. It
does not search user directories or discover profiles. Names are
case-insensitive for the three built-ins; every other string is treated as a
path.

Portable files have schema version 1 and exactly three top-level fields:

```json
{
  "schema_version": 1,
  "name": "functional",
  "support": {
    "spacing_mm": 2.5,
    "pillar_diameter_mm": 1.4
  }
}
```

The `support` object may contain only keys known to the resolved support
settings. It may be partial. The implementation merges it over a copy of the
full defaults and runs `validate_settings`, which rejects unknown fields,
invalid relationships, nonfinite numbers, and unsupported values. Applying a
preset validates the resulting complete settings and returns a new dictionary;
the input dictionary is unchanged.

`save_preset` writes UTF-8 JSON through a same-directory temporary file and an
atomic replacement. It accepts a preset dictionary, built-in name, or JSON
path, and also supports the convenient `save_preset(path, name, support)` form.
An optional `notes` array of strings is informational and survives preset
load/save; it does not alter settings. The reference preset uses it for source
attribution, derivations, and unresolved measurements.

The CLI offers `preset list`, `preset show NAME_OR_PATH`, and
`preset save --output FILE --name NAME` (saving the resolved support values).
`--support-preset NAME_OR_PATH` selects one for preparation or other configured
commands. The GUI **Parts → Support presets** submenu applies built-ins, loads
JSON or saves the current support section, with undo for application. All
options are also available through **Tasks → Run operation**.

## Measured against CHITUBOX Light (2026-11-29)

CHITUBOX Basic 2.3, Mars 5 Ultra machine profile (resin shown as ABS-like;
CHITUBOX has no separate support settings per resin), preset Light, auto
support `+All` at Middle accuracy. The supported models were exported as STL,
split into shells and measured; VoxelMill was run with the Sunlu resin and
`chitubox-mars5`, and its `--graph-out` graph measured the same way. The two
parts: a 20 mm cube lifted 25 mm, and `overhang_bracket.stl` lifted 4 mm
(CHITUBOX's default lift). "Joints" counts both ends of every cross on a
pillar; "tall" pillars are over 20 mm. The full method and the raw numbers
are in [reports/beta/chitubox-light.md](../reports/beta/chitubox-light.md).

| Raised cube | Light | VoxelMill before (15 mm) | VoxelMill now |
| --- | --- | --- | --- |
| Contacts / pillars to the plate | 76 / 31 | 67 / 67 | 67 / 67 |
| Pillar height | 24.3 mm | 23.0 mm | 23.0 mm |
| Cross braces | 77 | 66 | 166 |
| Cross joints per pillar | 4.55 | 1.97 | 4.96 |
| Cross joints per pillar per 10 mm | 1.89 | 0.86 | 2.15 |
| Angle, pattern | 45°, zigzag with some X | 45°, zigzag | 45°, zigzag |
| Lowest cross end above the plate | 5.1 mm (on a 1 mm raft and 1 mm boss) | 4.8 mm | 3.9 mm (on a 0.8 mm skate) |
| Vertical gap between joints (10th / median / 90th) | 0.5 / 2.4 / 6.9 mm | 12.2 / 15.0 / 18.0 mm | 1.2 / 4.0 / 6.9 mm |
| Braced neighbour distance (median / max) | 3.3 / 7.3 mm | 2.8 / 3.2 mm | 2.8 / 3.2 mm |
| Contacts merged into a neighbour's pillar | 45 of 76 | 0 | 0 |
| Support volume | 1.80 ml (with raft) | 1.46 ml | 1.65 ml |

| Overhang bracket | Light | VoxelMill before (15 mm) | VoxelMill now |
| --- | --- | --- | --- |
| Tall pillars | 79 (21 unbraced) | 66 (0 unbraced) | 66 (0 unbraced) |
| Cross braces | 154 | 62 | 225 |
| Cross joints per tall pillar per 10 mm | 1.16 (1.58 on braced ones) | 0.57 | 2.13 |
| Lowest cross end above the plate | 4.1 mm (on a 1 mm raft) | 13.6 mm | 4.7 mm |
| Branch links into a neighbour's pillar | 27 | 0 | 0 |
| Support volume | 3.51 ml (with raft) | 2.53 ml | 2.73 ml |

The 15 mm brace spacing was the cause of the sparse bracing: it gave less
than half of Light's crosses on tall pillars. With 4 mm spacing and a 6 mm
minimum origin height VoxelMill now has slightly more crosses than Light on
the cube (+14 % per 10 mm) and more on the bracket, where Light leaves its
leaning edge pillars unbraced. The values alone do this; `_brace` is
unchanged. Two differences remain:

- Light mixes X pairs (14) with zigzags (21) on the cube; the preset now
  uses `brace_pattern = "x"`, which draws X pairs everywhere (see the
  branching section for the final values).
- Light hangs most contacts from a neighbour: a short vertical post drops
  about 4 mm below the tip, then a 45° link about 3.3 mm long joins the
  neighbouring pillar (1 to 4 branches per receiving pillar, up to 6). That is
  why it has 31 pillars to the plate under 76 contacts. VoxelMill routes every
  contact to its own foot unless `join_trunks` is on under a plate-first
  anchor policy, and then only for contacts no simple route reaches. Making
  that the first choice is a routing change; see VM-136 in ISSUES.md.
  The two tables above were measured with branching off; the preset now
  turns it on, with the values in the next section.

### Branching to neighbours

`chitubox-mars5` sets `support.branch_to_neighbours = true` and
`branch_post_length_mm = 1`. A contact that would stand on its own plate
pillar first tries to hang from a neighbour's: a 1 mm vertical post under its
2 mm tip, then a link at `branch_angle_deg` (45°) into a plate pillar within
1.5 × `spacing_mm` across, which then carries at most
`max_contacts_per_trunk` contacts (4). The link must clear the model, every
other support and every tip, with `support_clearance_mm`. When no link fits
the contact gets its own pillar as before. Light's links join about 6.2 mm
below the contact, tip included; a 2 mm post joined 7.8 mm below, a 1 mm post
6.6 mm.

With branching on there are half as many pillars, and the cross values from
the first comparison no longer held (the alternating pattern at 4 mm gave 1.00
joints per pillar per 10 mm). The preset now draws X pairs at 3.5 mm
(`brace_pattern = "x"`, `brace_spacing_mm = 3.5`; `brace_min_height_mm` stays
6 mm). Measured on the same two parts (2026-11-30):

| | Light | Branching off (4 mm, zigzag) | Branching on, first values (2 mm post, 4 mm, zigzag) | Final preset (1 mm post, 3.5 mm, X) |
| --- | --- | --- | --- | --- |
| Cube: contacts / pillars to the plate | 76 / 31 | 67 / 67 | 67 / 33 | 67 / 33 |
| Cube: contacts hanging from a neighbour | 45 | 0 | 34 | 34 |
| Cube: branches per receiving pillar | 1 to 4, at most 6 | -- | 1 (28 pillars), 2 (3) | 1 (32 pillars), 2 (1) |
| Cube: link length (median) | 3.3 mm | -- | 4.8 mm | 4.5 mm |
| Cube: link joint below the contact (median) | 6.2 mm | -- | 7.8 mm | 6.6 mm |
| Cube: cross joints per pillar per 10 mm | 1.89 | 2.15 | 1.00 | 2.27 |
| Cube: lowest cross end above the plate | 5.1 mm (on a raft) | 3.9 mm | 3.7 mm | 4.8 mm |
| Cube: unbraced pillars | 0 | 0 | 1 | 3 |
| Cube: support volume | 1.80 ml (with raft) | 1.65 ml | 1.17 ml | 1.20 ml |
| Bracket: pillars to the plate | -- | 165 | 140 | 141 |
| Bracket: branch links into a neighbour's pillar | 27 | 0 | 25 | 26 |
| Bracket: link joint below the contact (median) | 6.4 mm | -- | 7.9 mm | 6.8 mm |
| Bracket: tall pillars (over 20 mm) | 79 | 66 | 41 | 42 |
| Bracket: cross joints per tall pillar per 10 mm | 1.16 (1.58 braced) | 2.13 | 2.03 | 3.87 |
| Bracket: lowest cross end above the plate | 4.1 mm | 4.7 mm | 4.0 mm | 2.9 mm |
| Bracket: support volume | 3.51 ml (with raft) | 2.73 ml | 2.29 ml | 2.34 ml |

What the settings can and cannot do:

- Cross density on the cube is met. The X pattern at 3.5 mm gives 2.27; at
  4 mm or more it falls to 1.7 or less, and the alternating pattern reaches
  1.9 only with `brace_max_distance_mm` of 5 mm or more, which puts crosses
  as low as 0.5 to 1.7 mm above the plate.
- The bracket is above Light's range. Light leaves its leaning edge pillars
  unbraced, and the tall pillars of the bracket are a different set after
  branching (42, Light 79). No preset value brings the bracket to 1.2 to
  1.6 and keeps the cube at 1.89 or more: the cube-to-bracket ratio is about
  0.65 here and 1.6 in Light.
- Link length and joint depth are limited by the contact lattice. A link's
  sideways run is the distance between two pillars, at least `spacing_mm`
  (3 mm), so the link is 4.4 to 4.8 mm long at 45°, where Light's is 3.3 mm.
  A smaller `spacing_mm` shortens links but adds contacts (2.5 mm gives 93
  against Light's 76). A post under 1 mm and a steeper or shallower
  `branch_angle_deg` did not bring the median closer.
- Branches per receiving pillar stay at 1 or 2. `branch_post_length_mm`,
  `max_contacts_per_trunk` (4 to 8 gave the same plan) and the angle do not
  change it; a larger `spacing_mm` (3.3 mm) gives 2 for a third of the
  pillars but only 63 contacts. Light picks its trunks first and hangs the
  rest from the busiest; `find_trunk_link` takes the nearest pillar for each
  contact in turn, so a change there (prefer a trunk that already carries a
  branch, within `max_contacts_per_trunk`) is what would give 3 or 4.

## The reference CHITUBOX configuration

This is the known-good CHITUBOX configuration, transcribed from a working Mars 5 Ultra print. `chitubox-mars5` is built from it.

| Segment | Parameter | Value |
|---|---|---|
| Top | Touch Shape | None |
| Top | Contact Depth | 0.30 mm |
| Top | Connection Shape | Cone |
| Top | Tip Upper Diameter | 0.30 mm |
| Top | Tip Down Diameter | 0.80 mm |
| Top | Connection Length | 2.00 mm |
| Middle | Shape | Cylinder |
| Middle | Diameter | 0.80 mm |
| Middle | Angle | 70.00° |
| Middle | Small Pillar Shape | Cone |
| Middle | Small Pillar Diameter | 0.40 mm |
| Middle | Small Pillar Upper Depth | 0.25 mm |
| Middle | Small Pillar Lower Depth | 0.25 mm |
| Middle | Max Cross Structure Spacing | 30.00 mm |
| Middle | Cross Start Height | 3.00 mm |
| Bottom | Platform Touch Shape | Skate |
| Bottom | Touch Diameter | 10.00 mm |
| Bottom | Thickness | 0.80 mm |
| Bottom | Model Contact Shape | None |
| Bottom | Contact Diameter | 0.40 mm |
| Bottom | Contact Depth | 0.20 mm |
| Bottom | Contact Point | 1 |
| **Raft** | **Raft Shape** | **None** |

**The Raft tab reads `Shape: None`, and every other raft field is greyed out.**
The known-good print therefore uses **no raft at all** -- supports land directly
on the plate with a 10 mm "skate" foot, 0.80 mm thick. The greyed values are
CHITUBOX's defaults for when a raft *is* enabled and are recorded here only as
a starting point, explicitly uncalibrated: Area Ratio 110 %, Thickness 1.00 mm,
Height 1.80 mm, Slope 30°, Grid Side Length 2.00 mm, Grid Width 2.00 mm.

## Process presets

Process presets are the same portable format with a `process` table instead of
`support`. They never carry printer hardware. Built-ins are uncalibrated
starting points:

| Name | Starting points |
| --- | --- |
| `fine` | `layer_height_mm = 0.03` when the printer range allows it, otherwise `0.05` |
| `default` | The default process values from `voxelmill.config` |
| `fast` | `layer_height_mm = 0.1`, `bottom_layers` one below the default when valid |

```python
from voxelmill.config import resolve_settings
from voxelmill.presets import (
    apply_process_preset, list_process_presets, load_process_preset,
    save_process_preset,
)

print(list_process_presets())  # ('fine', 'default', 'fast')
settings = apply_process_preset(resolve_settings(), 'fast')
save_process_preset('path/to/process.json', 'draft', {
    'layer_height_mm': 0.1,
    'bottom_layers': 3,
})
```

```json
{
  "schema_version": 1,
  "name": "draft",
  "process": {
    "layer_height_mm": 0.1,
    "bottom_layers": 3
  }
}
```

CLI: `preset list --kind process`, `preset show fine --kind process`, and
`preset save --kind process --name NAME --output FILE`. `--process-preset`
applies after `--support-preset` and before `--set` on every settings-resolving
command.

### Bracing branched pillars at a low lift (2026-11-30)

The 3.5 mm values above were tuned on parts lifted 25 mm. At a 10 mm lift
the pillars are 8 mm tall and every one is split by a neighbour's branch
joint, and the cube got no braces. `_brace` now measures a pillar from its
foot to its top across the branch joint, and a brace may touch the pillar's
own branch links. With branching on, pillars are about 5 mm apart, so the
preset sets `brace_max_distance_mm = 6` and `brace_spacing_mm = 7`. Cross
joints per pillar per 10 mm: cube lifted 10 mm 2.31 (was 0), lifted 25 mm
2.48 (was 2.27, Light 1.89); bracket lifted 4 mm 1.85 per tall pillar (was
3.87, Light 1.16), lifted 10 mm 2.12 (was 3.81). Details are in
`reports/beta/chitubox-light.md`.
