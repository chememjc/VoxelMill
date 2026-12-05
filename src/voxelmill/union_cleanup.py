"""Post-union removal of zero-volume folds (VM-096).

The exact union is valid in float64, but where a brace or tip grazes a surface
it leaves faces separated by 1e-11 to 1e-6 mm. The STL stores float32, whose
step is 4 to 8 nm at plate coordinates, so those faces land on top of each
other: zero-area triangles, coplanar sheets of opposite orientation, edges
shared by four triangles, and triangles that cross. The strict importer
(``inspect``, or ``prepare`` of our own output) rejects every one of them.

A *fold* here means what the strict re-import counts, on the float32 triangles
that would be written:

* a zero-area triangle (cross product exactly zero, or a repeated vertex),
* an edge that is not shared by exactly two triangles of opposite direction
  (boundary and non-manifold edges), zero-area triangles excluded,
* a pair of triangles that intersect other than along shared sub-faces
  (``_native.inspect_intersections``, exact predicates).

Detection is exact and global: one hash weld of the float32 vertices, one edge
sort, and the same exact intersection scan the importer runs, tiled by space so
it can name the triangles involved (the scan reports only the first 100 pairs
per call). That is 5 to 6 microseconds per triangle, a few minutes for a 24 M
face union. The cleanup never calls ``Manifold.simplify`` (two to four times
the union, 12 GiB at 10 M faces), and a union with no fold comes back as the
same object.

Repair is local, on the triangle arrays. Every fold seeds a region: the
triangles that share a vertex with it. Two operators run per region, from the
smallest tolerance up a schedule to ``max_collapse_mm``:

* *collapse*: collinear zero-area triangles are removed by flipping their long
  edge (nothing moves), then the vertices of the fold triangles are clustered
  through edges shorter than the tolerance and each cluster collapses onto one
  of its own vertices (a float32 coordinate that already exists);
* *sheets*: coplanar triangles of opposite orientation that cross each other
  (a closed slit or a plate thinner than float32) are removed and the rim
  vertices within the tolerance of each other are merged, which zips the two
  walls together.

Triangles that become degenerate disappear and coincident triangles of
opposite orientation cancel. A repair is accepted only if every edge it
touches is shared by exactly two triangles of opposite direction, no surviving
triangle flipped, and the new triangles cross nothing around them. A region no
operator resolves is left as it was and counted in the report; a pass that
resolved something is followed by a new scan.
"""
from __future__ import annotations

import os
import time
from collections import Counter

import numpy as np

#: Edges shorter than this are collapsed first. Far below one voxel and below
#: float32 resolution at plate coordinates, so no printed feature can change.
COLLAPSE_MM = 1e-5
#: Largest edge a cluster may collapse, the top of the tolerance schedule.
MAX_COLLAPSE_MM = 0.05
_SCHEDULE = (COLLAPSE_MM, 1e-4, 1e-3, 5e-3, 2e-2, 5e-2, 1e-1, 2e-1)
_MAX_VOLUME_DRIFT = 1e-6
_CHUNK = 1 << 20
_CELLS = (0.25, 2.0, 16.0)
_MAX_CELLS = 4096
_PLANE_MM = 0.05
_LEAF = 1 << 14
_EXAMPLE_CAP = 100
_PASSES = 10
_OFFSET = 1 << 20
_SPAN = 1 << 21


def _arrays(solid):
    """``(float32-snapped vertices, int64 triangle rows, exact float64 vertices)``."""
    mesh = solid.to_mesh64()
    exact = np.asarray(mesh.vert_properties)[:, :3]
    return exact.astype(np.float32).astype(np.float64), np.asarray(mesh.tri_verts).astype(np.int64), exact


def _weld(vertices, faces):
    """Merge vertices with the same float32 coordinates, as the STL re-import does."""
    v32 = vertices.astype(np.float32) + np.float32(0)
    bits = v32.view(np.uint32).astype(np.uint64)
    h = (bits[:, 0] * np.uint64(0x9E3779B97F4A7C15)) ^ (bits[:, 1] * np.uint64(0xC2B2AE3D27D4EB4F)) \
        ^ (bits[:, 2] * np.uint64(0x165667B19E3779F9))
    order = np.argsort(h, kind='stable')
    hs = h[order]
    sv = v32[order]
    same = (hs[1:] == hs[:-1]) & np.all(sv[1:] == sv[:-1], axis=1)
    if not same.any():
        return faces, 0
    start = np.concatenate([[True], ~same])
    group = np.cumsum(start) - 1
    remap = np.empty(len(vertices), dtype=np.int64)
    remap[order] = order[start][group]
    return remap[faces], int(same.sum())


