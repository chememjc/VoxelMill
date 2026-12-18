"""The per-layer intrusion audit and the repair loop (WP-A3).

A support may touch the model only inside the zone of its own contact or
anchor. The audit ANDs the model raster with the support raster on every
layer above the raft, outside the zones, and attributes what is left to the
support graph; prepare then re-routes or drops the offenders and reslices once.
"""
import dataclasses
import json

import manifold3d as m
import numpy as np
import pytest

from voxelmill import _native
from voxelmill import pipeline as P
from voxelmill.assembly import Assembly, PartGroup
from voxelmill.config import resolve_settings
from voxelmill.contracts import SupportEdge, SupportGraph, SupportNode
from voxelmill.geometry import cylinder_between, manifold_triangles
from voxelmill.intrusion import MIN_COMPONENT_PIXELS, audit_assembly, zone_capsules
from voxelmill.mesh import write_stl
from voxelmill.tip_zone import zones_from_graph

COARSE = {'printer': {'pixels': [1000, 800], 'pixel_pitch_mm': [.1, .1],
                      'build_mm': [100., 80., 165.]},
          'process': {'layer_height_mm': 0.1}}


def coarse(**extra):
    overrides = {key: dict(value) for key, value in COARSE.items()}
    for key, value in extra.items():
        overrides.setdefault(key, {}).update(value)
    return resolve_settings(overrides=overrides)


def slab(z0=10.0, size=(10.0, 10.0, 2.0), center=(0.0, 0.0)):
    return m.Manifold.cube(size).translate((center[0] - size[0] / 2, center[1] - size[1] / 2, z0))


def tris(solid):
    return manifold_triangles(solid, np.float32)


def assembly_of(model, supports, settings, raft_top=0.0):
    groups = [PartGroup('model', tris(model), 'accepted_solid')]
    if supports:
        groups.append(PartGroup('supports_and_raft', np.concatenate([tris(s) for s in supports]),
                                'closed_positive'))
    return Assembly(tuple(groups), None, settings, {}, raft_top_mm=raft_top)


def node(name, position, kind, zone=None):
    return SupportNode(name, list(position), kind,
                       details=None if zone is None else {'zone_radius_mm': zone})


def pillar_with_tip(prefix, x, y, contact_z, zone=1.0, pillar_r=0.45, tip_r=0.15):
    """Graph pieces and solids of a plate pillar with a cone tip into a contact."""
    foot, joint, contact = (x, y, 0.0), (x, y, contact_z - 2.0), (x, y, contact_z)
    nodes = [node(f'{prefix}foot', foot, 'foot'), node(f'{prefix}joint', joint, 'junction'),
             node(f'{prefix}contact', contact, 'contact', zone)]
    edges = [SupportEdge(f'{prefix}foot', f'{prefix}joint', pillar_r, 'vertical'),
             SupportEdge(f'{prefix}joint', f'{prefix}contact', tip_r, 'tip')]
    solids = [cylinder_between(foot, joint, pillar_r),
              m.Manifold.cylinder(2.25, 0.4, tip_r, 24).translate(joint)]
    return nodes, edges, solids


# --- native kernel -----------------------------------------------------------

