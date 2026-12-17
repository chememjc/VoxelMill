"""Schema versions of every file VoxelMill reads, and how old ones upgrade.

Each persisted kind carries an integer ``schema_version``. :func:`upgrade` is
the one place that checks it: data from an older version is migrated one step
at a time through :data:`MIGRATIONS`, data from a newer build is refused with
a message that says so, and a version that cannot be migrated is refused with
the reason recorded in :data:`REFUSED`.

To change a format: bump its entry in :data:`CURRENT_VERSIONS` and register
``MIGRATIONS[kind][old] = function`` taking the old document and returning the
next version's. Loaders never compare version numbers themselves.

Policy: before 1.0 a version may be reset (the final pre-1.0 format becomes
version 1 and older steps are deleted). From 1.0 every bump needs a migration
step here and a test that loads a file of the previous version.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Callable

from .contracts import VoxelMillError

#: The version this build reads and writes, per kind.
CURRENT_VERSIONS = {
    'profile': 1,    # printer .ptr and resin .res TOML
    'settings': 4,   # a resolved settings tree (also embedded in projects)
    'preset': 1,     # portable support/process preset JSON
    'project': 2,    # .voxmil archive manifest
}

#: ``MIGRATIONS[kind][n]`` turns a version-n document into version n + 1.
MIGRATIONS: dict[str, dict[int, Callable[[dict], dict]]] = {kind: {} for kind in CURRENT_VERSIONS}

#: Versions deliberately not migrated, with the reason a user is told.
REFUSED = {
    ('project', 1): 'Schema 2 moved paint from plate-coordinate centroids to one local-frame '
                    'record per object; a schema-1 mark cannot be attributed to a part after '
                    'the fact, so it is refused rather than reinterpreted',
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
    # The base wall used to be vertical unless a slope was stored. Filling the
    # current -30 degree undercut would change the geometry of every old file.
    'base_edge_slope_deg': 0.0,
}


def fill_settings_v1_gaps(settings):
    """Fill sections and keys that schema-1 settings omit, in place.

    An absent ``peel`` or ``assembly`` table is filled from defaults. A present
    but incomplete table of either is left untouched so ``validate_settings``
    still rejects it. Keys added later to the already-universal ``support``
    table cannot be distinguished from omissions, so missing support keys take
    their current defaults, except the keys in ``_LEGACY_SUPPORT_OFF``, which
    fill their historical off values. Unknown keys are not invented and still
    fail.
    """
    from .config import DEFAULTS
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
        settings['assembly'].setdefault('union_cleanup_max_collapse_mm', 0.05)
        settings['assembly'].setdefault('union_cleanup_max_seconds', 600.0)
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
        # 0.7.1: the angular limit used to be fixed at 15 degrees.
        repair.setdefault('step_angular_deflection_deg',
                          deepcopy(DEFAULTS['repair']['step_angular_deflection_deg']))
        # 0.7.0 tuning keys of steps that stay off unless their switch is on
        # (remove_tiny_features, auto_drain_holes), so the defaults are inert.
        for key in ('tiny_feature_max_volume_mm3', 'tiny_feature_max_extent_mm',
                    'drain_diameter_mm', 'vent_diameter_mm', 'drain_max_angle_deg'):
            repair.setdefault(key, deepcopy(DEFAULTS['repair'][key]))
    handling = settings.get('island_handling')
    if isinstance(handling, dict):
        # 0.7.0 keep-out fallback (VM-150). Older releases had none, so an
        # older file keeps its decisions: no retry passes, no fallback cut.
        handling.setdefault('keepout_fallback_passes', 0)
        handling.setdefault('keepout_fallback_max_volume_mm3', 0.0)
    printer_table = settings.get('printer')
    if isinstance(printer_table, dict):
        # 0.7.0 pixel phase (VM-144). Older releases sampled the exact centred
        # panel, so an older file keeps its raster, island seeds and truncation
        # plans pixel for pixel; only a fresh resolve takes the CHITUBOX phase.
        printer_table.setdefault('raster_phase_px', [0.0, 0.0])
    process = settings.get('process')
    if isinstance(process, dict):
        for key in ('antialias_levels', 'antialias_supports'):
            process.setdefault(key, deepcopy(DEFAULTS['process'][key]))
    return settings


#: What the plate raft's slope (degrees from the plate) was when a v1 file did not store it.
_V1_RAFT_SLOPE_DEG = 30.0


def _settings_v1_to_v2_base_slope(settings):
    """Convert the base edge slope to schema 2's sign and convention, in place.

    Schema 1 measured two slopes from the plate: ``base_edge_slope_deg`` (0 =
    vertical, positive = taper inward) for every added base but ``plate``, and
    ``raft_slope_deg`` (default 30) for the plate only. Schema 2 has one signed
    ``base_edge_slope_deg`` measured from vertical, so a wall at theta degrees
    from the plate is 90 - theta, a vertical wall stays 0, and the plate's
    raft slope becomes its base edge slope. ``raft_slope_deg`` is dropped and
    ``base_min_foot_mm`` is added as 0 (derived). Run it on a tree that
    ``fill_settings_v1_gaps`` has already completed: an absent edge slope was
    filled with the old default 0, an absent raft slope is the old default 30.
    """
    support = settings.get('support') if isinstance(settings, dict) else None
    if not isinstance(support, dict):
        return settings
    from .config import DEFAULTS
    raft = support.pop('raft_slope_deg', _V1_RAFT_SLOPE_DEG)
    edge = support.get('base_edge_slope_deg', 0.0)
    kind = support.get('base_type', DEFAULTS['support']['base_type'])
    old = raft if kind == 'plate' else edge
    # A schema-1 slope is 0 or in (0, 90) from the plate. Anything else cannot
    # have come from a schema-1 writer (a negative edge slope is already the new
    # convention, e.g. a tree built from the current defaults), so it is left for
    # validation rather than converted into nonsense.
    if isinstance(edge, (int, float)) and not isinstance(edge, bool) and edge < 0:
        old = None
    if isinstance(old, (int, float)) and not isinstance(old, bool):
        support['base_edge_slope_deg'] = 90.0 - float(old) if 0 < old < 90 else float(old)
    elif old is not None:
        support['base_edge_slope_deg'] = old
    support.setdefault('base_min_foot_mm', 0.0)
    return settings


def _settings_v1_to_v2(settings):
    """Schema 1 -> 2: fill the keys older files omit, then convert conventions."""
    settings = fill_settings_v1_gaps(settings)
    return _settings_v1_to_v2_base_slope(settings)


MIGRATIONS['settings'][1] = _settings_v1_to_v2

#: The STEP angular deflection 0.7.0 and older used (not a setting then).
_V2_STEP_ANGULAR_DEFLECTION_DEG = 15.0


def _settings_v2_to_v3(settings):
    """Schema 2 -> 3 (0.7.1): the STEP angular deflection became a setting.

    A schema-2 file never stored it; the fixed angle it imported with was 15
    degrees. ``repair.step_linear_deflection_mm`` keeps its stored number (a
    0.7.0 file holds 0.1 whether or not it was chosen), and an explicit
    ``assembly.exact_union_max_faces`` of 0 stays unlimited.
    """
    repair = settings.get('repair') if isinstance(settings, dict) else None
    if isinstance(repair, dict):
        repair.setdefault('step_angular_deflection_deg', _V2_STEP_ANGULAR_DEFLECTION_DEG)
    return settings


MIGRATIONS['settings'][2] = _settings_v2_to_v3

def _settings_v3_to_v4(settings):
    """Schema 3 -> 4 (0.7.2): the tip tilt, contact shift, intrusion repair and
    boolean isolation keys appeared.

    Only absent keys are filled, with the current defaults; every value a file
    stores (contact, penetration, ball, tip base, minimum tip) is kept, so an
    older file reproduces its own geometry apart from the new behaviours.
    """
    from .config import DEFAULTS
    if not isinstance(settings, dict):
        return settings
    for section, keys in (('support', ('tip_tilt_max_deg', 'contact_shift_radius_mm',
                                       'intrusion_repair')),
                          ('assembly', ('isolate_booleans',))):
        table = settings.get(section)
        if isinstance(table, dict):
            for key in keys:
                table.setdefault(key, deepcopy(DEFAULTS[section][key]))
    return settings


MIGRATIONS['settings'][3] = _settings_v3_to_v4

_LABELS = {'profile': 'Profile', 'settings': 'Resolved settings', 'preset': 'Preset',
           'project': 'Project'}


def upgrade(kind, data, *, code):
    """Return ``data`` at the current version of ``kind``, or raise ``code``."""
    current = CURRENT_VERSIONS[kind]
    label = _LABELS[kind]
    version = data.get('schema_version') if isinstance(data, dict) else None
    if type(version) is not int:
        raise VoxelMillError(code, f'{label} requires integer schema_version {current}')
    if version > current:
        raise VoxelMillError(code, f'{label} schema_version {version} was written by a newer '
                                   f'VoxelMill; this build reads up to {current}',
                             {'schema_version': version, 'supported': current})
    while version < current:
        step = MIGRATIONS[kind].get(version)
        if step is None:
            reason = REFUSED.get((kind, version))
            raise VoxelMillError(code, f'{label} schema_version {version} is not supported; this '
                                       f'build reads and writes {current}'
                                       + (f'. {reason}' if reason else ''),
                                 {'schema_version': version, 'supported': current})
        data = step(data)
        version += 1
        data['schema_version'] = version
    return data