def _zero_mask(vertices, faces):
    """Triangles with a repeated vertex or an exactly zero cross product, chunked."""
    zero = np.zeros(len(faces), dtype=bool)
    for start in range(0, len(faces), _CHUNK):
        rows = faces[start:start + _CHUNK]
        t = vertices[rows]
        cross = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
        zero[start:start + _CHUNK] = np.all(cross == 0, axis=1) | (rows[:, 0] == rows[:, 1]) \
            | (rows[:, 1] == rows[:, 2]) | (rows[:, 0] == rows[:, 2])
    return zero


def _boxes(vertices, faces):
    low = np.empty((len(faces), 3), dtype=np.float32)
    high = np.empty((len(faces), 3), dtype=np.float32)
    for start in range(0, len(faces), _CHUNK):
        t = vertices[faces[start:start + _CHUNK]]
        low[start:start + _CHUNK] = t.min(axis=1)
        high[start:start + _CHUNK] = t.max(axis=1)
    return low, high


def _bad_edge_triangles(faces, ids, vertex_count):
    """Triangles with an edge not shared by exactly two triangles of opposite direction."""
    rows = faces[ids]
    if not len(rows):
        return np.empty(0, dtype=np.int64)
    pairs = np.stack([rows[:, [0, 1]], rows[:, [1, 2]], rows[:, [2, 0]]], axis=1).reshape(-1, 2)
    low, high = pairs.min(axis=1), pairs.max(axis=1)
    undirected = low * np.int64(vertex_count) + high
    keys = (undirected.astype(np.uint64) << np.uint64(1)) | (pairs[:, 0] > pairs[:, 1]).astype(np.uint64)
    keys.sort()
    undirected_sorted = keys >> np.uint64(1)
    direction = (keys & np.uint64(1)).astype(np.int64)
    del keys
    boundary = np.flatnonzero(np.concatenate([[True], undirected_sorted[1:] != undirected_sorted[:-1], [True]]))
    sizes = np.diff(boundary)
    ones = np.add.reduceat(direction, boundary[:-1])
    bad_group = ~((sizes == 2) & (ones == 1))
    if not bad_group.any():
        return np.empty(0, dtype=np.int64)
    bad_keys = undirected_sorted[boundary[:-1][bad_group]].astype(np.int64)
    hit = np.isin(undirected, bad_keys)
    return np.unique(np.repeat(ids, 3)[hit])


