"""Island correction under ``island_handling``: truncate-class islands are not work."""
from types import SimpleNamespace

import manifold3d as m
import numpy as np
import pytest

from voxelmill import geometry, island_guard, supports
from voxelmill.assembly import prepare_model
from voxelmill.config import resolve_settings
from voxelmill.contact_parameters import contact_key
from voxelmill.island_guard import IslandScreen, route_without_islands, scan_model_islands
from voxelmill.island_truncation import Decision, IslandPolicy
from voxelmill.keepout import KeepOuts
from voxelmill.supports import _screen_island_births, build_column_field, plan_supports

from test_island_guard import floating_disc_model, pillar_replan

LEGACY_KEYS = {'plan', 'raft', 'union', 'contacts', 'passes', 'islands_remaining',
               'island_positions', 'residual', 'islands_left_by_removal', 'islands_in_blocked',
               'islands_skipped_in_blocked', 'max_passes', 'resolved', 'routing'}
SHALLOW = (0.0, 0.0)   # dip centre; 0.1 mm deep
DEEP = (6.0, 0.0)      # dip centre; 1.0 mm deep


def settings(mode='keepout', **handling):
    base = {'process': {'layer_height_mm': .05},
            'printer': {'pixels': [1000, 800], 'pixel_pitch_mm': [.1, .1], 'build_mm': [100., 80., 165.]}}
    s = resolve_settings(overrides=base)
    s['island_handling'] = {**s['island_handling'], 'mode': mode, **handling}
    return s


def block(size, position):
    return m.Manifold.cube(size).translate(position)


def wavy_model(s, shallow=True, deep=True):
    """A ceiling held by a grounded wall, with a shallow and a deep dip hanging under it."""
    solid = block((3, 6, 6), (-10, -3, 0)) + block((20, 6, 1), (-10, -3, 5))
    if shallow:
        solid = solid + block((2, 2, 0.1), (SHALLOW[0] - 1, SHALLOW[1] - 1, 4.9))
    if deep:
        solid = solid + block((2, 2, 1.0), (DEEP[0] - 1, DEEP[1] - 1, 4.0))
    return prepare_model(geometry.manifold_triangles(solid).astype(np.float32), s)


def near(points, centre, z=None, radius=1.5):
    """Points within ``radius`` of a dip centre in xy (and at height ``z``, when given)."""
    return [p for p in points if np.hypot(p[0] - centre[0], p[1] - centre[1]) <= radius
            and (z is None or abs(p[2] - z) < 0.06)]


def routed(s, *, keepouts=None, removed=(), incremental=False, **model_options):
    """The guard around the real planner, wired as ``pipeline._route_supports`` wires it."""
    model = wavy_model(s, **model_options)
    bounds = geometry.triangle_bounds(model.triangles)
    field = build_column_field(model.triangles, bounds, s)
    planners = []

    def replan(extra):
        planners.clear()
        return plan_supports(model.triangles, bounds, s, field=field, extra_contacts=extra,
                             correction_contacts=extra, keepouts=keepouts, removed_contacts=removed,
                             planner_out=planners if incremental else None)

    def extend(new):
        return planners[-1].extend(new)
    return route_without_islands(model, s, replan=replan, max_passes=4, keepouts=keepouts,
                                 removed_contacts=list(removed),
                                 extend=extend if incremental else None)


def contacts_of(result):
    return [list(node.position_mm) for node in result['plan'].graph.nodes if node.kind == 'contact']


def dip_keepouts(*centres):
    return KeepOuts.from_marks([[x, y, 4.5] for x, y in centres], 1.6, mode='contacts')


# --- mode off -------------------------------------------------------------------------------

