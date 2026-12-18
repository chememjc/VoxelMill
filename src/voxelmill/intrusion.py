"""Per-layer audit of supports that enter the model outside their contact zones.

A support may touch the model only inside the zone of its own contact or
model anchor (:mod:`tip_zone`). This audit checks the plate that is actually
sliced, on the printer lattice: on every layer above the raft it ANDs the
model raster with the support raster and removes every zone's disk at that
height (``native/intrusion.cpp``). What is left is material where a pillar,
branch, brace or tip cone runs through the part, which is exactly how the
half skull came out with supports fused into it.

The pieces are labelled per layer with the run-based CCL of ``native/runs.cpp``
and merged across consecutive layers into 3D components; components under
:data:`MIN_COMPONENT_PIXELS` pixels are rasterization noise. Each component is
attributed to the graph edge it lies on (a cKDTree over points sampled along
every edge axis, then the exact segment distance), and through the edge to its
tree and the contacts that hang from it, so the repair loop in
``pipeline._repair_intrusions`` knows which supports to route again or drop.

Two ways to run it:

* :class:`IntrusionTap` rides on the reslice: ``assembly.GroupVolumeTap``
  already rasterizes the model on every layer for the resin split and hands
  each model mask to ``model_mask_sink``. The tap rasterizes only the support
  group, only inside the model's window, and only between the raft top and the
  top of the model or the supports, whichever is lower; a single worker thread
  overlaps that with the layer analysis.
* :func:`audit_assembly` runs the same per-layer step standalone, rasterizing
  the model too, for a plate whose slice did not come through
  ``pipeline._reslice`` (``reslice`` of stored supports).

Unlike the exact Manifold intersection it replaces, this needs no boolean of
the support solids (which crashed manifold3d past a few hundred solids, so
the old audit was skipped on almost every real plate) and excuses nothing but
the zones: the old audit excused any piece within about 2.7 mm of any contact.
"""
from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import math
import time

import numpy as np

from . import geometry
from .contracts import CancellationToken, ResourceBudget, no_progress
from .raster import RasterGrid, antialias_factor, layers_for_top, slice_coverage
from .tip_zone import ANCHOR_NODE_KINDS, CONTACT_NODE_KINDS, zones_from_graph

__all__ = ['IntrusionAudit', 'IntrusionTap', 'MIN_COMPONENT_PIXELS', 'EXAMPLE_LIMIT',
           'audit_assembly', 'empty_audit']

#: Components smaller than this (in pixels, over all their layers) are noise.
MIN_COMPONENT_PIXELS = 2
#: Components listed in a report; the count and volume always cover them all.
EXAMPLE_LIMIT = 32
#: Points per component used to attribute it to graph edges.
SAMPLES_PER_COMPONENT = 16
#: Layers the worker may hold before the producer waits.
MAX_IN_FLIGHT = 2
#: Edge kinds that join trees rather than belong to one (support_export.BRACE_KINDS).
BRACE_KINDS = ('brace', 'brace_foot')
#: The group names assembly.py gives supports and raft.
SUPPORT_GROUP_NAMES = frozenset({'supports_and_raft', 'supports', 'raft'})


def _is_support_group(group):
    return group.name in SUPPORT_GROUP_NAMES or group.name.startswith('support')


def _zone_array(zones):
    """``(n, 4)`` float64 rows of centre x, y, z and radius, the native format."""
    rows = [(float(z.center[0]), float(z.center[1]), float(z.center[2]), float(z.radius))
            for z in zones]
    return np.asarray(rows, dtype=np.float64).reshape(-1, 4)


def own_radius_mm(support):
    """Widest a zone's own support can be near its contact: tip base, ball or contact.

    The graph records a tip at its contact radius, but the cone widens to its
    base and an enabled break-point ball is wider still; a zone's own
    capsules use at least this, so its own tip is never mistaken for another
    support.
    """
    if support is None:
        return 0.0
    # A break-point diameter of 0 means no ball.
    return max(float(support.get('tip_base_diameter_mm') or 0.0),
               float(support.get('break_point_diameter_mm') or 0.0),
               float(support.get('contact_diameter_mm') or 0.0)) / 2


