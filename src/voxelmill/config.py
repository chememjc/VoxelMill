"""Strict versioned profile loading and deterministic process resolution."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import math
from typing import NoReturn
try:
    import tomllib
except ImportError:  # Python 3.10
    import tomli as tomllib

from .contracts import VoxelMillError
from .versioning import CURRENT_VERSIONS, upgrade

# Choice lists live with the field declarations; re-exported for callers.
from .settings_schema import (BASE_TYPES, BRACE_DESTINATIONS, BRACE_PATTERNS,  # noqa: E402,F401
                              FIELDS, MODEL_ANCHOR_POLICIES, MODEL_ANCHOR_SHAPES,
                              MODEL_CLASSES, SMALL_PILLAR_MODES,
                              SMALL_PILLAR_SHAPES, SUPPORT_VOID_POLICIES, TIP_SHAPES,
                              _number, check_field)
#: Layouts of the illustrative support fixture. Here rather than in
#: ``support_example`` so the CLI can offer them without importing the router.
EXAMPLE_LAYOUTS = ('array', 'part-to-part', 'showcase')

DEFAULTS = {
    'schema_version': CURRENT_VERSIONS['settings'],
    'printer': {
        'id': 'mars5-ultra', 'name': 'Elegoo Mars 5 Ultra',
        'build_mm': [153.36, 77.76, 165.0], 'pixels': [8520, 4320],
        'pixel_pitch_mm': [0.018, 0.018], 'edge_clearance_mm': 2.0,
        'image_mirror_x': False, 'image_mirror_y': False,
        # GOO header mirror bytes, independent of the pixel flips above. 'auto'
        # writes the image flag; 'on'/'off' force the byte. The Mars 5 Ultra
        # firmware wants unmirrored pixels with mirror_x=1 in the header
        # (measured on a printed part, 2026-11).
        'goo_header_mirror_x': 'auto', 'goo_header_mirror_y': 'auto',
        # How to treat the mirror bytes of a GOO file being read back. auto
        # keeps the legacy machine-name set.
        'goo_reader_header_mirror': 'auto',
        # Who drives the lift and retract motion of a GOO file. 'printer' writes
        # per_layer_settings=0 and the machine uses its own release motion;
        # 'per_layer' writes 1 and the machine obeys each layer record, so the
        # motion table below must hold real lift heights and speeds.
        'goo_motion_mode': 'printer',
        # Transition exposure curve this printer's slicer of record uses; the
        # process key of the same name wins when it is not 'linear'.
        'transition_curve': 'linear',
        # False until someone confirms the LCD orientation against a printed
        # part. The two reference GOO files for this machine disagree
        # (CHITUBOX mirror_x=1, ELEGOO SatelLite mirror_y=1), and a mirrored
        # threaded or keyed part is scrap, so every export says so until this
        # is set true deliberately. The mars5-ultra profile sets it true.
        'image_mirror_verified': False,
        'layer_height_range_mm': [0.01, 0.2], 'output_formats': ['goo'],
        # Reference-observed Mars tilt fields; hardware calibration is pending.
        'motion': {'bottom_lift_height': 0.05, 'bottom_lift_speed': 0.05, 'lift_height': 0.05, 'lift_speed': 0.05, 'bottom_retract_height': 0.05, 'bottom_retract_speed': 0.05, 'retract_height': 0.05, 'retract_speed': 0.05, 'bottom_lift_height2': 0.0, 'bottom_lift_speed2': 0.0, 'lift_height2': 0.0, 'lift_speed2': 0.0, 'bottom_retract_height2': 0.0, 'bottom_retract_speed2': 0.0, 'retract_height2': 0.0, 'retract_speed2': 0.0, 'bottom_light_pwm': 255, 'light_pwm': 255},
    },
    # Density and price are 0 for "not supplied". A guessed density would put a
    # fabricated weight in every report, so an unset value reports null rather
    # than a plausible number nobody entered.
    'resin': {'id': 'sunlu-abs-like-gray', 'name': 'Sunlu ABS-like gray',
              'density_g_cm3': 0.0, 'cost_per_liter': 0.0, 'currency': '$'},
    'process': {
        'layer_height_mm': 0.05, 'bottom_exposure_s': 35.0,
        'normal_exposure_s': 3.5, 'bottom_layers': 4, 'transition_layers': 5, 'transition_curve': 'linear',
        'bottom_rest_after_exposure_s': 1.0, 'normal_rest_after_exposure_s': 1.0,
        'bottom_settle_before_exposure_s': 0.5, 'normal_settle_before_exposure_s': 0.5,
        'bottom_wait_after_lift_s': 0.0, 'normal_wait_after_lift_s': 0.0,
        # Bottom layers are overexposed to stick, so they cure wider than the
        # model.  This shrinks the exported frame, in millimeters of radius, on
        # the layers below elephant_foot_layers, ramping linearly to zero.
        # 0 mm disables it; 0 layers derives the count from bottom_layers.
        'elephant_foot_compensation_mm': 0.0, 'elephant_foot_layers': 0,
        # Slice-time dimensional compensation. 0 means off and uncalibrated.
        # shrink_percent_xy scales each layer about the plate center without
        # changing the source mesh. tolerance_offset_mm is a morphological
        # radius: positive erodes (over-cure), negative dilates.
        'shrink_percent_xy': 0.0, 'shrink_percent_z': 0.0,
        'tolerance_offset_mm': 0.0, 'bottom_tolerance_offset_mm': 0.0,
        # 1 is binary occupancy. 2 or 4 supersample coverage grayscale.
        # Support tips stay binary unless antialias_supports is true.
        'antialias_levels': 1, 'antialias_supports': False,
        # Model height above the plate when the supports end in a raft. null
        # keeps the placement's own model_lift_mm.
        'lift_above_raft_mm': None,
    },
    'hollow': {
        'enabled': False, 'wall_thickness_mm': 2.0, 'voxel_size_mm': 0.0,
        'mode': 'inner', 'min_wall_thickness_mm': 1.0,
        'drain_diameter_mm': 2.0, 'vent_diameter_mm': 2.0,
        'infill': 'none', 'infill_pitch_mm': 4.0,
    },
    'support': {
        'automatic': True, 'auto_bracing': True,
        # Primary supports may anchor on another model only when explicitly
        # enabled.  Brace destinations are always support-network nodes and
        # never inherit this policy.
        'allow_part_to_part': True,
        # After routing, drop unroutable contacts that already have material in
        # a 3x3 printer-pitch neighbourhood one layer below. Near-vertical walls
        # sampled on both sides of the surface do not need a pillar. Island and
        # manual/correction contacts are never dropped.
        'drop_attached_unroutable': True,
        'tree_supports': False,
        # Extra automatic samples along the outer perimeter of downward-face
        # clusters. Off keeps the existing face-centroid/lattice sampling.
        'contour_supports': False,
        # Extra automatic samples along open mesh boundary edges (crop cuts).
        # Closed solids produce none. Off by default.
        'boundary_supports': False,
        # 0 clusters vertical plate supports within 2 * spacing_mm.
        'tree_cluster_mm': 0.0,
        # Diameter of the shared trunk a tree stands on. A value below the
        # branch (pillar) diameter is raised to it, so 0 means "as thick as
        # its branches", which is what trees were before this key existed.
        'trunk_diameter_mm': 1.2,
        # 0 scores model and plate routes by length equally. 1 always chooses
        # an available plate route. Intermediate values require a model route
        # to be proportionally shorter: model <= plate * (1 - avoidance).
        'part_to_part_avoidance': 1.0,
        'spacing_mm': 3.0, 'contact_diameter_mm': 0.35, 'penetration_mm': 0.2,
        'tip_shape': 'cone', 'break_point_diameter_mm': 0.8,
        'pillar_diameter_mm': 0.9, 'tip_length_mm': 2.0,
        # Diameter where the tip cone meets the pillar. CHITUBOX calls this
        # "Tip Down Diameter" and keeps it independent of the middle segment's
        # diameter; they merely happen to be equal in the known-good profile.
        # 0 derives it from pillar_diameter_mm, which is the old behavior.
        'tip_base_diameter_mm': 0.0,
        # Independent bottom connector for part-to-part supports. Both ends
        # are a ball plus a short cone; zero length keeps the historical
        # direct middle/tip attachment with no bottom ball. Zero diameter
        # derives the chosen middle diameter. Penetration is independent of
        # the top tip. The 0.8 mm break-point ball must fit in the 2 mm tip.
        'model_anchor_shape': 'cone', 'model_anchor_length_mm': 2.0,
        'model_anchor_diameter_mm': 0.4, 'model_anchor_penetration_mm': 0.15,
        # Steepest-to-shallowest limit for an angled branch, measured from
        # horizontal. 45 is what the router hard-coded before this existed.
        'pillar_angle_deg': 45.0,
        # A second, thinner pillar class for short runs. Both 0 disables it
        # as a length-gated class; a pillar no longer than
        # small_pillar_max_length_mm uses the thin diameter instead.
        # Short model-anchor gaps have a separate VoxelMill rule in
        # route_contacts: they stay point-to-point at this diameter if set,
        # else at the contact diameter, and do not swell to pillar_diameter_mm.
        'small_pillar_diameter_mm': 0.0, 'small_pillar_max_length_mm': 0.0,
        # The original thin-middle class is separate from an entire short
        # model-to-model connector, whose two ends penetrate independently.
        'small_pillar_mode': 'middle', 'small_pillar_shape': 'cone',
        'small_pillar_upper_depth_mm': 0.0, 'small_pillar_lower_depth_mm': 0.0,
        # Downward brace geometry (45 degrees by default).  Origins are sampled from the
        # shoulder below each tip taper; brace_spacing_mm is vertical spacing
        # between those origins.  brace_max_length_mm is the complete diagonal
        # length limit, while brace_max_distance_mm independently limits the
        # neighboring support search.
        'brace_spacing_mm': 5.0, 'brace_diameter_mm': 0.6,
        'brace_max_distance_mm': 0.0, 'brace_max_length_mm': 30.0,
        'brace_destination': 'supports', 'brace_pattern': 'alternating',
        'brace_branches_per_node': 1, 'brace_angle_deg': 45.0,
        'brace_min_height_mm': 3.0, 'brace_azimuth_deg': 0.0,
        # Off by default: a model-standing pillar's grounding requires a
        # support-only path to the plate or generated base, so it is never
        # braced. On admits the vertical shaft above a model pillar's own
        # bottom connector into that grounding, letting it send and receive
        # braces like a plate pillar.
        'brace_model_pillars': False,
        # What the supports land on. 'grid' is the default: less resin and
        # less suction than a solid slab, still one connected base. 'plate' is
        # the convex hull raft, with a 30 degree outer putty-knife bevel.
        # 'none' is feet only; 'pad' gives each foot its own disc.
        'base_type': 'grid',
        # Outer-perimeter wall angle of a plate raft, from the plate, so a
        # putty knife fits under the rim. 0 keeps the old near-vertical wall
        # with a tiny top chamfer. Other base types use base_edge_slope_deg.
        'raft_slope_deg': 30.0,
        # Pad diameter and thickness. 0 derives them from the raft values.
        'base_touch_diameter_mm': 0.0, 'base_thickness_mm': 0.0,
        # Skate is a capsule: total length, including its rounded ends. Zero
        # derives a circular foot from the touch diameter, without inventing
        # an elongation for the CHITUBOX reference that does not specify one.
        'base_skate_length_mm': 0.0, 'base_rotation_deg': 0.0,
        'base_strut_width_mm': 0.0, 'base_cell_size_mm': 6.0,
        # Wall angle from the plate for the added bases, so the base is widest
        # where it touches. 0 keeps the vertical wall every base had before.
        # The taper is quantised to whole printed layers because that is what
        # the machine can actually make; see docs/algorithms.md.
        'base_edge_slope_deg': 0.0,
        # Shortest tip cone the router may emit when a contact sits closer to
        # the material below it than a full tip. 0.30 mm is the contact depth
        # from the known-good CHITUBOX configuration recorded in plan2.
        'min_tip_length_mm': 0.3,
        'raft_thickness_mm': 1.0, 'raft_expansion_mm': 2.0,
        'max_slenderness': 40.0, 'max_span_mm': 3.0, 'min_overlap_pixels': 1,
        'overhang_angle_deg': 45.0, 'support_clearance_mm': 0.3,
        # How many times routing may add contacts under the islands a reslice
        # found before it reports what is left. Each pass is a full route plus
        # an assembly, so the cap is a time limit as much as a policy.
        'max_island_passes': 5,
        # 0 derives the limit from spacing_mm; see docs/algorithms.md.
        'max_contact_gap_mm': 0.0, 'max_contact_load_mm2': 0.0,
        # Whether a primary support may stand on the model. allow is the
        # historical behaviour; last_resort tries the plate and support
        # network first; forbid never anchors on the model.
        'model_anchor_policy': 'allow',
        # Limits on a routed support's path from contact to ground. The
        # length factor is a multiple of the vertical drop; an angle of 0
        # follows pillar_angle_deg.
        'max_route_bends': 3, 'max_route_length_factor': 3.0,
        'min_route_angle_deg': 0.0, 'route_grid_mm': 0.4,
        'route_node_budget': 200000,
        # Merge nearby contacts onto one trunk, at most this many per trunk.
        'join_trunks': False, 'max_contacts_per_trunk': 4,
        # Let a blocked plate route displace up to three neighbouring simple
        # routes and reroute them (VM-120). Only outside model_anchor_policy allow.
        'unfence_plate_routes': False,
        # Hang a plate contact from a neighbour's plate pillar by a vertical
        # post and an angled link, as CHITUBOX Light does. Off keeps one
        # pillar per contact.
        'branch_to_neighbours': False, 'branch_post_length_mm': 2.0, 'branch_angle_deg': 45.0,
        # One solid pillar across a model-to-model gap too short for two tips.
        # Off for mechanical parts: it welds the two surfaces together.
        'short_gap_pillars': False,
        # What to do with an island whose only candidate site is blocked.
        'island_policy_in_blocked': 'support',
        # Islands smaller than island_min_area_mm2 are not actionable, and a
        # smaller bar applies within island_near_base_mm of the support base.
        # 0 keeps every island actionable.
        'island_min_area_mm2': 0.0, 'island_near_base_area_mm2': 0.0,
        'island_near_base_mm': 0.0,
        # Stop the island passes early once the actionable count is 0 or
        # stops falling, instead of always running max_island_passes.
        'island_until_converged': False,
        # Island passes after the first add their contacts to the routed
        # plate and move only the supports in their way (VM-140); False
        # routes every contact again on every pass.
        'island_incremental': True,
        # Size the raft to the feet it carries.
        'raft_autofit': True,
    },
    # Peel analysis is advisory until calibrated against measured prints.
    'peel': {'enabled': True, 'max_angle_deg': 10.0,
             'area_threshold_mm2': 100.0, 'reference_lift_speed': 0.05},
    'repair': {
        'seal_voids': True, 'min_orifice_area_mm2': 1.0,
        'aggressiveness': 'conservative', 'max_deviation_mm': 0.05,
        'remove_tiny_features': False, 'auto_drain_holes': False,
        'voxel_size_mm': 0.0, 'smooth_iterations': 0, 'min_void_volume_mm3': 0.0,
        # Fill sealed voids up to this volume solid in the sliced file. 0 = off.
        # Never part of a model-class overlay: filling changes the anatomy.
        'fill_voids_max_mm3': 0.0,
        'step_linear_deflection_mm': 0.1,
        # 0 = exact-coordinate weld; positive (capped at 0.05 mm) is an explicit
        # STEP/CAD import repair for near-duplicate tessellation vertices.
        'weld_tolerance_mm': 0.0,
        # fail: any enclosed void or drainage bottleneck blocks export.
        # ignore (default): support-class findings are recorded and do not fail;
        # model-class still fails. fill: exact-path enclosed shells after union are filled;
        # drainage necks are not shells and still need tip geometry.
        'support_void_policy': 'ignore',
    },
    'assembly': {'union': 'auto', 'require_raster_parity': True, 'max_parity_examples': 16,
                 # Off by default: clipping destroys geometry the printer
                 # cannot reach, and that must be asked for, never assumed.
                 'clip_to_build_volume': False,
                 # mechanical is the historical behaviour. anatomical applies
                 # MODEL_CLASS_OVERLAYS under the user's own settings.
                 'model_class': 'mechanical',
                 # The post-union cleanup (VM-096) costs two to four times the
                 # union above a few million faces, and more than linearly, so
                 # larger unions skip it and say so. 0 never cleans.
                 'union_cleanup_max_faces': 3_000_000,
                 # Above this many triangles in model plus supports plus raft
                 # the exact union is skipped for the raster union. 0 = no limit.
                 'exact_union_max_faces': 0},
    # How strictly a prepared part is judged. strict is the historical rule;
    # display_model turns the findings a display piece can live with into
    # warnings, up to the thresholds below.
    'validation': {'profile': 'strict', 'void_max_total_mm3': 0.1,
                   'drainage_min_opening_mm2': 0.0, 'max_unroutable': 25,
                   'min_support_coverage': 0.0},
    # Island handling (0.6.6). off keeps every island supported, as 0.6.5 did.
    'island_handling': {
        # off | physical | keepout; see docs/configuration.md.
        'mode': 'off',
        # Truncate a small island (within the small_* limits) instead of
        # supporting it. A 0 limit means no cap, except depth: 0 = never small.
        'truncate_small': True,
        'small_max_depth_mm': 0.2, 'small_max_area_mm2': 0.0,
        'small_max_width_mm': 0.0,
        # An island born in a keepout: auto | support | fine_tip | truncate.
        'in_keepout': 'auto',
        # Deeper truncations are supported anyway, with this tip, and reported.
        'keepout_max_depth_mm': 0.5, 'keepout_override_tip': 'fine_tip',
        # Such an island's support may also anchor on painted-blocked surfaces
        # and mesh keep-outs; off refuses those anchors (it may stay unsupported).
        'keepout_override_anchors': True,
        'removed_contacts_as_keepouts': True,
        # Islands still unsupported after correction: truncate | keep | fail.
        'remaining': 'truncate', 'remaining_max_volume_mm3': 2.0,
    },
    'resources': {'memory_gib': 32.0,
                  # 0 derives the count from the machine's physical cores.
                  'workers': 0, 'worker_policy': 'performance',
                  'scratch_dir': None,
                  # auto selects CUDA only after a successful runtime/device
                  # probe. cpu is deterministic fallback; cuda is strict.
                  'acceleration': 'auto', 'cuda_device': 0,
                  # Opt-in only; never inherited from a printer/resin profile.
                  'post_slice_hook': None},
}


# Omitted from older archives, these used to mean "off". Filling the current
# nonzero DEFAULTS would sprout break-point balls and bottom connectors on
# projects that never stored those keys. Explicit zeros in a saved table are
# kept as zeros; only an absent key takes the historical off values.
_LEGACY_SUPPORT_OFF = {
    'break_point_diameter_mm': 0.0,
    'model_anchor_length_mm': 0.0,
    'model_anchor_diameter_mm': 0.0,
    'model_anchor_penetration_mm': 0.0,
    # Trees used to stand on a trunk as thick as their thickest branch.
    'trunk_diameter_mm': 0.0,
}


def fill_legacy_settings(settings):
    """Fill sections and support keys that older schema-1 archives omit.

    An absent ``peel`` or ``assembly`` table is filled from defaults. A present
    but incomplete table of either is left untouched so ``validate_settings``
    still rejects it. Keys added later to the already-universal ``support``
    table cannot be distinguished from omissions, so missing support keys take
    their current defaults — except the point-to-point ball/anchor keys, which
    fill historical zeros. Unknown keys are not invented and still fail.
    """
    if not isinstance(settings, dict):
        return settings
    for section in ('assembly', 'peel', 'hollow', 'validation', 'island_handling'):
        settings.setdefault(section, deepcopy(DEFAULTS[section]))
    # Keys added to tables that older archives did cover. Each default
    # reproduces what the older release did, so an absent key is unambiguous.
    for section, key in (('assembly', 'model_class'), ('printer', 'goo_reader_header_mirror'),
                         ('printer', 'goo_motion_mode'), ('printer', 'transition_curve'),
                         ('process', 'transition_curve'), ('process', 'lift_above_raft_mm')):
        table = settings.get(section)
        if isinstance(table, dict):
            table.setdefault(key, deepcopy(DEFAULTS[section][key]))
    # Older releases never cleaned the union.
    if isinstance(settings.get('assembly'), dict):
        settings['assembly'].setdefault('union_cleanup_max_faces', 0)
        settings['assembly'].setdefault('exact_union_max_faces', 0)
    support = settings.get('support')
    if isinstance(support, dict):
        for key, value in DEFAULTS['support'].items():
            if key in support:
                continue
            support[key] = deepcopy(_LEGACY_SUPPORT_OFF.get(key, value))
    resources = settings.get('resources')
    if isinstance(resources, dict):
        for key in ('acceleration', 'cuda_device'):
            resources.setdefault(key, deepcopy(DEFAULTS['resources'][key]))
    repair = settings.get('repair')
    if isinstance(repair, dict):
        repair.setdefault('weld_tolerance_mm', deepcopy(DEFAULTS['repair']['weld_tolerance_mm']))
        # Older releases never filled voids.
        repair.setdefault('fill_voids_max_mm3', 0.0)
    process = settings.get('process')
    if isinstance(process, dict):
        for key in ('antialias_levels', 'antialias_supports'):
            process.setdefault(key, deepcopy(DEFAULTS['process'][key]))
    return settings


def _error(message) -> NoReturn:
    raise VoxelMillError('invalid_profile', message)


def _keys(value, allowed, context):
    if not isinstance(value, dict):
        _error(f'{context} must be a table')
    unknown = set(value) - set(allowed)
    if unknown:
        _error(f'Unknown {context} fields: {sorted(unknown)}')


def _merge(target, changes, context):
    _keys(changes, target, context)
    for key, value in changes.items():
        if isinstance(target[key], dict):
            if key == 'motion':
                if not isinstance(value, dict):
                    _error('printer.motion must be a table')
                for name, setting in value.items():
                    if not isinstance(name, str) or not isinstance(setting, (str, bool, int, float)):
                        _error('Motion settings must be named scalar values')
                    if isinstance(setting, (int, float)) and not math.isfinite(setting):
                        _error('Motion settings must be finite')
                target[key].update(deepcopy(value))
            else:
                _merge(target[key], value, f'{context}.{key}')
        else:
            target[key] = deepcopy(value)


def _read(path):
    try:
        if Path(path).stat().st_size > 1024 * 1024:
            _error('Profile exceeds 1 MiB limit')
        with open(path, 'rb') as stream:
            data = tomllib.load(stream)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise VoxelMillError('invalid_profile', f'Cannot read profile {path}: {exc}') from exc
    return upgrade('profile', data, code='invalid_profile')


def validate_settings(settings):
    """Validate a fully resolved dictionary; return it unchanged.

    Every field is checked against its declaration in
    :data:`settings_schema.FIELDS`; the rules below relate fields to each other.
    """
    _keys(settings, DEFAULTS, 'settings')
    if set(settings) != set(DEFAULTS):
        _error('Resolved settings require all sections and schema_version 1')
    upgrade('settings', settings, code='invalid_profile')
    for section in ('printer', 'resin', 'process', 'support', 'peel', 'repair', 'assembly', 'resources', 'hollow',
                    'validation', 'island_handling'):
        _keys(settings[section], DEFAULTS[section], section)
        if set(settings[section]) != set(DEFAULTS[section]):
            _error(f'Incomplete resolved {section} settings')
    for path, field in FIELDS.items():
        section, key = path.split('.', 1)
        check_field(path, settings[section][key], field)
    p = settings['printer']
    for axis in range(2):
        if not math.isclose(p['pixels'][axis] * p['pixel_pitch_mm'][axis], p['build_mm'][axis], rel_tol=1e-6, abs_tol=1e-6):
            _error('Build dimensions must match pixel dimensions times pixel pitch')
    if 2 * p['edge_clearance_mm'] >= min(p['build_mm'][:2]):
        _error('Plate edge clearance leaves no usable build area')
    _merge({'motion': {}}, {'motion': p['motion']}, 'printer')
    _validate_motion(p['motion'])
    # A compensation wider than a bottom layer's own footprint would erase it.
    if settings['process']['elephant_foot_compensation_mm'] > 1.0:
        _error('process.elephant_foot_compensation_mm above 1.0 mm would erase bottom '
               'geometry rather than compensate it')
    lo, hi = p['layer_height_range_mm']
    if not lo <= settings['process']['layer_height_mm'] <= hi:
        _error('Layer height outside printer layer range')
    s = settings['support']
    if s['break_point_diameter_mm'] and s['break_point_diameter_mm'] < s['contact_diameter_mm']:
        _error('support.break_point_diameter_mm must be at least contact_diameter_mm when enabled')
    if s['break_point_diameter_mm'] > s['tip_length_mm'] + s['penetration_mm']:
        _error('support.break_point_diameter_mm must fit within the tip length and penetration')
    if (s['break_point_diameter_mm'] and s['model_anchor_length_mm']
            and s['break_point_diameter_mm'] > s['model_anchor_length_mm'] + s['model_anchor_penetration_mm']):
        _error('support.break_point_diameter_mm must fit within the model-anchor length and penetration')
    if s['model_anchor_diameter_mm'] and not s['model_anchor_length_mm']:
        _error('support.model_anchor_diameter_mm requires a positive model_anchor_length_mm')
    if s['part_to_part_avoidance'] > 1:
        _error('support.part_to_part_avoidance must be between 0 and 1')
    if s['min_route_angle_deg'] and not 30 <= s['min_route_angle_deg'] <= 90:
        _error('support.min_route_angle_deg must be 0 (follow pillar_angle_deg) or between 30 and 90')
    if not 0 < s['overhang_angle_deg'] < 90:
        _error('support.overhang_angle_deg must be between 0 and 90 exclusive')
    if not 0 < s['brace_angle_deg'] < 90:
        _error('support.brace_angle_deg must be between 0 and 90 exclusive')
    if not 0 < s['pillar_angle_deg'] < 90:
        _error('support.pillar_angle_deg must be between 0 and 90 exclusive')
    if s['tip_base_diameter_mm'] and s['contact_diameter_mm'] > s['tip_base_diameter_mm']:
        _error('support.contact_diameter_mm must not exceed tip_base_diameter_mm')
    if ((s['small_pillar_mode'] == 'middle' and
         bool(s['small_pillar_diameter_mm']) != bool(s['small_pillar_max_length_mm'])) or
        (s['small_pillar_max_length_mm'] and not s['small_pillar_diameter_mm'])):
        _error('support.small_pillar_diameter_mm and small_pillar_max_length_mm must both be '
               'set or both be zero; a thin pillar with no length limit would replace every pillar')
    if s['small_pillar_mode'] == 'middle' and (s['small_pillar_upper_depth_mm'] or s['small_pillar_lower_depth_mm']):
        _error('Small-pillar upper/lower depths require support.small_pillar_mode=model')
    if s['small_pillar_diameter_mm'] > s['pillar_diameter_mm']:
        _error('support.small_pillar_diameter_mm must not exceed pillar_diameter_mm')
    if s['base_type'] in ('plate', 'none') and (s['base_touch_diameter_mm'] or s['base_thickness_mm']):
        _error('support.base_touch_diameter_mm and base_thickness_mm apply to pad, skate, skeleton, grid, '
               'hex, or triangle; the plate raft is sized by raft_expansion_mm and raft_thickness_mm')
    if s['base_edge_slope_deg'] and not 0 < s['base_edge_slope_deg'] < 90:
        _error('support.base_edge_slope_deg must be between 0 and 90 exclusive, or 0 for a vertical wall')
    if s['raft_slope_deg'] and not 0 < s['raft_slope_deg'] < 90:
        _error('support.raft_slope_deg must be between 0 and 90 exclusive, or 0 for a vertical plate wall')
    if s['base_type'] in ('none',) and s['base_edge_slope_deg']:
        _error('support.base_edge_slope_deg applies to pad, skate, skeleton, grid, hex, triangle, or plate; '
               'bare feet have no base to taper')
    if s['base_type'] == 'plate' and s['base_edge_slope_deg']:
        _error('support.base_edge_slope_deg does not apply to plate; use support.raft_slope_deg for the outer rim')
    diameter = s['base_touch_diameter_mm'] or s['pillar_diameter_mm'] + 2 * s['raft_expansion_mm']
    if s['base_type'] not in ('plate', 'none') and diameter <= s['pillar_diameter_mm']:
        _error('support.base_touch_diameter_mm must exceed the pillar diameter')
    # A tree trunk below the pillar diameter is raised to it, so only a
    # thicker trunk can outgrow the foot it stands on.
    trunk = max(s['trunk_diameter_mm'], s['pillar_diameter_mm'])
    if s['tree_supports'] and s['base_type'] not in ('plate', 'none') and diameter <= trunk:
        _error(f'support.base_touch_diameter_mm (resolved {diameter:g} mm) must exceed the tree trunk '
               f'diameter ({trunk:g} mm); lower trunk_diameter_mm or raise base_touch_diameter_mm')
    if s['base_type'] == 'skate' and s['base_skate_length_mm'] and s['base_skate_length_mm'] < diameter:
        _error('support.base_skate_length_mm must be at least the resolved touch diameter')
    if s['base_type'] in ('grid', 'hex'):
        width = s['base_strut_width_mm'] or s['pillar_diameter_mm']
        if width >= s['base_cell_size_mm']:
            _error('support.base_strut_width_mm must be less than base_cell_size_mm for an open lattice')
    if s['contact_diameter_mm'] > s['pillar_diameter_mm']:
        _error(f"support.contact_diameter_mm ({s['contact_diameter_mm']:g} mm) must not exceed "
               f"pillar_diameter_mm ({s['pillar_diameter_mm']:g} mm): the tip narrows from the pillar "
               'to the contact')
    if s['penetration_mm'] >= s['tip_length_mm']:
        _error(f"support.penetration_mm ({s['penetration_mm']:g} mm) must be shorter than "
               f"tip_length_mm ({s['tip_length_mm']:g} mm): the tip would be buried whole in the model")
    if not s['penetration_mm'] < s['min_tip_length_mm'] <= s['tip_length_mm']:
        _error('support.min_tip_length_mm must be longer than penetration and no longer than tip_length_mm')
    r = settings['repair']
    if r['remove_tiny_features'] or r['auto_drain_holes']:
        _error('Tiny-feature removal and drilled drains are not implemented; these options must remain false')
    hollow = settings['hollow']
    if hollow['min_wall_thickness_mm'] > hollow['wall_thickness_mm']:
        _error('hollow.min_wall_thickness_mm cannot exceed hollow.wall_thickness_mm')
    return settings


def _validate_motion(motion):
    """TSMC: second-stage travel needs a speed; retract sums match lift sums."""
    for prefix in ('bottom_', ''):
        lift = float(motion[f'{prefix}lift_height']) + float(motion[f'{prefix}lift_height2'])
        retract = float(motion[f'{prefix}retract_height']) + float(motion[f'{prefix}retract_height2'])
        if not math.isclose(lift, retract, rel_tol=0.0, abs_tol=1e-9):
            _error(f'printer.motion.{prefix}retract heights must sum to the matching lift heights')
        for stage in ('lift', 'retract'):
            height2 = float(motion[f'{prefix}{stage}_height2'])
            speed2 = float(motion[f'{prefix}{stage}_speed2'])
            if height2 > 0 and speed2 <= 0:
                _error(f'printer.motion.{prefix}{stage}_height2 needs a positive {prefix}{stage}_speed2')


def _validate_embedded_support_presets(presets, base_settings, context):
    """Validate named support blocks on a resin process; never resolve them here."""
    if not isinstance(presets, dict):
        _error(f'{context} must be a table')
    for name, values in presets.items():
        if not isinstance(name, str) or not name.strip():
            _error(f'{context} names must be nonempty strings')
        if not isinstance(values, dict):
            _error(f'{context}.{name} must be a table')
        probe = deepcopy(base_settings)
        _merge(probe['support'], values, f'{context}.{name}')
        validate_settings(probe)


def _validate_resin_support_preset(name, entry, context):
    """A resin process may name its support preset: a built-in or one it embeds.

    Paths are refused: a profile is portable and a relative path would depend
    on the working directory of whoever resolves it.
    """
    if not isinstance(name, str) or not name.strip():
        _error(f'{context} must be a nonempty preset name')
    from .presets import list_presets
    embedded = entry.get('support_presets')
    known = {preset.lower() for preset in list_presets()}
    if isinstance(embedded, dict):
        known |= {preset.lower() for preset in embedded if isinstance(preset, str)}
    if name.strip().lower() not in known:
        _error(f'{context} {name!r} names neither a built-in support preset nor one '
               f'in this process\'s support_presets')


def _support_overlay_from_preset(source, embedded):
    """Prefer a resin-embedded named preset; otherwise load builtin/JSON."""
    if isinstance(source, str):
        needle = source.lower()
        for name, values in embedded.items():
            if isinstance(name, str) and name.lower() == needle:
                return deepcopy(values)
    from .presets import load_preset
    return load_preset(source)['support']


#: Values a model class sets before the user's own settings are applied.
#: ``mechanical`` is the historical behaviour and sets nothing.
MODEL_CLASS_OVERLAYS = {
    'mechanical': {},
    'anatomical': {
        'support.model_anchor_policy': 'last_resort',
        'support.join_trunks': True,
        'support.short_gap_pillars': True,
        'support.island_min_area_mm2': 0.03,
        'support.island_near_base_area_mm2': 0.02,
        'support.island_near_base_mm': 0.6,
        'support.max_island_passes': 10,
        'support.island_until_converged': True,
        'island_handling.mode': 'keepout',
        'validation.profile': 'display_model',
        # Agreed for CT-derived parts: sealed cells up to a few mm3 in total
        # are anatomy, drainage pockets and coverage are not gates, and
        # unroutable contacts count only through the islands they leave.
        'validation.void_max_total_mm3': -1.0,
        'validation.drainage_min_opening_mm2': 0.0,
        'validation.max_unroutable': -1,
        'validation.min_support_coverage': 0.0,
    },
}


def _overlay_of(settings):
    name = settings['assembly'].get('model_class')
    if not isinstance(name, str):
        return {}
    from .preset_store import model_class_overlay as stored
    overlay = stored(name)
    return overlay if overlay is not None else {}


def apply_model_class_overlay(settings):
    """Write the overlay of ``assembly.model_class`` into ``settings`` in place.

    Returns the ``{section.key: value}`` it applied. An unknown class applies
    nothing here; ``validate_settings`` rejects it.
    """
    overlay = _overlay_of(settings)
    for path, value in overlay.items():
        section, key = path.split('.', 1)
        settings[section][key] = deepcopy(value)
    return deepcopy(overlay)


def model_class_overlay(settings):
    """The overlay keys of the settings' class with their current values.

    What the report records as ``model_class_overlay``: empty for mechanical.
    """
    overlay = _overlay_of(settings)
    return {path: deepcopy(settings[path.split('.')[0]][path.split('.', 1)[1]]) for path in overlay}


def _apply_island_preset(settings, source):
    """Merge a named or file island preset into ``island_handling`` in place."""
    from .presets import load_island_preset
    _merge(settings['island_handling'], load_island_preset(source)['island_handling'],
           'island_handling')


def resolve_settings(printer_path=None, resin_path=None, overrides=None, *,
                     support_preset=None, island_preset=None):
    """Resolve defaults → printer → resin process → named support preset →
    model class overlay → island preset → overrides.

    The named preset is ``support_preset`` when given, otherwise the
    ``support_preset`` the matched resin process names, if any.
    """
    settings = deepcopy(DEFAULTS)
    embedded_presets = {}
    resin_preset = None
    if printer_path is not None:
        data = _read(printer_path)
        _keys(data, ('schema_version', 'printer', 'process', 'support', 'peel', 'repair', 'assembly', 'resources', 'hollow'), 'printer profile')
        if 'printer' not in data:
            _error('Printer profile requires a printer table')
        _merge(settings, data, 'settings')
        # A hook is arbitrary code; printer files must not carry one.
        settings['resources']['post_slice_hook'] = None
    if resin_path is not None:
        data = _read(resin_path)
        _keys(data, ('schema_version', 'resin', 'processes'), 'resin profile')
        if 'resin' not in data or 'processes' not in data:
            _error('Resin profile requires resin and processes tables')
        _merge(settings['resin'], data['resin'], 'resin')
        if not isinstance(data['processes'], dict):
            _error('Resin processes must be a table')
        # Validate every process, including unmatched entries: physical overrides never pass.
        for printer_id, entry in data['processes'].items():
            _keys(entry, ('process', 'support', 'support_presets', 'support_preset'),
                  f'resin processes.{printer_id}')
            for section, values in entry.items():
                if section == 'support_preset':
                    _validate_resin_support_preset(
                        values, entry, f'resin processes.{printer_id}.support_preset')
                    continue
                if section == 'support_presets':
                    _validate_embedded_support_presets(
                        values, settings, f'resin processes.{printer_id}.support_presets')
                    continue
                probe = deepcopy(settings)
                _merge(probe[section], values, f'resin processes.{printer_id}.{section}')
                validate_settings(probe)
        printer_id = settings['printer']['id']
        if printer_id not in data['processes']:
            _error(f'Resin has no process profile matching printer {printer_id!r}')
        matched = data['processes'][printer_id]
        if isinstance(matched.get('support_presets'), dict):
            embedded_presets = deepcopy(matched['support_presets'])
        if matched.get('support_preset') is not None:
            resin_preset = matched['support_preset'].strip()
        clean = {key: value for key, value in matched.items()
                 if key not in ('support_presets', 'support_preset')}
        _merge(settings, clean, 'settings')
    # An explicit preset replaces the one the resin names; it is not stacked on it.
    chosen_preset = support_preset if support_preset is not None else resin_preset
    if chosen_preset is not None:
        _merge(settings['support'],
               _support_overlay_from_preset(chosen_preset, embedded_presets),
               'support')
    # The class may come from the profile or from an explicit override; either
    # way its overlay goes under the overrides so a stated value still wins.
    assembly_override = (overrides or {}).get('assembly')
    if isinstance(assembly_override, dict) and 'model_class' in assembly_override:
        settings['assembly']['model_class'] = assembly_override['model_class']
    apply_model_class_overlay(settings)
    if island_preset is not None:
        _apply_island_preset(settings, island_preset)
    if overrides is not None:
        _merge(settings, overrides, 'settings')
    return validate_settings(settings)


def effective_transition_curve(settings):
    """``'linear'`` or ``'chitubox'``: the process key wins unless it is ``'linear'``."""
    curve = settings['process'].get('transition_curve', 'linear')
    if curve == 'linear':
        curve = settings['printer'].get('transition_curve', 'linear')
    return curve


def layer_exposure(settings, index):
    """Exposure seconds for a zero-based layer.

    ``linear`` ramps from bottom to normal over ``transition_layers`` steps
    that exclude both ends.  ``chitubox`` uses CHITUBOX's step,
    ``(bottom - normal) / (bottom_layers + transition_layers + 1)``, taken
    ``k`` times from the bottom exposure for transition layer ``k``.
    """
    if type(index) is not int or index < 0:
        raise VoxelMillError('invalid_layer', 'Layer index must be a nonnegative integer')
    p = settings['process']
    if index < p['bottom_layers']:
        return p['bottom_exposure_s']
    step = index - p['bottom_layers'] + 1
    if step <= p['transition_layers']:
        if effective_transition_curve(settings) == 'chitubox':
            drop = (p['bottom_exposure_s'] - p['normal_exposure_s']) / (
                p['bottom_layers'] + p['transition_layers'] + 1)
            return p['bottom_exposure_s'] - step * drop
        return p['bottom_exposure_s'] + (p['normal_exposure_s'] - p['bottom_exposure_s']) * step / (p['transition_layers'] + 1)
    return p['normal_exposure_s']


DENSITY_UNSET_NOTE = 'set resin density_g_cm3 to compute grams'
BREAKDOWN_METHOD = ('raster pixels on the printer lattice: total = union pixels, '
                    'model = model pixels inside the union, supports = total - model '
                    '(tip penetration counts as model)')


def _resin_amount(volume_mm3, density, price):
    """One row of the breakdown: mL always, grams/cost only when configured."""
    if volume_mm3 is None:
        return {'volume_mm3': None, 'volume_ml': None, 'mass_g': None, 'cost': None}
    milliliters = float(volume_mm3) / 1000.0
    return {'volume_mm3': float(volume_mm3), 'volume_ml': milliliters,
            'mass_g': milliliters * density if density > 0 else None,
            'cost': milliliters / 1000.0 * price if price > 0 else None}


def resin_usage(settings, volume_mm3, *, model_mm3=None, supports_mm3=None,
                breakdown_unavailable=None):
    """Cured resin volume, and the weight and cost it implies.

    ``volume_mm3`` is the cured volume the raster analysis measured, so it
    already includes supports and any base.  Weight and cost are ``None``
    unless the resin profile supplies a density or a price: a default density
    would put a fabricated number in every report.  An unset density never
    fails; ``note`` says how to get grams instead.

    The flat fields are the totals, as they always were.  ``breakdown`` splits
    them into ``total``, ``model`` and ``supports`` (supports include any raft
    or base).  ``model_mm3`` and ``supports_mm3`` must come from the same
    raster as ``volume_mm3`` so they add up to it exactly; without them the
    model and support rows are null and ``unavailable_reason`` says why
    (``breakdown_unavailable`` overrides the generic reason).
    """
    resin = settings['resin']
    density = float(resin['density_g_cm3'])
    price = float(resin['cost_per_liter'])
    if volume_mm3 is not None:
        _number(volume_mm3, 'volume_mm3')
    split = volume_mm3 is not None and model_mm3 is not None and supports_mm3 is not None
    if split:
        _number(model_mm3, 'model_mm3')
        _number(supports_mm3, 'supports_mm3')
    if volume_mm3 is None:
        reason = 'no raster volume was measured'
    elif split:
        reason = None
    else:
        reason = breakdown_unavailable or 'per-part volumes were not measured for this report'
    total = _resin_amount(volume_mm3, density, price)
    breakdown = {
        'total': total,
        'model': _resin_amount(model_mm3 if split else None, density, price),
        'supports': _resin_amount(supports_mm3 if split else None, density, price),
        'method': BREAKDOWN_METHOD if split else None,
        'unavailable_reason': reason,
    }
    return {
        **total,
        'currency': resin['currency'],
        # Unchanged from before the breakdown: no volume, no derived figures.
        'density_g_cm3': density if density > 0 and volume_mm3 is not None else None,
        'cost_per_liter': price if price > 0 and volume_mm3 is not None else None,
        'source': 'raster_volume_mm3' if volume_mm3 is not None else 'unavailable',
        'note': DENSITY_UNSET_NOTE if density <= 0 else None,
        'breakdown': breakdown,
    }


def resin_usage_from_metrics(settings, metrics, *, breakdown_unavailable=None):
    """:func:`resin_usage` from a validation report's metrics.

    Uses ``raster_volume_by_group`` (written by a reslice of a grouped
    assembly) for the model/support split when it measured the same pixels as
    ``raster_volume_mm3``; otherwise the split is reported unavailable.
    """
    metrics = metrics or {}
    total = metrics.get('raster_volume_mm3')
    groups = metrics.get('raster_volume_by_group')
    if total is not None and isinstance(groups, dict) and groups.get('total_pixels') == metrics.get('exposed_pixels'):
        return resin_usage(settings, total, model_mm3=groups['model_mm3'],
                           supports_mm3=groups['supports_mm3'])
    return resin_usage(settings, total, breakdown_unavailable=breakdown_unavailable)
