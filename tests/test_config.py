from copy import deepcopy
from pathlib import Path

import pytest

from voxelmill.config import DEFAULTS, layer_exposure, resolve_settings, validate_settings
from voxelmill.contracts import VoxelMillError
from voxelmill.presets import load_preset

PROFILES = Path(__file__).resolve().parents[1] / 'profiles'


def test_profiles_match_defaults_and_do_not_mutate():
    settings = resolve_settings(PROFILES / 'mars5-ultra.ptr', PROFILES / 'sunlu-abs-like-gray.res')
    # The one deliberate difference: the shipped resin profile supplies a
    # density, while the defaults leave it unset (reports then give only mL).
    assert settings['resin']['density_g_cm3'] == 1.10
    expected = deepcopy(DEFAULTS)
    expected['resin']['density_g_cm3'] = 1.10
    # The shipped printer profile also records the 2026-11 hardware result:
    # header-only mirror bytes, and a verified orientation. Defaults stay
    # 'auto'/unverified so other profiles keep the old coupling.
    expected['printer'].update(goo_header_mirror_x='on', goo_header_mirror_y='off',
                               goo_reader_header_mirror='ignore', image_mirror_verified=True,
                               transition_curve='chitubox')
    # The resin names chitubox-mars5 for this printer (VM-136); its own support
    # table repeats the defaults, so the support section is the preset over them.
    expected['support'].update(load_preset('chitubox-mars5')['support'])
    assert settings == expected
    settings['printer']['build_mm'][0] = 1
    assert resolve_settings()['printer']['build_mm'][0] == 153.36


def test_precedence_and_independent_waits(tmp_path):
    printer = tmp_path / 'printer.ptr'
    printer.write_text('schema_version=1\n[printer]\nid="mars5-ultra"\n[process]\nnormal_exposure_s=8.0\nnormal_wait_after_lift_s=2.0\n')
    settings = resolve_settings(printer, PROFILES / 'sunlu-abs-like-gray.res', {'process': {'normal_exposure_s': 7, 'normal_wait_after_lift_s': 3}})
    assert settings['process']['normal_exposure_s'] == 7
    assert settings['process']['bottom_exposure_s'] == 35
    assert settings['process']['bottom_wait_after_lift_s'] == 0
    assert settings['process']['normal_wait_after_lift_s'] == 3


def test_linear_transition_excludes_endpoints():
    settings = resolve_settings(overrides={'printer': {'transition_curve': 'linear'}})
    assert [layer_exposure(settings, i) for i in range(11)] == [35, 35, 35, 35, 29.75, 24.5, 19.25, 14, 8.75, 3.5, 3.5]
    settings['process']['transition_layers'] = 0
    assert layer_exposure(settings, 4) == 3.5
    with pytest.raises(VoxelMillError):
        layer_exposure(settings, -1)


@pytest.mark.parametrize('bottom,normal,bottom_layers,transition,expected', [
    (35, 3.25, 5, 7, [32.5577, 30.1154, 27.6731, 25.2308, 22.7885, 20.3462, 17.9038]),
    (32, 3, 2, 5, [28.375, 24.75, 21.125, 17.5, 13.875]),
    (35, 2.75, 5, 7, [32.5192, 30.0385]),
])
def test_chitubox_transition_curve_matches_chitubox_exposures(bottom, normal, bottom_layers,
                                                              transition, expected):
    settings = resolve_settings(overrides={'process': {
        'bottom_exposure_s': bottom, 'normal_exposure_s': normal, 'bottom_layers': bottom_layers,
        'transition_layers': transition, 'transition_curve': 'chitubox'}})
    values = [layer_exposure(settings, i) for i in range(bottom_layers + transition + 2)]
    assert values[:bottom_layers] == [bottom] * bottom_layers
    assert values[bottom_layers:bottom_layers + len(expected)] == pytest.approx(expected, abs=5e-5)
    assert values[-3] > normal
    assert values[-1] == normal


def test_chitubox_curve_last_transition_layer_for_the_third_reference():
    settings = resolve_settings(overrides={'process': {
        'bottom_exposure_s': 35, 'normal_exposure_s': 2.75, 'bottom_layers': 5,
        'transition_layers': 7, 'transition_curve': 'chitubox'}})
    assert layer_exposure(settings, 11) == pytest.approx(17.6346, abs=5e-5)
    assert layer_exposure(settings, 12) == 2.75