def embed_depth_mm(support):
    """Deepest a support end is sunk into the model past its contact or anchor node.

    A tip runs ``penetration_mm`` past its contact; a model anchor's foot
    and a short-gap pillar's ends run ``max(model_anchor_penetration_mm,
    penetration_mm)`` into the surface they stand on, as a flat-ended
    cylinder whose rim a capsule ending at the node would not cover.
    """
    if support is None:
        return 0.0
    return max(float(support.get('penetration_mm') or 0.0),
               float(support.get('model_anchor_penetration_mm') or 0.0))


def _embedded_ends(start, end, embed):
    """Edge end points, each contact or anchor end pushed ``embed`` mm outward along the edge."""
    a = [float(v) for v in start.position_mm]
    b = [float(v) for v in end.position_mm]
    length = math.dist(a, b)
    if embed <= 0 or length <= 1e-12:
        return a, b
    axis = [(q - p) / length for p, q in zip(a, b)]
    touching = CONTACT_NODE_KINDS + ANCHOR_NODE_KINDS
    if start.kind in touching:
        a = [p - embed * u for p, u in zip(a, axis)]
    if end.kind in touching:
        b = [q + embed * u for q, u in zip(b, axis)]
    return a, b


def zone_capsules(zones, graph, support=None, pad_mm=0.0):
    """Each zone's own support as capsules: ``(capsules (m, 7), offsets (n + 1,))``.

    A zone owns the edges its ``ids`` name (its tip, connector or stub) and
    the non-brace edges one joint further (the pillar under a tip, the shaft
    above a connector), at their radius, at least :func:`own_radius_mm`, plus
    ``pad_mm`` (pixel slack). Inside the zone only material within these
    counts as the zone's own; any other support there is an intrusion.
    """
    nodes = {node.id: node for node in getattr(graph, 'nodes', ())}
    by_key, touching = {}, {}
    for edge in getattr(graph, 'edges', ()):
        if edge.start not in nodes or edge.end not in nodes:
            continue
        by_key.setdefault((edge.start, edge.end), []).append(edge)
        if edge.kind not in BRACE_KINDS:
            for name in (edge.start, edge.end):
                touching.setdefault(name, []).append(edge)
    floor = own_radius_mm(support)
    embed = embed_depth_mm(support)
    rows, offsets = [], [0]
    for zone in zones:
        own = []
        seen = set()
        for key in zone.ids[1:]:
            for edge in by_key.get(tuple(key), ()):
                if id(edge) not in seen:
                    seen.add(id(edge))
                    own.append(edge)
        hop = []
        for edge in own:
            for name in (edge.start, edge.end):
                if name == zone.ids[0]:
                    continue
                for other in touching.get(name, ()):
                    if id(other) not in seen:
                        seen.add(id(other))
                        hop.append(other)
        for edge in own + hop:
            a, b = _embedded_ends(nodes[edge.start], nodes[edge.end], embed)
            radius = max(float(edge.radius_mm), floor) + float(pad_mm)
            rows.append((*a, *b, radius))
        offsets.append(len(rows))
    return (np.asarray(rows, dtype=np.float64).reshape(-1, 7),
            np.asarray(offsets, dtype=np.int64))


@dataclass
class _Piece:
    """One component on one layer, or (after merging) the running total of a 3D one."""
    pixels: int
    col: list           # [min, max] in window pixels
    row: list           # [min, max]
    layer: list         # [min, max] build layer indices
    thickness_mm: float
    samples: list = field(default_factory=list)   # (x, y, z) mm


class _UnionFind:
    def __init__(self):
        self.parent = []

    def add(self):
        self.parent.append(len(self.parent))
        return len(self.parent) - 1

    def find(self, item):
        parent = self.parent
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    def union(self, a, b):
        a, b = self.find(a), self.find(b)
        if a != b:
            if b < a:
                a, b = b, a
            self.parent[b] = a