def test_mode_off_routes_and_reports_exactly_as_before(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('mode off must not scan the model alone')
    monkeypatch.setattr(island_guard, 'scan_model_islands', forbidden)
    s = settings('off')
    legacy = resolve_settings(overrides={'process': {'layer_height_mm': .05},
                                         'printer': {'pixels': [1000, 800], 'pixel_pitch_mm': [.1, .1],
                                                     'build_mm': [100., 80., 165.]}})
    legacy.pop('island_handling', None)
    results = [route_without_islands(floating_disc_model(cfg), cfg, replan=pillar_replan(), max_passes=4)
               for cfg in (s, legacy)]
    for result in results:
        assert set(result) == LEGACY_KEYS
        assert result['resolved'] and len(result['contacts']) == 1
        for record in result['passes']:
            assert 'islands_truncated' not in record and '_classified' not in record
    assert results[0]['contacts'] == results[1]['contacts']
    assert [r['islands'] for r in results[0]['passes']] == [r['islands'] for r in results[1]['passes']]


def test_mode_off_with_the_real_planner_keeps_every_birth_contact():
    result = routed(settings('off'), keepouts=dip_keepouts(SHALLOW, DEEP))
    metrics = result['plan'].metrics
    assert set(result) == LEGACY_KEYS
    assert 'islands_truncated' not in metrics and '_protected' not in metrics
    # Today's island_policy_in_blocked = support: both dips get a contact despite the keepout.
    assert all('policy' not in entry for entry in metrics['islands_in_blocked'])
    assert near(contacts_of(result), SHALLOW, 4.9) and near(contacts_of(result), DEEP, 4.0)


def test_no_screen_means_the_legacy_screening():
    births = [(np.array([0.0, 0.0, 1.0]), 'raster_island', 4)]
    legacy = _screen_island_births(births, 0.01, np.empty((0, 3)), 1.5, None, 3.0, None, 'support')
    explicit = _screen_island_births(births, 0.01, np.empty((0, 3)), 1.5, None, 3.0, None, 'support',
                                     screen=None)
    assert legacy[1] == explicit[1] and 'islands_truncated' not in legacy[1]


# --- keepout mode ---------------------------------------------------------------------------

def test_a_shallow_dip_is_truncated_and_a_deep_one_supported():
    s = settings('keepout')
    replan = pillar_replan()
    result = route_without_islands(wavy_model(s), s, replan=replan, max_passes=4)
    assert result['resolved'] and result['islands_remaining'] == 0
    assert len(result['contacts']) == 1 and near(result['contacts'], DEEP)
    assert not near(result['contacts'], SHALLOW)
    assert result['truncation_reasons'] == {'threshold': 1}
    (summary,) = result['islands_truncated']
    assert summary['reason'] == 'threshold' and summary['depth_mm'] == pytest.approx(0.1)
    assert summary['volume_mm3'] > 0 and near([summary['position_mm']], SHALLOW)
    assert set(summary) == {'reason', 'layer', 'position_mm', 'depth_mm', 'volume_mm3'}
    assert result['island_policy'].mode == 'keepout'
    assert result['island_handling']['model_scan']['truncate_class'] == 1
    assert [r['action'] for r in result['island_records']] == ['truncate']
    assert result['remaining_candidates'] == []
    assert result['passes'][0]['islands'] == 1 and result['passes'][0]['islands_truncated'] == 1


def test_the_planner_gives_a_truncate_class_birth_no_contact():
    result = routed(settings('keepout'))
    metrics = result['plan'].metrics
    truncated = metrics['islands_truncated']
    assert truncated and {entry['reason'] for entry in truncated} == {'threshold'}
    assert all(near([entry['position_mm']], SHALLOW) for entry in truncated)
    births = {contact_key(entry['position_mm']) for entry in truncated}
    assert not births & {contact_key(point) for point in contacts_of(result)}
    # Nor do its downward faces: the dip is removed, so no overhang sample stays on it.
    assert not near(contacts_of(result), SHALLOW, 4.9)
    assert metrics['truncated_island_samples'] > 0
    assert near(contacts_of(result), DEEP, 4.0)
    assert result['island_handling']['contacts_withheld']
    assert result['resolved']
    # Mode off keeps both the birth and the overhang samples on the shallow dip.
    legacy = routed(settings('off'))
    assert near(contacts_of(legacy), SHALLOW, 4.9)
    assert 'truncated_island_samples' not in legacy['plan'].metrics


def test_a_keepout_island_is_truncated_when_shallow_and_fine_tipped_when_deep():
    result = routed(settings('keepout'), keepouts=dip_keepouts(SHALLOW, DEEP))
    metrics = result['plan'].metrics
    assert {entry['reason'] for entry in metrics['islands_truncated']} == {'keepout'}
    assert not near(contacts_of(result), SHALLOW, 4.9)
    deep = near(contacts_of(result), DEEP, 4.0)
    assert deep, 'the deep keepout island is supported despite the keepout'
    blocked = [entry for entry in metrics['islands_in_blocked'] if near([entry['position_mm']], DEEP)]
    assert blocked and {entry['policy'] for entry in blocked} == {'fine_tip'}
    fine = {contact_key(point) for point in metrics['fine_tip_contacts']}
    assert any(contact_key(point) in fine for point in deep)
    assert result['truncation_reasons'] == {'keepout': 1} and result['resolved']


def test_the_override_tip_can_be_a_normal_support():
    result = routed(settings('keepout', keepout_override_tip='support'), keepouts=dip_keepouts(DEEP))
    metrics = result['plan'].metrics
    assert near(contacts_of(result), DEEP, 4.0)
    blocked = [entry for entry in metrics['islands_in_blocked'] if near([entry['position_mm']], DEEP)]
    assert blocked and {entry['policy'] for entry in blocked} == {'support'}
    assert not near(metrics['fine_tip_contacts'], DEEP)


# --- physical mode --------------------------------------------------------------------------

def test_physical_mode_supports_an_island_in_a_keepout():
    result = routed(settings('physical'), keepouts=dip_keepouts(SHALLOW, DEEP))
    metrics = result['plan'].metrics
    assert near(contacts_of(result), SHALLOW, 4.9) and near(contacts_of(result), DEEP, 4.0)
    assert metrics['islands_truncated'] == []
    assert {entry['policy'] for entry in metrics['islands_in_blocked']} == {'support'}
    assert result['truncation_reasons'] == {} and result['resolved']


# --- removed contacts -----------------------------------------------------------------------

REMOVED = [(DEEP[0], DEEP[1], 4.0), (SHALLOW[0], SHALLOW[1], 4.9)]


def test_removed_contacts_as_keepouts_in_keepout_mode():
    result = routed(settings('keepout'), removed=REMOVED)
    metrics = result['plan'].metrics
    assert {entry['reason'] for entry in metrics['islands_truncated']} == {'keepout'}
    assert near(contacts_of(result), DEEP, 4.0)
    assert near(metrics['fine_tip_contacts'], DEEP)
    assert not metrics['islands_left_by_removal'] and result['resolved']


def test_removed_contacts_as_keepouts_in_physical_mode():
    result = routed(settings('physical'), removed=REMOVED)
    contacts = contacts_of(result)
    assert near(contacts, DEEP, 4.0) and near(contacts, SHALLOW, 4.9)
    assert not result['plan'].metrics['islands_left_by_removal'] and result['resolved']


@pytest.mark.parametrize('mode', ['keepout', 'physical'])
def test_without_removed_contacts_as_keepouts_a_removal_still_vetoes(mode):
    result = routed(settings(mode, removed_contacts_as_keepouts=False), removed=REMOVED[:1],
                    shallow=False)
    assert not near(contacts_of(result), DEEP, 4.0)
    assert result['islands_left_by_removal']
    assert not result['resolved'] and result['islands_remaining'] >= 1
    assert result['remaining_candidates'] and result['truncation_reasons'] == {}


def test_a_birth_at_the_removed_position_is_a_keepout_birth_not_a_veto():
    """Removed contacts count as keep-outs, so the island's decision governs even at the
    removed position; a deep island there is supported with the override tip."""
    s = settings('physical')
    policy = IslandPolicy.from_settings(s)
    screen = IslandScreen(policy, s)
    point = np.array([1.0, 2.0, 3.0])
    births = [(point, 'correction', None), (point + [0.3, 0, 0], 'correction', None)]
    accepted, report = _screen_island_births(births, 0.01, np.asarray([point]), 1.5, None, 3.0,
                                             None, 'support', screen=screen)
    assert [contact_key(p) for p in accepted] == [contact_key(point),
                                                  contact_key(point + [0.3, 0, 0])]
    assert report['islands_left_by_removal'] == []
    assert report['_protected'] == [list(point), list(point + [0.3, 0, 0])]


# --- the loop ignores truncate-class roots --------------------------------------------------

def test_resolved_ignores_truncate_class_islands():
    s = settings('keepout')
    replan = pillar_replan(limit=lambda n: 0)
    result = route_without_islands(wavy_model(s, deep=False), s, replan=replan, max_passes=4)
    assert result['resolved'] and result['islands_remaining'] == 0 and result['contacts'] == []
    assert replan.calls['n'] == 1
    assert result['passes'][0]['stopped'] == 'no_islands_found'
    assert result['islands_truncated'] and result['passes'][0]['positions'] == []


def test_no_progress_counts_support_class_islands_only():
    s = settings('keepout')
    result = route_without_islands(wavy_model(s), s, replan=pillar_replan(limit=lambda n: 0),
                                   max_passes=6)
    assert not result['resolved']
    counts = [record['islands'] for record in result['passes']]
    assert counts and set(counts) == {1}
    assert all(record['islands_truncated'] == 1 for record in result['passes'] if record['scan'] == 'full')
    assert any(record.get('stopped') == 'no_progress' for record in result['passes'])
    (candidate,) = result['remaining_candidates']
    assert candidate['action'] == 'support' and near(candidate['birth_positions_mm'], DEEP)


def test_incremental_passes_screen_their_contacts_too():
    result = routed(settings('keepout'), keepouts=dip_keepouts(SHALLOW, DEEP), incremental=True)
    assert not near(contacts_of(result), SHALLOW, 4.9) and near(contacts_of(result), DEEP, 4.0)
    assert result['resolved']


def test_the_screen_is_only_published_while_the_guard_routes():
    s = settings('keepout')
    seen = []

    def replan(extra):
        seen.append(supports._ISLAND_SCREEN.get())
        return pillar_replan()(extra)
    route_without_islands(wavy_model(s), s, replan=replan, max_passes=3)
    assert seen and all(isinstance(screen, IslandScreen) for screen in seen)
    assert supports._ISLAND_SCREEN.get() is None


def test_the_model_scan_stands_the_model_on_its_own_base():
    s = settings('keepout')
    lifted = prepare_model(geometry.manifold_triangles(
        block((4, 4, 2), (-2, -2, 3)) + block((1, 1, 0.1), (-0.5, -0.5, 2.9))).astype(np.float32), s)
    policy = IslandPolicy.from_settings(s)
    screen = IslandScreen(policy, s)
    summary = scan_model_islands(lifted, s, policy, screen=screen)
    # The lifted block is not an island of the model; the nub under it is not either:
    # it is the model's lowest layer.
    assert summary['roots'] == 0
    model = wavy_model(s)
    summary = scan_model_islands(model, s, policy, screen=screen)
    assert summary['roots'] == 2 and summary['truncate_class'] == 1


def test_field_births_match_regions_and_support_wins():
    s = settings('keepout')
    policy = IslandPolicy.from_settings(s)
    screen = IslandScreen(policy, s)
    roots = [SimpleNamespace(col_range=[0, 10], row_range=[0, 9], z_range=[1.0, 1.1], births=[]),
             SimpleNamespace(col_range=[8, 20], row_range=[0, 9], z_range=[1.0, 1.1], births=[])]
    grid = SimpleNamespace(x0=0.0, y0=0.0, dx=0.1, dy=0.1)
    screen.add_regions(roots, [Decision('truncate', 'threshold'), Decision('support')], grid)
    verdicts = screen.verdicts([[0.3, 0.3, 1.0], [0.9, 0.3, 1.05], [5.0, 5.0, 1.0], [0.3, 0.3, 2.0]],
                               pitch_mm=0.1)
    assert verdicts[0].action == 'truncate'
    assert verdicts[1].action == 'support'
    assert verdicts[2] is None and verdicts[3] is None