def test_transition_curve_defaults_to_the_printer_which_selects_chitubox():
    # The built-in printer is the Mars 5 Ultra and matches its profile
    # (VM-166): CHITUBOX's curve, deferred to by the process key's 'linear'.
    assert DEFAULTS['process']['transition_curve'] == 'linear'
    assert DEFAULTS['printer']['transition_curve'] == 'chitubox'
    for settings in (resolve_settings(), resolve_settings(PROFILES / 'mars5-ultra.ptr')):
        assert settings['process']['transition_curve'] == 'linear'
        assert settings['printer']['transition_curve'] == 'chitubox'
        assert layer_exposure(settings, 5) == pytest.approx(35 - 2 * (35 - 3.5) / 10)
    # A printer set to linear gives the linear ramp.
    settings = resolve_settings(overrides={'printer': {'transition_curve': 'linear'}})
    assert layer_exposure(settings, 5) == pytest.approx(24.5)


@pytest.mark.parametrize('overrides', [
    {'printer': {'transition_curve': 'cubic'}},
    {'process': {'transition_curve': 'cubic'}},
    {'printer': {'goo_motion_mode': 'both'}},
    {'printer': {'build_mm': [153.36, 77.76, float('nan')]}},
    {'printer': {'pixels': [8520.0, 4320]}},
    {'printer': {'edge_clearance_mm': 40}},
    {'printer': {'build_mm': [100, 100, 100]}},
    {'process': {'bottom_layers': True}},
    {'process': {'normal_exposure_s': float('inf')}},
    {'process': {'layer_height_mm': 1}},
    {'support': {'contact_diameter_mm': 3}},
    {'support': {'penetration_mm': 3}},
    {'repair': {'seal_voids': 1}},
    {'repair': {'aggressiveness': 'magic'}},
    {'repair': {'support_void_policy': 'skip'}},
    {'repair': {'weld_tolerance_mm': 0.06}},
    {'repair': {'weld_tolerance_mm': -0.001}},
    {'support': {'drop_attached_unroutable': 1}},
    {'support': {'contour_supports': 1}},
    {'support': {'boundary_supports': 1}},
    {'resources': {'workers': -1}},
    {'resources': {'workers': 33}},
    {'resources': {'worker_policy': 'fastest'}},
    {'resources': {'memory_gib': .1}},
    {'process': {'antialias_levels': 3}},
    {'process': {'antialias_supports': 1}},
    {'hollow': {'mode': 'outer'}},
    {'hollow': {'infill': 'gyroidx'}},
    {'printer': {'motion': {'lift_height': 1.0, 'retract_height': 0.5}}},
    {'resin': {'build_mm': [1, 2, 3]}},
    {'typo': {}},
    {'support': {'tip_tilt_max_deg': -1}},
    {'support': {'tip_tilt_max_deg': 61}},
    {'support': {'tip_tilt_max_deg': 'steep'}},
    {'support': {'contact_shift_radius_mm': -0.1}},
    {'support': {'contact_shift_radius_mm': 5.1}},
    {'support': {'intrusion_repair': 1}},
    {'assembly': {'isolate_booleans': 'sometimes'}},
    {'assembly': {'isolate_booleans': True}},
])
def test_reject_invalid_overrides(overrides):
    with pytest.raises(VoxelMillError):
        resolve_settings(overrides=overrides)


def test_zero_workers_is_the_derive_sentinel_not_an_error():
    """0 means "ask the machine", the same convention the brace sizes use."""
    from voxelmill.contracts import ResourceBudget
    from voxelmill.topology import default_workers
    settings = resolve_settings(overrides={'resources': {'workers': 0}})
    assert settings['resources']['workers'] == 0
    assert ResourceBudget(**settings['resources']).workers == default_workers()
    assert resolve_settings()['resources']['workers'] == 0


@pytest.mark.parametrize('body', [
    'schema_version=true\n',
    'schema_version=2\n',
    'schema_version=1\n[resin]\nid="test"\n[processes.mars5-ultra.printer]\nbuild_mm=[1,2,3]\n',
    'schema_version=1\n[resin]\nid="test"\n[processes.mars5-ultra.process]\nbuild_mm=[1,2,3]\n',
    'schema_version=1\n[resin]\nid="test"\n[processes.other.process]\nnormal_exposure_s=2.0\n',
])
def test_reject_bad_resin_profiles(tmp_path, body):
    path = tmp_path / 'resin.res'
    path.write_text(body)
    with pytest.raises(VoxelMillError):
        resolve_settings(resin_path=path)


