"""Every setting, declared once.

``FIELDS`` maps each ``section.key`` path of the resolved settings tree to a
:class:`Field`: how to validate its value, and how the editor and help present
it. ``config.DEFAULTS`` holds the default values; everything else about a
setting lives here:

* ``config.validate_settings`` checks every field with :func:`check_field`,
  then applies the rules that relate several fields to each other;
* ``gui/settings_table.py`` builds the editor's descriptors (tier, risk, unit,
  slider range, choices, CLI flag) from these entries;
* ``gui/helptext.py`` reads the help text from here.

Adding a setting means a default in ``config.DEFAULTS`` and an entry here
(``tests/test_settings_schema.py`` fails until both exist), plus a cross-field
rule in ``validate_settings`` if it constrains another setting.
"""
from __future__ import annotations

from dataclasses import dataclass
import math

from .contracts import VoxelMillError

BASE_TYPES = ('plate', 'none', 'pad', 'skate', 'skeleton', 'grid', 'hex', 'triangle')
#: Steepest undercut (negative degrees from vertical) the base edge allows.
BASE_EDGE_SLOPE_MIN_DEG = -60.0
MODEL_ANCHOR_SHAPES = ('cone', 'cylinder')
SMALL_PILLAR_MODES = ('middle', 'model')
SMALL_PILLAR_SHAPES = ('cone', 'cylinder')
TIP_SHAPES = ('cone', 'cylinder')
BRACE_DESTINATIONS = ('supports', 'base', 'both')
BRACE_PATTERNS = ('single', 'alternating', 'x')
SUPPORT_VOID_POLICIES = ('fail', 'ignore', 'fill')
MODEL_ANCHOR_POLICIES = ('allow', 'last_resort', 'forbid')
ISLAND_BLOCKED_POLICIES = ('support', 'fine_tip', 'skip')
ISLAND_MODES = ('off', 'physical', 'keepout')
ISLAND_KEEPOUT_ACTIONS = ('auto', 'support', 'fine_tip', 'truncate')
ISLAND_OVERRIDE_TIPS = ('fine_tip', 'support')
ISLAND_REMAINING = ('truncate', 'keep', 'fail')
MODEL_CLASSES = ('mechanical', 'anatomical')
VALIDATION_PROFILES = ('strict', 'display_model')
GOO_READER_MIRROR_MODES = ('auto', 'ignore', 'apply')
GOO_MOTION_MODES = ('printer', 'per_layer')
TRANSITION_CURVES = ('linear', 'chitubox')


@dataclass(frozen=True)
class Field:
    """One setting's rule and presentation.

    ``kind`` is one of:

    * ``number``: finite, at least ``minimum`` (strictly above it when
      ``positive``), at most ``maximum``, below ``below``; ``integer`` also
      requires an int;
    * ``int``: an int. With a ``message`` and no ``count`` the type and range
      are checked together and share that message;
    * ``int_or_auto``: the string ``auto`` or an int from ``minimum`` to
      ``maximum`` (the setting resolves ``auto`` itself);
    * ``optional_number``: None or a number checked as ``number``;
    * ``auto_number``: the text ``auto`` or a number checked as ``number``;
    * ``bool``, ``text`` (nonempty string), ``optional_text`` (None or a
      nonempty string), ``text_list`` (nonempty list of nonempty strings),
      ``choice`` (one of ``choices``), ``currency``;
    * ``motion``: validated separately by ``config._validate_motion``.

    ``count`` makes the value a list of exactly that many elements, each
    checked as above. ``message`` replaces the generated error text where a
    specific wording is part of the contract.
    """
    kind: str
    minimum: float = 0
    positive: bool = False
    maximum: float | None = None
    below: float | None = None
    integer: bool = False
    count: int | None = None
    choices: tuple | None = None
    message: str | None = None
    # Presentation
    tier: str = 'advanced'
    risk: str = 'normal'
    unit: str | None = None
    label: str | None = None
    value_type: str | None = None
    range: tuple | None = None
    flag: str | None = None
    help: str | None = None
    # How the command line differs from the value's own type: 'text' takes the
    # raw string (the setting converts it), 'open' takes any string where the
    # field's choices are only the built-in ones.
    flag_kind: str | None = None
    # Appended to the help of the flag only.
    flag_note: str | None = None


def _error(message):
    raise VoxelMillError('invalid_profile', message)


def _number(value, name, minimum=0, positive=False):
    if type(value) not in (int, float) or not math.isfinite(value):
        _error(f'{name} must be a finite number')
    if value < minimum or (positive and value == minimum):
        _error(f'{name} must be {">" if positive else ">="} {minimum}')


def known_model_classes():
    """Built-in classes first, then every user, profile-path and project class."""
    try:
        from .preset_store import list_model_classes
        found = list_model_classes()
    except Exception:  # an unreadable store must not break validation
        found = ()
    return tuple(MODEL_CLASSES) + tuple(c for c in found if c not in MODEL_CLASSES)


def _check_model_class(value):
    known = known_model_classes()
    if not isinstance(value, str) or value not in known:
        _error(f'assembly.model_class {value!r} is not a known model class; '
               f'known classes: {", ".join(known)}. Create one with '
               f'`voxelmill preset create --kind model-class`.')


def check_field(path, value, field):
    """Raise ``invalid_profile`` when ``value`` breaks ``field``'s rule."""
    kind = field.kind
    if field.count is not None:
        if not isinstance(value, list) or len(value) != field.count:
            _error(f'{path} must contain {field.count} values')
        for item in value:
            _number(item, path, field.minimum, field.positive)
            if field.maximum is not None and item > field.maximum:
                _error(field.message or f'{path} must be <= {field.maximum}')
            if kind == 'int' and type(item) is not int:
                _error(field.message or f'{path} must be an integer')
        return
    if kind == 'number':
        _number(value, path, field.minimum, field.positive)
        if field.maximum is not None and value > field.maximum:
            _error(field.message or f'{path} must be <= {field.maximum}')
        if field.below is not None and not value < field.below:
            _error(field.message or f'{path} must be less than {field.below}')
        if field.integer and type(value) is not int:
            _error(f'{path} must be an integer')
    elif kind == 'int':
        if field.message is not None:
            upper = math.inf if field.maximum is None else field.maximum
            if type(value) is not int or not field.minimum <= value <= upper:
                _error(field.message)
        else:
            _number(value, path, field.minimum, field.positive)
            if type(value) is not int:
                _error(f'{path} must be an integer')
    elif kind == 'int_or_auto':
        upper = math.inf if field.maximum is None else field.maximum
        if value != 'auto' and (type(value) is not int or not field.minimum <= value <= upper):
            _error(field.message or f'{path} must be auto or an integer from {field.minimum} to {upper}')
    elif kind == 'optional_number':
        if value is not None:
            _number(value, path, field.minimum, field.positive)
            if field.maximum is not None and value > field.maximum:
                _error(field.message or f'{path} must be <= {field.maximum}')
    elif kind == 'auto_number':
        if value != 'auto':
            _number(value, path, field.minimum, field.positive)
            if field.maximum is not None and value > field.maximum:
                _error(field.message or f'{path} must be <= {field.maximum}')
    elif kind == 'bool':
        if type(value) is not bool:
            _error(f'{path} must be boolean')
    elif kind == 'text':
        if not isinstance(value, str) or not value.strip():
            _error(f'{path} must be a nonempty string')
    elif kind == 'optional_text':
        if value is not None and (not isinstance(value, str) or not value.strip()):
            _error(field.message or f'{path} must be null or a nonempty string')
    elif kind == 'text_list':
        if not isinstance(value, list) or not value or not all(isinstance(x, str) and x for x in value):
            _error(f'{path} must be a nonempty list of strings')
    elif kind == 'choice' and path == 'assembly.model_class':
        _check_model_class(value)
    elif kind == 'choice':
        numeric = all(type(c) is int for c in field.choices)
        if (numeric and type(value) is not int) or value not in field.choices:
            _error(field.message or f'{path} must be one of {", ".join(map(str, field.choices))}')
    elif kind == 'currency':
        if not isinstance(value, str) or not value.strip():
            _error(f'{path} must be a nonempty string')
        # The GOO header stores the currency in an 8-byte ASCII field, so a
        # value that cannot be written there is rejected when it is set.
        try:
            encoded = value.encode('ascii', 'strict')
        except UnicodeError:
            _error(f'{path} must be ASCII; the GOO header field is 8 ASCII bytes')
        if len(encoded) > 8:
            _error(f'{path} must be at most 8 ASCII bytes')
    elif kind != 'motion':
        raise ValueError(f'unknown field kind {kind!r} for {path}')


