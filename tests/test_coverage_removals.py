"""Coverage gaps the user's removed contacts explain are accepted, with the regions named."""
import json

import manifold3d as m
import numpy as np
import pytest

from voxelmill.config import resolve_settings
from voxelmill.contracts import ValidationReport
from voxelmill.geometry import manifold_triangles
from voxelmill.overhangs import analyze_overhangs
from voxelmill.resources import scratch_parent
from voxelmill.supports import apply_support_validation, contact_coverage, plan_supports
from voxelmill.validation_profile import apply_validation_profile


@pytest.fixture(scope='module')
def slab():
    """A 24 mm square slab floating 10 mm up: one flat downward face."""
    solid = m.Manifold.cube((24, 24, 2), True).translate((0, 0, 11))
    triangles = manifold_triangles(solid).astype(np.float32)
    flat = triangles.reshape(-1, 3)
    return triangles, np.stack((flat.min(axis=0), flat.max(axis=0)))


@pytest.fixture(scope='module')
def baseline(slab):
    plan, _ = plan_supports(*slab, resolve_settings())
    contacts = np.asarray([n.position_mm for n in plan.graph.nodes if n.kind == 'contact'])
    return plan, contacts


def _validate(plan, settings):
    report = ValidationReport()
    apply_support_validation(report, plan, settings)
    return report


def _coverage_diagnostic(report):
    return next(d for d in report.diagnostics if d.code == 'support_coverage')


def test_without_removals_the_slab_passes(baseline):
    plan, _ = baseline
    assert plan.metrics['coverage'] == 'pass'
    assert plan.metrics['uncovered_regions'] == []
    assert plan.metrics['uncovered_area_mm2'] == 0.0
    report = _validate(plan, resolve_settings())
    assert report.checks['support_coverage'] == 'pass'
    assert not [d for d in report.diagnostics if d.code == 'support_coverage']


@pytest.fixture(scope='module')
def removed(baseline):
    contacts = baseline[1]
    return contacts[np.hypot(contacts[:, 0], contacts[:, 1]) < 3.2]


def test_removals_that_open_a_gap_downgrade_the_failure_to_a_warning(slab, removed):
    settings = resolve_settings()
    plan, _ = plan_supports(*slab, settings, removed_contacts=removed.tolist())
    metrics = plan.metrics
    assert metrics['max_contact_gap_mm'] > metrics['coverage_gap_limit_mm']
    assert metrics['uncovered_samples'] > 0
    assert metrics['coverage'] == 'warn'
    assert metrics['coverage_reason'] == 'accepted by user removals'
    report = _validate(plan, settings)
    assert report.checks['support_coverage'] == 'warn'
    assert report.passed
    diagnostic = _coverage_diagnostic(report)
    assert diagnostic.severity == 'warning'
    assert 'Accepted by user removals' in diagnostic.message
    assert f"{len(removed)} contact(s) you removed" in diagnostic.message
    assert diagnostic.position_mm == pytest.approx([0.0, 0.0, 10.0], abs=0.2)
    details = diagnostic.details
    assert details['accepted_by_user_removals'] is True
    assert details['uncovered_regions'][0]['explained_by_removals'] is True
    assert details['removed_contacts_involved'] == len(removed)
    assert any('restore the removed contacts' in a for a in details['suggested_actions'])
    json.dumps(report.to_dict(), allow_nan=False)


