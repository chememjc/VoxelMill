"""display_model acceptance rules for CT-derived parts, one test per criterion.

The anatomical overlay sets the values agreed with the print-job pipeline:
sealed cells up to 5 mm3 are warnings, drainage pockets and coverage are not
gates, unroutable contacts count only through the islands they leave, and an
island fails only at or above the island-correction thresholds outside blocked
paint and keep-outs.
"""
from __future__ import annotations

import copy

import numpy as np
import pytest

from voxelmill.config import MODEL_CLASS_OVERLAYS
from voxelmill.contracts import Diagnostic, Layer, ValidationReport
from voxelmill.raster import RasterGrid
from voxelmill.validation import DISPLAY_MODEL_ISLAND_EXAMPLES, analyze_layers
from voxelmill.validation_profile import apply_validation_profile, mark_island_exemptions

from test_plate_validation_profile import settings_for

PIXEL_AREA = 0.018 * 0.018


@pytest.fixture(scope='module')
def anatomical():
    return settings_for(assembly={'model_class': 'anatomical'})


def _report(checks, **metrics):
    report = ValidationReport()
    report.checks.update({'raster_connectivity': 'pass', 'overlap': 'pass', **checks})
    report.metrics.update({'pixel_pitch_mm': [0.018, 0.018], **metrics})
    return report


def _island(area_mm2, z_mm, **details):
    return Diagnostic('raster_island', 'island', layer=int(z_mm / 0.05),
                      position_mm=[1.0, 2.0, z_mm],
                      details={'pixels': int(round(area_mm2 / PIXEL_AREA)), 'overlap_pixels': 0,
                               'touches_crop_edge': False, **details})


def _island_report(*islands, base_z=10.0):
    report = _report({'raster_connectivity': 'fail', 'overlap': 'fail'},
                     island_components=len(islands), lowest_material_z_mm=0.05)
    report.metrics['island_exemptions'] = {'base_z_mm': base_z, 'base_source': 'model'}
    report.diagnostics.extend(islands)
    return report


def test_the_overlay_carries_the_agreed_values():
    overlay = MODEL_CLASS_OVERLAYS['anatomical']
    assert overlay['validation.void_max_total_mm3'] == -1.0
    assert overlay['validation.drainage_min_opening_mm2'] == 0.0
    assert overlay['validation.max_unroutable'] == -1
    assert overlay['validation.min_support_coverage'] == 0.0
    assert overlay['support.island_min_area_mm2'] == 0.03
    assert overlay['support.island_near_base_area_mm2'] == 0.02
    assert overlay['support.island_near_base_mm'] == 0.6
    # Filling changes the anatomy, so the user opts in.
    assert not any(key.startswith('repair.') for key in overlay)


# ---- enclosed voids ---------------------------------------------------------

@pytest.mark.parametrize('volume', [0.00002, 5.8, 500.0])
def test_enclosed_voids_are_warnings_at_any_total(anatomical, volume):
    report = _report({'enclosed_voids': 'fail'},
                     enclosed_voids={'count': 300, 'volume_mm3': volume})
    report.diagnostics.append(Diagnostic('enclosed_voids', 'voids'))
    apply_validation_profile(report, anatomical)
    assert report.checks['enclosed_voids'] == 'warn'
    assert report.passed


@pytest.mark.parametrize('volume, expected', [(4.9, 'warn'), (5.1, 'fail')])
def test_a_void_limit_set_by_the_user_still_gates(anatomical, volume, expected):
    settings = copy.deepcopy(anatomical)
    settings['validation']['void_max_total_mm3'] = 5.0
    report = _report({'enclosed_voids': 'fail'},
                     enclosed_voids={'count': 300, 'volume_mm3': volume})
    report.diagnostics.append(Diagnostic('enclosed_voids', 'voids'))
    apply_validation_profile(report, settings)
    assert report.checks['enclosed_voids'] == expected


def test_the_void_limit_is_still_overridable(anatomical):
    settings = copy.deepcopy(anatomical)
    settings['validation']['void_max_total_mm3'] = 0.01
    report = _report({'enclosed_voids': 'fail'}, enclosed_voids={'count': 3, 'volume_mm3': 0.03})
    apply_validation_profile(report, settings)
    assert report.checks['enclosed_voids'] == 'fail'


# ---- drainage ---------------------------------------------------------------