#: Every leaf of ``config.DEFAULTS`` except ``schema_version``, in its order.
FIELDS: dict[str, Field] = {
    'printer.id': Field('text', tier='expert', risk='caution', help='Printer identifier, matched against the resin process table to select the exposure and motion settings for this machine.'),
    'printer.name': Field('text', tier='expert', help='Machine name, written into the GOO or CTB header.'),
    'printer.build_mm': Field('number', count=3, positive=True, tier='expert', risk='caution', unit='mm', help='Build width, depth, height in mm, as a JSON array. Width/depth must match pixels times pitch.'),
    'printer.pixels': Field('int', count=2, positive=True, message='Pixel dimensions must be integers', tier='expert', risk='caution', help='LCD width and height in pixels, as a JSON array of integers.'),
    'printer.pixel_pitch_mm': Field('number', count=2, positive=True, tier='expert', risk='caution', unit='mm', help='Pixel width and height in mm, as a JSON array.'),
    'printer.edge_clearance_mm': Field('number', tier='advanced', unit='mm', range=(0.0, 50.0), help='Margin kept clear from the build plate edges when placing and validating parts, in mm on every side. Twice this value must be less than the shorter build dimension, or no usable build area remains.'),
    'printer.image_mirror_x': Field('bool', tier='expert', risk='caution', help='Mirror the exported raster left to right before writing it, to match the LCD orientation of this machine.'),
    'printer.image_mirror_y': Field('bool', tier='expert', risk='caution', help='Mirror the exported raster top to bottom before writing it, to match the LCD orientation of this machine.'),
    'printer.raster_phase_px': Field('number', count=2, minimum=-1.0, maximum=1.0, range=(-1.0, 1.0), tier='expert', risk='caution', unit='px', help='Sub-pixel shift of the sampling lattice against the part, in pixels of the exported image as [x, y] (x to the right, y down the image rows). CHITUBOX samples each pixel at its centre but lands a part\'s bounding box on the pixel lattice, which moves it by -0.5 px in x and +0.5 px in y on average; the default [-0.5, 0.5] puts a VoxelMill slice on the same pixels as a CHITUBOX slice on average. [0, 0] keeps the part exactly where the mesh puts it (releases up to 0.6.6). A mirrored image axis flips the sign in the raster. Support contacts, island seeds, the plate clip measurement, elephant-foot compensation and the layer view all follow it.'),
    'printer.goo_header_mirror_x': Field('choice', choices=('auto', 'on', 'off'), message='printer.goo_header_mirror_x must be auto, on or off', tier='expert', risk='caution', help='The mirror_x byte written to the GOO header, independent of image_mirror_x (which flips pixels). auto copies image_mirror_x; on or off forces it. The Mars 5 Ultra profile uses on with unmirrored pixels, as CHITUBOX does.'),
    'printer.goo_header_mirror_y': Field('choice', choices=('auto', 'on', 'off'), message='printer.goo_header_mirror_y must be auto, on or off', tier='expert', risk='caution', help='The mirror_y byte written to the GOO header, independent of image_mirror_y (which flips pixels). auto copies image_mirror_y; on or off forces it.'),
    'printer.goo_reader_header_mirror': Field('choice', choices=GOO_READER_MIRROR_MODES, message='printer.goo_reader_header_mirror must be auto, ignore or apply', tier='expert', risk='caution', help='How reading a GOO file back treats its header mirror bytes. auto applies them for the machines known to need it and ignores them elsewhere; ignore never flips the pixels; apply always does.'),
    'printer.goo_motion_mode': Field('choice', choices=GOO_MOTION_MODES, message='printer.goo_motion_mode must be printer or per_layer', tier='expert', risk='caution', help='Who drives the lift and retract motion of a GOO file. printer writes per_layer_settings 0 and the machine uses its own release motion (what CHITUBOX writes for the Mars 5 Ultra). per_layer writes 1 and the machine obeys the motion values of every layer record; it needs lift heights of at least 1 mm and speeds of at least 10 mm/min.'),
    'printer.transition_curve': Field('choice', choices=TRANSITION_CURVES, message='printer.transition_curve must be linear or chitubox', tier='expert', help='Transition exposure curve that this printer profile selects. Used when process.transition_curve is linear. chitubox steps down by (bottom - normal) / (bottom_layers + transition_layers + 1) per transition layer.'),
    'printer.image_mirror_verified': Field('bool', tier='expert', risk='caution', help='Whether the mirror settings above have been checked against an actual printed part. False keeps a goo_orientation_unverified warning on every export; true suppresses it.'),
    'printer.layer_height_range_mm': Field('number', count=2, positive=True, tier='expert', unit='mm', help='Hard minimum and maximum layer height in mm, as a JSON array.'),
    'printer.output_formats': Field('text_list', tier='expert', help='Export formats this printer profile accepts: goo and/or ctb. slice, convert, reslice and the editor export refuse any other output format with output_format_unsupported. Must be a nonempty list of known format names; records the printer format, not hardware verification status.'),
    'printer.motion': Field('motion', help='Reference motion fields as a JSON object; these are not a calibrated timing or strength model.'),
    'resin.id': Field('text', tier='advanced', help='Resin identifier, recording which resin these settings belong to in saved profiles and project files.'),
    'resin.name': Field('text', tier='advanced', help='Resin profile name, written into the GOO or CTB header.'),
    'resin.density_g_cm3': Field('number', tier='advanced', unit='g/cm³', range=(0.0, 5.0), help='Resin density. 0 means unknown; no weight is estimated.'),
    'resin.cost_per_liter': Field('number', tier='advanced', range=(0.0, 1000000.0), help='Resin price per liter in the chosen currency. 0 means unknown.'),
    'resin.currency': Field('currency', tier='advanced', help='Currency symbol or code used for cost figures. Must be a nonempty ASCII string of at most 8 bytes, the size of the GOO header currency field.'),
    'process.layer_height_mm': Field('number', positive=True, tier='simple', unit='mm', range=(0.001, 1.0), flag='--layer-height-mm', help='Sliced layer thickness, in mm. Must fall within printer.layer_height_range_mm.'),
    'process.bottom_exposure_s': Field('number', positive=True, tier='simple', unit='s', range=(0.01, 300.0), flag='--bottom-exposure-s', help='Exposure time for each bottom layer, in seconds. Longer than the normal exposure so the first layers stick to the plate.'),
    'process.normal_exposure_s': Field('number', positive=True, tier='simple', unit='s', range=(0.01, 300.0), flag='--exposure-s', help='Exposure time for each normal layer after the bottom and transition layers, in seconds.'),
    'process.bottom_layers': Field('int', tier='simple', range=(0, 1000), flag='--bottom-layers', help='Number of initial layers exposed at bottom_exposure_s for plate adhesion.'),
    'process.transition_layers': Field('int', tier='simple', range=(0, 1000), flag='--transition-layers', help='Number of layers after the bottom layers whose exposure ramps linearly from bottom_exposure_s to normal_exposure_s. 0 jumps straight to normal exposure on the next layer.'),
    'process.transition_curve': Field('choice', choices=TRANSITION_CURVES, message='process.transition_curve must be linear or chitubox', tier='advanced', help='Exposure ramp across the transition layers. linear ends one step above normal exposure and has transition_layers + 1 equal steps. chitubox reproduces CHITUBOX: the step is spread over bottom_layers + transition_layers + 1, so the last transition layer is still well above normal. linear defers to printer.transition_curve.'),
    'process.bottom_rest_after_exposure_s': Field('number', help='Dwell time after curing a bottom layer, before the plate lifts.'),
    'process.normal_rest_after_exposure_s': Field('number', flag='--rest-s', help='Dwell time after curing a normal layer, before the plate lifts.'),
    'process.bottom_settle_before_exposure_s': Field('number', help='Dwell time after reaching a bottom layer print position, before exposure starts, to let resin settle.'),
    'process.normal_settle_before_exposure_s': Field('number', help='Dwell time after reaching a normal layer print position, before exposure starts, to let resin settle.'),
    'process.bottom_wait_after_lift_s': Field('number', help='Dwell time after the lift and retract motion for a bottom layer, before the next layer begins.'),
    'process.normal_wait_after_lift_s': Field('number', help='Dwell time after the lift and retract motion for a normal layer, before the next layer begins.'),
    'process.elephant_foot_compensation_mm': Field('number', tier='advanced', risk='caution', unit='mm', flag='--elephant-foot-mm', help='Radius, in mm, shrunk from the exported bottom layers to counter elephant-foot overcure widening, ramping linearly to zero over elephant_foot_layers. 0 disables it; values above 1.0 mm are rejected because they would erase bottom geometry instead of compensating it.'),
    'process.elephant_foot_layers': Field('int', flag='--elephant-foot-layers', help='Number of layers the elephant-foot compensation ramps down to zero over. 0 derives the count from bottom_layers.'),
    'process.lift_above_raft_mm': Field('optional_number', value_type='optional_float', tier='advanced', unit='mm', range=(0.0, 50.0), flag='--lift-above-raft-mm', help='Height of the lowest model point above the plate, in mm, when the supports end in a raft or base. null keeps the placement\'s own model lift.'),
    'process.shrink_percent_xy': Field('number', minimum=-2.0, tier='expert', risk='uncalibrated', unit='%', help='Slice-time XY scale correction, as a percent, applied about the plate center without changing the source mesh. 0 disables it; uncalibrated.'),
    'process.shrink_percent_z': Field('number', minimum=-2.0, tier='expert', risk='uncalibrated', unit='%', help='Slice-time Z scale correction, as a percent. 0 disables it; uncalibrated.'),
    'process.tolerance_offset_mm': Field('number', minimum=-2.0, tier='expert', risk='uncalibrated', unit='mm', help='Morphological radius applied to normal layers: positive erodes for over-cure, negative dilates. 0 disables it; uncalibrated.'),
    'process.bottom_tolerance_offset_mm': Field('number', minimum=-2.0, tier='expert', risk='uncalibrated', unit='mm', help='Morphological radius applied to bottom layers only, same convention as tolerance_offset_mm. 0 disables it; uncalibrated.'),
    'process.antialias_levels': Field('choice', choices=(1, 2, 4), message='process.antialias_levels must be 1, 2 or 4', help='Grayscale supersampling factor for the exported raster. 1 is binary occupancy; 2 or 4 supersample to coverage grayscale.'),
    'process.antialias_supports': Field('bool', help='Grayscale-antialias support tips as well when antialias_levels is above 1, instead of keeping them binary. Only takes effect where model and support occupancy can be rasterized separately; otherwise the export records antialias_supports_unseparated instead of honoring it.'),
    'hollow.enabled': Field('bool', tier='advanced', risk='caution', help='Voxel-hollow the solid before export, leaving a shell of the configured wall thickness.'),
    'hollow.wall_thickness_mm': Field('number', positive=True, help='Depth eroded inward from the outer surface to carve the hollow cavity, in mm.'),
    'hollow.voxel_size_mm': Field('number', tier='expert', risk='caution', unit='mm', help='Voxel pitch for hollowing, in mm. 0 derives it from the wall thickness.'),
    'hollow.mode': Field('choice', choices=('inner', 'bottom_open'), message='hollow.mode must be inner or bottom_open', help='inner keeps the cavity fully enclosed. bottom_open extends it through the base of the part so it opens to the exterior there instead of being sealed.'),
    'hollow.min_wall_thickness_mm': Field('number', positive=True, help='Threshold the thickness command checks measured wall regions against. A report floor, not a parameter hollowing itself enforces.'),
    'hollow.drain_diameter_mm': Field('number', positive=True, help='Diameter of the drain hole punched per enclosed cavity so trapped resin can escape, in mm.'),
    'hollow.vent_diameter_mm': Field('number', positive=True, help='Diameter of the vent hole punched per enclosed cavity alongside the drain hole, in mm.'),
    'hollow.infill': Field('choice', choices=('none', 'grid', 'hex', 'gyroid'), message='hollow.infill must be none, grid, hex or gyroid', help='none leaves the hollow cavity open. grid, hex, and gyroid fill it with that lattice at infill_pitch_mm, unioned in before the drain and vent holes are punched.'),
    'hollow.infill_pitch_mm': Field('number', positive=True, help='Lattice cell spacing for the hollow infill, in mm. Only applies when infill is not none.'),
    'support.automatic': Field('bool', tier='simple', flag='--auto-supports', help='Sample downward-facing surfaces automatically. Off leaves only manual, island and correction contacts.'),
    'support.auto_bracing': Field('bool', tier='simple', label='Enable bracing', flag='--auto-bracing', help='Add the diagonal brace network between standing supports after routing. Off leaves unbraced pillars.'),
    'support.allow_part_to_part': Field('bool', tier='advanced', risk='caution', flag='--part-to-part-supports', help='Allow primary supports to anchor on model material. Brace networks require a continuous support-only path to the plate or generated base, unless brace_model_pillars also admits a model-anchored pillar\'s own bottom connector into that grounding.'),
    'support.drop_attached_unroutable': Field('bool', flag='--drop-attached-unroutable', help='After routing, drop contacts that will not fit if they already have material one printer layer below. Island and manual contacts are never dropped.'),
    'support.tree_supports': Field('bool', tier='advanced', risk='caution', flag='--tree-supports', help='Cluster nearby vertical plate supports onto one trunk with branches. Off keeps independent pillars.'),
    'support.contour_supports': Field('bool', tier='advanced', risk='caution', flag='--contour-supports', help='Also sample the outer perimeter of downward-face clusters, not just face centroids and interior lattices.'),
    'support.boundary_supports': Field('bool', tier='advanced', risk='caution', flag='--boundary-supports', help='Also sample open mesh boundary edges (crop cuts). Closed solids add none.'),
    'support.tree_cluster_mm': Field('number', help='Tree cluster radius. 0 uses twice the support spacing.'),
    'support.trunk_diameter_mm': Field('number', tier='advanced', unit='mm', range=(0.0, 10.0), label='Tree trunk diameter', flag='--trunk-diameter-mm', help='Diameter of the shared trunk under a tree support, in mm. A value below the branch (pillar) diameter is raised to it, so 0 gives a trunk as thick as its branches. When the thicker trunk would hit the model or another support, the tree falls back to independent pillars and the report says why. The resolved base touch diameter must exceed it.'),
    'support.part_to_part_avoidance': Field('number', tier='advanced', risk='caution', range=(0.0, 1.0), flag='--part-to-part-avoidance', help='0: compare routes equally by length. 1: prefer any available plate route. At 0.5 a model route must be less than half the plate route length.'),
    'support.spacing_mm': Field('number', positive=True, tier='simple', unit='mm', range=(0.2, 50.0), flag='--support-spacing-mm', help='Nominal distance between automatic contacts on a downward surface. Also the scale for several derived limits, including the branch search radius and the default tree cluster.'),
    'support.contact_diameter_mm': Field('number', positive=True, help='Diameter of the tip where it touches the model. The single biggest influence on how much of a mark a support leaves.'),
    'support.penetration_mm': Field('number', help='How far the tip is driven past the contact point into the model, so support and model union into one solid instead of touching shells.'),
    'support.tip_shape': Field('choice', choices=TIP_SHAPES, flag='--tip-shape', help='Top contact shape. Cone tapers from the tip-base diameter to the contact diameter; cylinder keeps the contact diameter.'),
    'support.break_point_diameter_mm': Field('number', flag='--break-point-diameter-mm', help='Optional ball at the top contact for a controlled snap-off. 0 (the default) turns it off. When set it must be at least the contact diameter and must fit in the tip length plus penetration; a ball that does not fit the tip fails the contact.'),
    'support.pillar_diameter_mm': Field('number', positive=True, help='Diameter of the straight middle segment of a support. The thin pillar keys can override it for short runs.'),
    'support.tip_length_mm': Field('number', positive=True, help='Length of the tapered tip between the pillar and the contact. Shortened automatically when a contact sits closer to the material below than this.'),
    'support.tip_base_diameter_mm': Field('number', help='Tip cone lower diameter (default 0.8 mm). 0 derives it from the nominal pillar diameter. Keep it no wider than the pillar so the cone does not flare out of a thinner pillar.'),
    'support.model_anchor_shape': Field('choice', choices=TIP_SHAPES, flag='--model-anchor-shape', help='Shape of the bottom connector between the lower model surface and the middle pillar. Cone tapers from the middle pillar radius down to the buried endpoint; cylinder keeps one diameter throughout.'),
    'support.model_anchor_length_mm': Field('number', help='How far the bottom connector rises above the lower model surface before the middle pillar takes over. 0 removes the separate connector, so the middle pillar meets the surface directly.'),
    'support.model_anchor_diameter_mm': Field('number', help='Diameter of the bottom connector where it is buried in the lower model, which is the mark it leaves on that surface. 0 derives it from the middle pillar diameter. Needs a nonzero anchor length.'),
    'support.model_anchor_penetration_mm': Field('number', help='How far the bottom connector is buried below the lower model surface, so the two form one solid rather than touching shells. Separate from the top contact penetration. The surface height comes from the analysis raster, so it is only as exact as that pitch.'),
    'support.pillar_angle_deg': Field('number', positive=True, flag='--pillar-angle-deg', help='Shallowest angle from horizontal an angled branch may take when the column directly below a contact is blocked. 45 gives equal sideways travel and drop.'),
    'support.small_pillar_diameter_mm': Field('number', help='Diameter used instead of the nominal pillar diameter for runs within the thin pillar maximum length. 0 disables the thin pillar class entirely; it must be set together with that maximum length.'),
    'support.small_pillar_max_length_mm': Field('number', help='Runs no longer than this use the thin pillar diameter instead of the nominal pillar diameter. 0 disables the thin pillar class entirely; it must be set together with the thin diameter.'),
    'support.small_pillar_mode': Field('choice', choices=SMALL_PILLAR_MODES, flag='--small-pillar-mode', help='Where the thin pillar class applies. Middle: the straight middle segment of any pillar short enough, part-to-part or not. Model: only the connector bridging a short model-to-model gap.'),
    'support.small_pillar_shape': Field('choice', choices=TIP_SHAPES, flag='--small-pillar-shape', help='Buried end shape for a thin model connector: cone tapers to a point; cylinder keeps the shaft diameter. Both use the independent upper and lower depths below.'),
    'support.small_pillar_upper_depth_mm': Field('number', help='How far a thin model connector is buried into the upper model surface. Requires model mode; 0 stops at the surface.'),
    'support.small_pillar_lower_depth_mm': Field('number', help='How far a thin model connector is buried into the lower model surface. Requires model mode; 0 stops at the surface.'),
    'support.brace_spacing_mm': Field('number', positive=True, tier='simple', risk='caution', unit='mm', range=(0.1, 200.0), flag='--brace-spacing-mm', help='Vertical spacing between downward brace origins, measured from each support shoulder. Default 5 mm.'),
    'support.brace_diameter_mm': Field('number', tier='advanced', risk='caution', unit='mm', range=(0.0, 20.0), flag='--brace-diameter-mm', help='Brace diameter. 0 derives half the thinner adjoining pillar diameter.'),
    'support.brace_max_distance_mm': Field('number', tier='simple', risk='caution', unit='mm', range=(0.0, 200.0), flag='--brace-max-distance-mm', help='Maximum neighbor distance for finding an existing support destination. 0 derives 1.5 times primary support spacing.'),
    'support.brace_max_length_mm': Field('number', positive=True, tier='simple', risk='caution', unit='mm', range=(0.1, 200.0), flag='--brace-max-length-mm', help='Maximum complete downward brace length, including the diagonal connection. Default 30 mm; candidates that cannot reach a valid grounded support or plate landing are omitted.'),
    'support.brace_destination': Field('choice', choices=BRACE_DESTINATIONS, tier='simple', label='Brace destinations (supports / base / both)', flag='--brace-destination', help='Supports only: grounded support network. Base only: new checked feet. Supports or base: try grounded supports first. Model parts never anchor braces.'),
    'support.brace_pattern': Field('choice', choices=BRACE_PATTERNS, tier='simple', label='Bracing pattern', flag='--brace-pattern', help='Single diagonals; alternating XY directions at successive levels; or paired X diagonals between vertical shaft spans. X crossings share a junction. Base feet use fan branches in every pattern.'),
    'support.brace_branches_per_node': Field('int', minimum=1, maximum=8, message='support.brace_branches_per_node must be an integer from 1 to 8', tier='simple', label='Brace connections per node', range=(1, 8), flag='--brace-branches-per-node', help='Maximum distinct neighbour connections per vertical spacing interval, 1–8. Incoming connections count too. Each X pair consumes one slot. Clearance can reduce the result.'),
    'support.brace_angle_deg': Field('number', positive=True, tier='simple', unit='deg', range=(0.1, 89.9), flag='--brace-angle-deg', help='Downward angle from horizontal, between 0 and 90 degrees. Default 45 gives equal horizontal travel and vertical drop.'),
    'support.brace_min_height_mm': Field('number', tier='advanced', unit='mm', range=(0.0, 200.0), flag='--brace-min-height-mm', help='Minimum origin height above the plate, or, for a model-standing pillar with brace_model_pillars on, above that pillar\'s own foot on the model. 0 allows every shoulder-derived level; default 3 mm.'),
    'support.brace_azimuth_deg': Field('number', minimum=-360, maximum=360, message='support.brace_azimuth_deg must be between -360 and 360', tier='advanced', unit='deg', range=(-360.0, 360.0), flag='--brace-azimuth-deg', help='Rotate base fans and the alternating direction axis around Z, in degrees.'),
    'support.brace_model_pillars': Field('bool', tier='simple', label='Allow braces to join pillars that stand on the model', flag='--brace-model-pillars', help='Off (default): bracing only reaches vertical shaft edges grounded through a support-only path to the plate or generated base, so a pillar anchored on the model is never braced. On: a model-anchored pillar that has a bottom connector is also treated as grounded, starting from the top of that connector, so it can send and receive braces like a plate pillar. A model pillar with no separate bottom connector, and a thin whole model-to-model pillar, are still never braced.'),
    'support.base_type': Field('choice', choices=BASE_TYPES, tier='simple', flag='--base-type', help='grid is the default porous lattice. plate is a solid hull with a 30 degree outer bevel. none is feet only.'),
    'support.base_touch_diameter_mm': Field('number', help='Pad and per-foot footprint diameter. 0 derives it from the raft expansion.'),
    'support.base_thickness_mm': Field('number', help='Pad and per-foot footprint thickness. 0 derives it from raft thickness.'),
    'support.base_skate_length_mm': Field('number', help='Skate capsule total length. 0 derives the length from the touch diameter.'),
    'support.base_rotation_deg': Field('number', minimum=-360, maximum=360, message='support.base_rotation_deg must be between -360 and 360', help='Skate orientation around each foot, or grid orientation, in degrees.'),
    'support.base_strut_width_mm': Field('number', help='Skeleton/grid strut width. 0 derives the width from the nominal pillar diameter.'),
    'support.base_cell_size_mm': Field('number', positive=True, help='Lattice cell spacing, center to center, in mm. Grid and hex share it.'),
    'support.base_edge_slope_deg': Field('number', minimum=BASE_EDGE_SLOPE_MIN_DEG, below=90, tier='simple', unit='deg', range=(BASE_EDGE_SLOPE_MIN_DEG, 89.0), message='support.base_edge_slope_deg must be at least -60 and below 90 degrees from vertical', help='Outer-perimeter wall angle of every base, from vertical. Negative undercuts: the top keeps the footprint and the bottom shrinks by thickness * tan(angle), a pry lip for a scraper (default -30). Positive is a chamfer, widest at the plate. 0 is a vertical wall. Quantised to printed layers; unused with base type none.'),
    'support.base_min_foot_mm': Field('number', unit='mm', range=(0.0, 20.0), help='Narrowest the base may be at the plate along its outer perimeter when an undercut would thin it. 0 derives half the strut width (half the touch diameter for pad and skate). The outer edge grows outward to keep it.'),
    'support.min_tip_length_mm': Field('number', positive=True, help='Shortest tip the router may emit when a contact sits too close to the material below for a full taper. The contact is still reached; the cone just starts lower.'),
    'support.tip_tilt_max_deg': Field('number', minimum=0, maximum=60, message='support.tip_tilt_max_deg must be between 0 and 60', tier='advanced', unit='deg', range=(0.0, 60.0), help='Most a support tip may lean away from straight down so its contact reaches a surface that a vertical tip would miss or collide with. 0 disables tilting and keeps every tip vertical. Default 30.'),
    'support.contact_shift_radius_mm': Field('number', minimum=0, maximum=5, message='support.contact_shift_radius_mm must be between 0 and 5', tier='advanced', unit='mm', range=(0.0, 5.0), help='How far a contact may slide along the model surface to find a spot that clears the model and other supports. 0 disables the slide and keeps the sampled position. Default 1 mm.'),
    'support.intrusion_repair': Field('bool', tier='advanced', help='After routing, check every layer for a support that intrudes into the model. A support that does is re-routed or dropped and the report lists it. Off skips the check and keeps what the router chose.'),
    'support.raft_thickness_mm': Field('number', positive=True, help='Thickness of the raft the supports stand on.'),
    'support.raft_expansion_mm': Field('number', help='How far the raft extends beyond the outline of the support feet.'),
    'support.max_slenderness': Field('number', positive=True, help='Length-to-diameter limit above which a pillar is reported as slender. Guidance from geometry, not a fitted strength model.'),
    'support.max_span_mm': Field('number', positive=True, help='Largest unsupported span reported between neighbouring contacts on one surface.'),
    'support.min_overlap_pixels': Field('number', positive=True, integer=True, help='Fewest printed pixels a support must share with the model to count as attached in the raster check.'),
    'support.overhang_angle_deg': Field('number', positive=True, tier='simple', unit='deg', range=(1.0, 89.0), flag='--overhang-angle-deg', help='Surfaces steeper than this from horizontal are treated as self-supporting and get no automatic contacts.'),
    'support.support_clearance_mm': Field('number', positive=True, help='Sideways gap a support shaft or brace must keep from model material to be accepted. A collision check, not a length adjustment: it never shortens a strut.'),
    'support.max_island_passes': Field('int', minimum=1, maximum=10, message='support.max_island_passes must be an integer from 1 to 10', help='How many times routing may add contacts under newly found islands before reporting what is left. Each pass is a full route plus an assembly, so this is a time limit as much as a policy.'),
    'support.max_contact_gap_mm': Field('number', help='Largest gap allowed between neighbouring contacts before coverage is reported as failing. 0 derives the limit from the support spacing.'),
    'support.max_contact_load_mm2': Field('number', help='Largest downward area one contact is allowed to carry before coverage is reported as failing. 0 derives the limit from the support spacing.'),
    'support.model_anchor_policy': Field('choice', choices=MODEL_ANCHOR_POLICIES, message='support.model_anchor_policy must be allow, last_resort or forbid', tier='advanced', risk='caution', flag='--model-anchor-policy', help='When a support may stand on the model. allow takes the shortest route, plate or model. last_resort tries the plate and the support network first and anchors on the model only when no other route exists. forbid never anchors on the model, so a contact with no other route is reported unroutable.'),
    'support.max_route_bends': Field('int', minimum=1, maximum=8, message='support.max_route_bends must be an integer from 1 to 8', tier='expert', range=(1, 8), help='Most bends a routed support may take between its contact and the ground.'),
    'support.max_route_length_factor': Field('number', minimum=1.0, maximum=10.0, tier='expert', range=(1.0, 10.0), help='Longest routed support, as a multiple of the vertical drop from its contact to the ground.'),
    'support.min_route_angle_deg': Field('number', maximum=90.0, tier='expert', unit='deg', range=(0.0, 90.0), help='Shallowest angle from horizontal a routed segment may take. 0 follows pillar_angle_deg; otherwise from 30 to 90.'),
    'support.route_grid_mm': Field('number', minimum=0.1, maximum=2.0, tier='expert', unit='mm', range=(0.1, 2.0), help='Cell size of the grid the router searches. Finer finds tighter paths and takes longer.'),
    'support.route_node_budget': Field('int', minimum=1, message='support.route_node_budget must be a positive integer', tier='expert', range=(1000, 5000000), help='Most grid cells the router may expand for one contact before it gives up and reports the contact unroutable.'),
    'support.join_trunks': Field('bool', tier='advanced', risk='caution', help='Merge routed supports that run close together onto one shared trunk. Off keeps one pillar per contact.'),
    'support.unfence_plate_routes': Field('bool', tier='advanced', help='When a deferred contact\'s plate route is blocked only by the simple routes (verticals and single elbows) of up to three neighbours, take those routes out, route the contact, and route the neighbours again. The change is kept only when every neighbour still reaches the plate; otherwise nothing changes. Applies only when model_anchor_policy is last_resort or forbid.'),
    'support.branch_to_neighbours': Field('bool', tier='advanced', help='Let a contact that would stand on its own plate pillar hang from a neighbouring plate pillar instead: a vertical post under the tip, then an angled link into the neighbour within 1.5 times spacing_mm. A pillar takes at most max_contacts_per_trunk contacts. Off keeps one pillar per contact.'),
    'support.branch_post_length_mm': Field('number', positive=True, tier='advanced', unit='mm', range=(0.5, 20.0), help='Length of the vertical post under the tip before a neighbour branch turns toward its neighbour.'),
    'support.branch_angle_deg': Field('number', tier='advanced', unit='deg', range=(20.0, 80.0), help='Slope of a neighbour branch link from horizontal.'),
    'support.short_gap_pillars': Field('bool', tier='advanced', risk='caution', help='Span a model-to-model gap too short for two tips with one solid pillar fused into both surfaces. It holds an island over a one-layer gap, but welds the two surfaces together, so leave it off for parts with slots, hinges or clearances.'),
    'support.max_contacts_per_trunk': Field('int', minimum=1, maximum=64, message='support.max_contacts_per_trunk must be an integer from 1 to 64', tier='advanced', range=(1, 64), help='Most contacts that may share one joined trunk.'),
    'support.island_policy_in_blocked': Field('choice', choices=ISLAND_BLOCKED_POLICIES, message='support.island_policy_in_blocked must be support, fine_tip or skip', tier='advanced', risk='caution', help='What to do for an island whose support site lies in a blocked region. support places the support anyway, fine_tip places the thinnest tip, and skip leaves the island and reports it.'),
    'support.island_min_area_mm2': Field('number', tier='advanced', unit='mm²', range=(0.0, 10.0), help='Islands smaller than this are not acted on. 0 treats every island as actionable.'),
    'support.island_near_base_area_mm2': Field('number', tier='advanced', unit='mm²', range=(0.0, 10.0), help='Smaller island area that is still acted on within island_near_base_mm of the support base. 0 disables the exception.'),
    'support.island_near_base_mm': Field('number', tier='advanced', unit='mm', range=(0.0, 20.0), help='Height above the support base within which the near-base island area applies. 0 disables it.'),
    'support.island_until_converged': Field('bool', tier='advanced', help='Stop the island passes early once no actionable island is left or the count stops falling, rather than always using max_island_passes.'),
    'support.island_incremental': Field('bool', tier='advanced', help='Island passes after the first add their contacts to the routed plate, remove automatic contacts they make redundant and move only the supports in their way. Off routes every contact again on every pass.'),
    'support.island_defer_bracing': Field('bool', tier='advanced', help='With island_incremental, island passes after the first leave the cross braces out and the plate is braced once, from the final routed state, before the last scan. The result is the same braced plan; the intermediate scans just do not pay for bracing. Off braces the whole plate on every pass.'),
    'support.raft_autofit': Field('bool', tier='advanced', help='Size the raft to the feet it carries instead of using the fixed expansion alone.'),
    'peel.enabled': Field('bool', tier='advanced', risk='uncalibrated', flag='--peel-analysis', help='Run the peel-risk advisory check. Uncalibrated: it screens geometry and is not fitted to measured peel forces.'),
    'peel.max_angle_deg': Field('number', below=90, message='peel.max_angle_deg must be less than 90', tier='advanced', risk='uncalibrated', unit='deg', help='Downward-facing angle, from straight down, within which triangle normals are grouped into a peel-risk region. Must be less than 90.'),
    'peel.area_threshold_mm2': Field('number', positive=True, tier='advanced', risk='uncalibrated', unit='mm²', help='Projected area a grouped peel-risk region must reach to produce an advisory warning, in mm2.'),
    'peel.reference_lift_speed': Field('number', positive=True, tier='expert', risk='uncalibrated', help='Baseline lift speed the peel-risk score speed ratio is normalized against, in the same native units as the motion table fields. Uncalibrated: a starting assumption, not a measured safe process.'),
    'repair.seal_voids': Field('bool', tier='simple', flag='--seal-voids', help='Fill enclosed voids found in the assembled solid after an exact union, instead of only reporting them. Needs the exact solid path or repair.aggressiveness = aggressive; on the raster union path this stage does not run.'),
    'repair.min_orifice_area_mm2': Field('number', tier='simple', unit='mm²', range=(0.0, 100.0), flag='--min-orifice-area-mm2', help='Smallest circular-equivalent drainage opening area, in mm2, that counts as draining a chamber. 0 skips the drainage check entirely.'),
    'repair.aggressiveness': Field('choice', choices=('none', 'conservative', 'aggressive'), message='repair.aggressiveness must be none, conservative, or aggressive', tier='simple', flag='--repair', help='none skips solid conversion and keeps the authored triangles. conservative tries an exact, lossless Manifold conversion and falls back to a raster union per assembly.union. aggressive rebuilds the model from an occupancy voxelization when the exact conversion is rejected.'),
    'repair.max_deviation_mm': Field('number', flag='--max-deviation-mm', help='Largest surface deviation voxel repair may introduce, in mm, checked against the original triangles in both directions after repair.'),
    'repair.remove_tiny_features': Field('bool', tier='expert', risk='caution', help='Drop disconnected shells of the model whose volume is below repair.tiny_feature_max_volume_mm3 (and, when set, within repair.tiny_feature_max_extent_mm), such as stray fragments in a scan. The largest shell is never removed. Each removed shell is listed in the repair report with its centroid, volume and triangle count; paint on a removed shell is simply gone. It changes the printed shape.'),
    'repair.tiny_feature_max_volume_mm3': Field('number', tier='expert', risk='caution', unit='mm\u00b3', range=(0.0, 100.0), help='A disconnected shell is removed when its volume is below this, in mm3. Used only when repair.remove_tiny_features is on, which then needs a positive value.'),
    'repair.tiny_feature_max_extent_mm': Field('number', tier='expert', risk='caution', unit='mm', range=(0.0, 50.0), help='When above 0, a shell is also kept if its longest bounding-box side exceeds this, in mm, so long thin features are not removed on volume alone. 0 applies only the volume limit.'),
    'repair.auto_drain_holes': Field('bool', tier='advanced', risk='caution', help='Drill a drain hole from the lowest point and a vent hole from the highest point of every sealed chamber in the model, along the shortest wall path to the outside that avoids keep-outs and blocked paint when it can. It runs after repair and before hollowing and support planning, replaces filling those chambers (repair.seal_voids still fills any left), and lists each hole in the repair report. It changes the printed shape.'),
    'repair.drain_diameter_mm': Field('number', tier='expert', unit='mm', range=(0.0, 10.0), help='Diameter of the automatic drain holes, in mm. 0 uses hollow.drain_diameter_mm. The hole must open at least repair.min_orifice_area_mm2.'),
    'repair.vent_diameter_mm': Field('number', tier='expert', unit='mm', range=(0.0, 10.0), help='Diameter of the automatic vent holes, in mm. 0 uses hollow.vent_diameter_mm.'),
    'repair.drain_max_angle_deg': Field('number', maximum=90, message='repair.drain_max_angle_deg must be from 0 to 90', tier='expert', unit='deg', range=(0.0, 90.0), help='Widest tilt, in degrees, of an automatic drain from straight down or of a vent from straight up. 0 allows only straight holes; larger values let the hole take a shorter wall path, and 90 allows sideways holes.'),
    'repair.voxel_size_mm': Field('number', tier='expert', risk='caution', unit='mm', range=(0.0, 5.0), flag='--repair-voxel-mm', help='Voxel pitch for voxel-based repair, in mm. 0 derives it from the maximum deviation within the memory budget.'),
    'repair.smooth_iterations': Field('int', minimum=0, maximum=64, message='repair.smooth_iterations must be an integer from 0 to 64', tier='expert', risk='caution', range=(0, 50), help='Taubin smoothing passes applied after voxel repair, from 0 to 64. 0 disables smoothing; more passes need deviation headroom under max_deviation_mm.'),
    'repair.fill_voids_max_mm3': Field('number', tier='simple', risk='caution', unit='mm³', range=(0.0, 10.0), flag='--fill-voids-max-mm3', help='Fill each sealed void (empty space enclosed on every side) of at most this volume solid in the sliced file; larger voids stay and are still reported. 0 (the default) fills nothing. It changes the printed shape, so no model class turns it on. Runs in slice and reslice on the raster, so it also works on the raster union path.'),
    'repair.min_void_volume_mm3': Field('number', tier='expert', risk='caution', unit='mm³', help='Smallest enclosed void or drainage-bottleneck volume, in mm3, that is reported as a failure. 0 reports every enclosed void regardless of size.'),
    'repair.step_linear_deflection_mm': Field('auto_number', positive=True, tier='advanced', value_type='auto_float', unit='mm', help='Linear deflection (chord error) of the STEP tessellation, in mm: the text auto or a positive number. auto is half the smaller printer pixel pitch (0.009 mm on the Mars 5 Ultra), so a curved face deviates by less than half a pixel. A larger number gives a coarser, smaller mesh.'),
    'repair.step_angular_deflection_deg': Field('number', positive=True, maximum=90, message='repair.step_angular_deflection_deg must be greater than 0 and at most 90', tier='advanced', unit='deg', help='Largest angle, in degrees, between neighbouring normals of the STEP tessellation. Smaller is finer. 15 is the long-standing default; the linear deflection usually decides on small curved parts.'),
    'repair.weld_tolerance_mm': Field('number', maximum=0.05, message='repair.weld_tolerance_mm must be <= 0.05', tier='expert', risk='caution', unit='mm', range=(0.0, 0.05), help='Radius within which near-duplicate STEP/CAD tessellation vertices are welded together on import, in mm. 0 keeps exact-coordinate matching only; capped at 0.05 mm.'),
    'repair.support_void_policy': Field('choice', choices=SUPPORT_VOID_POLICIES, message='repair.support_void_policy must be fail, ignore, or fill', flag='--support-void-policy', help='fail blocks export on any enclosed void or drainage bottleneck. ignore drops support-class findings only; a hollow model cavity still fails. Where one file cannot attribute a finding (validate, slice, verify), ignore and fill warn on voids no larger than a support contact and on single-cell sealed chambers. fill seals enclosed shells after an exact union and re-validates; drainage necks still need tip geometry, not a volume floor.'),
    'assembly.union': Field('choice', choices=('auto', 'exact'), message='assembly.union must be auto or exact', help='auto tries an exact solid union first and falls back to raster occupancy on a geometric rejection. exact requires the solid path and refuses that fallback.'),
    'assembly.isolate_booleans': Field('choice', choices=('auto', 'always', 'never'), message='assembly.isolate_booleans must be auto, always or never', tier='advanced', help='Run the large solid boolean in a separate process so a native crash or out-of-memory kill cannot end the application. auto isolates only large assemblies, always isolates every boolean, never runs in this process as before.'),
    'assembly.require_raster_parity': Field('bool', tier='expert', risk='caution', help='Require the raster union path to be checked against reopened STL group masks. Disabling it records the parity check as not_run, which cannot pass validation.'),
    'assembly.max_parity_examples': Field('int', minimum=0, maximum=256, message='assembly.max_parity_examples must be an integer from 0 to 256', help='Most raster/mask mismatch examples recorded in the parity report, from 0 to 256.'),
    'assembly.union_cleanup_max_faces': Field('int', tier='advanced', range=(0, 100_000_000), help='Largest exact union, in triangles, that gets the post-union fold cleanup (VM-096): an exact scan for zero-area triangles, bad edges and crossing triangles, then local repair. It costs about 4.5 microseconds and 0.5 KB per triangle (47 s at 10 M faces), so the default covers every union; a smaller limit skips the cleanup above it and the report says so. 0 never cleans.'),
    'assembly.union_cleanup_max_collapse_mm': Field('number', tier='expert', risk='caution', unit='mm', range=(0.0, 1.0), help='Longest edge, in mm, the post-union fold cleanup may collapse while repairing a fold (VM-096). Repairs try 10 nm first and climb to this; a larger value repairs more folds but may move the surface by up to this much near them. 0 allows only the smallest step.'),
    'assembly.union_cleanup_max_seconds': Field('number', tier='advanced', unit='s', range=(0.0, 86400.0), help='Wall-clock budget, in seconds, of the post-union fold cleanup (VM-096). Ordinary parts take well under a minute; when the budget is spent the cleanup stops, keeps the folds it has not repaired and reports status partial with reason time_budget. 0 means no limit.'),
    'assembly.exact_union_max_faces': Field('int_or_auto', maximum=1_000_000_000, message='assembly.exact_union_max_faces must be auto or an integer from 0 to 1000000000', tier='advanced', value_type='auto_int', help='Largest assembly (model plus supports plus raft), in triangles, that gets the exact solid union. auto (the default) derives it from resources.memory_gib at about 0.9 GiB + 1.11 GiB per million faces, keeping the estimate under 45% of the budget: 12.1 million faces at 32 GiB, 5.6 million at 16 GiB. An integer is used as given. A larger assembly uses the raster union instead, which needs far less memory but cannot make a boolean-resolved solid: supported.stl is then a triangle soup, support_void_policy=fill does not run, and the report names the cap, whether it came from auto, and the estimated GiB. 0 means no limit. With assembly.union = exact a larger assembly is refused. See docs/performance.md for a value for a 32 GiB machine.'),
    'assembly.clip_to_build_volume': Field('bool', tier='simple', risk='caution', flag='--clip-to-build-volume', help='Off refuses a part outside the reachable envelope of the printer with goo_envelope, changing nothing. On, prepare and slice proceed against only the reachable geometry and record how much was discarded, but the export still needs --allow-unresolved because the clipped_geometry diagnostic is error severity.'),
    'assembly.model_class': Field('choice', choices=MODEL_CLASSES, tier='simple', flag='--model-class', flag_kind='open', help='mechanical keeps every default. anatomical sets the support, island and validation values suited to organic display models (see the report\'s model_class_overlay for the list); a user or project model class (voxelmill preset list --kind model-class) works the same way; settings you give explicitly still win.'),
    'island_handling.mode': Field('choice', choices=ISLAND_MODES, message='island_handling.mode must be off, physical or keepout', tier='advanced', risk='caution', help='off keeps today\'s behaviour: islands are only supported and nothing is removed. physical supports every island, even in a keepout, unless the support collides with other supports. keepout respects keepouts: it truncates small islands and islands in keepouts instead of supporting them.'),
    'island_handling.truncate_small': Field('bool', tier='advanced', risk='caution', help='Truncate an island within the small_* limits instead of supporting it. Applies in keepout mode; physical mode ignores it unless a custom preset sets it true.'),
    'island_handling.small_max_depth_mm': Field('number', unit='mm', range=(0.0, 5.0), tier='advanced', risk='caution', help='An island is small only if it joins supported material within this height. 0 means no island is small.'),
    'island_handling.small_max_area_mm2': Field('number', unit='mm²', range=(0.0, 100.0), tier='advanced', risk='caution', help='Largest footprint area, on any layer, of a small island. 0 means no area cap.'),
    'island_handling.small_max_width_mm': Field('number', unit='mm', range=(0.0, 20.0), tier='advanced', risk='caution', help='Largest thickest-point diameter (largest inscribed circle on any layer) of a small island. 0 means no width cap.'),
    'island_handling.in_keepout': Field('choice', choices=ISLAND_KEEPOUT_ACTIONS, message='island_handling.in_keepout must be auto, support, fine_tip or truncate', tier='advanced', risk='caution', help='What to do with an island born in a keepout (blocked paint, mesh keep-out, or a removed contact when removed_contacts_as_keepouts is on). auto supports it in physical mode and truncates it in keepout mode.'),
    'island_handling.keepout_max_depth_mm': Field('number', unit='mm', range=(0.0, 5.0), tier='advanced', risk='caution', help='Deepest truncation allowed for an island in a keepout. A deeper one is supported anyway, overriding the keepout, with keepout_override_tip, and reported.'),
    'island_handling.keepout_override_tip': Field('choice', choices=ISLAND_OVERRIDE_TIPS, message='island_handling.keepout_override_tip must be fine_tip or support', tier='advanced', risk='caution', help='Tip used when an island is supported despite a keepout: the thinnest tip, or a normal support.'),
    'island_handling.keepout_override_anchors': Field('bool', tier='advanced', risk='caution', help='When an island in a keepout is supported anyway (keepout mode past keepout_max_depth_mm, or physical mode), its support may also anchor on painted-blocked surfaces and mesh keep-outs. Off refuses those anchors, so such an island may be left unsupported and handled by `remaining`.'),
    'island_handling.removed_contacts_as_keepouts': Field('bool', tier='advanced', risk='caution', help='Removed contacts count as keepouts for island handling.'),
    'island_handling.remaining': Field('choice', choices=ISLAND_REMAINING, message='island_handling.remaining must be truncate, keep or fail', tier='advanced', risk='caution', help='Islands still unsupported after island correction: truncate them, keep them reported (today\'s behaviour), or fail the job. Mode off always behaves as keep.'),
    'island_handling.remaining_max_volume_mm3': Field('number', unit='mm³', range=(0.0, 100.0), tier='advanced', risk='caution', help='A remaining island whose removal would exceed this volume is not truncated; it is kept and reported with a warning. 0 means no cap.'),
    'island_handling.keepout_fallback_passes': Field('int', range=(0, 10), tier='advanced', risk='caution', help='A keepout island supported despite its keepout whose contact found no route is retried at its other birth pixels, in up to this many extra island passes. 0 turns the retry off.'),
    'island_handling.keepout_fallback_max_volume_mm3': Field('number', unit='mm\u00b3', range=(0.0, 100.0), tier='advanced', risk='caution', help='A keepout island that no route reached, even after the retries, is truncated when its volume is at most this, even past remaining_max_volume_mm3 (only with remaining = truncate). A larger one is kept and reported with island_keepout_unroutable. 0 turns the fallback truncation off.'),
    'validation.profile': Field('choice', choices=VALIDATION_PROFILES, message='validation.profile must be strict or display_model', tier='simple', risk='caution', flag='--validation-profile', help='strict fails on every finding. display_model turns the findings a display piece can live with into warnings, up to the thresholds below.'),
    'validation.void_max_total_mm3': Field('number', minimum=-1.0, message='validation.void_max_total_mm3 must be -1 or a volume of 0 or more', tier='advanced', unit='mm³', range=(-1.0, 100.0), help='Under display_model, total enclosed void volume up to this is a warning rather than a failure. -1 means no limit, which the anatomical class sets: sealed cells are listed, never a failure.'),
    'validation.drainage_min_opening_mm2': Field('number', tier='advanced', unit='mm²', range=(0.0, 100.0), help='Under display_model, smallest drainage opening that still passes; a narrower one fails. 0 (the default) means drainage pockets are always warnings, listed with position, opening and volume.'),
    'validation.max_unroutable': Field('int', minimum=-1, message='validation.max_unroutable must be an integer of -1 or more', tier='advanced', range=(-1, 1000), help='Under display_model, unroutable contacts are accepted while the island check passes; this adds a count limit on top. -1 means no count limit, which the anatomical class sets.'),
    'validation.min_support_coverage': Field('number', maximum=1.0, tier='advanced', range=(0.0, 1.0), help='Under display_model, smallest covered fraction of the downward area that passes, from 0 to 1. 0 disables the check.'),
    'resources.memory_gib': Field('number', minimum=0.25, tier='advanced', unit='GiB', range=(0.25, 1024.0), flag='--memory-gib', help='Memory budget assumed available for analysis and repair, in GiB. Minimum 0.25; several voxel and grid operations size themselves against it.'),
    'resources.workers': Field('int', minimum=0, maximum=32, message='resources.workers must be an integer from 0 to 32, where 0 derives it from the machine', tier='advanced', range=(0, 32), flag='--workers', flag_kind='text', flag_note='On the command line, auto also means 0.', help='Number of worker CPUs to use, from 0 to 32. 0 derives the count from the physical cores of the machine.'),
    'resources.worker_policy': Field('choice', choices=('performance', 'efficiency', 'all'), message='resources.worker_policy must be performance, efficiency, or all', tier='advanced', flag='--worker-policy', help='performance picks P-cores first. efficiency picks E-cores first, for background work that must not stall an interactive session. all uses every allowed CPU with no restriction.'),
    'resources.scratch_dir': Field('optional_text', message='resources.scratch_dir must be null or a nonempty path string', tier='expert', flag='--scratch-dir', help='Directory used for temporary files during prepare and STL repair. Null uses the system default temp location.'),
    'resources.acceleration': Field('choice', choices=('auto', 'cpu', 'cuda'), message='resources.acceleration must be auto, cpu, or cuda', tier='advanced', flag='--acceleration', help='auto uses CUDA only after a successful runtime and device probe and otherwise falls back to CPU. cpu is the deterministic fallback. cuda is refused outright when no usable device is found.'),
    'resources.cuda_device': Field('int', minimum=0, message='resources.cuda_device must be a nonnegative integer', tier='advanced', range=(0, 16), flag='--cuda-device', help='CUDA device index to probe and use when acceleration is auto or cuda. Must be a nonnegative integer.'),
    'resources.post_slice_hook': Field('optional_text', message='resources.post_slice_hook must be null or a nonempty command string', tier='expert', risk='caution', help='Optional shell command run after a successful slice/GOO export, given the output and report paths as VOXELMILL_OUTPUT and VOXELMILL_REPORT environment variables with a 120 second timeout. Null runs nothing; never inherited from a printer or resin profile.'),
}
