"""VM-150: a keepout override contact that finds no route retries, then truncates within limits."""
import numpy as np
import pytest

from voxelmill import geometry
from voxelmill.assembly import UnionLayerStream, prepare_model
from voxelmill.config import DEFAULTS
from voxelmill.island_truncation import IslandPolicy, plan_truncation
from voxelmill.pipeline import apply_truncation_evidence
from voxelmill.contracts import ValidationReport
from voxelmill.raster import RasterGrid
from voxelmill.settings_schema import FIELDS

import test_keepout_override_anchors as base
from test_island_guard_truncation import block, settings

FLOOR_TOP = base.FLOOR_TOP


def two_prong_model(s):
    """A 2 mm prong and a 0.4 mm prong hang from one bar under a ceiling, over a floor.

    The prongs are one island with two birth pixels; the small one is below
    ``island_min_area_mm2`` so the passes never give it a contact.
    """
    solid = (block((3, 6, 6), (-10, -3, 0)) + block((20, 6, 1), (-10, -3, 5))
             + block((2, 2, 0.45), (5, -1, 4.0)) + block((0.4, 0.4, 0.45), (9, -0.2, 4.0))
             + block((4.4, 2, 0.55), (5, -1, 4.45)) + block((19, 16, FLOOR_TOP), (-7, -8, 0)))
    return prepare_model(geometry.manifold_triangles(solid).astype(np.float32), s)


@pytest.fixture
def two_prongs(monkeypatch):
    monkeypatch.setattr(base, 'boxed_dip_model', two_prong_model)


def fallback_settings(**handling):
    # Anchors on the painted floor are refused, so the big prong has no route at all.
    s = settings('keepout', keepout_override_anchors=False, **handling)
    s['support']['island_min_area_mm2'] = 1.0
    return s


def final_records(result, s):
    union = result['union']
    bounds = np.asarray(union.bounds, dtype=float).reshape(2, 3)
    grid = RasterGrid.for_bounds(bounds, s)
    stream = UnionLayerStream(union.groups, bounds, s, grid=grid)
    return plan_truncation(stream, s, result['island_policy'], grid=grid)


def test_settings_are_registered_with_defaults():
    handling = DEFAULTS['island_handling']
    assert handling['keepout_fallback_passes'] == 2
    assert handling['keepout_fallback_max_volume_mm3'] == 4.0
    assert 'island_handling.keepout_fallback_passes' in FIELDS
    assert 'island_handling.keepout_fallback_max_volume_mm3' in FIELDS


def test_the_retry_gives_the_islands_other_birth_a_contact(two_prongs):
    result = base.routed(fallback_settings())
    retry = result['island_handling']['keepout_fallback']
    assert retry['passes'] == 1 and retry['contacts_added'] == 1
    assert [p.get('stopped') for p in result['passes']][-1] == 'keepout_fallback'
    # The anchor is still refused, so the island is still there for the final decision.
    assert result['islands_remaining'] == 1
    assert result['remaining_candidates'][0]['override']


def test_retries_off_adds_no_pass(two_prongs):
    result = base.routed(fallback_settings(keepout_fallback_passes=0))
    assert result['island_handling']['keepout_fallback'] is None
    assert all(p.get('stopped') != 'keepout_fallback' for p in result['passes'])


def test_unroutable_override_island_is_truncated_within_the_fallback_volume(two_prongs):
    s = fallback_settings(keepout_fallback_max_volume_mm3=8.0)
    plan = final_records(base.routed(s), s)
    record, = plan.records
    assert record['action'] == 'truncate' and record['reason'] == 'remaining'
    assert 'keepout_fallback' in record['flags']
    assert 2.0 < record['volume_mm3'] <= 8.0
    report = ValidationReport()
    apply_truncation_evidence(report, plan)
    assert [d.code for d in report.diagnostics if d.code.startswith('island_keepout')] == [
        'island_keepout_fallback']


def test_past_the_fallback_volume_it_is_kept_and_the_report_says_what_to_raise(two_prongs):
    s = fallback_settings(keepout_fallback_max_volume_mm3=3.0)
    plan = final_records(base.routed(s), s)
    record, = plan.records
    assert record['action'] == 'keep'
    assert {'over_volume_cap', 'keepout_unroutable'} <= set(record['flags'])
    report = ValidationReport()
    apply_truncation_evidence(report, plan)
    codes = [d.code for d in report.diagnostics]
    assert 'island_keepout_unroutable' in codes and 'island_over_volume_cap' in codes
    unroutable = next(d for d in report.diagnostics if d.code == 'island_keepout_unroutable')
    assert 'keepout_fallback_max_volume_mm3' in unroutable.message


def test_zero_turns_the_fallback_truncation_off(two_prongs):
    s = fallback_settings(keepout_fallback_max_volume_mm3=0.0)
    plan = final_records(base.routed(s), s)
    assert plan.records[0]['action'] == 'keep'


def test_an_ordinary_remaining_island_is_not_touched_by_the_fallback():
    # Not an override island: the volume cap alone decides, as before.
    policy = IslandPolicy({'mode': 'keepout', 'keepout_fallback_max_volume_mm3': 100.0})
    from voxelmill.island_truncation import Decision
    root = type('Root', (), {'volume_mm3': 5.0})()
    assert policy.final(root, Decision('support')).flags == ('over_volume_cap',)
    kept = policy.final(root, Decision('support', 'keepout', True, 'fine_tip'))
    assert kept.action == 'truncate' and kept.flags == ('keepout_fallback',)
