"""Record the mechanical support baseline that ``tests/test_mechanical_regression.py`` checks.

Run ``.venv/bin/python scripts/record_mechanical_baseline.py`` only for an intentional change
to mechanical support output, and say why in the commit message. The summary function lives
here so the recorder and the test cannot drift apart.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import manifold3d as m
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'tests' / 'data' / 'mechanical_baseline.json'
SHAPES = ROOT / 'fixtures' / 'shapes'
WORKERS = 2
LIFT_MM = 5.0
FIXTURES = ('overhang_bracket', 'stepped_pyramid', 'cone')


def _placed(solid):
    from voxelmill.geometry import manifold_triangles
    triangles = manifold_triangles(solid).astype(np.float32)
    flat = triangles.reshape(-1, 3)
    return triangles, np.stack((flat.min(axis=0), flat.max(axis=0)))


def _fixture(name):
    from voxelmill.mesh import read_stl
    with read_stl(SHAPES / f'{name}.stl') as mesh:
        triangles = np.array(mesh.triangles, dtype=np.float32)
    triangles[..., 2] += LIFT_MM
    flat = triangles.reshape(-1, 3)
    return triangles, np.stack((flat.min(axis=0), flat.max(axis=0)))


def _slabs(gap):
    lower = m.Manifold.cube((10, 10, 3), True).translate((0, 0, 1.5))
    upper = m.Manifold.cube((10, 10, 3), True).translate((0, 0, 3 + gap + 1.5))
    return lower + upper


def _pedestal():
    return (m.Manifold.cube((10, 10, 8), True).translate((0, 0, 4))
            + m.Manifold.cube((20, 20, 2), True).translate((0, 0, 15)))


def scenes():
    """Name -> callable returning ``(triangles, bounds)``."""
    table = {name: (lambda n=name: _fixture(n)) for name in FIXTURES}
    table['slabs_gap1'] = lambda: _placed(_slabs(1.0))
    table['pedestal'] = lambda: _placed(_pedestal())
    table['sphere_on_stilts'] = lambda: _placed(m.Manifold.sphere(6, 64).translate((0, 0, 11)))
    return table


def variants():
    """Name -> support overrides. ``chitubox-mars5`` is applied as a preset."""
    return {'default': None, 'mars5': 'chitubox-mars5'}


def _settings(variant, extra):
    from voxelmill.config import resolve_settings
    from voxelmill.presets import apply_preset
    settings = resolve_settings(overrides={'resources': {'workers': WORKERS}})
    if variant:
        settings = apply_preset(settings, variant)
    if extra:
        settings = resolve_settings(overrides={**settings, 'support': {**settings['support'], **extra}})
    return settings


#: Cases that must produce model anchors, so routing-rule changes are caught.
ANCHOR_EXTRA = {'allow_part_to_part': True, 'part_to_part_avoidance': 0.0}


def cases():
    """(case id, scene, variant, extra support overrides)."""
    out = []
    for scene in scenes():
        for label, variant in variants().items():
            out.append((f'{scene}:{label}', scene, variant, None))
    for scene in ('pedestal',):
        for label, variant in variants().items():
            out.append((f'{scene}:{label}:part_to_part', scene, variant, ANCHOR_EXTRA))
    return out


def _digest(rows):
    return hashlib.sha256(json.dumps(rows, separators=(',', ':')).encode()).hexdigest()


def summarize(plan, raft):
    nodes = sorted([round(float(c), 4) + 0.0 for c in n.position_mm] + [n.kind] for n in plan.graph.nodes)
    ids = {n.id: [round(float(c), 4) + 0.0 for c in n.position_mm] for n in plan.graph.nodes}
    edges = sorted([e.kind, round(float(e.radius_mm), 4) + 0.0] + sorted([ids[e.start], ids[e.end]])
                   for e in plan.graph.edges)
    routing = plan.metrics['routing']
    summary = {
        'routing': {'vertical': int(routing.get('vertical', 0)), 'branched': int(routing.get('branched', 0)),
                    'model_anchor': int(routing.get('model_anchor', 0)),
                    'unroutable': int(plan.metrics['contacts_failed'])},
        'contacts': int(plan.metrics['contacts_requested']),
        'nodes_by_kind': {},
        'edges_by_kind': {},
        'graph_sha256': _digest({'nodes': nodes, 'edges': edges}),
        'raft_bbox': None,
    }
    for n in plan.graph.nodes:
        summary['nodes_by_kind'][n.kind] = summary['nodes_by_kind'].get(n.kind, 0) + 1
    for e in plan.graph.edges:
        summary['edges_by_kind'][e.kind] = summary['edges_by_kind'].get(e.kind, 0) + 1
    summary['nodes_by_kind'] = dict(sorted(summary['nodes_by_kind'].items()))
    summary['edges_by_kind'] = dict(sorted(summary['edges_by_kind'].items()))
    if raft is not None:
        summary['raft_bbox'] = [round(float(v), 3) + 0.0 for v in raft.bounding_box()]
    return summary


def compute_case(scene, variant, extra):
    from voxelmill.supports import plan_supports
    triangles, bounds = scenes()[scene]()
    plan, raft = plan_supports(triangles, bounds, _settings(variant, extra))
    return summarize(plan, raft)


def compute_all():
    return {case_id: compute_case(scene, variant, extra) for case_id, scene, variant, extra in cases()}


def main():
    result = compute_all()
    DATA.parent.mkdir(parents=True, exist_ok=True)
    DATA.write_text(json.dumps(result, indent=1, sort_keys=True) + '\n')
    print(f'wrote {DATA} ({len(result)} cases)')


if __name__ == '__main__':
    sys.path.insert(0, str(ROOT / 'src'))
    main()
