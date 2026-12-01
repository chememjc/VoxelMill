"""Lift above the raft, raft autofit, clip classes, validation profile, drainage chambers,
reader mirror mode, grayscale header fields and report class metadata."""
from __future__ import annotations

import copy
from pathlib import Path

import numpy as np
import pytest

from voxelmill import geometry
from voxelmill.bases import build_base
from voxelmill.config import resolve_settings
from voxelmill.contracts import CancellationToken, Diagnostic, ValidationReport
from voxelmill.goo import GooReader, _measure_clip, pixel_mirror_flags, slice_stl, verify_goo
from voxelmill.mesh import write_stl
from voxelmill.pipeline import prepare
from voxelmill.profiles import dumps_printer_profile
from voxelmill.contracts import ResourceBudget
from voxelmill.validation import analyze_drainage
from voxelmill.validation_profile import apply_validation_profile

ROOT = Path(__file__).resolve().parents[1]
PRINTER = ROOT / 'profiles/mars5-ultra.ptr'
RESIN = ROOT / 'profiles/sunlu-abs-like-gray.res'


def box(lo, hi):
    (x0, y0, z0), (x1, y1, z1) = lo, hi
    p = np.array([[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
                  [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]], dtype=np.float32)
    faces = ((0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
             (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7))
    return p[np.asarray(faces)]


MARS = {'build_mm': [153.36, 77.76, 165.0], 'pixels': [8520, 4320],
        'pixel_pitch_mm': [0.018, 0.018], 'edge_clearance_mm': 2.0}


def settings_for(printer=None, support=None, process=None, **sections):
    base = {'build_mm': [24.0, 20.0, 30.0], 'pixels': [240, 200],
            'pixel_pitch_mm': [0.1, 0.1], 'edge_clearance_mm': 1.0}
    base.update(printer or {})
    overrides = {'printer': base,
                 'process': {'layer_height_mm': 0.1, 'bottom_layers': 2, 'transition_layers': 0,
                             'bottom_exposure_s': 8.0, 'normal_exposure_s': 2.0, **(process or {})},
                 'support': dict(support or {}), 'resources': {'workers': 1}}
    overrides.update(sections)
    # The default support table, not the Light-matched preset the resin names.
    return resolve_settings(PRINTER, RESIN, overrides, support_preset='medium')


# ---- lift above the raft ---------------------------------------------------

@pytest.mark.parametrize('kind,expected_top', [('plate', 1.0), ('grid', 1.0), ('none', 0.0)])
def test_effective_lift_is_raft_top_plus_gap_for_every_base_type(kind, expected_top):
    settings = settings_for(support={'base_type': kind}, process={'lift_above_raft_mm': 0.35})
    lift, record = geometry.effective_lift_mm(settings, 5.0)
    assert lift == pytest.approx(expected_top + 0.35)
    assert record['raft_top_mm'] == pytest.approx(expected_top)


def test_a_base_thickness_overrides_the_raft_thickness_for_pads():
    settings = settings_for(support={'base_type': 'pad', 'base_thickness_mm': 0.7,
                                     'raft_thickness_mm': 1.0},
                            process={'lift_above_raft_mm': 0.5})
    assert geometry.effective_lift_mm(settings, 5.0)[0] == pytest.approx(1.2)


def test_the_layer_grid_gap_is_reported_beside_the_measured_gap():
    settings = settings_for(support={'raft_thickness_mm': 1.04}, process={'lift_above_raft_mm': 0.5})
    lift, record = geometry.effective_lift_mm(settings, 5.0)
    assert lift == pytest.approx(1.54)
    assert record['raft_top_layers'] == 11 and record['raft_top_on_grid_mm'] == pytest.approx(1.1)
    assert record['gap_on_layer_grid_mm'] == pytest.approx(0.44)


def test_unset_lift_above_raft_keeps_the_given_lift():
    assert geometry.effective_lift_mm(settings_for(), 5.0) == (5.0, None)


def test_prepare_places_the_lowest_point_above_the_raft_top(tmp_path):
    source = tmp_path / 'block.stl'
    write_stl(source, box((-3, -3, 0), (3, 3, 3)))
    settings = settings_for(support={'raft_thickness_mm': 1.0}, process={'lift_above_raft_mm': 0.6})
    report = prepare(source, settings, lift_mm=9.0, max_passes=1)
    stage = report['stages']['lift_above_raft']
    assert report['placement']['bounds'][0][2] == pytest.approx(1.6)
    assert stage['measured_gap_mm'] == pytest.approx(0.6)
    assert stage['measured_gap_on_layer_grid_mm'] == pytest.approx(0.6)
    assert stage['raft_top_layers'] == 10
    assert report['model_class'] == 'mechanical' and report['model_class_overlay'] == {}


# ---- raft autofit ----------------------------------------------------------

def _edge_feet(settings, margin):
    limit = settings['printer']['build_mm'][0] / 2 - settings['printer']['edge_clearance_mm']
    return [[limit - margin, 0.0], [0.0, 0.0], [-5.0, 3.0]]


@pytest.mark.parametrize('kind', ['plate', 'grid', 'skeleton'])
def test_autofit_trims_a_raft_that_overshoots_by_a_fraction_of_a_millimetre(kind):
    settings = settings_for(printer=MARS, support={'base_type': kind})
    reserve = settings['support']['raft_expansion_mm'] + 0.6
    feet = _edge_feet(settings, reserve - 0.3)
    base = build_base(feet, settings, 0.6)
    fit = base['record']['raft_autofit']
    assert fit['applied'] and fit['fitted']
    assert fit['shrink_mm']['x_max'] == pytest.approx(0.3, abs=0.02)
    limit = 153.36 / 2 - settings['printer']['edge_clearance_mm']
    assert np.asarray(base['solid'].bounding_box()).reshape(2, 3)[1, 0] <= limit
    settings['support']['raft_autofit'] = False
    off = build_base(feet, settings, 0.6)
    assert not off['record']['raft_autofit']['applied']
    assert np.asarray(off['solid'].bounding_box()).reshape(2, 3)[1, 0] > limit


@pytest.mark.parametrize('kind', ['pad', 'skate'])
def test_autofit_cuts_an_overshooting_pad_flat_and_keeps_the_others(kind):
    settings = settings_for(printer=MARS, support={'base_type': kind, 'base_touch_diameter_mm': 4.68})
    limit = 153.36 / 2 - settings['printer']['edge_clearance_mm']
    feet = [[limit - 2.04, 0.0], [0.0, 0.0], [-20.0, 5.0]]   # edge pad reaches 0.3 mm past
    base = build_base(feet, settings, 0.4)
    fit = base['record']['raft_autofit']
    assert fit['applied'] and fit['fitted'] and fit['pads_trimmed'] == 1
    assert fit['max_shrink_mm'] == pytest.approx(0.3, abs=0.02)
    assert np.asarray(base['solid'].bounding_box()).reshape(2, 3)[1, 0] <= limit
    # The foot circle survives: the cut pad still covers a 0.4 mm disc about the pillar.
    assert base['record']['contact_area_mm2'] > 3 * 3.14 * 0.4 ** 2
    settings['support']['raft_autofit'] = False
    assert not build_base(feet, settings, 0.4)['record']['raft_autofit']['applied']


def test_autofit_reports_lost_feet_when_the_pillar_foot_itself_is_past_the_limit():
    settings = settings_for(printer=MARS, support={'base_type': 'skate', 'base_touch_diameter_mm': 4.68})
    limit = 153.36 / 2 - settings['printer']['edge_clearance_mm']
    base = build_base([[limit - 0.1, 0.0], [0.0, 0.0]], settings, 0.4)
    fit = base['record']['raft_autofit']
    assert not fit['applied'] and not fit['fitted']
    assert fit['lost_foot_count'] == 1 and fit['max_shrink_mm'] > 1.9


def test_autofit_is_a_no_op_when_everything_fits():
    settings = settings_for(printer=MARS)
    feet = [[0.0, 0.0], [10.0, 5.0], [-8.0, 2.0]]
    on = build_base(feet, settings, 0.6)
    settings['support']['raft_autofit'] = False
    off = build_base(feet, settings, 0.6)
    assert not on['record']['raft_autofit']['applied'] and on['record']['raft_autofit']['fitted']
    assert on['record']['volume_mm3'] == off['record']['volume_mm3']
    for kind in ('pad', 'skate'):
        settings['support'].update(base_type=kind, raft_autofit=True)
        a = build_base(feet, settings, 0.6)
        settings['support']['raft_autofit'] = False
        b = build_base(feet, settings, 0.6)
        assert not a['record']['raft_autofit']['applied']
        assert a['record']['volume_mm3'] == b['record']['volume_mm3']
    settings['support'].update(base_type='plate', raft_autofit=False)
    assert on['solid'].bounding_box() == off['solid'].bounding_box()


def test_autofit_refuses_to_lose_a_foot_pad():
    settings = settings_for(printer=MARS)
    limit = 153.36 / 2 - settings['printer']['edge_clearance_mm']
    base = build_base([[limit - 0.3, 0.0], [0.0, 0.0]], settings, 0.6)
    fit = base['record']['raft_autofit']
    assert not fit['applied'] and not fit['fitted'] and fit['lost_foot_count'] == 1
    assert np.asarray(base['solid'].bounding_box()).reshape(2, 3)[1, 0] > limit


def test_prepare_fits_a_raft_that_overshot_by_about_a_third_of_a_millimetre(tmp_path):
    source = tmp_path / 'block.stl'
    write_stl(source, box((-3, -3, 0), (3, 3, 3)))
    wide = settings_for(printer={'build_mm': [60.0, 60.0, 30.0], 'pixels': [600, 600]},
                        support={'raft_thickness_mm': 1.0})
    first = prepare(source, wide, max_passes=1)
    bounds = np.asarray(first['passes'][-1]['union_bounds'])
    reach = float(max(abs(bounds[0, 0]), abs(bounds[1, 0])))
    clearance = wide['printer']['edge_clearance_mm']
    tight = copy.deepcopy(wide)
    tight['printer']['build_mm'][0] = 2 * (reach - 0.3 + clearance)
    tight['printer']['pixels'][0] = int(round(tight['printer']['build_mm'][0] / 0.1))
    tight['printer']['build_mm'][0] = tight['printer']['pixels'][0] * 0.1
    report = prepare(source, tight, max_passes=1)
    fit = report['stages']['raft_autofit']
    assert fit['applied'] and fit['fitted'] and fit['union_fits']
    assert 0.0 < max(fit['shrink_mm'].values()) < 0.5
    assert report['validation']['checks']['plate_fit'] == 'pass'
    tight['support']['raft_autofit'] = False
    report = prepare(source, tight, max_passes=1)
    assert report['validation']['checks']['plate_fit'] == 'fail'


def test_prepare_reports_clipped_pixels_by_class_when_the_raft_overshoots(tmp_path):
    source = tmp_path / 'block.stl'
    write_stl(source, box((-3, -3, 0), (3, 3, 3)))
    wide = settings_for(printer={'build_mm': [60.0, 60.0, 30.0], 'pixels': [600, 600]},
                        support={'raft_thickness_mm': 1.0})
    first = prepare(source, wide, max_passes=1)
    bounds = np.asarray(first['passes'][-1]['union_bounds'])
    reach = float(max(abs(bounds[0, 0]), abs(bounds[1, 0])))
    tight = copy.deepcopy(wide)
    # The panel itself, not only the edge clearance, ends inside the raft.
    tight['printer']['pixels'][0] = int(round(2 * (reach - 0.3) / 0.1))
    tight['printer']['build_mm'][0] = tight['printer']['pixels'][0] * 0.1
    tight['support']['raft_autofit'] = False
    tight['assembly']['clip_to_build_volume'] = True
    report = prepare(source, tight, max_passes=1, allow_unresolved=True)
    by_class = report['stages']['build_volume']['clipped_pixels_by_class']
    assert by_class['raft'] > 0
    assert by_class['model'] == 0
    assert report['validation']['metrics']['clipped']['clipped_pixels'] > 0


# ---- clipped pixels by class ----------------------------------------------

def test_clipped_pixels_are_split_by_class_when_groups_are_given():
    settings = settings_for(printer={'build_mm': [4.0, 4.0, 4.0], 'pixels': [40, 40],
                                     'edge_clearance_mm': 0.0})
    model = box((-1.0, -1.0, 0.0), (1.0, 1.0, 1.0))
    support = box((1.0, -1.0, 0.0), (3.0, 1.0, 1.0))
    merged = np.concatenate([model, support])
    bounds = np.array([[-1.0, -1.0, 0.0], [3.0, 1.0, 1.0]])
    kwargs = dict(budget=ResourceBudget(workers=1), cancel=CancellationToken(),
                  progress=lambda *a: None)
    split = _measure_clip(merged, bounds, settings, 10, groups={'model': model, 'support': support},
                          **kwargs)
    assert split['clipped_pixels_by_class']['model'] == 0
    assert split['clipped_pixels_by_class']['support'] == split['clipped_pixels'] > 0
    assert _measure_clip(merged, bounds, settings, 10, **kwargs)['clipped_pixels_by_class'] == 'unseparated'


# ---- validation profile ----------------------------------------------------

def _failing_report():
    report = ValidationReport()
    report.checks.update({'enclosed_voids': 'fail', 'drainage_bottlenecks': 'fail',
                          'support_routes': 'fail', 'support_coverage': 'fail',
                          'raster_connectivity': 'pass'})
    report.metrics['enclosed_voids'] = {'volume_mm3': 0.03, 'count': 301}
    report.metrics['drainage'] = {
        'drainage_chambers': [{'opening_mm2': 0.4}, {'opening_mm2': 0.9}], 'drainage_chambers_total': 2,
        'enclosed_volume_mm3': 0.0}
    report.metrics['supports'] = {'contacts_failed': 11, 'contacts_in_sealed_cavities': 0,
                                  'uncovered_fraction': 1.7e-5}
    for code in ('enclosed_voids', 'drainage_bottleneck', 'incomplete_support_routes',
                 'support_coverage'):
        report.diagnostics.append(Diagnostic(code, code))
    return report


def test_strict_profile_changes_nothing():
    report = _failing_report()
    apply_validation_profile(report, settings_for())
    assert not report.passed and report.checks['enclosed_voids'] == 'fail'
    assert 'validation_profile' not in report.metrics


def test_display_model_downgrades_findings_within_their_thresholds():
    report = _failing_report()
    settings = settings_for(validation={'profile': 'display_model'})
    apply_validation_profile(report, settings)
    assert all(report.checks[name] == 'warn' for name in (
        'enclosed_voids', 'drainage_bottlenecks', 'support_routes', 'support_coverage'))
    assert report.passed
    recorded = report.metrics['validation_profile']
    assert recorded['profile'] == 'display_model'
    assert recorded['checks']['support_routes']['limit'] == 25
    assert recorded['thresholds']['void_max_total_mm3'] == 0.1
    apply_validation_profile(report, settings)  # idempotent
    assert report.passed


def test_display_model_still_fails_above_each_threshold():
    base = settings_for(validation={'profile': 'display_model'})
    cases = [('void_max_total_mm3', 0.01, 'enclosed_voids'),
             ('drainage_min_opening_mm2', 0.5, 'drainage_bottlenecks'),
             ('max_unroutable', 10, 'support_routes'),
             ('min_support_coverage', 0.99999999, 'support_coverage')]
    for key, value, check in cases:
        settings = copy.deepcopy(base)
        settings['validation'][key] = value
        report = _failing_report()
        apply_validation_profile(report, settings)
        assert report.checks[check] == 'fail', key
        assert not report.passed, key


def test_the_anatomical_class_selects_the_display_model_profile():
    settings = settings_for(assembly={'model_class': 'anatomical'})
    assert settings['validation']['profile'] == 'display_model'


# ---- drainage chambers -----------------------------------------------------

def test_drainage_pockets_carry_positions_volume_and_opening():
    # A 12 mm cube with a cavity whose only way out is a 0.6 x 0.6 mm hole in the lid.
    parts = [box((-6, -6, 0), (6, 6, 2)),
             box((-6, -6, 2), (-6 + 1.5, 6, 10)), box((6 - 1.5, -6, 2), (6, 6, 10)),
             box((-6, -6, 2), (6, -6 + 1.5, 10)), box((-6, 6 - 1.5, 2), (6, 6, 10)),
             box((-6, -6, 10), (6, -0.3, 12)), box((-6, 0.3, 10), (6, 6, 12)),
             box((-0.3, -0.3, 10), (0.3, 0.3, 10.0))[:0]]
    parts += [box((-6, -0.3, 10), (-0.3, 0.3, 12)), box((0.3, -0.3, 10), (6, 0.3, 12))]
    triangles = np.concatenate(parts)
    settings = settings_for(printer={'build_mm': [40.0, 40.0, 30.0], 'pixels': [400, 400]},
                            repair={'min_orifice_area_mm2': 2.0})
    bounds = np.array([[-6, -6, 0], [6, 6, 12]], dtype=float)
    result = analyze_drainage(triangles, bounds, settings)
    chambers = result['drainage_chambers']
    assert chambers and result['drainage_chambers_total'] == len(chambers)
    top = chambers[0]
    x, y, z = top['position_mm']
    assert -4.5 < x < 4.5 and -4.5 < y < 4.5 and 2.0 < z < 10.0
    assert top['volume_mm3'] > 1.0
    assert 0 <= top['opening_mm2'] < 2.0
    assert set(top) >= {'position_mm', 'volume_mm3', 'opening_mm2'}


# ---- reader mirror mode ----------------------------------------------------

def test_reader_mirror_modes():
    mars = {'machine_name': 'ELEGOO  Mars 5 Ultra', 'mirror_x': 1, 'mirror_y': 0}
    other = {'machine_name': 'Other', 'mirror_x': 1, 'mirror_y': 0}
    assert pixel_mirror_flags(mars) == (0, 0) and pixel_mirror_flags(mars, 'auto') == (0, 0)
    assert pixel_mirror_flags(mars, 'ignore') == (0, 0)
    assert pixel_mirror_flags(mars, 'apply') == (1, 0)
    assert pixel_mirror_flags(other) == (1, 0) and pixel_mirror_flags(other, 'ignore') == (0, 0)


def test_the_shipped_mars_profile_reads_header_only_and_round_trips():
    settings = resolve_settings(PRINTER, None, None)
    assert settings['printer']['goo_reader_header_mirror'] == 'ignore'
    text = dumps_printer_profile(settings)
    assert 'goo_reader_header_mirror = "ignore"' in text
    for name in ('profiles/mars5-ultra.ptr', 'src/voxelmill/data/mars5-ultra.ptr'):
        assert (ROOT / name).read_text().count('goo_reader_header_mirror = "ignore"') == 1


def test_verify_honours_the_profile_reader_mode(tmp_path):
    source = tmp_path / 'l.stl'
    write_stl(source, np.concatenate([box((-1.0, -0.8, 0.0), (0.0, 0.8, 0.5)),
                                      box((0.0, -0.8, 0.0), (0.8, -0.4, 0.5))]))
    printer = {'build_mm': [3.2, 2.4, 10.0], 'pixels': [32, 24], 'pixel_pitch_mm': [0.1, 0.1],
               'edge_clearance_mm': 0.0, 'name': 'Other panel', 'image_mirror_x': False,
               'image_mirror_y': False, 'goo_header_mirror_x': 'on', 'goo_header_mirror_y': 'off'}
    settings = settings_for(printer={**printer, 'goo_reader_header_mirror': 'auto'})
    output = tmp_path / 'l.goo'
    slice_stl(source, output, settings, allow_unresolved=True)
    seen = {}
    for mode in ('auto', 'ignore', 'apply'):
        reader_settings = copy.deepcopy(settings)
        reader_settings['printer']['goo_reader_header_mirror'] = mode
        flags = verify_goo(output, reader_settings)['report']['metrics']['goo']['unmirrored_for_analysis']
        seen[mode] = (flags['x'], flags['y'])
    assert seen == {'auto': (True, False), 'ignore': (False, False), 'apply': (True, False)}


# ---- grayscale header fields ----------------------------------------------

@pytest.mark.parametrize('levels,expected', [(1, (0, 1)), (2, (2, 1)), (4, (4, 1))])
def test_grayscale_header_fields_follow_antialias_levels(tmp_path, levels, expected):
    source = tmp_path / 'c.stl'
    tris = box((-0.4, -0.4, 0.0), (0.4, 0.4, 0.4))
    write_stl(source, tris)
    settings = settings_for(printer={'build_mm': [3.2, 2.4, 10.0], 'pixels': [32, 24],
                                     'edge_clearance_mm': 0.0}, process={'antialias_levels': levels})
    output = tmp_path / 'c.goo'
    slice_stl(source, output, settings)
    with GooReader(output) as reader:
        assert (reader.header['anti_aliasing_level'], reader.header['grayscale_level']) == expected
        assert reader.header['gray_level'] == 0 and reader.header['blur_level'] == 0
