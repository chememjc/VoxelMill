"""Island truncation: remove unsupported material instead of supporting it.

An island is a 4-connected component of a layer whose overlap with the
previous layer's material is below ``support.min_overlap_pixels``
(``validation._analyze_layer``). SLA cannot print it, so each one is either
supported or truncated. Truncating removes the island's pixels, then every
component of the next layer that stands on removed pixels and on too little
*kept* material, and so on upward until the region joins supported material
sideways.

Region membership is decided once, independently of any decision: a component
belongs to an island region (a *root*) when it is unsupported with respect to
the pixels that belong to no root. Removing or keeping a root therefore never
changes which components belong to it or to any other root, and once every
truncated root is gone no new island appears. That is what lets one streaming
pass (:class:`IslandTracker`, fed by ``validation.analyze_layers``) collect the
regions, :class:`IslandPolicy` decide them, and :class:`TruncationPlan` replay
the removal on the same layer stream, the way ``validation.VoidFill`` replays
filled voids.

Depth is how far a root rises before it joins supported material:
``(close_layer - birth_layer) * layer_height``, where the root closes on the
first layer that holds none of its components. A root that never touches
supported material from above (a free-floating cone tip, a particle) has an
infinite depth whether or not it ends before the build does: it never joins.
"""
from __future__ import annotations

import dataclasses
import math

import numpy as np
from scipy import ndimage as ndi

from .contracts import CancellationToken, ResourceBudget, VoxelMillError, no_progress

#: ``island_handling`` defaults, used for any key the settings do not carry.
DEFAULTS = {
    'mode': 'off',
    'truncate_small': True,
    'small_max_depth_mm': 0.2,
    'small_max_area_mm2': 0.0,
    'small_max_width_mm': 0.0,
    'in_keepout': 'auto',
    'keepout_max_depth_mm': 0.5,
    'keepout_override_tip': 'fine_tip',
    'keepout_override_anchors': True,
    'removed_contacts_as_keepouts': True,
    'remaining': 'truncate',
    'remaining_max_volume_mm3': 2.0,
    'keepout_fallback_passes': 2,
    'keepout_fallback_max_volume_mm3': 4.0,
}

#: Birth positions listed per record; the count is never capped.
BIRTH_POSITIONS = 16

#: Bytes per stored run: row, start and end as int32 plus an int64 root id.
RUN_BYTES = 20

PLAN_VERSION = 1

#: Version of the keepout context ``prepare`` records for ``slice`` (VM-148).
CONTEXT_VERSION = 1

_TOLERANCE = 1e-9


def context_dict(policy, keepout_specs=(), matrix=None):
    """The keepout context of ``policy`` as plain data, for ``report['islands']['context']``.

    Paint, removed contacts and spacing are plate coordinates of the prepared
    STL; mesh keep-outs are the given ``{'path', 'margin_mm', 'mode'}`` specs
    with the placement ``matrix`` that moved them onto the plate, so
    :meth:`IslandPolicy.from_context` can load them again.
    """
    from .paint import normalize_paint
    return {
        'version': CONTEXT_VERSION, 'frame': 'plate',
        'spacing_mm': policy.spacing_mm, 'removal_radius_mm': policy.removal_radius_mm,
        'paint': normalize_paint(policy.paint),
        'removed_contacts': [[float(v) for v in point] for point in policy.removed_contacts],
        'keepouts': [{'path': str(spec['path']), 'margin_mm': float(spec.get('margin_mm', 0.5)),
                      'mode': spec.get('mode', 'both')} for spec in keepout_specs or ()],
        'matrix': None if matrix is None else np.asarray(matrix, dtype=float).tolist(),
    }


def island_settings(settings):
    """``island_handling`` over :data:`DEFAULTS`, so a missing table means off."""
    return {**DEFAULTS, **((settings or {}).get('island_handling') or {})}


def _native():
    from . import _native as native
    return native


def _subset(starts, ends, rows, select, height):
    """The runs where ``select`` holds, with their row offsets rebuilt."""
    counts = np.bincount(rows[select], minlength=height)
    offsets = np.zeros(height + 1, dtype=np.int32)
    np.cumsum(counts, out=offsets[1:])
    return (np.ascontiguousarray(starts[select]), np.ascontiguousarray(ends[select]), offsets)


def _run_columns(rows, starts, ends):
    """Every pixel of a run list as ``(rows, columns)`` index arrays."""
    lengths = (ends - starts).astype(np.int64)
    offsets = np.cumsum(lengths) - lengths
    columns = (np.arange(int(lengths.sum()), dtype=np.int64)
               - np.repeat(offsets, lengths) + np.repeat(starts.astype(np.int64), lengths))
    return np.repeat(rows.astype(np.int64), lengths), columns


