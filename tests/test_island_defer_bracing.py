"""Incremental island passes brace the plate once, at the end (VM-143)."""
import numpy as np
import pytest

from voxelmill.contracts import VoxelMillError

from voxelmill.config import resolve_settings
from voxelmill.island_guard import route_without_islands
from voxelmill.presets import apply_preset
from voxelmill.supports import plan_supports, build_column_field
from voxelmill import geometry
from voxelmill.assembly import prepare_model

import manifold3d as m
from test_supports import placed
from test_island_incremental import cones, LAST_RESORT, first_pass, farthest_bottom_point
from test_island_incremental import settings_with


def mars5(defer):
    settings = resolve_settings(overrides={'process': {'layer_height_mm': 0.05}})
    settings = apply_preset(settings, 'chitubox-mars5')
    return resolve_settings(overrides={**settings, 'support': {
        **settings['support'], **LAST_RESORT, 'island_defer_bracing': defer}})


def guard_run(settings):
    model = prepare_model(geometry.manifold_triangles(cones()).astype(np.float32), settings)
    bounds = geometry.triangle_bounds(model.triangles)
    field = build_column_field(model.triangles, bounds, settings)
    planners, calls = [], []

    def replan(extra):
        planners.clear()
        return plan_supports(model.triangles, bounds, settings, field=field, extra_contacts=extra,
                             correction_contacts=extra, planner_out=planners)

    def extend(new):
        calls.append(len(new))
        return planners[-1].extend(new)
    return route_without_islands(model, settings, replan=replan, max_passes=6, extend=extend), calls


def test_the_final_plan_is_the_one_bracing_every_pass_gives():
    deferred, calls = guard_run(mars5(True))
    eager, _ = guard_run(mars5(False))
    assert calls and deferred['routing']['incremental_routings'] >= 1
    assert deferred['routing']['bracing_deferred_passes'] == 1
    assert 'bracing_deferred_passes' not in eager['routing']
    a, b = deferred['plan'], eager['plan']
    assert a.metrics['braces'] == b.metrics['braces'] > 0
    assert 'braces_deferred' not in a.metrics
    assert a.metrics['brace_candidates_examined'] == b.metrics['brace_candidates_examined']
    assert len(a.solids) == len(b.solids)
    assert np.array_equal(a.feet, b.feet)
    assert a.metrics['island_incremental']['bracing_deferred'] is False
    assert deferred['islands_remaining'] == eager['islands_remaining']


def test_the_last_scan_reads_the_braced_plan():
    deferred, _ = guard_run(mars5(True))
    last = deferred['passes'][-1]
    assert last['stopped'] == 'confirmation' and last['braced'] is True and last['scan'] == 'full'
    assert not any(record.get('braced') for record in deferred['passes'][:-1])


def tall_slab():
    return placed(m.Manifold.cube((16, 16, 1)).translate((-8, -8, 20)))


def test_a_deferred_extend_leaves_the_braces_out_and_finish_bracing_adds_them():
    settings = settings_with('chitubox-mars5')
    plan, _raft, planner = first_pass(settings, scene=tall_slab)
    assert plan.metrics['braces'] > 0
    gap, point = farthest_bottom_point(plan, z=20.0)
    bare, _raft, report = planner.extend([point], defer_bracing=True)
    assert report['bracing_deferred'] is True and report.pop('_finish_bracing')
    assert bare.metrics['braces'] == 0 and bare.metrics['braces_deferred'] is True
    braced, _raft = planner.finish_bracing()
    eager, _raft, _ = planner.extend([], defer_bracing=False)
    assert braced.metrics['braces'] == eager.metrics['braces'] > 0
    assert len(braced.solids) == len(eager.solids)


def test_the_setting_is_validated_and_documented():
    from voxelmill.settings_schema import FIELDS
    assert 'support.island_defer_bracing' in FIELDS
    assert resolve_settings()['support']['island_defer_bracing'] is True
    with pytest.raises(VoxelMillError):
        resolve_settings(overrides={'support': {'island_defer_bracing': 'maybe'}})
