"""Island passes that add contacts to the routed plate instead of routing it again (VM-140)."""
import importlib.util
import re
from pathlib import Path
from types import SimpleNamespace

import manifold3d as m
import numpy as np
import pytest

from voxelmill import geometry, island_guard
from voxelmill.assembly import prepare_model
from voxelmill.config import resolve_settings
from voxelmill.contact_parameters import contact_key
from voxelmill.island_guard import route_without_islands
from voxelmill.presets import apply_preset
from voxelmill.support_routing import kill_capsule
from voxelmill.supports import CapsuleIndex, build_column_field, plan_supports

from test_supports import placed

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location('record_mechanical_baseline',
                                               ROOT / 'scripts' / 'record_mechanical_baseline.py')
baseline = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(baseline)

ROUTED_NODE = re.compile(r'^(foot|joint|contact|elbow|trunk_joint|post|anchor_joint|tip_joint|'
                         r'stub_joint)(\d+)(_\d+)?$')
LAST_RESORT = {'model_anchor_policy': 'last_resort', 'join_trunks': True}


def settings_with(preset=None, **support):
    settings = resolve_settings(overrides={'resources': {'workers': 2}})
    if preset:
        settings = apply_preset(settings, preset)
    return resolve_settings(overrides={**settings, 'support': {**settings['support'], **support}})


def slab():
    """A flat slab held 6 mm above the plate: one automatic contact per lattice node."""
    return placed(m.Manifold.cube((16, 16, 1)).translate((-8, -8, 6)))


def cones(count=40, seed=7):
    """A slab with thin cones hanging under it. The column field sees a cone's
    birth a little above its tip, so the first island scan finds some tips."""
    solid = m.Manifold.cube((24, 24, 1)).translate((-12, -12, 8))
    rng = np.random.default_rng(seed)
    for _ in range(count):
        x, y = rng.uniform(-10.5, 10.5, 2)
        solid = solid + m.Manifold.cylinder(3.0, 0.02, 0.25, 24).translate((x, y, 5.05))
    return solid


def contacts_of(plan):
    return {contact_key(node.position_mm): node for node in plan.graph.nodes if node.kind == 'contact'}


def routed_nodes(plan):
    """``{order: {node id: (kind, position)}}`` for the nodes routing names after a contact."""
    out = {}
    for node in plan.graph.nodes:
        found = ROUTED_NODE.match(node.id)
        if found:
            out.setdefault(int(found.group(2)), {})[node.id] = (
                node.kind, [round(float(v), 9) for v in node.position_mm])
    return out


def keys_near(plan, positions):
    """Contact keys of ``plan`` at report positions, which are rounded to 0.1 um."""
    nodes = list(contacts_of(plan).items())
    return {key for key, node in nodes for position in positions
            if np.allclose(node.position_mm, position, atol=1e-3)}


def order_of(node):
    return int(ROUTED_NODE.match(node.id).group(2))


def first_pass(settings, scene=slab, **options):
    triangles, bounds = scene()
    out = []
    plan, raft = plan_supports(triangles, bounds, settings, planner_out=out, **options)
    return plan, raft, out[0]


def farthest_bottom_point(plan, z=6.0, step=0.25):
    """The point of the slab's underside farthest from every contact."""
    points = np.array([node.position_mm for node in contacts_of(plan).values()])
    best = None
    for x in np.arange(-7.5, 7.5, step):
        for y in np.arange(-7.5, 7.5, step):
            gap = float(np.min(np.hypot(points[:, 0] - x, points[:, 1] - y)))
            if best is None or gap > best[0]:
                best = (gap, (float(x), float(y), z))
    return best


def assert_untouched(before, after, touched_keys):
    """Every contact not moved, removed or new has exactly the nodes it had."""
    old, new = routed_nodes(before), routed_nodes(after)
    checked = 0
    for key, node in contacts_of(before).items():
        if key in touched_keys:
            continue
        order = order_of(node)
        # A split junction left on a host's shaft by a moved contact is the
        # only node that may appear; nothing of the contact's own changes.
        assert {k: v for k, v in new[order].items() if not k.startswith(('trunk_joint', 'tip_joint', 'stub_joint'))} \
            == {k: v for k, v in old[order].items() if not k.startswith(('trunk_joint', 'tip_joint', 'stub_joint'))}
        checked += 1
    return checked


@pytest.mark.parametrize('variant', ['default', 'mars5_last_resort'])
def test_tracking_does_not_change_the_plan(variant):
    settings = (settings_with() if variant == 'default'
                else settings_with('chitubox-mars5', **LAST_RESORT))
    triangles, bounds = baseline.scenes()['pedestal']()
    plain, plain_raft = plan_supports(triangles, bounds, settings)
    out = []
    tracked, tracked_raft = plan_supports(triangles, bounds, settings, planner_out=out)
    assert out and out[0] is not None
    assert baseline.summarize(tracked, tracked_raft) == baseline.summarize(plain, plain_raft)
    assert len(tracked.solids) == len(plain.solids)
    assert np.array_equal(tracked.feet, plain.feet)
    assert tracked.metrics['routing_levels'] == plain.metrics['routing_levels']