def empty_audit(reason=None, *, zones=0, raft_top_mm=0.0):
    """An audit that found nothing because there was nothing to check (no supports)."""
    report = _report_shell(zones, raft_top_mm)
    if reason:
        report['note'] = reason
    return IntrusionAudit(report, [])


def _report_shell(zones, raft_top_mm):
    return {'status': 'complete', 'method': 'per_layer_raster', 'intrusions': 0,
            'intrusion_volume_mm3': 0.0, 'worst': None, 'max_thickness_mm': 0.0,
            'examples': [], 'offenders': {'trees': [], 'contacts': [], 'edge_kinds': {}},
            'layers_scanned': 0, 'layers_with_intrusion': 0, 'ignored_components': 0,
            'zones': int(zones), 'raft_top_mm': float(raft_top_mm),
            'min_component_pixels': MIN_COMPONENT_PIXELS, 'seconds': 0.0}


class IntrusionAudit:
    """The audit result: ``report`` (JSON-ready) and the components behind it.

    ``components`` keep what the repair loop needs and the report leaves out:
    each one's box in mm, its edges, trees and contacts (ids and positions).
    """

    def __init__(self, report, components):
        self.report = report
        self.components = components

    @property
    def count(self):
        return int(self.report['intrusions'])

    def contact_positions(self):
        """``[(contact id, (x, y, z))]`` of every offending contact, in id order."""
        found = {}
        for component in self.components:
            for name, position in component['contact_positions'].items():
                found.setdefault(name, position)
        return sorted(found.items())

    def tree_ids(self):
        return sorted({tree for component in self.components for tree in component['trees']
                       if tree >= 0})

    def obstacles(self, margin_mm=0.0):
        """Each component's box, ``(low_xyz, high_xyz)``, grown by ``margin_mm``.

        The repair loop passes these to ``IncrementalPlanner.reroute``, whose
        routes then keep ``support_clearance_mm`` from where the old support
        went into the part.
        """
        boxes = []
        for component in self.components:
            low = tuple(float(v) - margin_mm for v in component['low_mm'])
            high = tuple(float(v) + margin_mm for v in component['high_mm'])
            boxes.append((low, high))
        return boxes


