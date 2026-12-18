"""Schema 1 -> 2: the from-plate base slopes become one signed from-vertical slope.

``OLD_VOLUMES`` were measured with the pre-change code (slope measured from the
plate, ``raft_slope_deg`` for the plate) on FEET with a 3 mm pad, 0.8 mm strut,
0.8 mm thickness and a 6 mm cell. A migrated tree must rebuild the same base.
"""
import copy
import math

import numpy as np
import pytest

from voxelmill import config, versioning
from voxelmill.bases import build_base
from voxelmill.config import DEFAULTS

FEET = np.array([[-10, -10], [-10, 10], [10, -10], [10, 10], [0, 3]], dtype=float)

OLD_VOLUMES = {
    'pad_0': 27.952456849071467, 'pad_45': 16.304364522386912, 'pad_70': 23.146025461666458,
    'grid_0': 171.98900279290157, 'grid_45': 60.37472803114709, 'grid_70': 122.6382264518134,
    'hex_0': 176.0874987973887, 'hex_45': 63.01564851981816, 'hex_70': 126.53896468239351,
    'skeleton_0': 57.10654638062073, 'skeleton_45': 24.83513071917957,
    'skeleton_70': 42.76589367605975,
    'triangle_0': 147.150354285362, 'triangle_45': 51.12721632809579,
    'triangle_70': 103.1455491194761,
    'skate_0': 28.09300635820886, 'skate_45': 16.42112497091152, 'skate_70': 23.279340130344075,
    'plate_0': 626.1099919188572, 'plate_30': 548.8834779272161, 'plate_60': 601.6681509836354,
}


def v1_tree(**support):
    """A schema-1 tree: from-plate slopes, no minimum foot, only what the file stored."""
    tree = copy.deepcopy(DEFAULTS)
    tree['schema_version'] = 1
    for key in ('base_min_foot_mm', 'base_edge_slope_deg'):
        del tree['support'][key]
    tree['support']['raft_slope_deg'] = 30.0
    tree['support'].update(base_type='grid', base_touch_diameter_mm=3.0, base_strut_width_mm=.8,
                           base_thickness_mm=.8, base_cell_size_mm=6.0)
    for key, value in support.items():
        if value is None:
            tree['support'].pop(key, None)
        else:
            tree['support'][key] = value
    return tree


def volume_of(settings):
    return build_base(FEET, settings, .6)['record']['volume_mm3']


@pytest.mark.parametrize('name', sorted(OLD_VOLUMES))
def test_a_migrated_v1_base_has_the_pre_change_volume(name):
    kind, old = name.split('_')
    old = float(old)
    if kind == 'plate':
        tree = v1_tree(base_type='plate', raft_slope_deg=old, base_touch_diameter_mm=0.0,
                       base_thickness_mm=0.0)
    else:
        tree = v1_tree(base_type=kind, base_edge_slope_deg=old)
    settings = config.upgrade_settings(tree)
    assert settings['schema_version'] == DEFAULTS['schema_version']
    assert 'raft_slope_deg' not in settings['support']
    assert settings['support']['base_edge_slope_deg'] == (90.0 - old if old else 0.0)
    assert settings['support']['base_min_foot_mm'] == 0.0
    config.validate_settings(settings)
    assert volume_of(settings) == pytest.approx(OLD_VOLUMES[name], rel=1e-9)


def test_an_absent_edge_slope_means_the_old_vertical_wall_not_the_new_default():
    settings = config.upgrade_settings(v1_tree(base_type='pad', base_edge_slope_deg=None))
    assert settings['support']['base_edge_slope_deg'] == 0.0
    assert volume_of(settings) == pytest.approx(OLD_VOLUMES['pad_0'], rel=1e-9)
    assert DEFAULTS['support']['base_edge_slope_deg'] == -30.0


def test_an_absent_raft_slope_means_the_old_default_of_thirty_from_the_plate():
    tree = v1_tree(base_type='plate', raft_slope_deg=None, base_touch_diameter_mm=0.0,
                   base_thickness_mm=0.0)
    settings = config.upgrade_settings(tree)
    assert settings['support']['base_edge_slope_deg'] == 60.0
    assert volume_of(settings) == pytest.approx(OLD_VOLUMES['plate_30'], rel=1e-9)


def test_a_sparse_v1_file_keeps_its_vertical_walls():
    """Only a few support keys stored: gap filling must not hand it the -30 undercut."""
    tree = v1_tree()
    keep = {'base_type': 'skate', 'base_touch_diameter_mm': 3.0}
    tree['support'] = dict(keep)
    settings = config.upgrade_settings(tree)
    assert settings['support']['base_edge_slope_deg'] == 0.0
    assert settings['support']['base_type'] == 'skate'


def test_the_plate_ignores_its_edge_key_and_takes_the_raft_slope():
    tree = v1_tree(base_type='plate', raft_slope_deg=45.0, base_touch_diameter_mm=0.0,
                   base_thickness_mm=0.0)
    assert config.upgrade_settings(tree)['support']['base_edge_slope_deg'] == 45.0


def test_a_non_plate_base_drops_raft_slope_and_keeps_its_own_edge_slope():
    tree = v1_tree(base_type='hex', base_edge_slope_deg=70.0, raft_slope_deg=10.0)
    support = config.upgrade_settings(tree)['support']
    assert 'raft_slope_deg' not in support
    assert support['base_edge_slope_deg'] == pytest.approx(20.0)


def test_the_hook_converts_in_place_and_leaves_a_tree_without_support_alone():
    tree = {'schema_version': 1, 'support': {'base_type': 'pad', 'base_edge_slope_deg': 60.0,
                                             'raft_slope_deg': 30.0}}
    assert versioning._settings_v1_to_v2_base_slope(tree) is tree
    assert tree['support'] == {'base_type': 'pad', 'base_edge_slope_deg': 30.0,
                               'base_min_foot_mm': 0.0}
    bare = {'schema_version': 1}
    assert versioning._settings_v1_to_v2_base_slope(bare) is bare and bare == {'schema_version': 1}


def test_a_schema_2_tree_is_not_converted_again():
    tree = copy.deepcopy(DEFAULTS)
    tree['support']['base_edge_slope_deg'] = 60.0
    assert config.upgrade_settings(tree)['support']['base_edge_slope_deg'] == 60.0


def test_the_raft_slope_key_is_gone_from_schema_2():
    tree = copy.deepcopy(DEFAULTS)
    tree['support']['raft_slope_deg'] = 30.0
    with pytest.raises(config.VoxelMillError, match='raft_slope_deg'):
        config.validate_settings(tree)
    assert math.isclose(DEFAULTS['support']['base_edge_slope_deg'], -30.0)