def _drainage_report():
    chambers = [{'position_mm': [float(i), 0.0, 20.0], 'opening_mm2': 0.05 + i / 100,
                 'volume_mm3': 100.0 - i} for i in range(80)]
    report = _report({'drainage_bottlenecks': 'fail'}, drainage={
        'drainage_chambers': chambers, 'drainage_chambers_total': 2578,
        'enclosed_volume_mm3': 22.9, 'bottlenecked_components': 2578})
    report.diagnostics.append(Diagnostic('drainage_bottleneck', 'neck'))
    return report


def test_drainage_never_fails_and_lists_each_pocket(anatomical):
    report = _drainage_report()
    apply_validation_profile(report, anatomical)
    assert report.checks['drainage_bottlenecks'] == 'warn'
    assert report.passed
    record = report.metrics['validation_profile']['checks']['drainage_bottlenecks']
    # Sealed volume at the coarse drainage pitch is not a gate any more.
    assert record['sealed_volume_mm3'] == 22.9
    pocket = record['pockets'][0]
    assert set(pocket) == {'position_mm', 'opening_mm2', 'volume_mm3'}
    assert record['chambers'] == 2578
    assert len(record['pockets']) == record['pockets_listed_capped_at']


def test_a_drainage_opening_floor_can_still_be_set(anatomical):
    settings = copy.deepcopy(anatomical)
    settings['validation']['drainage_min_opening_mm2'] = 0.5
    report = _drainage_report()
    apply_validation_profile(report, settings)
    assert report.checks['drainage_bottlenecks'] == 'fail'


# ---- unroutable contacts ----------------------------------------------------

def _routes_report(island_check):
    report = _report({'support_routes': 'fail', 'raster_connectivity': island_check},
                     supports={'contacts_failed': 458, 'contacts_in_sealed_cavities': 2})
    report.diagnostics.append(Diagnostic('incomplete_support_routes', 'unroutable'))
    if island_check == 'fail':
        report.diagnostics.append(_island(0.5, 30.0))
        report.metrics['island_components'] = 1
    return report


def test_unroutable_contacts_pass_when_no_actionable_island_is_left(anatomical):
    report = _routes_report('pass')
    apply_validation_profile(report, anatomical)
    assert report.checks['support_routes'] == 'warn'
    assert report.metrics['validation_profile']['checks']['support_routes']['measured_unroutable'] == 460
    assert report.passed


def test_unroutable_contacts_fail_with_an_actionable_island(anatomical):
    report = _routes_report('fail')
    apply_validation_profile(report, anatomical)
    assert report.checks['support_routes'] == 'fail'


def test_a_count_limit_can_still_be_set(anatomical):
    settings = copy.deepcopy(anatomical)
    settings['validation']['max_unroutable'] = 100
    report = _routes_report('pass')
    apply_validation_profile(report, settings)
    assert report.checks['support_routes'] == 'fail'


# ---- support coverage -------------------------------------------------------

def test_support_coverage_is_not_a_gate(anatomical):
    report = _report({'support_coverage': 'fail'}, supports={'uncovered_fraction': 0.4})
    report.diagnostics.append(Diagnostic('support_coverage', 'coverage'))
    apply_validation_profile(report, anatomical)
    assert report.checks['support_coverage'] == 'warn'
    assert report.passed


# ---- residual islands -------------------------------------------------------

@pytest.mark.parametrize('area, z, expected', [
    (0.020, 30.0, 'warn'),    # below 0.03 mm2, far above the base
    (0.040, 30.0, 'fail'),    # at least 0.03 mm2
    (0.025, 10.5, 'fail'),    # at least 0.02 mm2 within 0.6 mm of the base
    (0.025, 10.7, 'warn'),    # the same island 0.7 mm above the base
    (0.015, 10.2, 'warn'),    # below 0.02 mm2 near the base
])
def test_an_island_fails_only_at_or_above_its_threshold(anatomical, area, z, expected):
    report = _island_report(_island(area, z))
    apply_validation_profile(report, anatomical)
    assert report.checks['raster_connectivity'] == expected
    assert report.checks['overlap'] == expected  # the same test, so the same result
    island = next(d for d in report.diagnostics if d.code == 'raster_island')
    assert island.severity == ('warning' if expected == 'warn' else 'error')
    record = report.metrics['validation_profile']['checks']['raster_connectivity']
    listed = record['islands_listed'][0]
    assert listed['area_mm2'] == pytest.approx(area, rel=0.02) and listed['position_mm'][2] == z
    if expected == 'warn':
        assert listed['tag'] == 'below_threshold'
    else:
        assert record['actionable'] == 1 and listed['tag'] == 'actionable'