def test_native_zone_disk_and_own_capsule():
    model = np.ones((10, 10), np.uint8)
    support = np.zeros((10, 10), np.uint8)
    support[:, 3:8] = 1
    zone = np.array([[5.0, 5.0, 1.0, 2.0]])
    bare = _native.IntrusionZones(zone)
    starts, ends, rows = bare.runs(model, support, 1.0, 0.0, 0.0, 1.0, 1.0)
    # Row 4 (centre y 4.5): the disk covers columns 3-6, so only 7 is left.
    assert list(zip(starts[rows[4]:rows[5]], ends[rows[4]:rows[5]])) == [(7, 8)]
    assert bare.active(1.0) == 1 and bare.active(3.5) == 0
    # A zone excuses only its own support: a capsule along x = 3.5 owns column 3.
    owned = _native.IntrusionZones(zone, np.array([[3.5, 5, 0, 3.5, 5, 5, .6]]), np.array([0, 1]))
    starts, ends, rows = owned.runs(model, support, 1.0, 0.0, 0.0, 1.0, 1.0)
    assert list(zip(starts[rows[4]:rows[5]], ends[rows[4]:rows[5]])) == [(4, 8)]
    # Row-strided views (a crop of a larger raster) read the same as copies.
    big_model = np.ones((12, 14), np.uint8)
    big_support = np.zeros((12, 14), np.uint8)
    big_support[1:11, 5:10] = 1
    cropped = bare.runs(big_model[1:11, 2:12], big_support[1:11, 2:12], 1.0, 0.0, 0.0, 1.0, 1.0)
    copied = bare.runs(model, support, 1.0, 0.0, 0.0, 1.0, 1.0)
    assert all(np.array_equal(a, b) for a, b in zip(cropped, copied))


# --- the audit ------------------------------------------------------------------

def test_rod_through_slab_away_from_its_tip_is_caught():
    settings = coarse()
    lower = slab(10.0)
    upper = slab(17.0, size=(4.0, 4.0, 2.0), center=(-3.0, 0.0))
    # A pillar standing on the plate climbs through the lower slab to a
    # contact under the upper one: its own tip zone excuses the top, nothing
    # excuses the 2 mm it runs through the lower slab.
    nodes, edges, solids = pillar_with_tip('a', -3.0, 0.0, 17.0, pillar_r=0.6)
    graph = SupportGraph(nodes, edges)
    audit = audit_assembly(assembly_of(lower + upper, solids, settings), graph, settings)
    report = audit.report
    assert report['status'] == 'complete'
    assert report['intrusions'] == 1, report['examples']
    worst = report['worst']
    assert worst['center_mm'][2] == pytest.approx(11.0, abs=0.15)
    assert worst['center_mm'][0] == pytest.approx(-3.0, abs=0.15)
    assert worst['volume_mm3'] == pytest.approx(np.pi * 0.6 ** 2 * 2.0, rel=0.15)
    assert worst['edge'] == ['afoot', 'ajoint', 'vertical']
    assert worst['contacts'] == ['acontact']
    assert report['offenders']['contacts'] == ['acontact']
    assert report['offenders']['edge_kinds'] == {'vertical': 1}
    assert audit.tree_ids() == worst['trees'] and worst['trees']
    assert audit.contact_positions() == [('acontact', (-3.0, 0.0, 17.0))]
    (low, high), = audit.obstacles()
    assert low[2] == pytest.approx(10.0, abs=0.11) and high[2] == pytest.approx(12.0, abs=0.11)


def test_tip_inside_its_own_zone_is_not_caught():
    settings = coarse()
    nodes, edges, solids = pillar_with_tip('a', 3.0, 0.0, 10.0)
    # The cone ends 0.25 mm inside the slab (its penetration).
    graph = SupportGraph(nodes, edges)
    union = assembly_of(slab(10.0), solids, settings)
    assert audit_assembly(union, graph, settings).count == 0
    # The same tip with no zone is caught: the audit is not blind there.
    bare = SupportGraph([dataclasses.replace(n, details={'zone_radius_mm': 0.0}) for n in nodes],
                        edges)
    caught = audit_assembly(union, bare, settings)
    assert caught.count == 1
    assert caught.report['worst']['edge_kinds'] == ['tip']