def test_the_area_totals_follow_the_sample_weighting(slab, removed):
    plan, _ = plan_supports(*slab, resolve_settings(), removed_contacts=removed.tolist())
    metrics = plan.metrics
    per_sample = metrics['downward_face_area_mm2'] / metrics['downward_samples']
    assert metrics['uncovered_area_mm2'] == pytest.approx(metrics['uncovered_samples'] * per_sample,
                                                          abs=1e-3)
    assert metrics['uncovered_area_explained_by_removals_mm2'] == metrics['uncovered_area_mm2']
    assert metrics['uncovered_fraction'] == pytest.approx(
        metrics['uncovered_samples'] / metrics['downward_samples'])
    region = metrics['uncovered_regions'][0]
    assert region['area_mm2'] == pytest.approx(metrics['uncovered_area_mm2'], abs=1e-3)
    assert region['max_gap_mm'] == pytest.approx(metrics['max_contact_gap_mm'], abs=1e-2)
    assert len(region['removed_contact_positions_mm']) == min(len(removed), 10)


def test_a_gap_the_removals_do_not_explain_still_fails(slab, removed):
    # A tight limit leaves the whole face uncovered even before any removal.
    settings = resolve_settings(overrides={'support': {'max_contact_gap_mm': 1.0}})
    plain, _ = plan_supports(*slab, settings)
    assert plain.metrics['coverage'] == 'fail'
    assert _validate(plain, settings).checks['support_coverage'] == 'fail'
    plan, _ = plan_supports(*slab, settings, removed_contacts=removed.tolist())
    metrics = plan.metrics
    assert metrics['coverage'] == 'fail'
    assert 0 < metrics['uncovered_area_explained_by_removals_mm2'] < metrics['uncovered_area_mm2']
    report = _validate(plan, settings)
    assert report.checks['support_coverage'] == 'fail' and not report.passed
    diagnostic = _coverage_diagnostic(report)
    assert diagnostic.severity == 'error'
    assert 'not explained by removed contacts' in diagnostic.message
    assert diagnostic.details['accepted_by_user_removals'] is False
    assert not diagnostic.details['uncovered_regions'][0]['explained_by_removals']


def test_removed_points_off_the_model_explain_nothing(slab, removed):
    elsewhere = removed + np.array([200.0, 0.0, 0.0])
    plan, _ = plan_supports(*slab, resolve_settings(), removed_contacts=elsewhere.tolist())
    assert plan.metrics['coverage'] == 'pass'  # they suppressed nothing either
    # Survivors that leave a gap, plus removals nowhere near it, stay a failure.
    samples = np.array([[x, 0.0, 10.0] for x in np.linspace(0, 8, 33)])
    survivors = np.array([[0.0, 0.0, 10.0]])
    result = contact_coverage(samples, survivors, resolve_settings(), 10.0,
                              removed=np.array([[500.0, 0.0, 10.0]]))
    assert result['coverage'] == 'fail'
    assert result['uncovered_area_explained_by_removals_mm2'] == 0.0
    assert result['uncovered_regions'][0]['explained_by_removals'] is False
    near = contact_coverage(samples, survivors, resolve_settings(), 10.0,
                            removed=np.array([[6.0, 0.0, 10.0]]))
    assert near['coverage'] == 'warn'
    # Reinstating the removed point covers every sample.
    both = contact_coverage(samples, np.vstack([survivors, [[6.0, 0.0, 10.0]]]),
                            resolve_settings(), 10.0)
    assert both['coverage'] == 'pass'


def test_two_separate_gaps_are_two_regions_largest_first():
    samples = np.array([[x, 0.0, 5.0] for x in np.linspace(0, 24, 97)])
    contacts = np.array([[0.0, 0.0, 5.0], [12.0, 0.0, 5.0], [24.0, 0.0, 5.0]])
    removed = np.array([[6.0, 0.0, 5.0], [18.0, 0.0, 5.0]])
    result = contact_coverage(samples, contacts, resolve_settings(), 48.0, removed=removed)
    assert result['coverage'] == 'warn'
    regions = result['uncovered_regions']
    assert result['uncovered_regions_total'] == len(regions) == 2
    assert regions[0]['area_mm2'] >= regions[1]['area_mm2']
    assert {r['removed_contacts_involved'] for r in regions} == {1}