class IntrusionTap:
    """Per-layer intrusion audit of an assembly; see the module docstring.

    ``graph`` is the routed support graph the assembly was built from (zones
    and attribution); ``assembly`` supplies the support group triangles and
    ``raft_top_mm``. Call :meth:`bind` with the model window grid (the
    ``GroupVolumeTap``'s ``window_grid``), pass :meth:`sink` as the tap's
    ``model_mask_sink``, and call :meth:`finish` once the layers are consumed
    (always :meth:`close` afterwards, also on failure).
    """

    def __init__(self, assembly, graph, settings, *, budget=None, cancel=None):
        self.cancel = cancel or CancellationToken()
        self.budget = budget or ResourceBudget(**settings['resources'])
        self.settings = settings
        self.graph = graph
        self.layer_height = float(settings['process']['layer_height_mm'])
        self.raft_top_mm = float(getattr(assembly, 'raft_top_mm', 0.0) or 0.0)
        groups = tuple(getattr(assembly, 'groups', None) or ())
        support = [g.triangles for g in groups if _is_support_group(g) and len(g.triangles)]
        self.support_triangles = (None if not support else support[0] if len(support) == 1
                                  else np.concatenate(support))
        self.zones = zones_from_graph(graph, settings['support']) if graph is not None else []
        self.native_zones = None
        self.raster = None
        self.window = None
        self.grid = None
        self.z_span = (math.inf, -math.inf)
        if self.support_triangles is not None:
            low, high = geometry.triangle_bounds(self.support_triangles, cancel=self.cancel)
            self.support_bounds = (np.asarray(low, dtype=float), np.asarray(high, dtype=float))
        self._uf = _UnionFind()
        self._pieces = []
        self._previous = None
        self._layers = 0
        self._layers_hit = 0
        self._started = time.monotonic()
        self._busy = 0.0
        self._pool = None
        self._pending = deque()

    @property
    def active(self):
        """Whether there is anything to audit (the assembly has supports)."""
        return self.support_triangles is not None

    # --- setup ------------------------------------------------------------

    def bind(self, window_grid, model_z_span=None):
        """Audit inside ``window_grid`` (where the model masks will cover).

        The support raster is cropped further to the supports' own XY box,
        and layers outside the supports' Z span (or below the raft top) are
        skipped without rasterizing anything.
        """
        if not self.active:
            return self
        from . import _native
        low, high = self.support_bounds
        g = window_grid
        c0 = max(0, min(g.width, math.floor((low[0] - g.x0) / g.dx) - 1))
        r0 = max(0, min(g.height, math.floor((low[1] - g.y0) / g.dy) - 1))
        c1 = max(c0, min(g.width, math.ceil((high[0] - g.x0) / g.dx) + 1))
        r1 = max(r0, min(g.height, math.ceil((high[1] - g.y0) / g.dy) + 1))
        self.window = (slice(r0, r1), slice(c0, c1))
        self.grid = RasterGrid(c1 - c0, r1 - r0, g.x0 + c0 * g.dx, g.y0 + r0 * g.dy, g.dx, g.dy)
        z0 = max(float(low[2]), self.raft_top_mm)
        z1 = float(high[2])
        if model_z_span is not None:
            z0, z1 = max(z0, float(model_z_span[0])), min(z1, float(model_z_span[1]))
        self.z_span = (z0, z1)
        if self.grid.width and self.grid.height:
            self.budget.require(self.grid.width * self.grid.height * 3
                                + len(self.support_triangles) * 80, 'intrusion audit support raster')
            # A pixel centre may sit up to half a diagonal off the solid it
            # samples; one and a half pixels of slack covers that.
            pad = 1.5 * max(g.dx, g.dy)
            capsules, offsets = zone_capsules(self.zones, self.graph, self.settings['support'], pad)
            self.native_zones = _native.IntrusionZones(_zone_array(self.zones), capsules, offsets)
            self.raster = _native.Rasterizer(self.support_triangles, self.cancel.check)
        return self

    # --- per layer ----------------------------------------------------------

    def sink(self, index, z, model_mask):
        """``GroupVolumeTap.model_mask_sink``: queue one layer for the worker, in order."""
        if self.raster is None:
            return
        if model_mask is None or not self._wanted(z):
            # Nothing to rasterize; the worker still has to close the layer
            # chain, so a component is never merged across a gap.
            model_mask = None
        if self._pool is None:
            self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='intrusion')
        self._pending.append(self._pool.submit(self.process, index, z, model_mask))
        while len(self._pending) > MAX_IN_FLIGHT:
            self._pending.popleft().result()

    def _wanted(self, z):
        return self.z_span[0] < z <= self.z_span[1] and z > self.raft_top_mm

    def process(self, index, z, model_mask):
        """Audit one layer now; ``model_mask`` covers the bound window grid's parent window."""
        if self.raster is None:
            return
        if model_mask is None or not self._wanted(z):
            self._previous = None
            return
        started = time.monotonic()
        self.cancel.check()
        g = self.grid
        model = model_mask[self.window]
        support = self.raster.slice(float(z), g.width, g.height, g.x0, g.y0, g.dx, g.dy,
                                    self.cancel.check, 'nonzero')['mask']
        self._layers += 1
        runs = self.native_zones.runs(model, support, float(z), g.x0, g.y0, g.dx, g.dy)
        if not len(runs[0]):
            self._previous = None
            self._busy += time.monotonic() - started
            return
        self._layers_hit += 1
        self._add_layer(int(index), float(z), runs)
        self._busy += time.monotonic() - started

    def _add_layer(self, index, z, runs):
        from . import _native
        starts, ends, offsets = runs
        g = self.grid
        labels, count = _native.run_ccl(starts, ends, offsets, g.height)
        pixels = _native.run_counts(starts, ends, labels, count)
        rows = np.repeat(np.arange(g.height, dtype=np.int64), np.diff(offsets))
        size = count + 1
        col_min = np.full(size, np.iinfo(np.int64).max)
        col_max = np.full(size, -1, dtype=np.int64)
        row_min = np.full(size, np.iinfo(np.int64).max)
        row_max = np.full(size, -1, dtype=np.int64)
        np.minimum.at(col_min, labels, starts.astype(np.int64))
        np.maximum.at(col_max, labels, ends.astype(np.int64) - 1)
        np.minimum.at(row_min, labels, rows)
        np.maximum.at(row_max, labels, rows)
        # One sample per piece: the middle of its first run.
        _unique, first = np.unique(labels, return_index=True)
        ids = []
        for label in range(1, count + 1):
            run = int(first[label - 1])
            mid = (int(starts[run]) + int(ends[run]) - 1) / 2
            x = g.x0 + (mid + .5) * g.dx
            y = g.y0 + (int(rows[run]) + .5) * g.dy
            extent = max((int(col_max[label]) - int(col_min[label]) + 1) * g.dx,
                         (int(row_max[label]) - int(row_min[label]) + 1) * g.dy)
            area = int(pixels[label]) * g.dx * g.dy
            piece = _Piece(int(pixels[label]), [int(col_min[label]), int(col_max[label])],
                           [int(row_min[label]), int(row_max[label])], [index, index],
                           area / extent if extent > 0 else 0.0, [(x, y, z)])
            ids.append(self._uf.add())
            self._pieces.append(piece)
        previous = self._previous
        if previous is not None and previous[0] == index - 1:
            p_starts, p_ends, p_offsets, p_labels, p_ids = previous[1:]
            pairs = _native.run_pairs(starts, ends, offsets, labels, p_starts, p_ends, p_offsets,
                                      p_labels, max(1, g.height))
            for before, after in pairs:
                self._uf.union(p_ids[int(before) - 1], ids[int(after) - 1])
        self._previous = (index, starts, ends, offsets, labels, ids)

    # --- result ---------------------------------------------------------------

    def drain(self):
        """Wait for every queued layer; re-raises a worker failure."""
        while self._pending:
            self._pending.popleft().result()

    def close(self):
        for future in self._pending:
            future.cancel()
        self._pending.clear()
        if self._pool is not None:
            self._pool.shutdown(wait=True)
            self._pool = None

    def finish(self):
        """The :class:`IntrusionAudit` of every layer seen so far."""
        self.drain()
        report = _report_shell(len(self.zones), self.raft_top_mm)
        if not self.active:
            report['note'] = 'the assembly has no supports'
            return IntrusionAudit(report, [])
        report['layers_scanned'] = self._layers
        report['layers_with_intrusion'] = self._layers_hit
        g = self.grid
        merged = {}
        for item, piece in enumerate(self._pieces):
            root = self._uf.find(item)
            total = merged.get(root)
            if total is None:
                merged[root] = _Piece(piece.pixels, list(piece.col), list(piece.row),
                                      list(piece.layer), piece.thickness_mm, list(piece.samples))
                continue
            total.pixels += piece.pixels
            total.col = [min(total.col[0], piece.col[0]), max(total.col[1], piece.col[1])]
            total.row = [min(total.row[0], piece.row[0]), max(total.row[1], piece.row[1])]
            total.layer = [min(total.layer[0], piece.layer[0]), max(total.layer[1], piece.layer[1])]
            total.thickness_mm = max(total.thickness_mm, piece.thickness_mm)
            total.samples.extend(piece.samples)
        kept = [piece for _root, piece in sorted(merged.items()) if piece.pixels >= MIN_COMPONENT_PIXELS]
        report['ignored_components'] = len(merged) - len(kept)
        voxel = g.dx * g.dy * self.layer_height if g is not None else 0.0
        attribution = _Attribution(self.graph) if kept else None
        components = []
        for piece in kept:
            low = [g.x0 + piece.col[0] * g.dx, g.y0 + piece.row[0] * g.dy,
                   piece.layer[0] * self.layer_height]
            high = [g.x0 + (piece.col[1] + 1) * g.dx, g.y0 + (piece.row[1] + 1) * g.dy,
                    (piece.layer[1] + 1) * self.layer_height]
            samples = _spread(piece.samples, SAMPLES_PER_COMPONENT)
            owner = attribution.attribute(samples)
            components.append({
                'pixels': piece.pixels, 'volume_mm3': piece.pixels * voxel,
                'low_mm': low, 'high_mm': high,
                'layers': [piece.layer[0], piece.layer[1]],
                'thickness_mm': piece.thickness_mm,
                'height_mm': (piece.layer[1] - piece.layer[0] + 1) * self.layer_height,
                **owner})
        # Largest first, ties by position, so the examples lead with the worst.
        components.sort(key=lambda c: (-c['pixels'], [round(v, 4) for v in c['low_mm']]))
        report['intrusions'] = len(components)
        report['intrusion_volume_mm3'] = float(sum(c['volume_mm3'] for c in components))
        report['max_thickness_mm'] = round(max((c['thickness_mm'] for c in components), default=0.0), 4)
        report['examples'] = [_example(c) for c in components[:EXAMPLE_LIMIT]]
        report['worst'] = report['examples'][0] if report['examples'] else None
        kinds = {}
        for component in components:
            for kind in component['edge_kinds']:
                kinds[kind] = kinds.get(kind, 0) + 1
        report['offenders'] = {
            'trees': sorted({t for c in components for t in c['trees'] if t >= 0}),
            'contacts': sorted({name for c in components for name in c['contacts']}),
            'edge_kinds': dict(sorted(kinds.items()))}
        report['pixel_mm'] = [g.dx, g.dy] if g is not None else None
        report['layer_height_mm'] = self.layer_height
        report['seconds'] = round(self._busy, 4)
        return IntrusionAudit(report, components)