def test_a_short_gap_pillars_sunk_ends_are_its_own():
    # A pillar standing on a lower slab and holding the upper one (a short
    # gap): a flat-ended cylinder sunk past both its nodes. The rim of each
    # sunk end lies outside a capsule that stops at the node, so the own
    # capsules run the embed depth past contact and anchor nodes.
    settings = coarse(support={'model_anchor_penetration_mm': 0.6})
    embed = 0.6
    foot, contact = (3.0, 0.0, 10.0), (3.0, 0.0, 10.4)
    nodes = [node('foot1', foot, 'model_anchor', 1.1), node('contact1', contact, 'contact', 1.35)]
    edges = [SupportEdge('foot1', 'contact1', 0.4, 'model_anchor')]
    pillar = cylinder_between((3.0, 0.0, 10.0 - embed), (3.0, 0.0, 10.4 + embed), 0.4)
    model = slab(8.0) + slab(10.4)
    audit = audit_assembly(assembly_of(model, [pillar], settings), SupportGraph(nodes, edges),
                           settings)
    assert audit.count == 0
    # A second rod through the lower slab beside it is still caught.
    rod = cylinder_between((-2.0, 0.0, 7.0), (-2.0, 0.0, 10.2), 0.4)
    rod_nodes = [node('rfoot', (-2.0, 0.0, 0.0), 'foot'), node('rtop', (-2.0, 0.0, 10.2), 'junction')]
    rod_edges = [SupportEdge('rfoot', 'rtop', 0.4, 'vertical')]
    graph = SupportGraph(nodes + rod_nodes, edges + rod_edges)
    caught = audit_assembly(assembly_of(model, [pillar, rod], settings), graph, settings)
    assert caught.count == 1
    assert caught.report['worst']['edge_kinds'] == ['vertical']


def test_another_contacts_zone_does_not_excuse_it():
    settings = coarse()
    nodes, edges, solids = pillar_with_tip('a', -3.0, 0.0, 25.0, pillar_r=0.6)
    # A second contact on the slab's underside, 1.5 mm from the rod, whose
    # zone (3 mm) holds the whole crossing. The old audit excused anything
    # near any contact; the zone excuses only its own tip.
    other_nodes, other_edges, other_solids = pillar_with_tip('b', -1.5, 0.0, 10.0, zone=3.0)
    graph = SupportGraph(nodes + other_nodes, edges + other_edges)
    audit = audit_assembly(assembly_of(slab(10.0), solids + other_solids, settings), graph, settings)
    assert audit.count == 1
    worst = audit.report['worst']
    assert worst['contacts'] == ['acontact']
    assert worst['volume_mm3'] == pytest.approx(np.pi * 0.6 ** 2 * 2.0, rel=0.15)
    # Without own capsules the same zone would have excused the crossing.
    zones = zones_from_graph(graph)
    capsules, offsets = zone_capsules(zones, graph, settings['support'], 0.15)
    assert len(capsules) and offsets[-1] == len(capsules)


def test_raft_layers_are_skipped():
    settings = coarse()
    # A part resting in the raft: below the raft top the raft and the part
    # share pixels by design.
    model = slab(0.0, size=(6.0, 6.0, 3.0))
    raft = m.Manifold.cube((20.0, 20.0, 0.6)).translate((-10.0, -10.0, 0.0))
    graph = SupportGraph()
    assert audit_assembly(assembly_of(model, [raft], settings, raft_top=0.6), graph,
                          settings).count == 0
    assert audit_assembly(assembly_of(model, [raft], settings, raft_top=0.0), graph,
                          settings).count == 1


def test_specks_below_the_minimum_are_ignored():
    assert MIN_COMPONENT_PIXELS == 2
    settings = coarse()
    model = slab(10.0)
    # One pixel's worth of support grazing the slab on one layer: a speck
    # around one pixel centre and one layer centre (z 10.45).
    from voxelmill.raster import plate_origin
    x0, y0 = plate_origin(settings['printer'])
    cx = x0 + (round((2.0 - x0) / 0.1) + 0.5) * 0.1
    cy = y0 + (round((2.0 - y0) / 0.1) + 0.5) * 0.1
    speck = m.Manifold.cube((0.06, 0.06, 0.06), True).translate((cx, cy, 10.45))
    audit = audit_assembly(assembly_of(model, [speck], settings), SupportGraph(), settings)
    assert audit.count == 0
    assert audit.report['ignored_components'] == 1