class _Frame:
    """One consumed layer: its labels, and the root of each label (None = all kept).

    Runs are only materialised when a later layer needs them, so a dense-path
    layer with no island and no open root costs the tracker nothing but a
    reference to labels ``analyze_layers`` has already built.
    """

    __slots__ = ('index', 'source', 'count', 'height', 'label_root', '_runs')

    def __init__(self, index, source, count, height, label_root=None):
        self.index = index
        self.source = source
        self.count = int(count)
        self.height = int(height)
        self.label_root = label_root
        self._runs = None

    def runs(self):
        """``(starts, ends, row_offsets, run_labels, run_rows)`` of the material."""
        if self._runs is None:
            from .validation import _RunLayer
            source = self.source
            if isinstance(source, _RunLayer):
                starts = np.ascontiguousarray(source.starts, dtype=np.int32)
                ends = np.ascontiguousarray(source.ends, dtype=np.int32)
                offsets = np.ascontiguousarray(source.row_offsets, dtype=np.int32)
                labels = np.ascontiguousarray(source.labels, dtype=np.int32)
            else:
                labels_dense = np.asarray(source)
                try:
                    starts, ends, offsets = _native().extract_runs(
                        np.ascontiguousarray(labels_dense != 0), 1)
                except ValueError as error:
                    raise VoxelMillError(
                        'island_truncation',
                        'A layer has too many material runs to track islands', {
                            'layer': self.index}) from error
                rows = np.repeat(np.arange(self.height, dtype=np.int64), np.diff(offsets))
                labels = np.ascontiguousarray(labels_dense[rows, starts], dtype=np.int32)
                self._runs = (starts, ends, offsets, labels, rows)
                return self._runs
            rows = np.repeat(np.arange(self.height, dtype=np.int64), np.diff(offsets))
            self._runs = (starts, ends, offsets, labels, rows)
        return self._runs


class IslandRoot:
    """One island region: every component that stands on it, merged by touch.

    ``births`` lists ``(layer, row, col, [x, y, z])`` for every unsupported
    component that touched no earlier root, the position matching the
    ``raster_island`` diagnostic of that component. ``runs_dropped`` means the
    tracker let go of its pixels because it can no longer be truncated.
    """

    __slots__ = ('id', 'births', 'birth_layer', 'last_layer', 'close_layer', 'merged',
                 'pixels', 'layer_pixels', 'width_mm', 'row_range', 'col_range', 'z_range',
                 'runs_dropped', 'depth_mm', 'volume_mm3', 'max_area_mm2', 'open_at_end')

    def __init__(self, ident, layer, row, col, position, collect):
        self.id = ident
        self.births = [(layer, row, col, position)]
        self.birth_layer = layer
        self.last_layer = layer
        self.close_layer = None
        self.merged = False
        self.pixels = 0
        self.layer_pixels = {}
        self.width_mm = 0.0
        self.row_range = [row, row]
        self.col_range = [col, col + 1]
        self.z_range = [position[2], position[2]]
        self.runs_dropped = not collect
        self.depth_mm = math.inf
        self.volume_mm3 = 0.0
        self.max_area_mm2 = 0.0
        self.open_at_end = False

    @property
    def seed(self):
        """The earliest birth's first pixel: what identifies the root on a replay."""
        layer, row, col, _ = min(self.births, key=lambda birth: birth[:3])
        return (int(layer), int(row), int(col))

    def absorb(self, other):
        self.births.extend(other.births)
        self.birth_layer = min(self.birth_layer, other.birth_layer)
        self.last_layer = max(self.last_layer, other.last_layer)
        self.merged = self.merged or other.merged
        self.pixels += other.pixels
        for layer, pixels in other.layer_pixels.items():
            self.layer_pixels[layer] = self.layer_pixels.get(layer, 0) + pixels
        self.width_mm = max(self.width_mm, other.width_mm)
        self.row_range = [min(self.row_range[0], other.row_range[0]),
                          max(self.row_range[1], other.row_range[1])]
        self.col_range = [min(self.col_range[0], other.col_range[0]),
                          max(self.col_range[1], other.col_range[1])]
        self.z_range = [min(self.z_range[0], other.z_range[0]),
                        max(self.z_range[1], other.z_range[1])]
        self.runs_dropped = self.runs_dropped or other.runs_dropped


