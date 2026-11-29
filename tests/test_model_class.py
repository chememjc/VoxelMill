"""The anatomical model class is an overlay under every explicit setting."""
import copy
import json

import pytest

from voxelmill.cli import _overrides, _settings, build_parser, _keepout, _tree_ids
from voxelmill.config import (DEFAULTS, MODEL_CLASS_OVERLAYS, model_class_overlay,
                              resolve_settings)
from voxelmill.contracts import VoxelMillError


def _args(*argv):
    return build_parser().parse_args(['prepare', 'part.stl', *argv])


def _lookup(settings, path):
    section, key = path.split('.')
    return settings[section][key]


def test_overlay_applies_when_the_class_is_chosen():
    settings = resolve_settings(overrides={'assembly': {'model_class': 'anatomical'}})
    for path, value in MODEL_CLASS_OVERLAYS['anatomical'].items():
        assert _lookup(settings, path) == value, path
    assert model_class_overlay(settings) == MODEL_CLASS_OVERLAYS['anatomical']


def test_overlay_comes_from_the_command_line_flag():
    settings = _settings(_args('--model-class', 'anatomical'))
    assert settings['validation']['profile'] == 'display_model'
    assert settings['support']['model_anchor_policy'] == 'last_resort'


def test_explicit_values_beat_the_overlay():
    settings = _settings(_args('--model-class', 'anatomical', '--model-anchor-policy', 'forbid',
                               '--set', 'support.max_island_passes=7',
                               '--set', 'support.join_trunks=false'))
    assert settings['support']['model_anchor_policy'] == 'forbid'
    assert settings['support']['max_island_passes'] == 7
    assert settings['support']['join_trunks'] is False
    assert settings['support']['island_min_area_mm2'] == 0.03  # untouched overlay value


def test_mechanical_changes_nothing():
    assert resolve_settings() == DEFAULTS
    assert resolve_settings(overrides={'assembly': {'model_class': 'mechanical'}}) == DEFAULTS
    assert model_class_overlay(DEFAULTS) == {}


def test_unknown_class_is_rejected():
    with pytest.raises(VoxelMillError):
        resolve_settings(overrides={'assembly': {'model_class': 'organic'}})
    with pytest.raises(VoxelMillError):
        resolve_settings(overrides={'assembly': {'model_class': ['anatomical']}})


def test_project_round_trip_keeps_the_class_and_later_edits():
    stored = resolve_settings(overrides={'assembly': {'model_class': 'anatomical'},
                                         'support': {'max_island_passes': 4}})
    stored = json.loads(json.dumps(stored))
    again = _settings(_args(), copy.deepcopy(stored))
    assert again == stored
    same_class = _settings(_args('--model-class', 'anatomical'), copy.deepcopy(stored))
    assert same_class['support']['max_island_passes'] == 4
    back = _settings(_args('--model-class', 'mechanical'), copy.deepcopy(stored))
    assert back['assembly']['model_class'] == 'mechanical'


def test_changing_the_class_of_a_stored_project_applies_the_overlay():
    stored = json.loads(json.dumps(DEFAULTS))
    changed = _settings(_args('--model-class', 'anatomical'), stored)
    assert changed['support']['island_until_converged'] is True


@pytest.mark.parametrize('flag, value, path, expected', [
    ('--exposure-s', '2.5', 'process.normal_exposure_s', 2.5),
    ('--bottom-exposure-s', '30', 'process.bottom_exposure_s', 30.0),
    ('--bottom-layers', '6', 'process.bottom_layers', 6),
    ('--transition-layers', '3', 'process.transition_layers', 3),
    ('--rest-s', '0.5', 'process.normal_rest_after_exposure_s', 0.5),
    ('--lift-above-raft-mm', '4', 'process.lift_above_raft_mm', 4.0),
    ('--validation-profile', 'display_model', 'validation.profile', 'display_model'),
])
def test_process_aliases_set_the_right_keys(flag, value, path, expected):
    settings = _settings(_args(flag, value))
    assert _lookup(settings, path) == expected
    changed = {p for p in (path,) if _lookup(DEFAULTS, p) != expected}
    assert changed == {path}


def test_keepout_parser():
    assert _keepout('a.stl') == {'path': 'a.stl', 'margin_mm': 0.5, 'mode': 'both'}
    assert _keepout('a.stl:1.5') == {'path': 'a.stl', 'margin_mm': 1.5, 'mode': 'both'}
    assert _keepout('a.stl:0:fine_tip') == {'path': 'a.stl', 'margin_mm': 0.0, 'mode': 'fine_tip'}
    assert _keepout('C:\\k.stl:0.2:contacts')['path'] == 'C:\\k.stl'
    for bad in ('a.stl:1:nope', ':1', 'a.stl:-1'):
        with pytest.raises(VoxelMillError):
            _keepout(bad)


def test_export_flags_parse_and_ids_are_checked():
    args = _args('--graph-out', 'g.json', '--exclude-trees', '1,4', '--keepout-mesh', 'k.stl:1',
                 '--keepout-mesh', 'm.stl')
    assert args.graph_out == 'g.json'
    assert _tree_ids(args.exclude_trees) == (1, 4)
    assert len(args.keepout_mesh) == 2
    with pytest.raises(VoxelMillError):
        _tree_ids('a,b')
    assert _overrides(args) is None  # none of them is a setting