# --- prepare ---------------------------------------------------------------------

@pytest.fixture(scope='module')
def wide_slab(tmp_path_factory):
    path = tmp_path_factory.mktemp('wide') / 'wide.stl'
    write_stl(path, tris(m.Manifold.cube((60.0, 40.0, 1.5)).translate((-30.0, -20.0, 0.0))))
    return path


def test_plate_with_more_than_600_support_solids_is_audited(wide_slab):
    # The raster union (forced by a face limit) has no exact part solid; the
    # 0.7.1 audit returned not_run there and skipped support_overlaps.
    settings = coarse(assembly={'exact_union_max_faces': 1000})
    held = []
    report = P.prepare(wide_slab, settings, max_passes=1, on_run=held.append)
    assert len(held[0].plan.solids) > 600
    assert report['stages']['assembly']['union'] == 'raster'
    validation = report['validation']
    assert validation['checks']['support_collisions'] in ('pass', 'warn')
    audit = validation['metrics']['support_collisions']
    assert audit['status'] == 'complete'
    assert isinstance(audit['intrusions'], int)
    assert 'support_overlaps' in audit and 'support_overlap_examples' in audit
    assert audit['layers_scanned'] > 0 and audit['zones'] > 300
    # The standalone audit (reslice of stored supports) agrees with the tap.
    run = held[0]
    alone = audit_assembly(run.union, run.plan.graph, run.settings)
    assert alone.count == audit['intrusions']
    assert alone.report['layers_scanned'] == audit['layers_scanned']


def _inject_rod(monkeypatch):
    """Wrap plan_supports so the plan gains a rod from a contact's joint up through the part."""
    real = P.plan_supports
    injected = []

    def wrapped(*args, **kwargs):
        plan, raft = real(*args, **kwargs)
        if injected:
            return plan, raft
        graph = plan.graph
        where = {n.id: n for n in graph.nodes}
        tip = next(e for e in graph.edges if e.kind == 'tip' and where[e.end].kind == 'contact')
        joint = where[tip.start].position_mm
        top = [joint[0] + 2.5, joint[1], joint[2] + 4.0]
        rod = cylinder_between(joint, top, 0.3)
        nodes = list(graph.nodes) + [SupportNode('rogue_top', top, 'elbow')]
        edges = list(graph.edges) + [SupportEdge(tip.start, 'rogue_top', 0.3, 'branched')]
        injected.append(tip.end)
        rogue = dataclasses.replace(plan, graph=SupportGraph(nodes, edges, graph.overrides,
                                                             graph.diagnostics),
                                    solids=list(plan.solids) + [rod])
        return rogue, raft
    monkeypatch.setattr(P, 'plan_supports', wrapped)
    return injected


@pytest.fixture(scope='module')
def floating_slab(tmp_path_factory):
    path = tmp_path_factory.mktemp('float') / 'slab.stl'
    write_stl(path, tris(m.Manifold.cube((12.0, 8.0, 2.0)).translate((-6.0, -4.0, 0.0))))
    return path