def _spread(samples, limit):
    """At most ``limit`` of ``samples``, evenly spaced through the list."""
    if len(samples) <= limit:
        return list(samples)
    step = (len(samples) - 1) / (limit - 1)
    return [samples[int(round(i * step))] for i in range(limit)]


def _example(component):
    """The JSON record of one component."""
    from .collisions import edge_kind_name
    center = [(a + b) / 2 for a, b in zip(component['low_mm'], component['high_mm'])]
    edge = component['edge']
    names = [edge_kind_name(kind) for kind in component['edge_kinds']]
    where = ', '.join(names) if names else 'a support'
    contacts = component['contacts']
    return {
        'center_mm': [round(v, 4) for v in center],
        'low_mm': [round(v, 4) for v in component['low_mm']],
        'high_mm': [round(v, 4) for v in component['high_mm']],
        'volume_mm3': round(component['volume_mm3'], 6),
        'pixels': component['pixels'],
        'layers': component['layers'],
        'thickness_mm': round(component['thickness_mm'], 4),
        'height_mm': round(component['height_mm'], 4),
        'edge': edge,
        'edge_kinds': component['edge_kinds'],
        'trees': component['trees'],
        'contacts': contacts,
        'description': (f"{where} runs {component['volume_mm3']:.4f} mm3 into the model over "
                        f"{component['height_mm']:.2f} mm of height near "
                        f"({center[0]:.2f}, {center[1]:.2f}, {center[2]:.2f}) mm, outside every "
                        f"contact zone" + (f" (contact {', '.join(contacts[:4])}"
                                           + (', ...' if len(contacts) > 4 else '') + ')'
                                           if contacts else '')),
    }


