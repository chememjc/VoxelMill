"""The island_handling settings table (0.6.6)."""
from copy import deepcopy

import pytest

from voxelmill.cli import SECTIONS
from voxelmill.config import DEFAULTS, fill_legacy_settings, resolve_settings, validate_settings
from voxelmill.contracts import VoxelMillError


def _with(**values):
    return resolve_settings(overrides={'island_handling': values})


def test_section_is_a_cli_section_and_defaults_are_off():
    assert 'island_handling' in SECTIONS
    assert resolve_settings()['island_handling']['mode'] == 'off'


@pytest.mark.parametrize('values', [
    {'mode': 'keepout'}, {'mode': 'physical', 'truncate_small': False},
    {'in_keepout': 'truncate', 'keepout_override_tip': 'support'},
    {'remaining': 'fail', 'remaining_max_volume_mm3': 0.0},
    {'small_max_depth_mm': 0.0, 'small_max_area_mm2': 1.5, 'small_max_width_mm': 0.8},
])
def test_valid_values_resolve(values):
    for key, value in values.items():
        assert _with(**values)['island_handling'][key] == value


@pytest.mark.parametrize('values', [
    {'mode': 'sometimes'}, {'in_keepout': 'skip'}, {'keepout_override_tip': 'truncate'},
    {'remaining': 'drop'}, {'truncate_small': 'yes'}, {'removed_contacts_as_keepouts': 1},
    {'small_max_depth_mm': -0.1}, {'small_max_area_mm2': -1}, {'small_max_width_mm': float('nan')},
    {'keepout_max_depth_mm': -0.5}, {'remaining_max_volume_mm3': -2},
])
def test_bad_values_are_rejected(values):
    with pytest.raises(VoxelMillError):
        _with(**values)


def test_unknown_key_is_rejected():
    with pytest.raises(VoxelMillError):
        _with(bogus=1)


def test_absent_table_is_filled_from_defaults():
    settings = deepcopy(resolve_settings())
    del settings['island_handling']
    fill_legacy_settings(settings)
    assert settings['island_handling'] == DEFAULTS['island_handling']
    validate_settings(settings)
