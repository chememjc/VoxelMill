"""``island_handling.keepout_override_anchors``: an island supported despite its
keepout may anchor on a painted-blocked surface below it."""
import numpy as np
import pytest

from voxelmill import geometry
from voxelmill.assembly import prepare_model
from voxelmill.config import DEFAULTS
from voxelmill.contact_parameters import contact_key
from voxelmill.island_guard import route_without_islands
from voxelmill.preset_store import _builtin_island
from voxelmill.supports import build_column_field, plan_supports

from test_island_guard_truncation import DEEP, block, contacts_of, near, settings

FLOOR_TOP = 1.4


def boxed_dip_model(s):
    """A ceiling over a floor, both part of the model, with a 1 mm dip under the ceiling.

    The floor covers the plate under the dip on every side, so the dip's only
    route is a model anchor onto the floor 2.6 mm below it (its connector then keeps
    the clearance plus the lattice margin from the dip).
    """
    solid = (block((3, 6, 6), (-10, -3, 0)) + block((20, 6, 1), (-10, -3, 5))
             + block((2, 2, 1.0), (DEEP[0] - 1, DEEP[1] - 1, 4.0))
             + block((19, 16, FLOOR_TOP), (-7, -8, 0)))
    return prepare_model(geometry.manifold_triangles(solid).astype(np.float32), s)


def painted():
    """Blocked paint over the dip's underside and the floor below it."""
    marks = []
    for x in np.arange(4.0, 8.01, 0.5):
        for y in np.arange(-2.0, 2.01, 0.5):
            marks.extend(([float(x), float(y), 4.0], [float(x), float(y), FLOOR_TOP]))
    return {'blocked': marks, 'enforced': []}


def routed(s, *, incremental=False):
    """The guard around the real planner, wired as ``pipeline._route_supports`` wires it."""
    model = boxed_dip_model(s)
    bounds = geometry.triangle_bounds(model.triangles)
    field = build_column_field(model.triangles, bounds, s)
    paint = painted()
    planners = []

    def replan(extra):
        planners.clear()
        return plan_supports(model.triangles, bounds, s, field=field, extra_contacts=extra,
                             correction_contacts=extra, paint=paint,
                             planner_out=planners if incremental else None)

    def extend(new):
        return planners[-1].extend(new)
    return route_without_islands(model, s, replan=replan, max_passes=4, paint=paint,
                                 extend=extend if incremental else None)


def dip_failures(result):
    """Unroutable reasons of the contacts on the dip's underside."""
    return [d.details['reason'] for d in result['plan'].diagnostics
            if d.code == 'support_unroutable' and near([d.position_mm], DEEP, 4.0)]


def summary(result):
    plan = result['plan']
    return (sorted(contact_key(point) for point in contacts_of(result)),
            plan.metrics['unroutable_reasons'], plan.metrics['routing'],
            result['islands_remaining'])


def test_the_setting_defaults_on_in_every_supporting_preset():
    assert DEFAULTS['island_handling']['keepout_override_anchors'] is True
    presets = _builtin_island()
    for name in ('physical', 'keepout', 'ct-anatomical'):
        assert presets[name][0]['keepout_override_anchors'] is True
    assert 'keepout_override_anchors' not in presets['off'][0]


@pytest.mark.parametrize('mode', ['keepout', 'physical'])
@pytest.mark.parametrize('incremental', [False, True])
def test_a_deep_keepout_island_anchors_on_blocked_paint(mode, incremental):
    result = routed(settings(mode), incremental=incremental)
    metrics = result['plan'].metrics
    assert result['resolved'] and result['islands_remaining'] == 0
    assert near(contacts_of(result), DEEP, 4.0), 'the deep island is supported'
    assert not dip_failures(result)
    landed = metrics['override_anchors_on_keepout']
    assert landed['count'] == 1
    example, = landed['examples']
    assert example['region'] == 'blocked paint'
    assert near([example['contact_mm']], DEEP, 4.0)
    assert example['anchor_mm'][2] == pytest.approx(FLOOR_TOP, abs=0.06)
    blocked = [e for e in metrics['islands_in_blocked'] if near([e['position_mm']], DEEP)]
    tip = {'keepout': 'fine_tip', 'physical': 'support'}[mode]   # in_keepout auto
    assert blocked and all(e['policy'] == tip for e in blocked)


@pytest.mark.parametrize('incremental', [False, True])
def test_without_the_setting_the_anchor_is_refused(incremental):
    result = routed(settings('keepout', keepout_override_anchors=False), incremental=incremental)
    assert not result['resolved'] and result['islands_remaining'] == 1
    assert not near(contacts_of(result), DEEP, 4.0)
    assert dip_failures(result) and set(dip_failures(result)) == {'anchor_rejected:keepout'}
    assert 'override_anchors_on_keepout' not in result['plan'].metrics


def test_mode_off_ignores_the_setting():
    on = routed(settings('off', keepout_override_anchors=True))
    off = routed(settings('off', keepout_override_anchors=False))
    assert summary(on) == summary(off)
    assert on['islands_remaining'] == 1
    assert set(dip_failures(on)) == {'anchor_rejected:keepout'}
    assert 'override_anchors_on_keepout' not in on['plan'].metrics


def test_the_island_report_counts_the_override_anchors():
    from voxelmill.pipeline import _island_report
    s = settings('keepout')
    result = routed(s)
    report = _island_report(s, result)
    assert report['handling']['override_anchors_on_keepout'] == 1
    assert report['handling']['keepout_override_anchors'] is True
    off = routed(settings('off'))
    assert 'handling' not in _island_report(settings('off'), off)
