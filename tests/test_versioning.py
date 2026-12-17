"""One place decides what schema versions each file kind accepts."""
import pytest

from voxelmill import versioning
from voxelmill.contracts import VoxelMillError
from voxelmill.versioning import CURRENT_VERSIONS, upgrade


def test_current_documents_pass_through_unchanged():
    for kind, version in CURRENT_VERSIONS.items():
        data = {'schema_version': version, 'x': 1}
        assert upgrade(kind, data, code='bad') == {'schema_version': version, 'x': 1}


def test_a_newer_file_is_refused_as_newer():
    with pytest.raises(VoxelMillError) as error:
        upgrade('preset', {'schema_version': 99}, code='invalid_preset')
    assert error.value.code == 'invalid_preset' and 'newer VoxelMill' in str(error.value)


def test_a_missing_or_non_integer_version_is_refused():
    for data in ({}, {'schema_version': '1'}, {'schema_version': 1.0}, []):
        with pytest.raises(VoxelMillError):
            upgrade('profile', data, code='invalid_profile')


def test_a_deliberately_refused_version_says_why():
    with pytest.raises(VoxelMillError) as error:
        upgrade('project', {'schema_version': 1}, code='invalid_project')
    assert 'cannot be attributed to a part' in str(error.value)


def test_migrations_run_one_step_at_a_time(monkeypatch):
    monkeypatch.setitem(CURRENT_VERSIONS, 'preset', 3)
    monkeypatch.setitem(versioning.MIGRATIONS, 'preset', {
        1: lambda d: {'renamed': d.pop('old'), **d},
        2: lambda d: {**d, 'added': True},
    })
    upgraded = upgrade('preset', {'schema_version': 1, 'old': 'value'}, code='invalid_preset')
    assert upgraded == {'schema_version': 3, 'renamed': 'value', 'added': True}


# ---- settings schema 2 -------------------------------------------------------

import copy
import json
from pathlib import Path

from voxelmill import config
from voxelmill.config import DEFAULTS

ROOT = Path(__file__).resolve().parents[1]


def _schema1_settings():
    """A schema-1 tree as an older release wrote it: gaps and an old stamp."""
    legacy = copy.deepcopy(DEFAULTS)
    legacy['schema_version'] = 1
    del legacy['peel'], legacy['island_handling']
    del legacy['assembly']['model_class']
    del legacy['repair']['fill_voids_max_mm3']
    for key in ('break_point_diameter_mm', 'model_anchor_length_mm', 'model_anchor_diameter_mm',
                'model_anchor_penetration_mm', 'trunk_diameter_mm', 'join_trunks'):
        del legacy['support'][key]
    # Schema 1 had a from-plate raft slope, a from-plate edge slope that
    # defaulted to a vertical wall, and no minimum foot.
    del legacy['support']['base_min_foot_mm']
    legacy['support']['base_edge_slope_deg'] = 0.0
    legacy['support']['raft_slope_deg'] = 30.0
    return legacy


def test_settings_are_at_schema_four():
    assert CURRENT_VERSIONS['settings'] == 4
    assert DEFAULTS['schema_version'] == 4
    for old in (1, 2, 3):
        assert old in versioning.MIGRATIONS['settings']


def _schema3_settings():
    """A resolved tree as 0.7.1 wrote it: schema 3, none of the 0.7.2 keys, old tip values."""
    tree = copy.deepcopy(DEFAULTS)
    tree['schema_version'] = 3
    for key in ('tip_tilt_max_deg', 'contact_shift_radius_mm', 'intrusion_repair'):
        del tree['support'][key]
    del tree['assembly']['isolate_booleans']
    tree['support'].update(contact_diameter_mm=0.35, penetration_mm=0.2, tip_base_diameter_mm=0.0,
                           break_point_diameter_mm=0.8, min_tip_length_mm=0.3)
    return tree