class _Attribution:
    """Maps points inside a support to the graph edge, tree and contacts they belong to."""

    #: Spacing of the points sampled along each edge axis, at least.
    SPACING_MM = 0.25
    #: Total sampled points at most; the spacing grows to stay under it.
    MAX_POINTS = 2_000_000
    #: Nearest sampled points whose edges are measured exactly.
    CANDIDATES = 16

    def __init__(self, graph):
        from scipy.spatial import cKDTree
        from .support_export import assign_trees
        self.graph = graph
        nodes = {node.id: node for node in getattr(graph, 'nodes', ())}
        self.nodes = nodes
        edges = [edge for edge in getattr(graph, 'edges', ())
                 if edge.start in nodes and edge.end in nodes]
        self.edges = edges
        if edges:
            assign_trees(graph)
        starts = np.array([nodes[e.start].position_mm for e in edges], dtype=float).reshape(-1, 3)
        ends = np.array([nodes[e.end].position_mm for e in edges], dtype=float).reshape(-1, 3)
        self.starts, self.ends = starts, ends
        self.radii = np.array([float(e.radius_mm) for e in edges], dtype=float)
        lengths = np.sqrt(((ends - starts) ** 2).sum(axis=1)) if len(edges) else np.zeros(0)
        spacing = max(self.SPACING_MM, float(lengths.sum()) / self.MAX_POINTS if len(edges) else 0.0)
        counts = np.maximum(1, np.ceil(lengths / spacing).astype(np.int64)) + 1
        owner = np.repeat(np.arange(len(edges)), counts)
        t = np.concatenate([np.linspace(0.0, 1.0, int(n)) for n in counts]) if len(edges) else np.zeros(0)
        points = starts[owner] + (ends[owner] - starts[owner]) * t[:, None] if len(edges) else np.zeros((0, 3))
        self.owner = owner
        self.tree = cKDTree(points) if len(points) else None
        self.adjacent = {}
        for edge in edges:
            if edge.kind in BRACE_KINDS:
                continue
            self.adjacent.setdefault(edge.start, []).append(edge.end)
            self.adjacent.setdefault(edge.end, []).append(edge.start)
        self._contacts = {}

    def nearest_edge(self, point):
        """Index of the edge whose surface is nearest ``point`` (inside it when negative)."""
        if self.tree is None:
            return None
        k = min(self.CANDIDATES, len(self.owner))
        _d, found = self.tree.query(point, k=k)
        candidates = sorted({int(self.owner[i]) for i in np.atleast_1d(found)})
        best, best_gap = None, math.inf
        p = np.asarray(point, dtype=float)
        for index in candidates:
            a, b = self.starts[index], self.ends[index]
            d = b - a
            length2 = float(d[0] * d[0] + d[1] * d[1] + d[2] * d[2])
            if length2 > 1e-18:
                t = ((p[0] - a[0]) * d[0] + (p[1] - a[1]) * d[1] + (p[2] - a[2]) * d[2]) / length2
                t = min(1.0, max(0.0, t))
            else:
                t = 0.0
            q = a + d * t
            gap = math.dist(p, q) - float(self.radii[index])
            # Ties by rounded gap, then edge order (gotchas VM-137).
            if round(gap, 9) < round(best_gap, 9):
                best, best_gap = index, gap
        return best

    def contacts_of(self, index):
        """Contacts hanging from edge ``index``: reached upward over non-brace edges."""
        if index in self._contacts:
            return self._contacts[index]
        edge = self.edges[index]
        z = {name: float(self.nodes[name].position_mm[2]) for name in (edge.start, edge.end)}
        if edge.kind in BRACE_KINDS:
            seeds = [edge.start, edge.end]
        else:
            top = max(z.values())
            seeds = [name for name in (edge.start, edge.end) if z[name] >= top - 1e-9]
        found = self._walk(seeds, upward=True)
        if not found:
            found = self._walk([edge.start, edge.end], upward=False)
        self._contacts[index] = found
        return found

    def _walk(self, seeds, *, upward):
        seen, stack, found = set(seeds), list(seeds), set()
        while stack:
            name = stack.pop()
            node = self.nodes[name]
            if node.kind == 'contact':
                found.add(name)
            here = float(node.position_mm[2])
            for other in self.adjacent.get(name, ()):
                if other in seen:
                    continue
                if upward and float(self.nodes[other].position_mm[2]) < here - 1e-6:
                    continue
                seen.add(other)
                stack.append(other)
        return found

    def attribute(self, samples):
        """Edges, kinds, trees and contacts of one component from its sample points."""
        votes = {}
        for point in samples:
            index = self.nearest_edge(point)
            if index is not None:
                votes[index] = votes.get(index, 0) + 1
        if not votes:
            return {'edge': None, 'edge_kinds': [], 'trees': [], 'contacts': [],
                    'contact_positions': {}}
        ranked = sorted(votes.items(), key=lambda item: (-item[1], item[0]))
        primary = self.edges[ranked[0][0]]
        kinds, trees, contacts = [], set(), set()
        for index, _votes in ranked:
            edge = self.edges[index]
            if edge.kind not in kinds:
                kinds.append(edge.kind)
            if edge.kind in BRACE_KINDS:
                trees.update(int(t) for t in (edge.details or {}).get('trees', ()))
            elif edge.tree_id >= 0:
                trees.add(int(edge.tree_id))
            contacts |= self.contacts_of(index)
        for name in contacts:
            if self.nodes[name].tree_id >= 0:
                trees.add(int(self.nodes[name].tree_id))
        names = sorted(contacts)
        return {'edge': [primary.start, primary.end, primary.kind], 'edge_kinds': kinds,
                'trees': sorted(trees), 'contacts': names,
                'contact_positions': {name: tuple(float(v) for v in self.nodes[name].position_mm)
                                      for name in names}}


