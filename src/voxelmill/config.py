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
        # Where the sampling lattice sits against the part, in pixels of the
        # exported image (x right, y down the image rows). CHITUBOX slices
        # pixel-centre inside the polygon but lands a part's bounding box on the
        # pixel lattice, which on average moves it -0.5 px in x and +0.5 px in y
        # (VM-144, measured on CHITUBOX 2.3.1). [0, 0] is the exact centred panel
        # of releases up to 0.6.6, and what an older saved file migrates to.
        'raster_phase_px': [-0.5, 0.5],
        # GOO header mirror bytes, independent of the pixel flips above. 'auto'
        # writes the image flag; 'on'/'off' force the byte. The Mars 5 Ultra
        # firmware wants unmirrored pixels with mirror_x=1 in the header
        # (measured on a printed part, 2026-11), which is also what CHITUBOX
        # writes. The defaults match the mars5-ultra profile (VM-166).
        'goo_header_mirror_x': 'on', 'goo_header_mirror_y': 'off',
        # How to treat the mirror bytes of a GOO file being read back. This
        # firmware takes unmirrored pixels whatever the header says, so a
        # reader must not flip frames by them. auto keeps the legacy
        # machine-name set for other machines.
        'goo_reader_header_mirror': 'ignore',
        # Who drives the lift and retract motion of a GOO file. 'printer' writes
        # per_layer_settings=0 and the machine uses its own release motion;
        # 'per_layer' writes 1 and the machine obeys each layer record, so the
        # motion table below must hold real lift heights and speeds.
        'goo_motion_mode': 'printer',
        # Transition exposure curve this printer's slicer of record uses; the
        # process key of the same name wins when it is not 'linear'. CHITUBOX
        # is the slicer of record for the Mars 5 Ultra.
        'transition_curve': 'chitubox',
        # Whether the mirror settings above were confirmed against a printed
        # part; false keeps a goo_orientation_unverified warning on every
        # export. They were for the Mars 5 Ultra (N12, 2026-11): unmirrored
        # pixels with header mirror_x=1 printed correctly. A profile for
        # another machine must set it false until its own print confirms it.
        'image_mirror_verified': True,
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
        'spacing_mm': 3.0, 'contact_diameter_mm': 0.30, 'penetration_mm': 0.25,
        # The ball is opt-in (0 = off): a ball that does not fit the tip fails
        # the contact instead of shrinking.
        'tip_shape': 'cone', 'break_point_diameter_mm': 0.0,
        'pillar_diameter_mm': 0.9, 'tip_length_mm': 2.0,
        # Diameter where the tip cone meets the pillar. CHITUBOX calls this
        # "Tip Down Diameter" and keeps it independent of the middle segment's
        # diameter; they merely happen to be equal in the known-good profile.
        # 0 derives it from pillar_diameter_mm, which is the old behavior.
        # 0.8 keeps the cone from widening toward a thinner pillar.
        'tip_base_diameter_mm': 0.8,
        # Independent bottom connector for part-to-part supports. Both ends
        # are a ball plus a short cone; zero length keeps the historical
        # direct middle/tip attachment with no bottom ball. Zero diameter
        # derives the chosen middle diameter. Penetration is independent of
        # the top tip. An enabled break-point ball must fit in the tip.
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
        # Pad diameter and thickness. 0 derives them from the raft values.
        'base_touch_diameter_mm': 0.0, 'base_thickness_mm': 0.0,
        # Skate is a capsule: total length, including its rounded ends. Zero
        # derives a circular foot from the touch diameter, without inventing
        # an elongation for the CHITUBOX reference that does not specify one.
        'base_skate_length_mm': 0.0, 'base_rotation_deg': 0.0,
        'base_strut_width_mm': 0.0, 'base_cell_size_mm': 6.0,
        # Outer-perimeter wall angle of every added base (plate included),
        # measured from vertical and signed. Negative undercuts: the top keeps
        # the footprint and the bottom shrinks by thickness * tan(|angle|), a
        # pry lip a scraper gets under. Positive is a chamfer, widest at the
        # plate. 0 is a vertical wall. Quantised to whole printed layers; see
        # docs/algorithms.md. Valid: -60 to below 90.
        'base_edge_slope_deg': -30.0,
        # Narrowest the base may be where it touches the plate, along its
        # outer perimeter, when an undercut would thin it. 0 derives half the
        # strut width (or half the pad touch diameter for pad-type bases);
        # the outer edge grows outward until the foot keeps that width.
        'base_min_foot_mm': 0.0,
        # Shortest tip cone the router may emit when a contact sits closer to
        # the material below it than a full tip. 0.30 mm is the contact depth
        # from the known-good CHITUBOX configuration recorded in plan2. The
        # 0.7.2 default is twice the 0.25 mm penetration, so a shortened tip
        # keeps at least as much length above the surface as inside it.
        'min_tip_length_mm': 0.5,
        # Most a tip may lean away from vertical when a straight tip would hit
        # the model; the router tries 10, 20, then this. 0 disables the tilt.
        'tip_tilt_max_deg': 30.0,
        # How far a contact may slide along the surface to clear a collision
        # or a thin spot. 0 disables the slide.
        'contact_shift_radius_mm': 1.0,
        # Re-check the finished supports layer by layer against the model and
        # re-route or drop a support that intrudes into it.
        'intrusion_repair': True,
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
        'unfence_plate_routes': True,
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
        'island_defer_bracing': True,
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
        # remove_tiny_features: drop shells under this volume (never the largest);
        # an extent above 0 additionally limits the longest bounding-box side.
        'tiny_feature_max_volume_mm3': 0.5, 'tiny_feature_max_extent_mm': 0.0,
        # auto_drain_holes: 0 diameters take hollow.drain/vent_diameter_mm; the
        # angle is the widest tilt of a hole from straight down (drain) or up (vent).
        'drain_diameter_mm': 0.0, 'vent_diameter_mm': 0.0, 'drain_max_angle_deg': 75.0,
        'voxel_size_mm': 0.0, 'smooth_iterations': 0, 'min_void_volume_mm3': 0.0,
        # Fill sealed voids up to this volume solid in the sliced file. 0 = off.
        # Never part of a model-class overlay: filling changes the anatomy.
        'fill_voids_max_mm3': 0.0,
        # STEP tessellation. 'auto' (or a positive number of mm) is the linear
        # deflection; auto is half the smaller printer pixel pitch, so the
        # chord error of a curved face stays under half a pixel.
        'step_linear_deflection_mm': 'auto', 'step_angular_deflection_deg': 15.0,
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
                 # auto runs a large boolean in a child process so a native
                 # crash or out-of-memory kill cannot take the application down.
                 'isolate_booleans': 'auto',
                 # Off by default: clipping destroys geometry the printer
                 # cannot reach, and that must be asked for, never assumed.
                 'clip_to_build_volume': False,
                 # mechanical is the historical behaviour. anatomical applies
                 # MODEL_CLASS_OVERLAYS under the user's own settings.
                 'model_class': 'mechanical',
                 # Post-union fold cleanup (VM-096): exact scan plus local repair, about
                 # 4.5 us per triangle, so the default covers every union. 0 never cleans.
                 'union_cleanup_max_faces': 100_000_000,
                 # Longest edge the cleanup may collapse while repairing a fold, in mm.
                 'union_cleanup_max_collapse_mm': 0.05,
                 # Wall-clock budget of the fold cleanup, in seconds. 0 = no limit.
                 'union_cleanup_max_seconds': 600.0,
                 # Above this many triangles in model plus supports plus raft
                 # the exact union is skipped for the raster union. 0 = no limit.
                 'exact_union_max_faces': 'auto'},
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
        # A keepout island supported despite its keepout that no route reaches
        # (VM-150): extra guard passes that retry its other birth pixels, then
        # truncation up to this volume even past remaining_max_volume_mm3.
        'keepout_fallback_passes': 2, 'keepout_fallback_max_volume_mm3': 4.0,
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