def test_a_schema_3_tree_gains_the_new_keys_and_keeps_stored_values():
    stored = _schema3_settings()
    upgraded = config.upgrade_settings(stored)
    assert stored['schema_version'] == 3
    assert upgraded['schema_version'] == 4
    assert upgraded['support']['tip_tilt_max_deg'] == 30.0
    assert upgraded['support']['contact_shift_radius_mm'] == 1.0
    assert upgraded['support']['intrusion_repair'] is True
    assert upgraded['assembly']['isolate_booleans'] == 'auto'
    # Values a file stores are never replaced by the new defaults.
    support = upgraded['support']
    assert (support['contact_diameter_mm'], support['penetration_mm'],
            support['tip_base_diameter_mm'], support['break_point_diameter_mm'],
            support['min_tip_length_mm']) == (0.35, 0.2, 0.0, 0.8, 0.3)
    config.validate_settings(upgraded)


def test_a_schema_3_migration_keeps_an_explicit_new_key():
    stored = _schema3_settings()
    stored['support']['tip_tilt_max_deg'] = 10.0
    upgraded = config.upgrade_settings(stored)
    assert upgraded['support']['tip_tilt_max_deg'] == 10.0


def _schema2_settings():
    """A resolved tree as 0.7.0 wrote it: schema 2, no STEP angular key."""
    tree = copy.deepcopy(DEFAULTS)
    tree['schema_version'] = 2
    del tree['repair']['step_angular_deflection_deg']
    tree['repair']['step_linear_deflection_mm'] = 0.1
    tree['assembly']['exact_union_max_faces'] = 0
    return tree


def test_a_schema_2_settings_tree_gains_the_fixed_step_angle():
    stored = _schema2_settings()
    upgraded = config.upgrade_settings(stored)
    assert stored['schema_version'] == 2          # the caller's copy is untouched
    assert upgraded['schema_version'] == 4
    assert upgraded['repair']['step_angular_deflection_deg'] == 15.0
    # Stored numbers stay as written.
    assert upgraded['repair']['step_linear_deflection_mm'] == 0.1
    assert upgraded['assembly']['exact_union_max_faces'] == 0
    config.validate_settings(upgraded)


def test_a_schema_2_project_loads(tmp_path):
    from voxelmill.project import load_project, save_project
    project = tmp_path / 'old070.voxmil'
    save_project(project, {'settings': _schema2_settings()})
    state = load_project(project)
    assert state['settings']['schema_version'] == 4
    assert state['settings']['repair']['step_angular_deflection_deg'] == 15.0
    config.validate_settings(state['settings'])


def test_a_schema_1_settings_tree_upgrades_with_historical_values():
    upgraded = upgrade('settings', _schema1_settings(), code='invalid_profile')
    assert upgraded['schema_version'] == CURRENT_VERSIONS['settings']
    assert upgraded['peel'] == DEFAULTS['peel']
    assert upgraded['island_handling'] == DEFAULTS['island_handling']
    assert upgraded['assembly']['model_class'] == 'mechanical'
    # Older releases never filled voids and had no break-point ball or trunk.
    assert upgraded['repair']['fill_voids_max_mm3'] == 0.0
    assert upgraded['support']['break_point_diameter_mm'] == 0.0
    assert upgraded['support']['model_anchor_length_mm'] == 0.0
    assert upgraded['support']['trunk_diameter_mm'] == 0.0
    assert upgraded['support']['join_trunks'] == DEFAULTS['support']['join_trunks']
    config.validate_settings(upgraded)


def test_an_incomplete_current_settings_tree_is_still_refused():
    current = copy.deepcopy(DEFAULTS)
    del current['peel']
    with pytest.raises(VoxelMillError):
        config.validate_settings(current)


def test_a_newer_settings_tree_is_refused():
    newer = copy.deepcopy(DEFAULTS)
    newer['schema_version'] = 5
    with pytest.raises(VoxelMillError) as error:
        config.upgrade_settings(newer)
    assert 'newer VoxelMill' in str(error.value)
    with pytest.raises(VoxelMillError):
        config.validate_settings(newer)


