"""Shared exact assembly and explicitly reported, grouped raster fallback.

The raster path preserves authored model triangles. Its STL is a soup carrier;
only comparison with a fresh grouped raster establishes what that carrier slices
into. It is never presented as a repaired or boolean-resolved solid.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import numpy as np

from . import geometry
from .contracts import CancellationToken, VoxelMillError, Diagnostic, Layer, ResourceBudget, no_progress
from .resources import resolve_exact_union_max_faces, exact_union_estimate_gib
from .raster import (RasterGrid, layers_for_top, antialias_factor, require_supersample_buffer,
                     resolve_layer_range, slice_coverage)
from .repair import voxel_repair

EXACT_FAILURES = frozenset(('degenerate_triangles', 'weld_rejected', 'invalid_solid',
                            'self_intersections', 'union_failed'))


@dataclass
class PartGroup:
    name: str
    triangles: np.ndarray
    orientation: str


@dataclass
class PreparedModel:
    triangles: np.ndarray
    solid: object
    settings: dict
    repair: dict
    cavity_fill: dict | None
    exact_union_attempted: bool
    blocked_by: list

    @property
    def bounds(self):
        return geometry.triangle_bounds(self.triangles)


def prepare_model(triangles, settings, *, budget=None, cancel=None, progress=no_progress,
                  source_volume=None):
    """Apply one ingestion/repair policy for both the CLI and the editor."""
    cancel = cancel or CancellationToken()
    budget = budget or ResourceBudget(**settings['resources'])
    cancel.check()
    policy = settings['repair']['aggressiveness']
    attempted, solid, blocked = policy != 'none', None, []
    repair = {'operation': 'none', 'max_displacement_mm': 0.0,
              'volumetric_repair': 'not_run'}
    if policy == 'aggressive':
        solid, repair = voxel_repair(triangles, geometry.triangle_bounds(triangles, cancel=cancel),
                                     settings, budget=budget, cancel=cancel, progress=progress,
                                     source_volume_mm3=source_volume)
    elif policy == 'none':
        blocked.append({'code': 'repair_disabled', 'message': 'repair=none uses authored triangles without solid conversion'})
    else:
        try:
            solid, repair = geometry.mesh_to_manifold(triangles, budget, settings['repair'], cancel)
        except VoxelMillError as error:
            if error.code not in EXACT_FAILURES:
                raise
            blocked.append(error.to_dict())
    if solid is None and settings['assembly']['union'] == 'exact':
        raise VoxelMillError('exact_union_unavailable', 'Exact union required but model solid conversion is unavailable',
                        {'findings': blocked, 'exact_union_attempted': attempted})
    cavity = None
    if settings['repair']['seal_voids']:
        if solid is None:
            cavity = {'status': 'not_run',
                      'reason': 'the raster union path has no solid to decompose; seal_voids requires the exact path or repair.aggressiveness = "aggressive"',
                      'consequence': 'enclosed voids are reported by the layer analysis rather than filled'}
        else:
            solid, cavity = geometry.fill_enclosed_cavities(solid)
    model_triangles = (geometry.manifold_triangles(solid, np.float32)
                       if solid is not None else triangles)
    return PreparedModel(model_triangles, solid, settings, repair, cavity, attempted, blocked)


@dataclass
class Assembly:
    groups: tuple[PartGroup, ...]
    solid: object
    settings: dict
    report: dict
    # Z of the raft top (0 without a raft): layers below it are raft only, so
    # a per-layer model/support audit can skip them.
    raft_top_mm: float = 0.0
    # (solid, arrays) while a caller holds the extracted triangles; see
    # hold_triangles. Not part of equality, repr or dataclasses.replace.
    _held: object = field(default=None, init=False, repr=False, compare=False)

    @property
    def triangle_arrays(self):
        """The assembly as triangle arrays; extracted once while held.

        Extracting the float64 triangles of an exact solid costs about 72
        bytes per face and the same time again for every access. Between
        ``hold_triangles`` and ``release_triangles`` the extraction is kept and
        shared by every consumer; otherwise each access extracts afresh, so a
        long-lived assembly (the GUI keeps one) never pins the array. A held
        array is dropped automatically if ``solid`` is reassigned.
        """
        if self.solid is None:
            return tuple(g.triangles for g in self.groups)
        held = self._held
        if held is not None and held[0] is self.solid:
            return held[1]
        arrays = (geometry.manifold_triangles(self.solid),)
        if held is not None:
            self._held = (self.solid, arrays)
        return arrays

    def hold_triangles(self):
        """Keep the next ``triangle_arrays`` extraction until released."""
        if self._held is None:
            self._held = (None, ())

    def release_triangles(self):
        """Drop the held extraction. Call once after the last consumer."""
        self._held = None

    @property
    def triangles_held(self):
        return self._held is not None and self._held[0] is self.solid and self.solid is not None

    @property
    def bounds(self):
        if self.solid is not None:
            return np.asarray(self.solid.bounding_box()).reshape(2, 3)
        bounds = np.asarray([geometry.triangle_bounds(g.triangles) for g in self.groups])
        return np.stack((bounds[:, 0].min(axis=0), bounds[:, 1].max(axis=0)))

    def num_tri(self):
        return int(self.solid.num_tri()) if self.solid is not None else sum(len(g.triangles) for g in self.groups)

    def soup_triangles(self, budget):
        """Bound the single-array allocation required by coarse drainage."""
        budget.require(self.num_tri() * 160 + 192 * 1024**2, 'assembly drainage triangles')
        arrays = self.triangle_arrays
        return arrays[0] if len(arrays) == 1 else np.concatenate(arrays)

    def bounding_box(self):
        return self.bounds.ravel().tolist()

    def volume(self):
        return float(self.solid.volume()) if self.solid is not None else None

    def diagnostics(self):
        if self.solid is not None:
            return []
        skipped = self.report.get('exact_union_skipped')
        source = (f", auto from the {skipped['memory_budget_gib']:g} GiB memory budget; the exact union is "
                  f"estimated at {skipped['estimated_exact_gib']:g} GiB"
                  if skipped and skipped.get('limit_source') == 'auto' else '')
        why = (f" (the assembly has {skipped['faces']} triangles, above "
               f"assembly.exact_union_max_faces = {skipped['max_faces']}{source})") if skipped else ''
        failed = next((f for f in self.report.get('exact_union_blocked_by', ())
                       if f.get('code') == 'exact_union_unavailable'), None)
        if failed is not None and not why:
            peak = failed.get('peak_rss_bytes') or 0
            why = (f" ({failed['message']}"
                   + (f", peak {peak / 1024**3:.2f} GiB resident" if peak else '') + ')')
        return [Diagnostic('exact_union_unavailable',
                           f'Raster union used{why}; exported STL is a triangle soup, not a certified solid',
                           severity='warning', details=self.report)]


def assemble(model, support_solids, raft, *, budget=None, cancel=None, exact=True):
    """Try the exact union; otherwise OR model and trusted generated occupancy.

    ``exact=False`` skips the boolean union and returns the grouped raster
    assembly only. The island scan reads nothing but the groups, so a search
    pass that is not the final answer need not pay for the union.
    """
    import manifold3d as m
    cancel = cancel or CancellationToken()
    budget = budget or ResourceBudget(**model.settings['resources'])
    cancel.check()
    generated = [*support_solids] + ([raft] if raft is not None else [])
    # Extraction yields float64 arrays, concatenation and float32 conversion
    # briefly coexist. Account for them before allocating the trusted group.
    budget.require(len(model.triangles) * 36 + sum(s.num_tri() for s in generated) * 180
                   + 192 * 1024**2, 'assembly triangle groups')
    groups = [PartGroup('model', model.triangles, 'untrusted' if model.solid is None else 'accepted_solid')]
    if generated:
        groups.append(PartGroup('supports_and_raft',
                                np.concatenate([geometry.manifold_triangles(s, np.float32) for s in generated]),
                                'closed_positive'))
    solid, blocked = None, list(model.blocked_by)
    limit, limit_source = resolve_exact_union_max_faces(
        model.settings['assembly'].get('exact_union_max_faces', 0), budget.memory_gib)
    faces = len(model.triangles) + sum(s.num_tri() for s in generated)
    too_large = bool(limit) and faces > limit
    face_limit = None
    if too_large and model.solid is not None and exact:
        face_limit = {'reason': 'face_limit', 'faces': faces, 'max_faces': limit,
                      'limit_source': limit_source,
                      'estimated_exact_gib': round(exact_union_estimate_gib(faces), 2),
                      'memory_budget_gib': float(budget.memory_gib),
                      'setting': 'assembly.exact_union_max_faces'}
        how = (f'{limit} (auto, from the {budget.memory_gib:g} GiB memory budget; the exact union of '
               f'this assembly is estimated at {face_limit["estimated_exact_gib"]:g} GiB; '
               f'set the setting to 0 for no limit)' if limit_source == 'auto' else f'{limit}')
        blocked.append({'code': 'exact_union_face_limit',
                        'message': f'the assembly has {faces} triangles, above assembly.exact_union_max_faces = {how}',
                        'faces': faces, 'max_faces': limit, 'limit_source': limit_source,
                        'estimated_exact_gib': face_limit['estimated_exact_gib'],
                        'memory_budget_gib': face_limit['memory_budget_gib']})
        if model.settings['assembly']['union'] == 'exact':
            raise VoxelMillError('exact_union_unavailable',
                                 f'Exact union required, but the assembly has {faces} triangles, above '
                                 f'assembly.exact_union_max_faces = {how}', {'findings': blocked})
    union_record = None
    if model.solid is not None and exact and face_limit is None:
        from .geomsafe import safe_union
        try:
            # A small plate is the same single batch_boolean as always; a
            # large one is chunked and, by default, isolated in a child so a
            # manifold3d segfault or an OOM kill falls back to the raster union.
            outcome = safe_union([model.solid, *generated], settings=model.settings,
                                 budget=budget, cancel=cancel)
            solid = outcome.solid
            union_record = outcome.record()
            if outcome.warning is not None:
                blocked.append(outcome.warning)
        except ValueError as error:
            blocked.append({'code': 'union_failed', 'message': str(error)})
        cancel.check()
        if solid is not None and (solid.status() != m.Error.NoError or solid.is_empty()):
            blocked.append({'code': 'union_failed', 'manifold_status': str(solid.status())})
            solid = None
    if exact and solid is None and model.settings['assembly']['union'] == 'exact':
        raise VoxelMillError('exact_union_unavailable', 'Exact boolean union is unavailable', {'findings': blocked})
    support_fill = None
    if model.settings['repair'].get('support_void_policy') == 'fill':
        if solid is not None:
            # All enclosed shells after union, including support-created pockets.
            # Drainage necks / tip crevices are not closed shells and stay.
            solid, support_fill = geometry.fill_enclosed_cavities(solid)
        else:
            support_fill = {
                'status': 'not_run',
                'operation': 'fill_enclosed_shells',
                'reason': 'support_void_policy=fill needs an exact union solid to decompose',
                'consequence': 'enclosed voids remain reported by layer analysis; drainage necks are never filled by this policy',
            }
    if face_limit is not None:
        # What the exact solid would have given, so the report says what is missing.
        face_limit['skipped'] = ['boolean-resolved supported.stl (it is a triangle soup)',
                                 'post-union cleanup (assembly.union_cleanup_max_faces)',
                                 *(['assembly.support_void_policy = fill'] if support_fill is not None else [])]
    report = {'union': 'exact' if solid is not None else 'raster',
              'exact_union_attempted': model.exact_union_attempted,
              'exact_union_blocked_by': blocked,
              'cavity_fill': model.cavity_fill,
              'support_cavity_fill': support_fill,
              **({'exact_union_skipped': face_limit} if face_limit is not None else {}),
              **({'exact_union_run': union_record}
                 if union_record is not None and union_record['path'] != 'batch' else {}),
              'groups': [{'name': g.name, 'triangles': len(g.triangles), 'orientation': g.orientation} for g in groups],
              'max_displacement_mm': 0.0,
              'establishes': 'boolean-resolved solid' if solid is not None else 'independent occupancy OR on the printer lattice; exported carrier requires raster parity',
              'does_not_establish': 'physical printability' if solid is not None else 'the exported STL is not a certified valid closed solid; it is not boolean-resolved or repaired'}
    return Assembly(tuple(groups), solid, model.settings, report,
                    raft_top_mm=geometry.raft_top_mm(model.settings) if raft is not None else 0.0)


class UnionLayerStream:
    """One layer at a time, without signed-winding cancellation between groups.

    With ``process.antialias_levels`` > 1, model groups receive coverage
    grayscale. Support/raft groups stay binary unless
    ``process.antialias_supports`` is true, then OR'd as full 255 onto the
    model coverage. A soup with no separate support group sets
    ``antialias_supports_unseparated`` when supports would otherwise stay binary.

    ``layer_range`` is an inclusive ``(first_index, last_index)`` pair of
    absolute build layer indices, or ``None`` for the whole build. Only that
    range is yielded and every ``Layer.index`` stays absolute, so a finding from
    a partial scan still names the layer the printer will expose. Island
    detection compares a layer against the one below it, so a caller that wants
    a correct verdict at layer ``lo`` must ask for ``lo - 1`` as the first
    index; ``analyze_layers`` skips the check on the first layer it sees,
    having no predecessor to compare it against.
    """
    def __init__(self, groups, bounds, settings, *, grid=None, layer_count=None,
                 layer_range=None, budget=None, cancel=None, progress=no_progress):
        from . import _native
        self.cancel = cancel or CancellationToken()
        self.budget = budget or ResourceBudget(**settings['resources'])
        self.settings = settings
        self.grid = grid if grid is not None else RasterGrid.for_bounds(bounds, settings)
        self.layer_height = settings['process']['layer_height_mm']
        self.layer_count = (layers_for_top(bounds[1][2], self.layer_height)
                            if layer_count is None else layer_count)
        self.first_index, self.last_index = resolve_layer_range(layer_range, self.layer_count)
        self.scan_count = max(0, self.last_index - self.first_index + 1)
        groups = tuple(groups)
        if not groups:
            raise VoxelMillError('invalid_mesh', 'Raster union needs at least one group')
        self.groups = groups
        self.antialias_levels = antialias_factor(settings)
        self.antialias_supports = bool(settings['process'].get('antialias_supports', False))
        self._support_names = frozenset({'supports_and_raft', 'supports', 'raft'})
        has_support = any(g.name in self._support_names or g.name.startswith('support')
                          for g in groups)
        has_model = any(g.name == 'model' or g.name not in self._support_names
                        for g in groups)
        # Separated model+support lets us keep tips binary; a single group cannot.
        self.antialias_supports_unseparated = (
            self.antialias_levels > 1 and not self.antialias_supports
            and not (has_support and has_model and len(groups) > 1))
        self.budget.require(self.grid.width * self.grid.height * 74 +
                            sum(len(g.triangles) for g in groups) * 80 + 192 * 1024**2,
                            'grouped raster validation')
        if self.antialias_levels > 1:
            require_supersample_buffer(self.budget, self.grid, self.antialias_levels)
        self.cancel.check()
        self.native = [_native.Rasterizer(g.triangles, self.cancel.check) for g in groups]
        self.progress = progress
        self.consumed = False
        self.open_rows = self.open_layers = self.negative_winding_crossings = self.filled_pixels = 0

    def _group_levels(self, group):
        if self.antialias_levels <= 1:
            return 1
        is_support = (group.name in self._support_names or group.name.startswith('support'))
        if is_support and not self.antialias_supports:
            return 1
        return self.antialias_levels

    def __iter__(self):
        if self.consumed:
            raise VoxelMillError('stream_consumed', 'Create a fresh layer stream for another pass')
        self.consumed = True
        g = self.grid
        levels = self.antialias_levels
        last = min(self.last_index, self.layer_count - 1)
        self.scan_count = max(0, last - self.first_index + 1)
        scanned = 0
        # Binary groups on an AA lattice OR in as full intensity, not occupancy 1.
        fill = 255 if levels > 1 else 1
        for index in range(self.first_index, last + 1):
            self.cancel.check()
            z = (index + .5) * self.layer_height
            mask = None
            open_rows = 0
            for group, native in zip(self.groups, self.native):
                group_levels = self._group_levels(group)
                if group_levels > 1:
                    if mask is None:
                        mask = np.zeros((g.height, g.width), dtype=np.uint8)
                    result = slice_coverage(native, z, g, group_levels,
                                            self.cancel.check, 'nonzero', budget=self.budget)
                    np.maximum(mask, result['mask'], out=mask)
                else:
                    if mask is None:
                        mask = np.empty((g.height, g.width), dtype=np.uint8)
                        combine = 'replace'
                    else:
                        combine = 'or'
                    result = native.slice_into(z, mask, g.x0, g.y0, g.dx, g.dy,
                                               self.cancel.check, 'nonzero', combine, fill)
                open_rows += int(result['odd_rows'])
                self.negative_winding_crossings += int(result['negative_winding_crossings'])
            self.open_rows += open_rows
            self.open_layers += bool(open_rows)
            self.filled_pixels += int(np.count_nonzero(mask))
            scanned += 1
            self.progress('union_raster', scanned, self.scan_count)
            yield Layer(index, z, mask)

    def diagnostics(self):
        if not self.open_rows:
            return []
        return [Diagnostic('open_contours', 'A raster union group has unclosed contours',
                           details={'open_rows': self.open_rows, 'open_layers': self.open_layers,
                                    'layers': self.layer_count})]


SUPPORT_GROUP_NAMES = frozenset({'supports_and_raft', 'supports', 'raft'})


def _is_support_group(group):
    return group.name in SUPPORT_GROUP_NAMES or group.name.startswith('support')


def volume_tap(layers, assembly, grid, settings, *, budget=None, cancel=None,
               model_mask_sink=None):
    """Wrap ``layers`` in a :class:`GroupVolumeTap` for a grouped assembly.

    ``None`` when there is no assembly or it has no model group, so nothing
    can be split. With no support group every pixel is model and no extra
    raster is needed. ``model_mask_sink`` is passed to the tap.
    """
    groups = tuple(getattr(assembly, 'groups', None) or ())
    model = [g.triangles for g in groups if not _is_support_group(g)]
    if not model:
        return None
    if len(model) == len(groups):
        return GroupVolumeTap(layers, None, grid, settings, budget=budget, cancel=cancel,
                              model_mask_sink=model_mask_sink)
    triangles = model[0] if len(model) == 1 else np.concatenate(model)
    return GroupVolumeTap(layers, triangles, grid, settings, budget=budget, cancel=cancel,
                          model_mask_sink=model_mask_sink)


class GroupVolumeTap:
    """Pass layers through unchanged while measuring how many are model pixels.

    Wraps whatever stream ``analyze_layers`` reads (the reopened STL, or its
    parity check) and rasterizes the model group on the same grid, at the same
    antialias level, at each yielded layer's Z. A pixel counts as model when
    both the model raster and the layer are nonzero, so the model count never
    exceeds the union count and ``supports = total - model`` is exact and
    nonnegative. Support tips that penetrate the model count as model.
    ``model_triangles=None`` means the assembly has no supports: every pixel
    is model and nothing extra is rasterized.

    ``model_mask_sink``, when given, is called as ``sink(layer_index, z_mm,
    model_mask)`` once per layer, in layer order, so a per-layer audit can AND
    the model with the supports without rasterizing the model again.
    ``model_mask`` covers only ``self.window`` (a ``(rows, cols)`` slice pair
    of the grid); it is None on a layer outside the model's Z span, and the
    layer's own mask when there is no support group (every pixel is model).
    Without supports it runs on the calling thread, otherwise on the helper
    thread that rasterizes the model.
    """
    def __init__(self, layers, model_triangles, grid, settings, *, budget=None, cancel=None,
                 model_mask_sink=None):
        from . import _native
        self.cancel = cancel or CancellationToken()
        self.budget = budget or ResourceBudget(**settings['resources'])
        self.layers = layers
        self.grid = grid
        self.levels = antialias_factor(settings)
        self.layer_height = settings['process']['layer_height_mm']
        self.model_mask_sink = model_mask_sink
        self.native = None
        self.window = (slice(None), slice(None))
        if model_triangles is not None:
            self.budget.require(grid.width * grid.height * 2 + len(model_triangles) * 80,
                                'resin breakdown model raster')
            if self.levels > 1:
                require_supersample_buffer(self.budget, grid, self.levels)
            self.native = _native.Rasterizer(model_triangles, self.cancel.check)
            # Rasterize only the model's own XY window (one pixel of margin)
            # and Z span; outside them the model raster is empty anyway.
            low, high = geometry.triangle_bounds(model_triangles, cancel=self.cancel)
            c0 = max(0, min(grid.width, math.floor((low[0] - grid.x0) / grid.dx) - 1))
            r0 = max(0, min(grid.height, math.floor((low[1] - grid.y0) / grid.dy) - 1))
            c1 = max(c0, min(grid.width, math.ceil((high[0] - grid.x0) / grid.dx) + 1))
            r1 = max(r0, min(grid.height, math.ceil((high[1] - grid.y0) / grid.dy) + 1))
            self.window = (slice(r0, r1), slice(c0, c1))
            self.window_grid = RasterGrid(c1 - c0, r1 - r0, grid.x0 + c0 * grid.dx,
                                          grid.y0 + r0 * grid.dy, grid.dx, grid.dy)
            self.z_span = (float(low[2]), float(high[2]))
        self.model_pixels = self.total_pixels = 0

    def _count(self, index, z, mask):
        """``(union pixels, model pixels inside them)`` for one layer."""
        filled = int(np.count_nonzero(mask))
        sink = self.model_mask_sink
        inside = (self.window_grid.width and self.window_grid.height
                  and self.z_span[0] <= z <= self.z_span[1])
        model = None
        if inside and (filled or sink is not None):
            model = slice_coverage(self.native, z, self.window_grid, self.levels,
                                   self.cancel.check, 'nonzero', budget=self.budget)['mask']
        if sink is not None:
            sink(index, z, model)
        if not filled or model is None:
            return filled, 0
        return filled, int(np.count_nonzero(np.logical_and(model, mask[self.window])))

    def _add(self, counts):
        self.total_pixels += counts[0]
        self.model_pixels += counts[1]

    def __iter__(self):
        if self.native is None:
            for layer in self.layers:
                filled = int(np.count_nonzero(layer.mask))
                self.total_pixels += filled
                self.model_pixels += filled
                if self.model_mask_sink is not None:
                    self.model_mask_sink(layer.index, layer.z_mm, layer.mask)
                yield layer
            return
        # The native raster and the NumPy counts release the GIL, so one
        # helper thread overlaps them with the layer analysis instead of
        # adding them to the serial producer. Two layers in flight at most.
        from concurrent.futures import ThreadPoolExecutor
        from collections import deque
        pending = deque()
        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                for layer in self.layers:
                    pending.append(pool.submit(self._count, layer.index, layer.z_mm, layer.mask))
                    while len(pending) > 2:
                        self._add(pending.popleft().result())
                    yield layer
                while pending:
                    self._add(pending.popleft().result())
            finally:
                for future in pending:
                    future.cancel()

    def volumes(self):
        """Model, support and total cured volume in mm3; model + supports == total."""
        g, height = self.grid, self.layer_height
        supports = self.total_pixels - self.model_pixels
        # Same expression order as analyze_layers' raster_volume_mm3, so the
        # total here is bit-identical to the one validation reports.
        return {'model_pixels': self.model_pixels, 'supports_pixels': supports,
                'total_pixels': self.total_pixels,
                'model_mm3': self.model_pixels * g.dx * g.dy * height,
                'supports_mm3': supports * g.dx * g.dy * height,
                'total_mm3': self.total_pixels * g.dx * g.dy * height}


class RasterParity:
    """Compare reopened bytes against a fresh grouped raster on its exact grid."""
    def __init__(self, actual, assembly, *, budget, cancel):
        self.actual = actual
        self.assembly = assembly
        # Both triangle indexes are live together; admission must cover both.
        budget.require(actual.grid.width * actual.grid.height * 76 +
                       assembly.num_tri() * 160 + 192 * 1024**2, 'raster parity')
        self.reference = UnionLayerStream(assembly.groups, assembly.bounds, assembly.settings,
                                          grid=actual.grid, layer_count=actual.layer_count,
                                          budget=budget, cancel=cancel)
        self.mismatched_pixels = self.mismatched_layers = 0
        self.examples = []

    def __iter__(self):
        limit = self.assembly.settings['assembly']['max_parity_examples']
        for layer, expected in zip(self.actual, self.reference):
            mismatch = layer.mask != expected.mask
            count = int(np.count_nonzero(mismatch))
            if count:
                self.mismatched_layers += 1
                self.mismatched_pixels += count
                # Scan rows to avoid allocating coordinates for a whole LCD.
                for row in range(mismatch.shape[0]):
                    if len(self.examples) >= limit:
                        break
                    for col in np.flatnonzero(mismatch[row])[:limit - len(self.examples)]:
                        self.examples.append({'layer': layer.index, 'pixel': [row, int(col)],
                                              'position_mm': [*self.actual.grid.xy(row, int(col)), layer.z_mm]})
            yield layer

    def apply(self, report):
        metrics = {'mismatched_pixels': self.mismatched_pixels,
                   'mismatched_layers': self.mismatched_layers, 'examples': self.examples,
                   'reference_open_rows': self.reference.open_rows}
        report.metrics['union_raster_parity'] = metrics
        report.checks['union_raster_parity'] = 'fail' if self.mismatched_pixels else 'pass'
        if self.mismatched_pixels:
            report.diagnostics.append(Diagnostic('union_raster_parity',
                'Exported soup differs from grouped occupancy; overlapping windings may cancel',
                position_mm=self.examples[0]['position_mm'] if self.examples else None, details=metrics))
        report.diagnostics.extend(self.reference.diagnostics())
        if self.reference.open_rows:
            report.checks['closed_surface'] = 'fail'