def test_exact_orifice_threshold_and_zero_deviation_allowed():
    settings = resolve_settings(overrides={'repair': {'min_orifice_area_mm2': 1., 'max_deviation_mm': 0}})
    assert settings['repair']['min_orifice_area_mm2'] == 1


def test_tsmc_retract_must_match_lift_and_stage2_needs_speed():
    with pytest.raises(VoxelMillError, match='retract heights must sum'):
        resolve_settings(overrides={'printer': {'motion': {'lift_height': 1.0, 'retract_height': 0.4}}})
    with pytest.raises(VoxelMillError, match='speed2'):
        resolve_settings(overrides={'printer': {'motion': {
            'lift_height': 1.0, 'lift_height2': 0.5, 'lift_speed2': 0.0,
            'retract_height': 1.5}}})
    settings = resolve_settings(overrides={'printer': {'motion': {
        'lift_height': 1.0, 'lift_height2': 0.5, 'lift_speed2': 2.0,
        'retract_height': 1.0, 'retract_height2': 0.5, 'retract_speed2': 4.0}}})
    assert settings['printer']['motion']['lift_height2'] == 0.5


def test_antialias_and_hollow_defaults():
    settings = resolve_settings()
    assert settings['process']['antialias_levels'] == 1
    assert settings['process']['antialias_supports'] is False
    assert settings['hollow']['enabled'] is False
    assert settings['hollow']['infill'] == 'none'


def test_weld_tolerance_default_and_cap():
    assert resolve_settings()['repair']['weld_tolerance_mm'] == 0.0
    settings = resolve_settings(overrides={'repair': {'weld_tolerance_mm': 0.05}})
    assert settings['repair']['weld_tolerance_mm'] == 0.05
    from voxelmill.config import DEFAULTS, fill_legacy_settings
    legacy = deepcopy(DEFAULTS)
    legacy['repair'].pop('weld_tolerance_mm')
    filled = fill_legacy_settings(legacy)
    assert filled['repair']['weld_tolerance_mm'] == 0.0


def test_incomplete_resolved_config_rejected():
    settings = deepcopy(DEFAULTS)
    del settings['support']['spacing_mm']
    with pytest.raises(VoxelMillError):
        validate_settings(settings)


def test_built_in_printer_defaults_equal_the_mars5_ultra_profile():
    # VM-166: the defaults carry the profile's name, so they must carry its
    # hardware-verified mirror layout and ramp too.
    assert resolve_settings()['printer'] == resolve_settings(PROFILES / 'mars5-ultra.ptr')['printer']


def test_0_7_2_support_defaults():
    support = resolve_settings()['support']
    assert support['contact_diameter_mm'] == 0.30
    assert support['penetration_mm'] == 0.25
    assert support['tip_base_diameter_mm'] == 0.8
    assert support['break_point_diameter_mm'] == 0.0     # the ball is opt-in
    assert support['min_tip_length_mm'] == 0.5            # twice the penetration
    assert support['pillar_diameter_mm'] == 0.9
    assert support['tip_length_mm'] == 2.0


def test_0_7_2_new_keys_default_and_accept_their_edges():
    settings = resolve_settings()
    assert settings['support']['tip_tilt_max_deg'] == 30.0
    assert settings['support']['contact_shift_radius_mm'] == 1.0
    assert settings['support']['intrusion_repair'] is True
    assert settings['assembly']['isolate_booleans'] == 'auto'
    resolve_settings(overrides={'support': {'tip_tilt_max_deg': 0, 'contact_shift_radius_mm': 0,
                                            'intrusion_repair': False}})
    resolve_settings(overrides={'support': {'tip_tilt_max_deg': 60, 'contact_shift_radius_mm': 5}})
    for mode in ('auto', 'always', 'never'):
        resolve_settings(overrides={'assembly': {'isolate_booleans': mode}})


def test_the_ball_can_be_turned_on_and_must_still_fit():
    resolve_settings(overrides={'support': {'break_point_diameter_mm': 0.8}})
    with pytest.raises(VoxelMillError):
        resolve_settings(overrides={'support': {'break_point_diameter_mm': 0.2}})   # below contact