def test_a_schema_1_settings_file_loads_through_the_public_entry_point():
    stored = _schema1_settings()
    upgraded = config.upgrade_settings(stored)
    assert stored['schema_version'] == 1          # the caller's copy is untouched
    assert upgraded['schema_version'] == CURRENT_VERSIONS['settings']
    config.validate_settings(upgraded)


def test_validate_settings_migrates_an_old_tree_in_place():
    legacy = _schema1_settings()
    config.validate_settings(legacy)
    assert legacy['schema_version'] == CURRENT_VERSIONS['settings']


def test_a_schema_1_project_loads_with_current_settings(tmp_path):
    from voxelmill.project import load_project, save_project
    project = tmp_path / 'old.voxmil'
    # The archive keeps the settings stamp an older release used.
    save_project(project, {'settings': _schema1_settings()})
    state = load_project(project)
    assert state['schema_version'] == CURRENT_VERSIONS['project']
    assert state['settings']['schema_version'] == CURRENT_VERSIONS['settings']
    assert state['settings']['peel'] == DEFAULTS['peel']
    assert state['settings']['support']['break_point_diameter_mm'] == 0.0


def test_a_project_with_newer_settings_is_refused(tmp_path):
    from voxelmill.project import save_project
    newer = copy.deepcopy(DEFAULTS)
    newer['schema_version'] = 9
    with pytest.raises(VoxelMillError):
        save_project(tmp_path / 'newer.voxmil', {'settings': newer})


def test_save_and_load_round_trip_writes_the_current_schema(tmp_path):
    from voxelmill.project import load_project, save_project
    project = tmp_path / 'current.voxmil'
    saved = save_project(project, {'settings': config.resolve_settings()})
    assert saved['settings']['schema_version'] == CURRENT_VERSIONS['settings']
    state = load_project(project)
    assert state['settings']['schema_version'] == CURRENT_VERSIONS['settings']
    assert state['settings'] == config.resolve_settings()


def test_resolved_settings_carry_the_current_schema_whatever_the_profile_version_is():
    printer = ROOT / 'profiles' / 'mars5-ultra.ptr'
    resin = ROOT / 'profiles' / 'sunlu-abs-like-gray.res'
    assert CURRENT_VERSIONS['profile'] == 1
    settings = config.resolve_settings(printer, resin)
    assert settings['schema_version'] == CURRENT_VERSIONS['settings']


def test_a_schema_1_profile_loads_and_a_saved_one_keeps_its_own_version(tmp_path):
    from voxelmill import profiles
    printer = ROOT / 'profiles' / 'mars5-ultra.ptr'
    assert 'schema_version = 1' in printer.read_text()
    settings = config.resolve_settings(printer)
    assert settings['schema_version'] == CURRENT_VERSIONS['settings']
    output = tmp_path / 'saved.ptr'
    profiles.save_printer_profile(output, settings, name='Saved')
    assert f"schema_version = {CURRENT_VERSIONS['profile']}" in output.read_text()
    assert config.resolve_settings(output)['schema_version'] == CURRENT_VERSIONS['settings']


def test_a_schema_1_preset_loads_and_a_saved_preset_is_current(tmp_path):
    from voxelmill import presets
    document = {'schema_version': 1, 'name': 'Old', 'support': {'spacing_mm': 3.5}}
    path = tmp_path / 'old.json'
    path.write_text(json.dumps(document))
    loaded = presets.load_preset(path)
    assert loaded['schema_version'] == CURRENT_VERSIONS['preset']
    assert loaded['support']['spacing_mm'] == 3.5
    document['schema_version'] = CURRENT_VERSIONS['preset'] + 1
    path.write_text(json.dumps(document))
    with pytest.raises(VoxelMillError) as error:
        presets.load_preset(path)
    assert 'newer VoxelMill' in str(error.value)


def test_the_deprecated_filler_still_completes_a_bare_dictionary():
    legacy = _schema1_settings()
    filled = config.fill_legacy_settings(legacy)
    assert filled is legacy and filled['schema_version'] == CURRENT_VERSIONS['settings']
    assert config.validate_settings(filled)['peel'] == DEFAULTS['peel']