class _Index:
    """Multi-level cell index of triangle boxes.

    A triangle goes to the first level whose cell is at least its largest box
    side, keyed by its box centre, so a query reads a few cells per level rather
    than every long triangle. Triangles changed by a repair are kept in a list
    that every query tests directly.
    """

    def __init__(self, vertices, faces, usable, low, high):
        self.vertices, self.faces = vertices, faces
        self.low, self.high = low, high
        side = (self.high - self.low).max(axis=1)
        self.levels = []
        remaining = usable.copy()
        for cell in _CELLS:
            ids = np.flatnonzero(remaining & (side <= cell))
            remaining[ids] = False
            centre = (self.low[ids].astype(np.float64) + self.high[ids]) / 2
            keys = self._key(np.floor(centre / cell).astype(np.int64))
            order = np.argsort(keys, kind='stable')
            self.levels.append((cell, keys[order], ids[order]))
        self.huge = np.flatnonzero(remaining)
        self.changed = set()

    @staticmethod
    def _key(cells):
        c = cells + _OFFSET
        return (c[..., 0] * _SPAN + c[..., 1]) * _SPAN + c[..., 2]

    def refresh(self, ids):
        t = self.vertices[self.faces[ids]]
        self.low[ids] = t.min(axis=1)
        self.high[ids] = t.max(axis=1)
        self.changed.update(int(i) for i in ids)

    def query_many(self, ids, margin):
        """Triangles whose box may overlap the box of any triangle in ``ids``, grown by ``margin``."""
        ids = np.asarray(ids)
        return self._gather(self.low[ids].astype(np.float64) - margin,
                            self.high[ids].astype(np.float64) + margin)

    def _gather(self, low, high):
        pieces = []
        for cell, keys, members in self.levels:
            a = np.floor((low - cell / 2) / cell).astype(np.int64)
            b = np.floor((high + cell / 2) / cell).astype(np.int64)
            extent = b - a + 1
            count = extent.prod(axis=1)
            narrow = count <= _MAX_CELLS
            n = int(narrow.sum())
            if n:
                e, base, c = extent[narrow], a[narrow], count[narrow]
                owner = np.repeat(np.arange(n), c)
                within = np.arange(int(c.sum())) - np.repeat(np.cumsum(c) - c, c)
                ex, ey = e[owner, 0], e[owner, 1]
                cells = base[owner] + np.stack([within % ex, (within // ex) % ey, within // (ex * ey)], axis=1)
                wanted = np.unique(self._key(cells))
                left = np.searchsorted(keys, wanted, 'left')
                length = np.searchsorted(keys, wanted, 'right') - left
                total = int(length.sum())
                if total:
                    start = np.repeat(left - (np.cumsum(length) - length), length)
                    pieces.append(members[start + np.arange(total)])
            for k in np.flatnonzero(~narrow):
                # A box spanning thousands of cells: test this level's boxes directly.
                hit = (self.low[members] <= high[k]).all(axis=1) & (self.high[members] >= low[k]).all(axis=1)
                pieces.append(members[hit])
        pieces.append(np.concatenate([self.huge, np.fromiter(self.changed, dtype=np.int64,
                                                             count=len(self.changed))]))
        found = np.unique(np.concatenate(pieces))
        # The whole group first, then each triangle's own box.
        group = (self.low[found] <= high.max(axis=0)).all(axis=1) & (self.high[found] >= low.min(axis=0)).all(axis=1)
        found = found[group]
        keep = np.zeros(len(found), dtype=bool)
        for start in range(0, len(found), 512):
            block = found[start:start + 512]
            near = (self.low[block][:, None, :] <= high[None]).all(axis=2) \
                & (self.high[block][:, None, :] >= low[None]).all(axis=2)
            keep[start:start + 512] = near.any(axis=1)
        return found[keep]

    def query(self, low, high, margin):
        """Triangles whose box may overlap ``[low, high]`` grown by ``margin``."""
        return self._gather(np.asarray(low, dtype=np.float64)[None] - margin,
                            np.asarray(high, dtype=np.float64)[None] + margin)


def _float32_triangles(vertices, faces, ids):
    return vertices[faces[ids]].astype(np.float32)


def _split(ids, low, high):
    """Two overlapping halves of ``ids`` cut at the median box centre, or ``None``.

    A triangle whose box spans the cut goes to both halves, so no pair of
    intersecting triangles is separated.
    """
    lo, hi = low[ids], high[ids]
    axis = int(np.argmax(hi.max(axis=0) - lo.min(axis=0)))
    cut = float(np.median((lo[:, axis].astype(np.float64) + hi[:, axis]) / 2))
    left, right = ids[lo[:, axis] <= cut], ids[hi[:, axis] >= cut]
    if max(len(left), len(right)) > 0.95 * len(ids):
        return None
    return left, right


def _tiles(ids, low, high):
    """Split ``ids`` into overlapping tiles of at most ``_LEAF`` triangles."""
    out, stack = [], [ids]
    while stack:
        part = stack.pop()
        halves = _split(part, low, high) if len(part) > _LEAF else None
        if halves is None:
            out.append(part)
        else:
            stack.extend(halves)
    return out


def _scan(vertices, faces, ids, low, high):
    """Triangle ids that take part in an intersecting pair, from tiles of at most ``_LEAF``.

    ``inspect_intersections`` reports only its first 100 pairs, so a tile with
    that many is split again. The native scan releases the GIL, so tiles run on
    a thread pool. Returns ``(ids, pairs_seen, tiles, pairs)``.
    """
    from concurrent.futures import ThreadPoolExecutor
    from . import _native
    found, pairs, tiles, links = set(), 0, 0, []

    def run(part):
        return part, _native.inspect_intersections(vertices[faces[part]].astype(np.float32))

    wave = _tiles(ids, low, high) if len(ids) else []
    workers = max(1, min(8, os.cpu_count() or 1))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while wave:
            tiles += len(wave)
            again = []
            for part, result in pool.map(run, wave):
                if not result['self_intersections']:
                    continue
                examples = result['intersection_examples']
                if len(examples) >= _EXAMPLE_CAP and len(part) > 64:
                    halves = _split(part, low, high)
                    if halves is not None:
                        again.extend(halves)
                        continue
                pairs += len(examples)
                for a, b in examples:
                    found.add(int(part[a]))
                    found.add(int(part[b]))
                    links.append((int(part[a]), int(part[b])))
            wave = again
    return found, pairs, tiles, links


def _find_folds(state, around=None):
    """The seeds: zero-area triangles, bad-edge triangles and intersecting triangles.

    The edge check is always global (one sort). The crossing scan covers every
    triangle, or with ``around`` (triangle ids) only the triangles whose boxes
    touch those, which is all a rescan after a local repair needs.
    """
    vertices, faces, alive = state['vertices'], state['faces'], state['alive']
    usable = np.flatnonzero(alive & ~state['zero'])
    bad = _bad_edge_triangles(faces, usable, len(vertices))
    if around is not None:
        near = state['index'].query_many(around, 1e-2)
        usable = near[alive[near] & ~state['zero'][near]]
    crossing, pairs, tiles, links = _scan(vertices, faces, usable, state['low'], state['high'])
    state['links'] = links
    zero = np.flatnonzero(alive & state['zero'])
    seeds = np.zeros(len(faces), dtype=bool)
    seeds[zero] = True
    seeds[bad] = True
    if crossing:
        seeds[np.fromiter(crossing, dtype=np.int64, count=len(crossing))] = True
    return seeds, {'zero_area': int(len(zero)), 'bad_edge_triangles': int(len(bad)),
                   'intersecting_triangles': int(len(crossing)), 'intersecting_pairs_seen': pairs,
                   'scan_tiles': tiles}


def _regions(state, seeds):
    """Group the triangles touching a seed vertex into connected regions."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    faces, alive, vertices = state['faces'], state['alive'], state['vertices']
    mark = np.zeros(len(vertices), dtype=bool)
    mark[faces[seeds & alive].ravel()] = True
    domain = np.flatnonzero(mark[faces].any(axis=1) & alive)
    rows = faces[domain]
    nodes = np.unique(rows)
    local = np.searchsorted(nodes, rows)
    links = np.asarray(state.get('links', []), dtype=np.int64).reshape(-1, 2)
    # Triangles that cross belong to one region even when they share no vertex.
    ends = np.searchsorted(nodes, faces[links][:, :, 0]) if len(links) else np.empty((0, 2), dtype=np.int64)
    graph = coo_matrix((np.ones(len(domain) * 2 + len(ends)),
                        (np.concatenate([local[:, 0], local[:, 1], ends[:, 0]]),
                         np.concatenate([local[:, 1], local[:, 2], ends[:, 1]]))),
                       shape=(len(nodes), len(nodes)))
    _, label = connected_components(graph, directed=False)
    region_of = label[local[:, 0]]
    order = np.argsort(region_of, kind='stable')
    bounds = np.flatnonzero(np.concatenate([[True], np.diff(region_of[order]) != 0, [True]]))
    return [domain[order[bounds[i]:bounds[i + 1]]] for i in range(len(bounds) - 1)], mark


def _orientation_sign(row):
    """Parity of the permutation that sorts ``row``: +1 even, -1 odd."""
    a, b, c = row
    inversions = (a > b) + (b > c) + (a > c)
    return -1 if inversions % 2 else 1


def _cancel(rows):
    """Drop coincident triangles of opposite orientation; keep one of equal orientation."""
    groups = {}
    for position, row in enumerate(rows):
        key = tuple(sorted(row))
        groups.setdefault(key, []).append((position, _orientation_sign(row)))
    keep = []
    for entries in groups.values():
        if len(entries) == 1:
            keep.append(entries[0][0])
            continue
        plus = [p for p, s in entries if s > 0]
        minus = [p for p, s in entries if s < 0]
        if plus and minus:
            survivors = plus[len(minus):] if len(plus) > len(minus) else minus[len(plus):]
            keep.extend(survivors[:1])
        else:
            keep.append(entries[0][0])
    return sorted(keep)


def _edges_valid(rows, touched):
    """Every directed edge with an endpoint in ``touched`` occurs once, with its reverse once."""
    counts = {}
    for a, b, c in rows:
        for edge in ((a, b), (b, c), (c, a)):
            counts[edge] = counts.get(edge, 0) + 1
    for (a, b), n in counts.items():
        if a in touched or b in touched:
            if n != 1 or counts.get((b, a), 0) != 1:
                return False
    return True


def _flip_needles(vertices, rows, parent):
    """Remove collinear zero-area triangles by flipping their long edge, which moves nothing.

    A triangle ``(p, q, m)`` whose vertex ``m`` lies on the segment ``p-q`` and the
    neighbour ``(q, p, d)`` across that edge become ``(q, m, d)`` and ``(m, p, d)``.
    """
    for _ in range(16):
        edge_row = {}
        for position, row in enumerate(rows):
            if row is not None:
                for k in range(3):
                    edge_row[(row[k], row[(k + 1) % 3])] = position
        flipped = False
        for position, row in enumerate(rows):
            if row is None or len(set(row)) < 3:
                continue
            t = vertices[list(row)]
            if np.any(np.cross(t[1] - t[0], t[2] - t[0]) != 0):
                continue
            lengths = [float(np.linalg.norm(t[(k + 1) % 3] - t[k])) for k in range(3)]
            k = int(np.argmax(lengths))
            p, q, m = row[k], row[(k + 1) % 3], row[(k + 2) % 3]
            other = edge_row.get((q, p))
            if other is None or other == position or rows[other] is None:
                continue
            twin = rows[other]
            d = [x for x in twin if x not in (p, q)]
            if len(d) != 1:
                continue
            d = d[0]
            rows[position], rows[other] = (q, m, d), (m, p, d)
            parent[position] = parent[other]
            flipped = True
            break
        if not flipped:
            break
    return rows, parent


def _fail(reasons, reason):
    reasons[reason] += 1
    return None


def _cluster(vertices, members, edges_ok):
    """Map each connected group of ``members`` (joined where ``edges_ok``) onto its member nearest the mean."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    mapping = {}
    if not len(members) or not len(edges_ok):
        return mapping
    graph = coo_matrix((np.ones(len(edges_ok)), (edges_ok[:, 0], edges_ok[:, 1])),
                       shape=(len(members), len(members)))
    _, label = connected_components(graph, directed=False)
    for k in np.unique(label):
        group = members[label == k]
        if len(group) < 2:
            continue
        centre = vertices[group].mean(axis=0)
        rep = int(group[np.argmin(((vertices[group] - centre) ** 2).sum(axis=1))])
        for g in group:
            mapping[int(g)] = rep
    return mapping


def _sheet_rows(state, region):
    """Region rows that lie in a coplanar pair of opposite orientation with a triangle they cross."""
    from . import _native
    vertices, faces, alive, index = state['vertices'], state['faces'], state['alive'], state['index']
    t = vertices[faces[region]]
    around = index.query(t.min(axis=(0, 1)), t.max(axis=(0, 1)), 1e-2)
    around = around[alive[around] & ~state['zero'][around]]
    ids = np.concatenate([region, np.setdiff1d(around, region, assume_unique=True)])
    tri = vertices[faces[ids]]
    result = _native.inspect_intersections(tri.astype(np.float32))
    normal = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    normal /= np.maximum(np.linalg.norm(normal, axis=1), 1e-300)[:, None]
    marked = np.zeros(len(region), dtype=bool)
    for a, b in result['intersection_examples']:
        if a >= len(region) or b >= len(region):
            continue
        if normal[a] @ normal[b] > -0.99:
            continue
        if np.abs((tri[b] - tri[a][0]) @ normal[a]).max() > _PLANE_MM:
            continue
        marked[a] = marked[b] = True
    return marked


def _open_sheets(state, region, reasons):
    """Pull apart coplanar sheets of opposite orientation by a few float32 steps.

    The float64 union keeps the two sheets a hair apart, with a void (a slit) or
    solid (a plate) between them; float32 rounds the gap away. Moving each
    sheet's own vertices along the plane normal, away from the other sheet, by
    four float32 steps restores a gap the file can hold. Vertices the two sheets
    share stay put, so they still meet there.
    """
    vertices, faces, exact = state['vertices'], state['faces'], state['exact']
    rows = faces[region]
    marked = _sheet_rows(state, region)
    if not marked.any():
        return _fail(reasons, 'nosheet')
    t = vertices[rows]
    normal = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    normal /= np.maximum(np.linalg.norm(normal, axis=1), 1e-300)[:, None]
    ids = np.flatnonzero(marked)
    reference = normal[ids[0]]
    plus = ids[normal[ids] @ reference > 0]
    minus = ids[normal[ids] @ reference < 0]
    if not len(plus) or not len(minus):
        return _fail(reasons, 'onesided')
    shared = np.intersect1d(rows[plus].ravel(), rows[minus].ravel())
    centre = lambda sel: exact[np.unique(rows[sel].ravel())].mean(axis=0)
    # Void (+1) when the minus sheet lies ahead of the plus sheet's normal.
    sign = 1.0 if (centre(minus) - centre(plus)) @ reference >= 0 else -1.0
    base = float(np.spacing(np.float32(np.abs(vertices[rows.ravel()]).max())))
    targets = {}
    for sel, direction in ((plus, -sign), (minus, sign)):
        for v in np.setdiff1d(np.unique(rows[sel].ravel()), shared):
            targets[int(v)] = direction * reference
    original = {v: vertices[v].copy() for v in targets}
    before = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    live = np.linalg.norm(before, axis=1) > 0
    was = _crossings(state, region, rows)
    for multiple in (4, 16, 64, 256):
        for v, direction in targets.items():
            vertices[v] = (original[v] + direction * multiple * base).astype(np.float32).astype(np.float64)
        after = vertices[rows]
        cross = np.cross(after[:, 1] - after[:, 0], after[:, 2] - after[:, 0])
        if np.any(np.all(cross[live] == 0, axis=1)) or np.any((before[live] * cross[live]).sum(axis=1) <= 0):
            continue
        # The sheets are not always all of the fold: keep the move when it leaves fewer crossings.
        if _crossings(state, region, rows) < was:
            return np.arange(len(rows)), rows
    for v, position in original.items():
        vertices[v] = position
    return _fail(reasons, 'open_cross')


def _attempt(state, region, seed_mask, tolerance, method, reasons):
    """New rows for ``region`` if repairing at ``tolerance`` leaves it fold-free.

    ``method`` ``collapse`` clusters the vertices of the fold triangles through
    edges under ``tolerance`` (after flipping collinear needles); ``sheets``
    removes the coplanar pairs of opposite orientation and zips their rims, the
    vertices within ``tolerance`` of each other, back together.

    Returns ``(kept, rows)``: ``rows`` replace the region's first ``len(rows)``
    slots. ``None`` when nothing changes or a check fails.
    """
    if method == 'open':
        return _open_sheets(state, region, reasons)
    vertices, faces = state['vertices'], state['faces']
    old = faces[region]
    seeded = np.unique(faces[region[seed_mask[region]]])
    if not len(seeded):
        return _fail(reasons, 'noseed')
    listed, parent = _flip_needles(vertices, [tuple(int(x) for x in r) for r in old.tolist()],
                                   list(range(len(old))))
    changed = any(r is None or tuple(r) != tuple(o) for r, o in zip(listed, old.tolist()))
    work = np.array([r if r is not None else (0, 0, 0) for r in listed], dtype=np.int64)
    mapping = np.arange(len(vertices), dtype=np.int64)
    rim = np.empty(0, dtype=np.int64)
    if method == 'sheets':
        marked = _sheet_rows(state, region)
        if not marked.any():
            return _fail(reasons, 'nosheet')
        work[marked] = 0
        left = work[~marked].ravel()
        rim = np.unique(np.intersect1d(old[marked].ravel(), left))
        if len(rim) > 1:
            distance = np.linalg.norm(vertices[rim][:, None] - vertices[rim][None], axis=2)
            pairs = np.argwhere(np.triu(distance < tolerance, 1))
            for vertex, rep in _cluster(vertices, rim, pairs).items():
                mapping[vertex] = rep
        changed = True
    else:
        edges = np.concatenate([work[:, [0, 1]], work[:, [1, 2]], work[:, [2, 0]]])
        inside = np.isin(edges[:, 0], seeded) & np.isin(edges[:, 1], seeded) & (edges[:, 0] != edges[:, 1])
        edges = edges[inside]
        length = np.linalg.norm(vertices[edges[:, 0]] - vertices[edges[:, 1]], axis=1)
        edges = edges[length < tolerance]
        if len(edges):
            local = np.searchsorted(seeded, edges)
            for vertex, rep in _cluster(vertices, seeded, local).items():
                mapping[vertex] = rep
    new = mapping[work]
    alive_rows = (new[:, 0] != new[:, 1]) & (new[:, 1] != new[:, 2]) & (new[:, 0] != new[:, 2])
    if not changed and alive_rows.all() and np.array_equal(new, work):
        return _fail(reasons, 'noop')
    t = vertices[new]
    cross = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    if np.any(np.all(cross[alive_rows] == 0, axis=1)):
        return _fail(reasons, 'zero_left')
    keep = np.flatnonzero(alive_rows)
    survivors = _cancel([tuple(int(x) for x in row) for row in new[keep]])
    kept = keep[survivors]
    rows = new[kept]
    touched = set(int(x) for x in np.unique(mapping[np.concatenate([seeded, rim])]))
    if not _edges_valid([tuple(int(x) for x in r) for r in rows], touched):
        return _fail(reasons, 'edges')
    # A surviving triangle must keep facing the way its parent did.
    source = old[np.asarray(parent)[kept]]
    before = np.cross(vertices[source[:, 1]] - vertices[source[:, 0]], vertices[source[:, 2]] - vertices[source[:, 0]])
    after = np.cross(vertices[rows[:, 1]] - vertices[rows[:, 0]], vertices[rows[:, 2]] - vertices[rows[:, 0]])
    moved = (np.linalg.norm(before, axis=1) > 0)
    if np.any((before[moved] * after[moved]).sum(axis=1) <= 0):
        return _fail(reasons, 'flip')
    if _crosses_neighbours(state, region, rows):
        return _fail(reasons, 'cross')
    return kept, rows


def _crossings(state, region, rows):
    """Intersecting pairs that involve a triangle of ``rows``, against the triangles around the region."""
    from . import _native
    vertices, faces, alive, index = state['vertices'], state['faces'], state['alive'], state['index']
    if not len(rows):
        return 0
    t = vertices[rows]
    old = vertices[faces[region]]
    low = np.minimum(t.min(axis=(0, 1)), old.min(axis=(0, 1)))
    high = np.maximum(t.max(axis=(0, 1)), old.max(axis=(0, 1)))
    around = index.query(low, high, 1e-2)
    around = around[alive[around] & ~state['zero'][around]]
    around = np.setdiff1d(around, region, assume_unique=True)
    stack = np.concatenate([t.astype(np.float32), _float32_triangles(vertices, faces, around)])
    result = _native.inspect_intersections(stack)
    return sum(1 for p in result['intersection_examples'] if p[0] < len(rows))


def _crosses_neighbours(state, region, rows):
    return _crossings(state, region, rows) > 0


def _commit(state, region, kept, rows):
    faces, alive, index = state['faces'], state['alive'], state['index']
    alive[region] = False
    slots = region[:len(rows)]
    faces[slots] = rows
    alive[slots] = True
    index.refresh(region)
    state['zero'][region] = False
    state['touched'].append(region)


def _rebuild(state, volume):
    import manifold3d as m
    vertices, faces, alive = state['vertices'], state['faces'], state['alive']
    rows = faces[alive]
    used = np.zeros(len(vertices), dtype=bool)
    used[rows.ravel()] = True
    new_id = np.cumsum(used) - 1
    mesh = m.Mesh64(np.ascontiguousarray(vertices[used]), np.ascontiguousarray(new_id[rows], dtype=np.uint64))
    solid = m.Manifold(mesh)
    if solid.status() != m.Error.NoError or solid.is_empty() \
            or abs(solid.volume() - volume) > _MAX_VOLUME_DRIFT * volume:
        return None
    return solid


def zero_area_after_float32(solid):
    """Triangles that would be zero-area once written as float32 STL."""
    vertices, faces, _ = _arrays(solid)
    return int(_zero_mask(vertices, faces).sum())


def _repair(state, seeds, schedule, reasons, deadline):
    """Run the operators over every region, smallest tolerance first. Returns ``(regions, resolved, used)``."""
    regions, _ = _regions(state, seeds)
    pending = list(range(len(regions)))
    resolved, used = 0, 0.0
    for tolerance in schedule:
        progress = True
        while pending and progress:
            progress = False
            for number in list(pending):
                region = regions[number]
                if not state['alive'][region].all():
                    continue
                if deadline and time.monotonic() > deadline:
                    state['timeout'] = True
                    return len(regions), resolved, used
                outcome = None
                for method in ('collapse', 'sheets', 'open'):
                    outcome = _attempt(state, region, seeds, tolerance, method, reasons)
                    if outcome is not None:
                        break
                if outcome is None:
                    continue
                _commit(state, region, *outcome)
                pending.remove(number)
                resolved += 1
                used = max(used, tolerance)
                progress = True
        if not pending:
            break
    return len(regions), resolved, used


def clean_union(solid, *, max_collapse_mm=MAX_COLLAPSE_MM, max_seconds=0.0):
    """Return ``(solid, info)``; the same solid comes back when it has no fold or cleanup is unsafe.

    ``max_collapse_mm`` is the longest edge a repair may collapse; ``max_seconds``
    (0 is no limit) stops the repair when spent, leaving the rest as it was with
    ``reason: time_budget``. ``info`` has
    ``status`` ``unchanged`` (no fold), ``cleaned``, ``partial`` (some regions
    could not be repaired and stay as they were) or ``rejected`` (the rebuilt
    solid was not valid or its volume moved by more than 1e-6 relative).
    """
    started = time.monotonic()

    def elapsed():
        return round(time.monotonic() - started, 3)

    vertices, faces, exact = _arrays(solid)
    triangles = int(len(faces))
    faces, welded = _weld(vertices, faces)
    low, high = _boxes(vertices, faces)
    state = {'vertices': vertices, 'faces': faces, 'alive': np.ones(len(faces), dtype=bool),
             'zero': _zero_mask(vertices, faces), 'low': low, 'high': high, 'exact': exact,
             'touched': [], 'timeout': False}
    deadline = started + float(max_seconds) if max_seconds else 0.0
    seeds, before = _find_folds(state)
    before = {'triangles': triangles, 'welded_vertices': welded, **before}
    if not seeds.any():
        return solid, {'status': 'unchanged', 'reason': 'no_folds', **before, 'seconds': elapsed()}
    state['index'] = _Index(vertices, faces, ~state['zero'], low, high)
    schedule = [t for t in _SCHEDULE if t <= max_collapse_mm] or [max_collapse_mm]
    reasons = Counter()
    regions = resolved = 0
    used = 0.0
    after = before
    for _ in range(_PASSES):
        state['touched'] = []
        count, done, tolerance = _repair(state, seeds, schedule, reasons, deadline)
        regions, resolved, used = regions + count, resolved + done, max(used, tolerance)
        if not done or state['timeout']:
            break
        # Only what the repairs moved, and the folds still open, can have changed.
        base = np.unique(np.concatenate(state['touched'] + [np.flatnonzero(seeds & state['alive'])]))
        base = base[state['alive'][base]]
        seeds, after = _find_folds(state, around=base)
        if not seeds.any():
            break
    if state['timeout']:
        # The last repairs were not rescanned; count what the full checks still see.
        base = np.unique(np.concatenate(state['touched'] + [np.flatnonzero(seeds & state['alive'])]))
        seeds, after = _find_folds(state, around=base[state['alive'][base]])
    volume = float(solid.volume())
    extra = {'reason': 'time_budget'} if state['timeout'] else {}
    if not resolved:
        return solid, {'status': 'unresolved', **extra, 'before': before, 'after': after, 'regions': regions,
                       'failed': dict(reasons), 'seconds': elapsed()}
    candidate = _rebuild(state, volume)
    if candidate is None:
        return solid, {'status': 'rejected', 'before': before, 'regions': regions, 'failed': dict(reasons),
                       'seconds': elapsed()}
    left = int(seeds.sum())
    return candidate, {'status': 'cleaned' if not left and not extra else 'partial', **extra, 'before': before, 'after': after,
                       'regions': regions, 'resolved': resolved, 'folds_left': left,
                       'max_collapse_used_mm': used, 'failed': dict(reasons),
                       'volume_change_mm3': float(candidate.volume()) - volume,
                       'triangles': int(candidate.num_tri()), 'seconds': elapsed()}