def test_an_island_pass_keeps_every_support_it_does_not_touch():
    settings = settings_with(auto_bracing=False)
    before, _raft, planner = first_pass(settings)
    gap, point = farthest_bottom_point(before)
    assert gap > settings['support']['spacing_mm'] / 2
    after, _raft, report = planner.extend([point])
    assert report['consistent'] and report['contacts_added'] == 1
    assert report['removed_superfluous'] == 0
    assert contact_key(point) in contacts_of(after)
    assert report['moved_positions'] == [] and report['removed_positions'] == []
    touched = set()
    assert assert_untouched(before, after, touched) >= len(contacts_of(before)) - len(touched)
    assert after.metrics['contacts_requested'] == before.metrics['contacts_requested'] + 1
    assert after.metrics['island_incremental']['contacts_added'] == 1


def test_a_new_support_beside_an_existing_one_moves_only_that_one():
    settings = settings_with(auto_bracing=False)
    # A manual contact is never removed as redundant, so the new contact
    # 0.8 mm away has to move it instead. Automatic contacts it makes
    # redundant are removed, not moved.
    manual = (4.0, 2.0, 6.0)
    before, _raft, planner = first_pass(settings, extra_contacts=[manual])
    node = contacts_of(before)[contact_key(manual)]
    assert routed_nodes(before)[order_of(node)][f'foot{order_of(node)}'] == ('foot', [4.0, 2.0, 0.0])
    others = np.array([node.position_mm for key, node in contacts_of(before).items()
                       if key != contact_key(manual)])
    best = None
    for angle in np.linspace(0, 2 * np.pi, 72, endpoint=False):
        candidate = (manual[0] + 0.8 * float(np.cos(angle)), manual[1] + 0.8 * float(np.sin(angle)), 6.0)
        gap = float(np.min(np.linalg.norm(others - candidate, axis=1)))
        if best is None or gap > best[0]:
            best = (gap, candidate)
    after, _raft, report = planner.extend([best[1]])
    assert report['consistent'] and report['contacts_added'] == 1
    assert report['supports_moved'] == 1
    assert np.allclose(report['moved_positions'], [manual], atol=1e-3)
    # The moved contact is still supported, and nothing else changed.
    assert contact_key(manual) in contacts_of(after)
    assert contact_key(best[1]) in contacts_of(after)
    removed = keys_near(before, report['removed_positions'])
    assert not removed & set(contacts_of(after))
    assert_untouched(before, after, {contact_key(manual)} | removed)


def test_an_automatic_contact_a_new_one_makes_redundant_is_removed():
    settings = settings_with(auto_bracing=False)
    before, _raft, planner = first_pass(settings)
    # Island births are never redundant; any other contact can be.
    exempt = {contact_key(p) for p in before.metrics['density_exempt_positions']}
    existing = next(node.position_mm for key, node in sorted(contacts_of(before).items())
                    if key not in exempt)
    point = (existing[0] + 0.5, existing[1] + 0.3, 6.0)
    after, _raft, report = planner.extend([point])
    assert report['consistent'] and report['removed_superfluous'] == 1
    assert np.allclose(report['removed_positions'], [existing], atol=1e-3)
    contacts = contacts_of(after)
    assert contact_key(existing) not in contacts and contact_key(point) in contacts
    assert after.metrics['contacts_requested'] == before.metrics['contacts_requested']
    assert report['supports_moved'] == 0
    assert_untouched(before, after, {contact_key(existing)})


def test_a_known_contact_is_not_added_twice():
    settings = settings_with(auto_bracing=False)
    before, _raft, planner = first_pass(settings)
    existing = next(iter(contacts_of(before).values())).position_mm
    after, _raft, report = planner.extend([existing])
    assert report['duplicates'] == 1 and report['contacts_added'] == 0
    assert after.metrics['contacts_requested'] == before.metrics['contacts_requested']


def guard_run(settings, incremental):
    model = prepare_model(geometry.manifold_triangles(cones()).astype(np.float32), settings)
    bounds = geometry.triangle_bounds(model.triangles)
    field = build_column_field(model.triangles, bounds, settings)
    planners = []

    def replan(extra):
        planners.clear()
        return plan_supports(model.triangles, bounds, settings, field=field, extra_contacts=extra,
                             correction_contacts=extra,
                             planner_out=planners if incremental else None)

    def extend(new):
        return planners[-1].extend(new)
    return route_without_islands(model, settings, replan=replan, max_passes=6,
                                 extend=extend if incremental else None)