@pytest.mark.parametrize('variant', ['kept', 'rebuilt', 'drop_trees'])
def test_repair_loop_reroutes_or_drops_and_the_reaudit_is_clean(floating_slab, monkeypatch, variant):
    injected = _inject_rod(monkeypatch)
    method = 'drop_trees' if variant == 'drop_trees' else 'reroute'
    if variant != 'kept':
        # No planner kept (as when memory is short): routed again, or dropped.
        monkeypatch.setattr(P, '_keep_planner', lambda run, planners, field: None)
    if variant == 'drop_trees':
        monkeypatch.setattr(P, '_rebuild_planner', lambda run: None)
    stages = []
    report = P.prepare(floating_slab, coarse(), max_passes=1,
                       checkpoint=lambda stage, **info: stages.append(stage))
    assert injected
    audit = report['validation']['metrics']['support_collisions']
    repair = audit['repair']
    assert repair['attempted'] and repair['method'] == method
    assert repair['intrusions_before'] >= 1
    assert injected[0] in repair['offending_contacts']
    assert repair['remaining'] == 0 and audit['intrusions'] == 0
    if method == 'reroute':
        assert repair['rerouted'] or repair['dropped']
        assert repair['planner']['source'] == variant
    else:
        assert repair['dropped_trees']
    codes = {d['code'] for d in report['validation']['diagnostics']}
    assert 'support_intrusion_repaired' in codes and 'support_model_intrusion' not in codes
    assert report['stages']['intrusion_repair'] is repair or report['stages']['intrusion_repair'] == repair
    assert stages.count('reslice') == 2 and 'repair' in stages
    assert stages.index('repair') < len(stages) - 1 - stages[::-1].index('reslice')


def test_repair_off_reports_the_intrusion(floating_slab, monkeypatch):
    _inject_rod(monkeypatch)
    report = P.prepare(floating_slab, coarse(support={'intrusion_repair': False}), max_passes=1)
    audit = report['validation']['metrics']['support_collisions']
    assert audit['intrusions'] >= 1
    assert audit['repair']['attempted'] is False
    assert 'intrusion_repair is off' in audit['repair']['reason']
    assert report['validation']['checks']['support_collisions'] == 'warn'
    finding = next(d for d in report['validation']['diagnostics']
                   if d['code'] == 'support_model_intrusion')
    assert finding['details']['offenders']['contacts']


def test_checkpoints_run_before_each_risky_stage(floating_slab, tmp_path):
    stages = []
    P.prepare(floating_slab, coarse(), max_passes=1, output=tmp_path / 'out.stl',
              checkpoint=lambda stage, **info: stages.append(stage))
    assert stages[:3] == ['routing', 'island_guard', 'reslice']
    assert stages[-1] == 'export'


def test_partial_report_is_written_before_an_injected_failure(floating_slab, tmp_path,
                                                              monkeypatch):
    from voxelmill.cli import main
    monkeypatch.setenv('VOXELMILL_TEST_HOOKS', '1')
    monkeypatch.setenv('VOXELMILL_TEST_FAIL_STAGE', 'reslice')
    report = tmp_path / 'report.json'
    code = main(['prepare', str(floating_slab), '--output', str(tmp_path / 'out.stl'),
                 '--report', str(report), '--max-passes', '1'])
    assert code == 3
    partial = json.loads((tmp_path / 'report.json.partial.json').read_text())
    assert partial['status'] == 'failed'
    assert partial['stage'] == 'reslice'
    assert partial['error']['code'] == 'test_hook'
    names = [entry['stage'] for entry in partial['stages']]
    assert names.index('routing') < names.index('reslice')
    assert not report.exists()


def test_the_kept_planner_estimate_counts_the_triangle_index_not_the_model():
    """The column field references the model's triangles for the exact
    clearance tests; the run holds them anyway, so the retained-planner
    estimate counts only the index the field builds from them."""
    from voxelmill.supports import build_column_field, triangle_index
    from voxelmill import geometry
    triangles = manifold_triangles(m.Manifold.cube((4, 4, 4)).translate((0, 0, 2))).astype(np.float32)
    settings = resolve_settings(None)
    field = build_column_field(triangles, geometry.triangle_bounds(triangles), settings)
    assert field.triangles is not None
    bare = P._field_bytes(field)
    owned = sum(int(v.nbytes) for k, v in vars(field).items()
                if isinstance(v, np.ndarray) and k != 'triangles')
    assert bare == owned
    index = triangle_index(field)
    assert P._field_bytes(field) == bare + index.ids.nbytes + index.ptr.nbytes