def test_an_island_in_blocked_paint_is_a_warning_whatever_its_size(anatomical):
    report = _island_report(_island(0.5, 30.0))
    mark_island_exemptions(report, paint={'blocked': [[1.2, 2.0, 30.0]], 'enforced': []},
                           spacing_mm=3.0, base_z_mm=10.0)
    island = report.diagnostics[0]
    assert island.details['in_blocked'] is True
    apply_validation_profile(report, anatomical)
    assert report.checks['raster_connectivity'] == 'warn' and report.passed
    record = report.metrics['validation_profile']['checks']['raster_connectivity']
    assert record['by_tag']['in_blocked'] == 1
    assert record['islands_listed'][0]['tag'] == 'in_blocked'
    assert record['exemptions_known'] is True


def test_an_island_in_a_contact_keepout_is_a_warning(anatomical):
    class KeepOut:
        regions = ('lumen',)

        def blocks_contact(self, points):
            return np.ones(len(points), dtype=bool)

    report = _island_report(_island(0.5, 30.0))
    mark_island_exemptions(report, spacing_mm=3.0, keepouts=KeepOut(), base_z_mm=10.0)
    apply_validation_profile(report, anatomical)
    assert report.checks['raster_connectivity'] == 'warn'


def test_paint_far_from_the_island_does_not_exempt_it(anatomical):
    report = _island_report(_island(0.5, 30.0), _island(0.01, 30.0))
    mark_island_exemptions(report, paint={'blocked': [[10.0, 2.0, 30.0]], 'enforced': []},
                           spacing_mm=3.0, base_z_mm=10.0)
    apply_validation_profile(report, anatomical)
    assert report.checks['raster_connectivity'] == 'fail' and not report.passed
    severities = sorted(d.severity for d in report.diagnostics if d.code == 'raster_island')
    assert severities == ['error', 'warning']  # the small one is listed as a warning


def test_an_island_the_diagnostics_did_not_name_still_fails(anatomical):
    report = _island_report(_island(0.01, 30.0))
    report.metrics['island_components'] = 2
    apply_validation_profile(report, anatomical)
    assert report.checks['raster_connectivity'] == 'fail'
    assert report.metrics['validation_profile']['checks']['raster_connectivity']['unnamed'] == 1


def test_strict_and_mechanical_thresholds_change_nothing():
    strict = settings_for()
    report = _island_report(_island(0.01, 30.0))
    apply_validation_profile(report, strict)
    assert report.checks['raster_connectivity'] == 'fail'
    assert report.diagnostics[0].severity == 'error'
    assert 'validation_profile' not in report.metrics
    # display_model on the mechanical class keeps island thresholds at 0:
    # every island is actionable, as island correction treats it.
    mechanical = settings_for(validation={'profile': 'display_model'})
    apply_validation_profile(report, mechanical)
    assert report.checks['raster_connectivity'] == 'fail'


# ---- the layer analysis under display_model ---------------------------------

