"""Native bracing kernels equal their Python reference bit for bit (0.7.1).

``voxelmill.kernels`` holds a numpy/Python reference beside each native kernel
of ``native/supports_kernels.cpp``. These tests compare the two on randomized
and edge-case inputs by raw bytes, then run the brace search end to end on both
paths. They are skipped when the extension predates the kernels.
"""
import math
from types import SimpleNamespace

import numpy as np
import pytest

from voxelmill import kernels, supports
from voxelmill.config import resolve_settings
from voxelmill.contracts import SupportEdge, SupportGraph, SupportNode

pytestmark = pytest.mark.skipif(not kernels.native_available(), reason='native kernels not built')


def _same(a, b):
    a, b = np.asarray(a), np.asarray(b)
    return a.shape == b.shape and a.dtype == b.dtype and a.tobytes() == b.tobytes()


def _field(rng, width, height, layers, density):
    ptr, lo, hi = [0], [], []
    for _ in range(width * height):
        if rng.random() < density:
            cuts = np.sort(rng.integers(0, layers + 1, size=2 * rng.integers(1, 4)))
            cuts = np.unique(cuts)
            cuts = cuts[:len(cuts) // 2 * 2]
            lo.extend(cuts[0::2].tolist())
            hi.extend(cuts[1::2].tolist())
        ptr.append(len(lo))
    return (np.array(ptr, dtype=np.int64), np.array(lo, dtype=np.int32), np.array(hi, dtype=np.int32))


def _scan_args(rng, field, want_hits, vertical=False):
    width, height = 40, 30
    ptr, lo, hi = field
    x0, y0, dx, dy = rng.uniform(-5, 5), rng.uniform(-5, 5), rng.uniform(.05, .6), rng.uniform(.05, .6)
    z0, dz = rng.uniform(0, 1), rng.uniform(.03, .2)
    a = np.array([x0 + rng.uniform(0, width * dx), y0 + rng.uniform(0, height * dy), rng.uniform(0, 8)])
    b = a.copy() if vertical else np.array([x0 + rng.uniform(-1, width * dx + 1),
                                            y0 + rng.uniform(-1, height * dy + 1), rng.uniform(0, 8)])
    if vertical:
        b[2] = rng.uniform(0, 8)
    reach = float(rng.uniform(.1, 1.2)) + float(rng.uniform(0, .3))
    hdiag = math.hypot(dx, dy) / 2
    allowance = reach + hdiag
    direction = b[:2] - a[:2]
    return (ptr, lo, hi, x0, y0, dx, dy, width, height, z0, dz, a, b, reach, reach ** 2, allowance,
            allowance ** 2, hdiag, float(direction @ direction), want_hits)


@pytest.mark.parametrize('seed', range(12))
@pytest.mark.parametrize('want_hits', [False, True])
def test_brace_clear_scan_matches_reference(seed, want_hits):
    rng = np.random.default_rng(seed)
    field = _field(rng, 40, 30, 80, density=float(rng.choice([.02, .2, .7])))
    seen = set()
    for call in range(40):
        args = _scan_args(rng, field, want_hits, vertical=call % 5 == 0)
        got = kernels.brace_clear_scan(*args)
        want = kernels.brace_clear_scan_python(*args)
        assert got[0] == want[0]
        for x, y in zip(got[1:], want[1:]):
            assert _same(x, y)
        seen.add(got[0])


def test_brace_clear_scan_sees_both_outcomes():
    seen = set()
    for seed in range(12):
        rng = np.random.default_rng(seed)
        field = _field(rng, 40, 30, 80, density=float(rng.choice([.02, .2, .7])))
        for call in range(40):
            seen.add(kernels.brace_clear_scan(*_scan_args(rng, field, True, vertical=call % 5 == 0))[0])
    assert seen == {0, 2}


def test_brace_clear_scan_edge_cases():
    ptr = np.zeros(1201, dtype=np.int64)
    lo = hi = np.empty(0, dtype=np.int32)
    # A strut entirely outside the grid, a zero-length strut, and an empty field.
    for start, end in (([100., 100., 1.], [101., 101., 2.]), ([1., 1., 1.], [1., 1., 1.]),
                       ([-50., 0., 0.], [-40., 0., 5.])):
        a, b = np.array(start), np.array(end)
        direction = b[:2] - a[:2]
        args = (ptr, lo, hi, 0., 0., .1, .1, 40, 30, 0., .05, a, b, .5, .25, .6, .36, .05,
                float(direction @ direction), True)
        got = kernels.brace_clear_scan(*args)
        want = kernels.brace_clear_scan_python(*args)
        assert got[0] == want[0] == 0
        assert all(_same(x, y) for x, y in zip(got[1:], want[1:]))


def _store(rng, count, owners_max=3):
    store = kernels.SegmentStore()
    for _ in range(count):
        start = rng.uniform(-10, 10, size=3)
        end = start + rng.uniform(-6, 6, size=3)
        owners = {int(v) for v in rng.integers(0, 12, size=rng.integers(1, owners_max + 1))}
        store.append({'start': start, 'end': end, 'edge': SimpleNamespace(radius_mm=float(rng.uniform(.1, .6))),
                      'owners': owners})
    return store


def test_segment_store_mirrors_the_list_through_appends_and_pops():
    rng = np.random.default_rng(0)
    store = _store(rng, 700)  # crosses the initial capacity twice
    for _ in range(200):
        index = store.index_of(store[int(rng.integers(0, len(store)))])
        removed = store.pop(index)
        assert id(removed) not in {id(item) for item in store}
        store.append({'start': rng.uniform(-3, 3, size=3), 'end': rng.uniform(-3, 3, size=3),
                      'edge': SimpleNamespace(radius_mm=.25), 'owners': {int(rng.integers(0, 12)), 40}})
    n = len(store)
    assert _same(store.starts[:n], np.array([s['start'] for s in store]))
    assert _same(store.ends[:n], np.array([s['end'] for s in store]))
    assert _same(store.radii, np.array([s['edge'].radius_mm for s in store]))
    for i, segment in enumerate(store):
        got = set(store.owner_flat[store.owner_ptr[i]:store.owner_ptr[i + 1]].tolist())
        assert got == segment['owners']
        assert store.index_of(segment) == i


@pytest.mark.parametrize('seed', range(8))
def test_cone_candidates_match_reference(seed):
    rng = np.random.default_rng(100 + seed)
    store = _store(rng, int(rng.integers(1, 400)))
    for _ in range(25):
        origin = rng.uniform(-6, 6, size=3)
        origin[2] += 6
        args = (store.starts, store.ends, store.owner_ptr, store.owner_flat, len(store),
                int(rng.integers(0, 12)), origin, float(math.tan(math.radians(rng.uniform(20, 70)))),
                float(rng.uniform(1, 15)))
        got = kernels.cone_candidates(*args)
        want = kernels.cone_candidates_python(*args)
        assert all(_same(x, y) for x, y in zip(got, want))


def test_cone_candidates_degenerate_segments():
    store = kernels.SegmentStore()
    # Vertical, horizontal, zero-length and on-the-cone segments.
    rows = [([0., 0., 0.], [0., 0., 10.]), ([-3., 0., 2.], [3., 0., 2.]), ([1., 1., 1.], [1., 1., 1.]),
            ([3., 0., 0.], [3., 0., 20.]), ([0., 0., 5.], [4., 0., 1.])]
    for start, end in rows:
        store.append({'start': np.array(start), 'end': np.array(end),
                      'edge': SimpleNamespace(radius_mm=.3), 'owners': {1}})
    origin = np.array([0., 0., 10.])
    args = (store.starts, store.ends, store.owner_ptr, store.owner_flat, len(store), 7, origin, 1.0, 12.)
    got = kernels.cone_candidates(*args)
    want = kernels.cone_candidates_python(*args)
    assert len(got[0]) > 0
    assert all(_same(x, y) for x, y in zip(got, want))


@pytest.mark.parametrize('seed', range(8))
def test_cone_crossing_matches_reference(seed):
    rng = np.random.default_rng(200 + seed)
    store = _store(rng, int(rng.integers(1, 300)))
    outcomes = set()
    for _ in range(40):
        apex = rng.uniform(-6, 6, size=3)
        apex[2] += 8
        target = apex + np.array([rng.uniform(-6, 6), rng.uniform(-6, 6), -rng.uniform(2, 14)])
        direction = (target - apex) / np.linalg.norm(target - apex)
        # Aim at a real cone point half of the time so both outcomes occur.
        if rng.random() < .5:
            tangent = 1.0
            for i in range(len(store)):
                points = kernels.cone_points_python(apex, store.starts[i], store.ends[i], tangent)
                if points:
                    point = np.array(points[0])
                    direction = (point - apex) / np.linalg.norm(point - apex)
                    target = point + direction * 2
                    break
        skip = np.array([int(v) for v in rng.integers(0, 12, size=2)], dtype=np.int64)
        limit = float(np.linalg.norm(target - apex))
        args = (store.starts, store.ends, store.owner_ptr, store.owner_flat, len(store), skip, apex,
                1.0, limit, direction)
        got = kernels.cone_crossing(*args)
        assert got == kernels.cone_crossing_python(*args)
        outcomes.add(got)
    assert outcomes <= {True, False}


def test_owners_disjoint_matches_reference():
    rng = np.random.default_rng(5)
    store = _store(rng, 500)
    for skip in ([], [3], [1, 5, 9], list(range(12))):
        args = (store.owner_ptr, store.owner_flat, len(store), np.array(skip, dtype=np.int64))
        assert _same(kernels.owners_disjoint(*args), kernels.owners_disjoint_python(*args))


def _lattice(count=5, spacing=3.0):
    settings = resolve_settings(overrides={'support': {'base_type': 'none', 'brace_pattern': 'x'}})
    graph = SupportGraph()
    index = 0
    for row in range(count):
        for col in range(count):
            x, y = spacing * col - 6.0, spacing * row - 6.0
            height = 18.0 + 0.7 * ((row * 3 + col) % 4)
            graph.nodes.extend([SupportNode(f'f{index}', [x, y, 0.], 'foot'),
                                SupportNode(f'j{index}', [x, y, height], 'junction')])
            graph.edges.append(SupportEdge(f'f{index}', f'j{index}', .45))
            index += 1
    return settings, graph


def _brace_result(monkeypatch, native, pattern):
    monkeypatch.setattr(kernels, 'USE_NATIVE', native)
    settings, graph = _lattice()
    settings['support']['brace_pattern'] = pattern
    evidence, solids = {}, []
    added = supports._brace([], settings, solids, graph=graph, evidence=evidence)
    edges = [(e.start, e.end, e.radius_mm, e.kind) for e in graph.edges]
    nodes = [(n.id, tuple(n.position_mm), n.kind) for n in graph.nodes]
    return added, dict(evidence), edges, nodes, len(solids)


@pytest.mark.parametrize('pattern', ['single', 'alternating', 'x'])
def test_brace_search_is_identical_native_and_python(monkeypatch, pattern):
    native = _brace_result(monkeypatch, True, pattern)
    python = _brace_result(monkeypatch, False, pattern)
    assert native[0] > 0
    assert native == python