def audit_assembly(assembly, graph, settings, *, budget=None, cancel=None, progress=no_progress):
    """Run the per-layer audit on ``assembly`` alone, rasterizing the model too.

    For a plate whose slice did not come through ``pipeline._reslice`` (and so
    has no :class:`IntrusionTap` result). The grid is the printer lattice
    cropped to the model, the layers those of ``process.layer_height_mm``.
    """
    from . import _native
    cancel = cancel or CancellationToken()
    budget = budget or ResourceBudget(**settings['resources'])
    started = time.monotonic()
    tap = IntrusionTap(assembly, graph, settings, budget=budget, cancel=cancel)
    groups = tuple(getattr(assembly, 'groups', None) or ())
    model = [g.triangles for g in groups if not _is_support_group(g) and len(g.triangles)]
    if not tap.active or not model:
        return tap.finish()
    triangles = model[0] if len(model) == 1 else np.concatenate(model)
    low, high = geometry.triangle_bounds(triangles, cancel=cancel)
    grid = RasterGrid.for_bounds(np.asarray([low, high], dtype=float), settings)
    tap.bind(grid, (float(low[2]), float(high[2])))
    levels = antialias_factor(settings)
    budget.require(grid.width * grid.height * 2 + len(triangles) * 80, 'intrusion audit model raster')
    raster = _native.Rasterizer(triangles, cancel.check)
    height = tap.layer_height
    first = max(0, int(math.floor(tap.z_span[0] / height)))
    last = min(layers_for_top(float(high[2]), height), int(math.ceil(tap.z_span[1] / height)) + 1)
    total = max(0, last - first)
    try:
        for step, index in enumerate(range(first, last)):
            z = (index + .5) * height
            if tap._wanted(z):
                mask = slice_coverage(raster, z, grid, levels, cancel.check, 'nonzero',
                                      budget=budget)['mask']
                tap.process(index, z, mask)
            else:
                tap.process(index, z, None)
            progress('intrusion_audit', step + 1, total)
        audit = tap.finish()
    finally:
        tap.close()
    audit.report['seconds'] = round(time.monotonic() - started, 4)
    audit.report['source'] = 'standalone raster of the assembly groups'
    return audit