def _speck_layers(grid, count, size):
    """A base on layer 0, then ``count`` floating squares of ``size`` px on layer 5."""
    layers = []
    for index in range(7):
        mask = np.zeros((grid.height, grid.width), dtype=np.uint8)
        if index == 0:
            mask[:4, :4] = 1
        if index == 5:
            for k in range(count):
                row, col = 10 + (k // 20) * 4, 10 + (k % 20) * 4
                mask[row:row + size, col:col + size] = 1
        layers.append(Layer(index, (index + 0.5) * 0.1, mask))
    return layers


def _speck_grid(settings):
    return RasterGrid.for_bounds(np.array([[-6.0, -6.0, 0.0], [6.0, 6.0, 0.7]]), settings)


def test_display_model_names_every_island_and_records_the_base():
    settings = settings_for(assembly={'model_class': 'anatomical'})
    grid = _speck_grid(settings)
    report = analyze_layers(_speck_layers(grid, 200, 1), grid, settings, track_voids=False,
                            check_growth=False)
    assert report.metrics['island_components'] == 200
    assert sum(d.code == 'raster_island' for d in report.diagnostics) == 200
    assert report.metrics['diagnostic_examples_capped'] == DISPLAY_MODEL_ISLAND_EXAMPLES
    assert report.metrics['lowest_material_z_mm'] == pytest.approx(0.05)
    # 1 px of 0.1 mm is 0.01 mm2, under 0.03 mm2, and 0.5 mm above the base
    # is inside 0.6 mm but under 0.02 mm2 too: every speck is a warning.
    apply_validation_profile(report, settings)
    assert report.checks['raster_connectivity'] == 'warn'
    strict = settings_for()
    capped = analyze_layers(_speck_layers(grid, 200, 1), grid, strict, track_voids=False,
                            check_growth=False)
    assert sum(d.code == 'raster_island' for d in capped.diagnostics) == 128
    assert 'lowest_material_z_mm' not in capped.metrics


def test_a_raster_island_above_the_threshold_fails_the_layer_analysis():
    settings = settings_for(assembly={'model_class': 'anatomical'})
    grid = _speck_grid(settings)
    report = analyze_layers(_speck_layers(grid, 1, 2), grid, settings, track_voids=False,
                            check_growth=False)   # 2 x 2 px = 0.04 mm2
    apply_validation_profile(report, settings)
    assert report.checks['raster_connectivity'] == 'fail' and not report.passed


def test_prepare_gives_the_island_check_the_paint_and_the_model_base(tmp_path):
    from voxelmill.mesh import write_stl
    from voxelmill.pipeline import prepare
    from test_plate_validation_profile import box
    source = tmp_path / 'block.stl'
    write_stl(source, box((-3, -3, 0), (3, 3, 3)))
    settings = settings_for(assembly={'model_class': 'anatomical'})
    paint = {'blocked': [[0.0, 0.0, 2.0]], 'enforced': []}
    report = prepare(source, settings, lift_mm=2.0, max_passes=1, paint=paint,
                     allow_unresolved=True)
    exemptions = report['validation']['metrics']['island_exemptions']
    assert exemptions['blocked_paint_marks'] == 1
    assert exemptions['paint_radius_mm'] == settings['support']['spacing_mm'] / 2
    assert exemptions['base_z_mm'] == pytest.approx(report['placement']['bounds'][0][2], abs=1e-4)
    strict = prepare(source, settings_for(), lift_mm=2.0, max_passes=1, paint=paint,
                     allow_unresolved=True)
    assert 'island_exemptions' not in strict['validation']['metrics']


# ---- removed contacts and routes refused by protection ------------------------

def test_an_island_left_by_a_removed_contact_is_a_warning(anatomical):
    report = _island_report(_island(0.5, 30.0), _island(0.5, 30.0))
    report.diagnostics[1].position_mm = [9.0, 2.0, 30.0]
    mark_island_exemptions(report, spacing_mm=3.0, base_z_mm=10.0,
                           removed_contacts=[[1.5, 2.0, 30.0]])
    apply_validation_profile(report, anatomical)
    record = report.metrics['validation_profile']['checks']['raster_connectivity']
    assert record['by_tag']['removed_contact'] == 1 and record['by_tag']['actionable'] == 1
    left = next(item for item in record['islands_listed'] if item['tag'] == 'removed_contact')
    assert left['removed_contact_mm'] == [1.5, 2.0, 30.0]
    assert left['area_mm2'] == pytest.approx(0.5, rel=0.01) and left['layer'] == 600
    # The other island is 7.5 mm from the removal: still actionable.
    assert report.checks['raster_connectivity'] == 'fail'
    assert report.metrics['island_exemptions']['removed_contacts'] == 1


def _refused(position, region):
    return {'position_mm': position, 'reason': 'anchor_rejected:keepout',
            'protection': {'level': 'model_anchor', 'region': region}}


def test_an_island_whose_route_only_protection_refused_is_a_warning(anatomical):
    region = {'kind': 'keep-out', 'index': 1, 'path': 'lumen.stl', 'mode': 'both'}
    report = _island_report(_island(0.5, 30.0))
    mark_island_exemptions(report, spacing_mm=3.0, base_z_mm=10.0, removed_contacts=[],
                           unroutable_records=[_refused([1.0, 2.0, 30.0], region)])
    apply_validation_profile(report, anatomical)
    assert report.checks['raster_connectivity'] == 'warn' and report.passed
    listed = report.metrics['validation_profile']['checks']['raster_connectivity']['islands_listed']
    assert listed[0]['tag'] == 'route_blocked_by_protection'
    assert listed[0]['blocking_region'] == region
    assert listed[0]['route_reason'] == 'anchor_rejected:keepout'


def test_an_island_whose_route_failed_for_another_reason_still_fails(anatomical):
    report = _island_report(_island(0.5, 30.0))
    mark_island_exemptions(report, spacing_mm=3.0, base_z_mm=10.0, removed_contacts=[],
                           unroutable_records=[{'position_mm': [1.0, 2.0, 30.0],
                                                'reason': 'tip_blocked'}])
    apply_validation_profile(report, anatomical)
    assert report.checks['raster_connectivity'] == 'fail'


def test_without_routing_evidence_the_report_says_so(anatomical):
    report = _island_report(_island(0.5, 30.0))
    mark_island_exemptions(report, spacing_mm=3.0, base_z_mm=10.0)
    apply_validation_profile(report, anatomical)
    record = report.metrics['validation_profile']['checks']['raster_connectivity']
    assert record['routing_evidence'] == 'not_recorded'
    assert report.metrics['island_exemptions']['removed_contacts'] is None


def test_the_island_list_counts_what_it_omits(anatomical, monkeypatch):
    from voxelmill import validation_profile
    monkeypatch.setattr(validation_profile, 'LISTED_ISLANDS', 2)
    report = _island_report(*[_island(0.01, 30.0) for _ in range(3)], _island(0.5, 30.0))
    report.metrics['island_components'] = 5
    apply_validation_profile(report, anatomical)
    record = report.metrics['validation_profile']['checks']['raster_connectivity']
    assert [item['tag'] for item in record['islands_listed']] == ['actionable', 'below_threshold']
    assert record['omitted_by_tag'] == {'below_threshold': 2, 'unnamed': 1}


def test_only_regions_that_forbid_routes_record_protection(tmp_path):
    from voxelmill.keepout import KeepOuts
    from voxelmill.mesh import write_stl
    from voxelmill.supports import _unroutable_record
    from test_plate_validation_profile import box
    details = {'anchor': {'surface_z_mm': 2.0}}
    painted = KeepOuts.from_marks([[0.1, 0.0, 2.0]], 0.5)
    record = _unroutable_record((0.0, 0.0, 3.0), 'anchor_rejected:keepout', details, painted)
    assert record['protection']['region'] == {'kind': 'blocked paint',
                                              'nearest_mark_mm': [0.1, 0.0, 2.0]}
    mesh = tmp_path / 'face.stl'
    write_stl(mesh, box((-1, -1, 1.5), (1, 1, 2.5)))
    for mode, blocks in (('both', True), ('anchors', True), ('contacts', False), ('fine_tip', False)):
        keepouts = KeepOuts.load([{'path': str(mesh), 'margin_mm': 0.2, 'mode': mode}])
        region = keepouts.blocking_region((0.0, 0.0, 2.0))
        assert (region is not None) == blocks, mode
        if blocks:
            assert region == {'kind': 'keep-out', 'index': 0, 'path': str(mesh), 'mode': mode}
    # A region listed after the paint keeps its own keep-out index.
    both = painted.merged(KeepOuts.load([{'path': str(mesh), 'margin_mm': 0.2, 'mode': 'both'}]))
    assert both.blocking_region((0.9, 0.9, 2.4))['index'] == 0
    assert _unroutable_record((0.0, 0.0, 3.0), 'tip_blocked', details, both) == {
        'position_mm': [0.0, 0.0, 3.0], 'reason': 'tip_blocked'}


def test_prepare_exempts_an_island_whose_anchor_only_paint_refused(tmp_path):
    """A shelf over a block: its only support is an anchor on the block, painted blocked."""
    from voxelmill.mesh import write_stl
    from voxelmill.pipeline import prepare
    from test_plate_validation_profile import box
    source = tmp_path / 'shelf.stl'
    write_stl(source, np.concatenate([box((-4, -4, 0), (4, 4, 2)), box((-2, -2, 3), (2, 2, 3.5))]))
    lift = 2.0
    xs = np.arange(-2.4, 2.41, 0.3)
    paint = {'blocked': [[x, y, 2.0 + lift] for x in xs for y in xs], 'enforced': []}
    anatomical = settings_for(assembly={'model_class': 'anatomical'}, support={'spacing_mm': 1.0})
    report = prepare(source, anatomical, lift_mm=lift, max_passes=2, paint=paint,
                     allow_unresolved=True)
    validation = report['validation']
    assert validation['passed']
    records = validation['metrics']['supports']['unroutable_records']
    assert records and all(r['protection']['region']['kind'] == 'blocked paint' for r in records)
    island = validation['metrics']['validation_profile']['checks']['raster_connectivity']
    assert island['by_tag']['route_blocked_by_protection'] >= 1
    assert island['by_tag']['actionable'] == 0
    # The strict profile does not record or exempt anything.
    strict = prepare(source, settings_for(support={'spacing_mm': 1.0}), lift_mm=lift,
                     max_passes=2, paint=paint, allow_unresolved=True)
    assert strict['validation']['checks']['raster_connectivity'] == 'fail'
    assert 'unroutable_records' not in strict['validation']['metrics']['supports']