def fill_legacy_settings(settings):
    """Deprecated: use :func:`upgrade_settings` or ``versioning.upgrade``.

    Applies the schema 1 -> 2 gap filling to ``settings`` in place whatever its
    ``schema_version`` says, finishes the migration when the stamp is older than
    current, and returns it. Kept for callers that fill a bare dictionary.
    """
    from .versioning import fill_settings_v1_gaps
    fill_settings_v1_gaps(settings)
    if isinstance(settings, dict) and type(settings.get('schema_version')) is int \
            and settings['schema_version'] < CURRENT_VERSIONS['settings']:
        upgrade('settings', settings, code='invalid_profile')
    return settings


def upgrade_settings(settings, *, code='invalid_profile'):
    """Return a copy of a stored settings tree at the current schema version.

    The single entry point for settings read from a project, a file or the
    editor. A newer-than-known or unmigratable version raises ``code``.
    """
    return upgrade('settings', deepcopy(settings), code=code)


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
    # An older tree is migrated in place first; a newer one is refused.
    upgrade('settings', settings, code='invalid_profile')
    if set(settings) != set(DEFAULTS):
        _error(f"Resolved settings require all sections and schema_version {CURRENT_VERSIONS['settings']}")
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
    if r['remove_tiny_features'] and not r['tiny_feature_max_volume_mm3'] > 0:
        _error('repair.tiny_feature_max_volume_mm3 must be positive when repair.remove_tiny_features is on')
    if r['auto_drain_holes']:
        from .repair import drain_diameters
        orifice = float(r['min_orifice_area_mm2'])
        for kind, diameter in zip(('drain', 'vent'), drain_diameters(settings)):
            if orifice > 0 and math.pi * (diameter / 2.0) ** 2 < orifice:
                _error(f'repair auto-drain {kind} diameter ({diameter:g} mm) opens less than '
                       f'repair.min_orifice_area_mm2 ({orifice:g} mm2); the drainage check would still fail')
    from .formats import FORMATS
    known = {fmt.name for fmt in FORMATS.values()}
    listed = p['output_formats']
    if len(set(listed)) != len(listed) or any(name not in known for name in listed):
        _error(f'printer.output_formats must list each of {sorted(known)} at most once; got {listed!r}')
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
        # Measured on the 2295-contact ear slab (VM-120): unfencing recovered
        # no anchor there and cost 45-250 s, so CT parts keep it off.
        'support.unfence_plate_routes': False,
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
    """Resolve defaults -> printer -> resin process -> named support preset ->
    model class overlay -> island preset -> overrides.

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
        # The file's schema_version is the profile's, not the settings tree's.
        _merge(settings, {key: value for key, value in data.items() if key != 'schema_version'},
               'settings')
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