def test_display_model_floor_keeps_its_meaning_and_carries_the_details(slab):
    settings = resolve_settings(overrides={'support': {'max_contact_gap_mm': 1.0},
                                           'validation': {'profile': 'display_model',
                                                          'min_support_coverage': 0.5}})
    plan, _ = plan_supports(*slab, settings)
    report = _validate(plan, settings)
    assert report.checks['support_coverage'] == 'fail'
    apply_validation_profile(report, settings)
    assert report.checks['support_coverage'] == 'fail'   # 62 percent uncovered is under the floor
    detail = report.metrics['validation_profile']['checks']['support_coverage']
    assert detail['uncovered_area_mm2'] > 0 and detail['result'] == 'fail'


def test_reinstating_the_removed_contacts_passes(slab, baseline, removed):
    plan, _ = plan_supports(*slab, resolve_settings(), removed_contacts=removed.tolist(),
                            extra_contacts=removed.tolist())
    assert plan.metrics['coverage'] == 'pass'


def test_the_overhang_check_marks_samples_beside_removed_contacts(slab, baseline, removed):
    triangles = slab[0]
    contacts = baseline[1]
    keep = ~np.isin(np.round(contacts, 3).view([('', float)] * 3).ravel(),
                    np.round(removed, 3).view([('', float)] * 3).ravel())
    settings = resolve_settings(overrides={'support': {'spacing_mm': 1.0,
                                                       'max_contact_gap_mm': 3.0}})
    plain = analyze_overhangs(triangles, settings, contacts[keep])
    assert plain['unsupported_count'] > 0 and plain['unsupported_near_removed_count'] == 0
    aware = analyze_overhangs(triangles, settings, contacts[keep], removed_contacts=removed)
    assert aware['unsupported_count'] == plain['unsupported_count']
    assert aware['unsupported_near_removed_count'] > 0
    assert aware['removed_contacts_considered'] == len(removed)
    assert any(s['near_removed_contact'] for s in aware['samples'])
    assert 'support_coverage' in aware['region_breakdown']


def test_a_missing_scratch_directory_is_created(tmp_path):
    target = tmp_path / 'a' / 'b' / 'scratch'
    assert scratch_parent(str(target)) == str(target) and target.is_dir()
    assert scratch_parent(str(target)) == str(target)
    assert scratch_parent(None) is None
    blocker = tmp_path / 'file'
    blocker.write_text('x')
    from voxelmill.contracts import VoxelMillError
    with pytest.raises(VoxelMillError):
        scratch_parent(str(blocker / 'inside'))


def test_prepare_creates_a_missing_scratch_directory(tmp_path):
    from voxelmill.mesh import write_stl
    from voxelmill.pipeline import prepare
    from test_plate_validation_profile import box, settings_for
    source = tmp_path / 'block.stl'
    write_stl(source, box((-3, -3, 0), (3, 3, 3)))
    scratch = tmp_path / 'new' / 'scratch'
    settings = settings_for()
    settings['resources']['scratch_dir'] = str(scratch)
    prepare(source, settings, lift_mm=2.0, max_passes=1, allow_unresolved=True)
    assert scratch.is_dir()


def test_a_coverage_record_from_an_older_release_says_to_prepare_again():
    from voxelmill.supports import coverage_diagnostic
    old = {'coverage': 'fail', 'uncovered_fraction': 0.1, 'coverage_gap_limit_mm': 3.0}
    diagnostic = coverage_diagnostic(old, accepted=False)
    assert diagnostic.severity == 'error'
    assert 'predates region reporting' in diagnostic.message
    assert 'run prepare' in diagnostic.message


def test_a_resource_budget_creates_its_scratch_directory(tmp_path):
    from voxelmill.contracts import ResourceBudget
    target = tmp_path / 'a' / 'b'
    budget = ResourceBudget(memory_gib=1.0, workers=1, scratch_dir=str(target))
    assert target.is_dir() and budget.scratch_dir == str(target)