class IslandTracker:
    """Streaming island regions, fed one layer at a time in layer order.

    ``validation.analyze_layers(..., island_tracker=tracker)`` calls
    :meth:`add` from its ordered consumer with the layer, its labels (dense or
    run payload, numbered as ``scipy.ndimage.label``), the component count and
    the island components it found. A layer with no island and no open root is
    only remembered, so a build without islands pays nothing measurable. While
    a root is open the layer's overlap with the previous layer's *kept* runs is
    measured with ``run_overlap`` and the touches with open roots with
    ``run_pairs``, both in run space.

    Pixels are stored as one run block per layer, ``(rows, starts, ends,
    root)`` with the root id as it was then, and resolved through the
    union-find when read, the way ``validation.VoidFill`` keeps void runs.
    ``can_truncate(depth_lower_mm, volume_mm3)`` must be monotone (false stays
    false as both grow); once it is false for a root its runs are dropped at
    the next prune, so stored runs scale with the roots that could still be
    removed. ``budget`` prices the stored runs.
    """

    PRUNE_EVERY = 32
    #: Side of the tiles that group small components into one distance transform.
    WIDTH_TILE = 256

    def __init__(self, grid, settings, *, collect_runs=True, budget=None, can_truncate=None):
        self.grid = grid
        self.layer_height = float(settings['process']['layer_height_mm'])
        self.min_overlap = int(settings['support']['min_overlap_pixels'])
        self.collect_runs = bool(collect_runs)
        self.budget = budget
        self.can_truncate = can_truncate
        self.roots = []
        self.parent = []
        self.stored = {}
        self.stored_runs = 0
        self.peak_runs = 0
        self.layers_examined = 0
        self._prev = None
        self._since_prune = 0
        self._finished = None

    def find(self, ident):
        parent = self.parent
        top = ident
        while parent[top] != top:
            top = parent[top]
        while parent[ident] != top:
            parent[ident], ident = top, parent[ident]
        return top

    def representatives(self):
        """``find`` of every root id at once, as an array."""
        parent = np.asarray(self.parent, dtype=np.int64)
        while True:
            step = parent[parent]
            if np.array_equal(step, parent):
                return parent
            parent = step

    def _union(self, idents):
        """Merge roots into the smallest id, which keeps numbering deterministic."""
        idents = sorted({self.find(i) for i in idents})
        keep = self.roots[idents[0]]
        for other in idents[1:]:
            keep.absorb(self.roots[other])
            self.parent[other] = keep.id
        return keep.id

    def add(self, layer, labels, count, islands):
        """Fold one layer in; ``islands`` are the components ``analyze_layers`` flagged."""
        height = int(self.grid.height)
        count = int(count)
        islands = np.asarray(islands if islands is not None else (), dtype=np.int64)
        prev = self._prev
        open_prev = prev is not None and prev.label_root is not None
        self.layers_examined += 1
        if not open_prev and not len(islands):
            self._prev = _Frame(layer.index, labels, count, height)
            return
        native = _native()
        current = _Frame(layer.index, labels, count, height)
        starts, ends, offsets, run_labels, rows = current.runs()
        pairs = np.empty((0, 2), dtype=np.int32)
        if open_prev:
            ps, pe, _, plabels, prows = prev.runs()
            ptag = prev.label_root[plabels]
            kept = ptag < 0
            overlap = native.run_overlap(starts, ends, offsets, run_labels, count,
                                         *_subset(ps, pe, prows, kept, height))
            unsupported = np.flatnonzero(overlap[1:] < self.min_overlap) + 1
            held = ~kept
            pairs = native.run_pairs(starts, ends, offsets, run_labels,
                                     *_subset(ps, pe, prows, held, height),
                                     np.ascontiguousarray(ptag[held] + 1, dtype=np.int32),
                                     max(1, height))
        else:
            # Every predecessor pixel is kept, so the validation verdict is ours.
            unsupported = islands
        parents = {}
        for before, after in np.asarray(pairs).tolist():
            parents.setdefault(after, []).append(before - 1)
        is_unsupported = np.zeros(count + 1, dtype=bool)
        is_unsupported[unsupported] = True
        label_root = np.full(count + 1, -1, dtype=np.int64)
        if len(unsupported):
            present, first = np.unique(run_labels, return_index=True)
            first_run = np.full(count + 1, -1, dtype=np.int64)
            first_run[present] = first
            z = float(layer.z_mm)
            for component in unsupported.tolist():
                touched = parents.get(component)
                if touched:
                    label_root[component] = self._union(touched)
                    continue
                run = int(first_run[component])
                row, col = int(rows[run]), int(starts[run])
                ident = len(self.roots)
                self.roots.append(IslandRoot(ident, int(layer.index), row, col,
                                             [*self.grid.xy(row, col), z], self.collect_runs))
                self.parent.append(ident)
                label_root[component] = ident
        for component, touched in parents.items():
            if not is_unsupported[component]:
                for ident in touched:
                    self.roots[self.find(ident)].merged = True
        open_now = set()
        if len(unsupported):
            label_root[unsupported] = [self.find(r) for r in label_root[unsupported].tolist()]
            open_now = self._accumulate(layer, current, label_root, is_unsupported)
        if open_prev:
            before = {self.find(r) for r in np.unique(prev.label_root).tolist() if r >= 0}
            for ident in sorted(before - open_now):
                self.roots[ident].close_layer = int(layer.index)
        current.label_root = label_root if len(unsupported) else None
        self._prev = current

    def _accumulate(self, layer, frame, label_root, is_unsupported):
        """Add this layer's unsupported components to their roots; return the open roots."""
        starts, ends, _, run_labels, rows = frame.runs()
        grid = self.grid
        chosen = is_unsupported[run_labels]
        c_labels = run_labels[chosen].astype(np.int64)
        c_rows = rows[chosen].astype(np.int32)
        c_starts = starts[chosen]
        c_ends = ends[chosen]
        lengths = (c_ends - c_starts).astype(np.int64)
        run_root = label_root[c_labels]
        order = np.argsort(run_root, kind='stable')
        root_ids, first = np.unique(run_root[order], return_index=True)
        pixels = np.add.reduceat(lengths[order], first)
        row_lo = np.minimum.reduceat(c_rows[order], first)
        row_hi = np.maximum.reduceat(c_rows[order], first)
        col_lo = np.minimum.reduceat(c_starts[order], first)
        col_hi = np.maximum.reduceat(c_ends[order], first)
        widths = self._widths(c_labels, c_rows, c_starts, c_ends, lengths, label_root)
        index = int(layer.index)
        z = float(layer.z_mm)
        voxel = grid.dx * grid.dy * self.layer_height
        for ident, count, r0, r1, c0, c1 in zip(
                root_ids.tolist(), pixels.tolist(), row_lo.tolist(), row_hi.tolist(),
                col_lo.tolist(), col_hi.tolist()):
            root = self.roots[ident]
            root.pixels += count
            root.layer_pixels[index] = root.layer_pixels.get(index, 0) + count
            root.last_layer = max(root.last_layer, index)
            root.row_range = [min(root.row_range[0], r0), max(root.row_range[1], r1)]
            root.col_range = [min(root.col_range[0], c0), max(root.col_range[1], c1)]
            root.z_range = [min(root.z_range[0], z), max(root.z_range[1], z)]
            root.width_mm = max(root.width_mm, widths.get(ident, 0.0))
            if not root.runs_dropped and self.can_truncate is not None:
                depth = (index + 1 - root.birth_layer) * self.layer_height
                if not self.can_truncate(depth, root.pixels * voxel):
                    root.runs_dropped = True
        if self.collect_runs:
            dropped = np.fromiter((self.roots[i].runs_dropped for i in root_ids.tolist()),
                                  dtype=bool, count=len(root_ids))
            keep = ~dropped[np.searchsorted(root_ids, run_root)]
            if keep.any():
                self.stored[index] = (c_rows[keep], c_starts[keep].copy(), c_ends[keep].copy(),
                                      run_root[keep])
                self.stored_runs += int(keep.sum())
                self._since_prune += 1
                if self._since_prune >= self.PRUNE_EVERY:
                    self._prune()
            self.peak_runs = max(self.peak_runs, self.stored_runs)
            if self.budget is not None and self.stored_runs:
                self.budget.require(self.stored_runs * RUN_BYTES, 'island truncation runs')
        return set(root_ids.tolist())

    def _dropped(self, representatives):
        flags = np.fromiter((root.runs_dropped for root in self.roots), dtype=bool,
                            count=len(self.roots))
        return flags[representatives]

    def _prune(self):
        """Forget the stored runs of roots that can no longer be truncated."""
        self._since_prune = 0
        if not self.stored:
            return
        dropped = self._dropped(self.representatives())
        for index in list(self.stored):
            rows, starts, ends, ids = self.stored[index]
            alive = ~dropped[ids]
            if alive.all():
                continue
            self.stored_runs -= int((~alive).sum())
            if alive.any():
                self.stored[index] = (rows[alive], starts[alive], ends[alive], ids[alive])
            else:
                del self.stored[index]

    def runs_by_root(self, wanted=None):
        """``{root id: [(layer, rows, starts, ends), ...]}`` for stored, undropped roots."""
        if not self.stored:
            return {}
        representatives = self.representatives()
        dropped = self._dropped(representatives)
        wanted_mask = None
        if wanted is not None:
            wanted_mask = np.zeros(len(self.roots), dtype=bool)
            wanted_mask[np.asarray(sorted(wanted), dtype=np.int64)] = True
        result = {}
        for index in sorted(self.stored):
            rows, starts, ends, ids = self.stored[index]
            owners = representatives[ids]
            take = ~dropped[owners]
            if wanted_mask is not None:
                take &= wanted_mask[owners]
            if not take.any():
                continue
            owners = owners[take]
            order = np.argsort(owners, kind='stable')
            unique, first = np.unique(owners[order], return_index=True)
            bounds = list(first) + [len(order)]
            rows, starts, ends = rows[take][order], starts[take][order], ends[take][order]
            for slot, ident in enumerate(unique.tolist()):
                part = slice(bounds[slot], bounds[slot + 1])
                result.setdefault(ident, []).append((index, rows[part], starts[part], ends[part]))
        return result

    def _widths(self, labels, rows, starts, ends, lengths, label_root):
        """Thickest-point diameter per root on this layer, 2 x max in-component EDT.

        The nearest pixel outside a component is never in another component
        (it would be 4-adjacent to one of its pixels), so one transform over
        many components gives each the value of its own. Components are
        grouped by the tile of their first pixel and each group transforms its
        own bounding box, which keeps scattered small islands off a full-panel
        transform. A component that cannot beat its root's width is skipped:
        the largest EDT value ``m`` it can hold satisfies
        ``area >= pi (m - d/2)^2`` (Gauss circle, ``d`` the pixel diagonal).
        """
        grid = self.grid
        components, inverse = np.unique(labels, return_inverse=True)
        area = np.bincount(inverse, weights=lengths) * (grid.dx * grid.dy)
        roots = label_root[components]
        best = np.fromiter((self.roots[r].width_mm for r in roots.tolist()), dtype=float,
                           count=len(roots))
        bound = 2.0 * (np.sqrt(area / math.pi) + math.hypot(grid.dx, grid.dy))
        need = bound > best
        if not need.any():
            return {}
        take = need[inverse]
        slot = inverse[take]
        rows, starts, ends = rows[take], starts[take], ends[take]
        # Runs arrive row-major, so a component's first run is its first pixel.
        first_run = np.full(len(components), -1, dtype=np.int64)
        present, first = np.unique(slot, return_index=True)
        first_run[present] = first
        tile = self.WIDTH_TILE
        tiles_across = int(grid.width) // tile + 1
        comp_tile = np.full(len(components), -1, dtype=np.int64)
        picked = np.flatnonzero(need)
        comp_tile[picked] = ((rows[first_run[picked]] // tile).astype(np.int64) * tiles_across
                             + starts[first_run[picked]] // tile)
        run_tile = comp_tile[slot]
        order = np.lexsort((slot, run_tile))
        rows, starts, ends, slot, run_tile = (rows[order], starts[order], ends[order],
                                              slot[order], run_tile[order])
        widest = np.zeros(len(components), dtype=float)
        _, group_first = np.unique(run_tile, return_index=True)
        group_bounds = list(group_first) + [len(run_tile)]
        for g in range(len(group_first)):
            part = slice(group_bounds[g], group_bounds[g + 1])
            r, s, e, k = rows[part], starts[part], ends[part], slot[part]
            r0, c0 = int(r.min()) - 1, int(s.min()) - 1
            crop = np.zeros((int(r.max()) - r0 + 2, int(e.max()) - c0 + 1), dtype=bool)
            pr, pc = _run_columns(r - r0, s - c0, e - c0)
            crop[pr, pc] = True
            distance = ndi.distance_transform_edt(crop, sampling=(grid.dy, grid.dx))
            values = distance[pr, pc]
            run_lengths = (e - s).astype(np.int64)
            _, k_first = np.unique(k, return_index=True)
            pixel_first = (np.cumsum(run_lengths) - run_lengths)[k_first]
            widest[np.unique(k)] = np.maximum.reduceat(values, pixel_first)
        result = {}
        for ident, value in zip(roots[need].tolist(), (2.0 * widest[need]).tolist()):
            result[ident] = max(result.get(ident, 0.0), value)
        return result

    def finish(self):
        """The final roots, with depth, volume and area set; idempotent."""
        if self._finished is not None:
            return self._finished
        grid, height = self.grid, self.layer_height
        result = []
        for root in self.roots:
            if self.find(root.id) != root.id:
                continue
            root.open_at_end = root.close_layer is None
            if root.open_at_end or not root.merged:
                root.depth_mm = math.inf
            else:
                root.depth_mm = (root.close_layer - root.birth_layer) * height
            root.volume_mm3 = root.pixels * grid.dx * grid.dy * height
            root.max_area_mm2 = max(root.layer_pixels.values(), default=0) * grid.dx * grid.dy
            result.append(root)
        result.sort(key=lambda root: root.seed)
        self._finished = result
        return result


@dataclasses.dataclass(frozen=True)
class Decision:
    """What to do with one root.

    ``action`` is ``truncate`` or ``support`` from :meth:`IslandPolicy.classify`,
    and :meth:`IslandPolicy.final` may turn a support into ``truncate``,
    ``keep`` or ``fail``. ``reason`` is ``threshold``, ``keepout``,
    ``remaining`` or None. ``override_keepout`` means the support lands in a
    keepout on purpose; ``tip`` is the tip it should use there.
    """

    action: str
    reason: str | None = None
    override_keepout: bool = False
    tip: str | None = None
    flags: tuple = ()


class IslandPolicy:
    """``island_handling`` plus the keepout context the decisions need.

    ``truncate_small`` applies in both modes; the physical preset turns it off,
    a custom physical preset may turn it back on. Width is the thickest-point
    diameter, two times the largest in-component distance transform, which
    reads at most one pixel wider than the inscribed circle.
    """

    def __init__(self, handling, *, paint=None, keepouts=None, removed_contacts=None,
                 spacing_mm=None, removal_radius_mm=None, base_z_mm=None):
        self.handling = {**DEFAULTS, **(handling or {})}
        self.mode = self.handling['mode']
        if self.mode not in ('off', 'physical', 'keepout'):
            raise VoxelMillError('island_handling', 'island_handling.mode must be off, physical or keepout')
        self.paint = paint
        self.keepouts = keepouts
        #: Whether the caller supplied the keepout context at all (VM-148). A
        #: policy built from settings alone decides without paint, keep-outs or
        #: removed contacts and says so in the report.
        self.has_context = (paint is not None or keepouts is not None
                            or removed_contacts is not None)
        removed = np.asarray(list(removed_contacts) if removed_contacts is not None else (),
                             dtype=float).reshape(-1, 3)
        self.removed_contacts = removed
        self.spacing_mm = None if spacing_mm is None else float(spacing_mm)
        self.removal_radius_mm = (float(removal_radius_mm) if removal_radius_mm is not None
                                  else (self.spacing_mm / 2 if self.spacing_mm else None))
        self.base_z_mm = base_z_mm

    @classmethod
    def from_settings(cls, settings, *, paint=None, keepouts=None, removed_contacts=None,
                      spacing_mm=None, removal_radius_mm=None, base_z_mm=None):
        if spacing_mm is None:
            spacing_mm = ((settings or {}).get('support') or {}).get('spacing_mm')
        return cls(island_settings(settings), paint=paint, keepouts=keepouts,
                   removed_contacts=removed_contacts, spacing_mm=spacing_mm,
                   removal_radius_mm=removal_radius_mm, base_z_mm=base_z_mm)

    @classmethod
    def from_context(cls, settings, context, *, budget=None, cancel=None):
        """The policy of a saved keepout context (see :func:`context_dict`).

        Re-reads the mesh keep-outs with the stored placement matrix, so the
        decisions are those of the ``prepare`` run that wrote the context, under
        this call's ``island_handling`` settings.
        """
        from .keepout import KeepOuts
        from .paint import normalize_paint
        if not isinstance(context, dict) or context.get('version') != CONTEXT_VERSION:
            raise VoxelMillError('island_context', 'The island context is missing or of an unknown version')
        specs = [dict(spec) for spec in context.get('keepouts') or ()]
        matrix = context.get('matrix')
        keepouts = (KeepOuts.load(specs, np.asarray(matrix, dtype=float), budget=budget, cancel=cancel)
                    if specs else None)
        return cls.from_settings(
            settings, paint=normalize_paint(context.get('paint')), keepouts=keepouts,
            removed_contacts=[tuple(point) for point in context.get('removed_contacts') or ()],
            spacing_mm=context.get('spacing_mm'),
            removal_radius_mm=context.get('removal_radius_mm'))

    @property
    def active(self):
        return self.mode != 'off'

    @property
    def in_keepout(self):
        """``in_keepout`` with ``auto`` resolved for the mode."""
        value = self.handling['in_keepout']
        if value == 'auto':
            return 'support' if self.mode == 'physical' else 'truncate'
        return value

    def max_truncation_depth_mm(self):
        """Deepest root :meth:`classify` could ever truncate."""
        depth = 0.0
        if self.handling['truncate_small']:
            depth = max(depth, float(self.handling['small_max_depth_mm']))
        if self.in_keepout == 'truncate':
            depth = max(depth, float(self.handling['keepout_max_depth_mm']))
        return depth

    def can_truncate(self, final=True):
        """A monotone ``(depth_lower_mm, volume_mm3) -> bool`` for the tracker's pruning."""
        if not self.active:
            return lambda depth, volume: False
        depth_limit = self.max_truncation_depth_mm() + _TOLERANCE
        remaining = final and self.handling['remaining'] == 'truncate'
        cap = float(self.handling['remaining_max_volume_mm3'])
        fallback = float(self.handling['keepout_fallback_max_volume_mm3'])
        if cap > 0 and fallback > cap:
            # An override island may still be truncated up to the fallback volume.
            cap = fallback

        def check(depth, volume):
            if depth <= depth_limit:
                return True
            return remaining and (cap <= 0 or volume <= cap * (1 + _TOLERANCE))
        return check

    def blocked(self, roots):
        """Per root: ``(all births in a keepout, sorted keepout sources)``."""
        roots = list(roots)
        if not roots:
            return []
        from .keepout import contact_blocked
        points = np.asarray([birth[3] for root in roots for birth in root.births],
                            dtype=float).reshape(-1, 3)
        use_removed = self.handling['removed_contacts_as_keepouts']
        flags = contact_blocked(
            points, paint=self.paint, spacing_mm=self.spacing_mm, keepouts=self.keepouts,
            removed_contacts=self.removed_contacts if use_removed else None,
            removal_radius_mm=self.removal_radius_mm)
        result, at = [], 0
        for root in roots:
            span = slice(at, at + len(root.births))
            at = span.stop
            sources = sorted(key for key in ('paint', 'mesh', 'removed') if flags[key][span].any())
            result.append((bool(flags['any'][span].all()), sources))
        return result

    def classify(self, root, blocked=None):
        """Truncate or support one finished root (see :meth:`classify_all`)."""
        if blocked is None:
            blocked = self.blocked([root])[0]
        return self._classify(root, blocked[0])

    def classify_all(self, roots):
        """:meth:`classify` for many roots with one batched keepout query."""
        roots = list(roots)
        if not self.active:
            return [Decision('support') for _ in roots]
        return [self._classify(root, inside) for root, (inside, _) in zip(roots, self.blocked(roots))]

    def _classify(self, root, inside):
        handling = self.handling
        if not self.active:
            return Decision('support')
        depth = root.depth_mm
        if inside:
            action = self.in_keepout
            if action == 'truncate':
                if depth <= float(handling['keepout_max_depth_mm']) + _TOLERANCE:
                    return Decision('truncate', 'keepout')
                return Decision('support', 'keepout', True, handling['keepout_override_tip'])
            return Decision('support', 'keepout', True, action)
        if handling['truncate_small'] and depth <= float(handling['small_max_depth_mm']) + _TOLERANCE:
            area_cap = float(handling['small_max_area_mm2'])
            width_cap = float(handling['small_max_width_mm'])
            if ((area_cap <= 0 or root.max_area_mm2 <= area_cap + _TOLERANCE)
                    and (width_cap <= 0 or root.width_mm <= width_cap + _TOLERANCE)):
                return Decision('truncate', 'threshold')
        return Decision('support')

    def final(self, root, decision):
        """A support-class root that is still an island after correction."""
        if decision.action != 'support':
            return decision
        remaining = self.handling['remaining'] if self.active else 'keep'
        if remaining == 'truncate':
            cap = float(self.handling['remaining_max_volume_mm3'])
            if cap > 0 and root.volume_mm3 > cap * (1 + _TOLERANCE):
                if decision.override_keepout:
                    # VM-150: a keepout island that no route reached, past the
                    # ordinary cap. It is truncated up to its own, larger cap and
                    # otherwise kept with a flag that names what to change.
                    limit = float(self.handling['keepout_fallback_max_volume_mm3'])
                    if limit > 0 and root.volume_mm3 <= limit * (1 + _TOLERANCE):
                        return Decision('truncate', 'remaining', flags=('keepout_fallback',))
                    return dataclasses.replace(decision, action='keep',
                                               flags=('over_volume_cap', 'keepout_unroutable'))
                return dataclasses.replace(decision, action='keep', flags=('over_volume_cap',))
            return Decision('truncate', 'remaining')
        if remaining == 'fail':
            return dataclasses.replace(decision, action='fail')
        return dataclasses.replace(decision, action='keep')


def _round(values, digits=4):
    return [round(float(v), digits) for v in values]


def _record(ident, root, decision, sources, grid):
    x0, y0 = grid.x0 + root.col_range[0] * grid.dx, grid.y0 + root.row_range[0] * grid.dy
    x1, y1 = grid.x0 + root.col_range[1] * grid.dx, grid.y0 + (root.row_range[1] + 1) * grid.dy
    births = sorted(root.births, key=lambda birth: birth[:3])
    return {
        'id': ident,
        'action': decision.action,
        'reason': decision.reason,
        'override': bool(decision.override_keepout),
        'tip': decision.tip,
        'flags': list(decision.flags),
        'first_layer': int(root.birth_layer),
        'last_layer': int(root.last_layer),
        'depth_mm': None if math.isinf(root.depth_mm) else float(root.depth_mm),
        'merged': bool(root.merged),
        'open_at_end': bool(root.open_at_end),
        'volume_mm3': float(root.volume_mm3),
        'pixels': int(root.pixels),
        'max_area_mm2': float(root.max_area_mm2),
        'width_mm': float(root.width_mm),
        'bbox_mm': [_round([x0, y0, root.z_range[0]]), _round([x1, y1, root.z_range[1]])],
        'births': len(births),
        'birth_positions_mm': [_round(birth[3]) for birth in births[:BIRTH_POSITIONS]],
        'seed': list(root.seed),
        'keepout_sources': list(sources),
        'runs_kept': not root.runs_dropped,
    }


class TruncationPlan:
    """The decided roots and, in memory, the runs of the truncated ones.

    :meth:`apply` zeroes a layer's removed pixels copy-on-write, so a layer
    with nothing removed is passed through as the same array. Only seeds and
    records survive :meth:`to_dict`; :func:`replay_plan` finds the pixels
    again from the seeds on the same layer stream.
    """

    def __init__(self, records=(), runs=None, *, metrics=None):
        self.records = list(records)
        self._runs = dict(runs or {})
        self.metrics = dict(metrics or {})
        self._by_layer = None

    def _layers(self):
        if self._by_layer is None:
            gathered = {}
            for ident in sorted(self._runs):
                for index, rows, starts, ends in self._runs[ident]:
                    gathered.setdefault(index, []).append((rows, starts, ends))
            self._by_layer = {
                index: tuple(np.concatenate([part[k] for part in parts]) for k in range(3))
                for index, parts in gathered.items()}
        return self._by_layer

    @property
    def layers(self):
        """Layer indices with removed pixels."""
        return set(self._layers())

    @property
    def truncated(self):
        return [record for record in self.records if record['action'] == 'truncate']

    @property
    def needs_replay(self):
        """True when a truncated record has no pixels here (a plan read from disk)."""
        return any(record['id'] not in self._runs for record in self.truncated)

    def apply(self, index, mask):
        """``mask`` with this layer's truncated pixels zeroed; the same array when none."""
        entry = self._layers().get(int(index))
        if entry is None:
            return mask
        rows, columns = _run_columns(*entry)
        out = np.array(mask, copy=True)
        out[rows, columns] = 0
        return out

    def runs_for(self, record_id):
        """``(layer, rows, starts, ends)`` of one truncated record, in layer order."""
        for entry in sorted(self._runs.get(record_id, ()), key=lambda item: item[0]):
            yield entry

    def totals(self):
        """Truncated count, volume and pixels per reason, plus kept/supported counts."""
        result = {}
        for record in self.truncated:
            entry = result.setdefault(record['reason'], {'count': 0, 'volume_mm3': 0.0, 'pixels': 0})
            entry['count'] += 1
            entry['volume_mm3'] += record['volume_mm3']
            entry['pixels'] += record['pixels']
        return result

    def counts(self):
        """Records per action."""
        result = {}
        for record in self.records:
            result[record['action']] = result.get(record['action'], 0) + 1
        return result

    def to_dict(self):
        return {'version': PLAN_VERSION, 'records': [dict(record) for record in self.records],
                'metrics': dict(self.metrics)}

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict) or data.get('version') != PLAN_VERSION:
            raise VoxelMillError('truncation_plan', f'Truncation plan must be version {PLAN_VERSION}')
        records = data.get('records')
        if not isinstance(records, list):
            raise VoxelMillError('truncation_plan', 'Truncation plan records must be a list')
        for record in records:
            if not isinstance(record, dict) or not {'id', 'action', 'seed'} <= set(record):
                raise VoxelMillError('truncation_plan', 'Each truncation plan record needs id, action and seed')
        return cls([dict(record) for record in records], metrics=data.get('metrics') or {})


class TruncatingLayerStream:
    """A layer stream with a plan's truncated pixels removed; other attributes pass through."""

    def __init__(self, stream, plan):
        self.stream = stream
        self.plan = plan

    def __iter__(self):
        for layer in self.stream:
            mask = self.plan.apply(layer.index, layer.mask)
            yield layer if mask is layer.mask else dataclasses.replace(layer, mask=mask)

    def __getattr__(self, name):
        if name in ('stream', 'plan'):
            raise AttributeError(name)
        return getattr(self.stream, name)


def track_islands(layer_stream, settings, *, grid, budget=None, cancel=None, progress=no_progress,
                  collect_runs=True, can_truncate=None):
    """One labeling pass with an :class:`IslandTracker`; returns ``(tracker, report)``.

    The pass is ``validation.analyze_layers`` itself, with voids and growth off,
    so the labeling (4-connected, nonzero is material, ``min_overlap_pixels``)
    is the validation's by construction.
    """
    from .validation import analyze_layers
    budget = budget or ResourceBudget(**settings.get('resources', {}))
    tracker = IslandTracker(grid, settings, collect_runs=collect_runs, budget=budget,
                            can_truncate=can_truncate)
    report = analyze_layers(layer_stream, grid, settings, cancel=cancel or CancellationToken(),
                            budget=budget, progress=progress, max_examples=0,
                            track_voids=False, check_growth=False, island_tracker=tracker)
    tracker.finish()
    return tracker, report


def _metrics(tracker, report, policy, final, settings):
    return {
        'mode': policy.mode, 'final': bool(final),
        'island_components': int(report.metrics.get('island_components', 0)),
        'roots': len(tracker.finish()),
        'peak_stored_runs': int(tracker.peak_runs),
        'layer_height_mm': tracker.layer_height,
        'pixel_pitch_mm': [tracker.grid.dx, tracker.grid.dy],
        # The lattice the seeds are pixels of; a plan from before the key is [0, 0].
        'raster_phase_px': list(settings['printer'].get('raster_phase_px', (0.0, 0.0))),
        'min_overlap_pixels': tracker.min_overlap,
        'depth_basis': 'layers from the first birth until the first layer without an '
                       'unsupported component; never joining supported material is infinite',
        'width_basis': 'two times the largest in-component distance transform on any layer',
    }


def plan_truncation(layer_stream, settings, policy, *, grid, budget=None, cancel=None,
                    progress=no_progress, final=True):
    """Track, decide and keep the pixels of the roots to truncate, in one pass.

    ``final=True`` treats every support-class root as one correction did not
    fix (:meth:`IslandPolicy.final`): use it for the scan of the supported
    assembly. ``final=False`` leaves support-class roots as ``support`` for the
    caller to give contacts. A policy that is not active plans nothing and does
    not read the stream.
    """
    if not policy.active:
        return TruncationPlan(metrics={'mode': policy.mode, 'final': bool(final), 'roots': 0})
    tracker, report = track_islands(layer_stream, settings, grid=grid, budget=budget,
                                    cancel=cancel, progress=progress,
                                    can_truncate=policy.can_truncate(final))
    roots = tracker.finish()
    blocked = policy.blocked(roots)
    decisions = [policy.classify(root, entry) for root, entry in zip(roots, blocked)]
    if final:
        decisions = [policy.final(root, decision) for root, decision in zip(roots, decisions)]
    return _build_plan(tracker, decisions, blocked, _metrics(tracker, report, policy, final, settings))


def _build_plan(tracker, decisions, blocked, metrics):
    roots = tracker.finish()
    truncated = {root.id for root, decision in zip(roots, decisions)
                 if decision.action == 'truncate'}
    stored = tracker.runs_by_root(truncated) if truncated else {}
    records, runs = [], {}
    for ident, (root, decision, (_, sources)) in enumerate(zip(roots, decisions, blocked)):
        record = _record(ident, root, decision, sources, tracker.grid)
        if decision.action == 'truncate':
            if root.id in stored:
                runs[ident] = stored[root.id]
            else:
                record['flags'] = [*record['flags'], 'pixels_unavailable']
        records.append(record)
    plan = TruncationPlan(records, runs, metrics=metrics)
    plan.metrics['totals'] = plan.totals()
    plan.metrics['counts'] = plan.counts()
    return plan


def replay_plan(layer_stream, saved, settings, *, grid, budget=None, cancel=None,
                progress=no_progress):
    """Recover a saved plan's pixels from its seeds on the same layer stream.

    Nothing is pruned on a replay, so the runs of every root are held until
    the plan is built; ``budget`` bounds them.

    Each root found is matched to a saved record by seed and takes that
    record's decision. A root no saved record names is listed as ``support``
    with the flag ``not_in_saved_plan``; a saved record no root matches is
    listed in ``metrics['unmatched_seeds']``.
    """
    tracker, report = track_islands(layer_stream, settings, grid=grid, budget=budget,
                                    cancel=cancel, progress=progress)
    roots = tracker.finish()
    by_seed = {tuple(record['seed']): record for record in saved.records}
    decisions, matched = [], set()
    for root in roots:
        record = by_seed.get(root.seed)
        if record is None:
            decisions.append(Decision('support', flags=('not_in_saved_plan',)))
            continue
        matched.add(root.seed)
        decisions.append(Decision(record['action'], record.get('reason'),
                                  bool(record.get('override')), record.get('tip'),
                                  tuple(record.get('flags') or ())))
    blocked = [(False, list(by_seed[root.seed].get('keepout_sources') or ()))
               if root.seed in by_seed else (False, []) for root in roots]
    metrics = {**saved.metrics, 'replayed': True,
               'island_components': int(report.metrics.get('island_components', 0)),
               'unmatched_seeds': [list(seed) for seed in by_seed if seed not in matched]}
    # Seeds are pixels (layer, row, column) of one lattice. A plan saved on another
    # phase (before VM-144 every plan was on [0, 0]) lands up to a pixel away, so its
    # seeds can miss; say so instead of leaving the user to read the unmatched list.
    saved_phase = [float(v) for v in saved.metrics.get('raster_phase_px', (0.0, 0.0))]
    current_phase = [float(v) for v in settings['printer'].get('raster_phase_px', (0.0, 0.0))]
    metrics['raster_phase_px'] = current_phase
    metrics['saved_raster_phase_px'] = saved_phase
    metrics['raster_phase_mismatch'] = saved_phase != current_phase
    if saved_phase != current_phase:
        metrics['raster_phase_note'] = (
            f'the plan was saved on raster phase {saved_phase} px and is replayed on {current_phase} px; '
            f'seeds can move by a pixel, so check unmatched_seeds, or restore printer.raster_phase_px '
            f'to {saved_phase} to replay it exactly')
    return _build_plan(tracker, decisions, blocked, metrics)