@pytest.mark.parametrize('variant', ['default', 'mars5_last_resort'])
def test_incremental_passes_leave_no_more_islands_than_full_routing(variant):
    base = {'process': {'layer_height_mm': 0.05}}
    settings = resolve_settings(overrides=base)
    if variant != 'default':
        settings = apply_preset(settings, 'chitubox-mars5')
        settings = resolve_settings(overrides={**settings, 'support': {**settings['support'],
                                                                       **LAST_RESORT}})
    full = guard_run(settings, incremental=False)
    incremental = guard_run(settings, incremental=True)
    # The scene needs at least one correction pass.
    assert full['passes'][0]['contacts_added'] > 0
    assert incremental['routing']['incremental_routings'] >= 1
    assert incremental['routing']['fallbacks'] == []
    assert full['routing']['mode'] == 'full' and full['routing']['incremental_routings'] == 0
    assert incremental['islands_remaining'] <= full['islands_remaining']
    full_metrics, metrics = full['plan'].metrics, incremental['plan'].metrics
    assert abs(metrics['contacts_requested'] - full_metrics['contacts_requested']) <= 3
    assert metrics['routing']['model_anchor'] <= full_metrics['routing']['model_anchor'] + 2
    assert metrics['contacts_failed'] <= full_metrics['contacts_failed'] + 1
    for record in incremental['passes'][1:]:
        if record.get('routing'):
            assert record['routing']['mode'] == 'incremental'
            assert record['routing']['seconds'] >= 0


def test_an_inconsistent_router_falls_back_to_a_full_routing(monkeypatch):
    calls = []

    def replan(extra):
        calls.append(list(extra))
        return SimpleNamespace(solids=[], metrics={}), None

    def extend(new):
        return SimpleNamespace(solids=[], metrics={}), None, {'consistent': False,
                                                              'problems': ['made up']}

    scans = iter([[(1.0, 2.0, 3.0)], [(4.0, 5.0, 6.0)], []])

    def fake_scan(union, settings, **kwargs):
        positions = next(scans)
        return {'scan': 'full', 'islands': len(positions), 'positions': positions}

    monkeypatch.setattr(island_guard, 'scan_assembly_islands', fake_scan)
    monkeypatch.setattr(island_guard, 'assemble',
                        lambda *args, **kwargs: SimpleNamespace(bounds=[[0, 0, 0], [1, 1, 60]]))
    result = route_without_islands(SimpleNamespace(), resolve_settings(), replan=replan,
                                   max_passes=3, extend=extend)
    assert len(calls) == 2 and calls[-1] == [(1.0, 2.0, 3.0)]
    second = result['passes'][1]['routing']
    assert second['mode'] == 'full' and second['fallback'].startswith('inconsistent: made up')
    assert result['routing']['fallbacks'] == ['inconsistent: made up']
    assert result['routing']['full_routings'] == 2


def test_the_setting_is_validated_and_documented():
    assert resolve_settings()['support']['island_incremental'] is True
    assert resolve_settings(overrides={'support': {'island_incremental': False}})[
        'support']['island_incremental'] is False
    from voxelmill.contracts import VoxelMillError
    with pytest.raises(VoxelMillError):
        resolve_settings(overrides={'support': {'island_incremental': 'yes'}})
    assert '`island_incremental=true`' in (ROOT / 'docs' / 'configuration.md').read_text()


def test_a_killed_capsule_is_gone_from_queries_and_iteration():
    index = CapsuleIndex(1.0)
    index.add((0, 0, 0), (0, 0, 1), 0.2)
    index.add((5, 0, 0), (5, 0, 1), 0.2)
    kill_capsule(index, 0)
    assert len(index) == 2
    assert [tuple(c[0]) for c in index] == [(5.0, 0.0, 0.0)]
    assert index.near(np.array([[0.0, 0.0, 0.5]]), 0.5) == []


def test_prepare_adds_island_contacts_without_routing_the_plate_again(tmp_path):
    from voxelmill.mesh import write_stl
    from voxelmill.pipeline import prepare
    source = tmp_path / 'cones.stl'
    write_stl(source, geometry.manifold_triangles(cones()).astype(np.float32))
    overrides = {'process': {'layer_height_mm': 0.05},
                 'printer': {'pixels': [2000, 1600], 'pixel_pitch_mm': [0.025, 0.025],
                             'build_mm': [50., 40., 100.]}}
    reports = {}
    for incremental in (True, False):
        settings = resolve_settings(overrides={**overrides,
                                               'support': {'island_incremental': incremental}})
        reports[incremental] = prepare(source, settings, output=tmp_path / f'{incremental}.stl',
                                       lift_mm=3.0, max_passes=4, allow_unresolved=True,
                                       drainage=False, track_voids=False)
    routing = reports[True]['islands']['routing']
    assert routing['mode'] == 'incremental' and routing['incremental_routings'] >= 1
    assert routing['full_routings'] == 1 and routing['fallbacks'] == []
    assert reports[False]['islands']['routing']['mode'] == 'full'
    assert reports[False]['islands']['routing']['incremental_routings'] == 0
    searched = [p for p in reports[True]['passes'] if p.get('kind') == 'search']
    assert any((p.get('routing') or {}).get('mode') == 'incremental' for p in searched)
