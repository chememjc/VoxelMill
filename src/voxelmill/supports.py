"""Support detection, routing and geometry for a single placed part.

The analysis is driven by two independent sources of evidence, because neither
alone is sufficient:

* the mesh itself, for downward-facing area that must be contacted at the
  configured spacing, and
* an internal raster of the placed model, for pixel islands that are born with
  no material beneath them at all, which a face sampler can miss on spikes.

Routing prefers a vertical pillar to the plate, then an angled branch from a
free neighbouring column, then a contact onto model material that is already
printed lower down. Unroutable contacts that already have material in a 3x3
printer-pitch neighbourhood one layer below are dropped when
``support.drop_attached_unroutable`` is on (the default): they are near-vertical
walls sampled on both sides of the surface and do not need a pillar. Island
births and manual/correction contacts are never dropped. Everything else the
router could not solve is reported. Mechanical limits (slenderness, span,
bracing, anchor load) are configured heuristics and are labeled as such; only
the raster island and connectivity findings are exact for the documented masks.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import contextlib
import contextvars
import copy
import math
import time

import numpy as np
from scipy import ndimage as ndi

from .contracts import (CancellationToken, VoxelMillError, Diagnostic, ResourceBudget,
                        SupportEdge, SupportGraph, SupportNode, no_progress)
from .geometry import cylinder_between
from .bases import build_base, FootEnvelopeCache
from .raster import RasterGrid
from .contact_parameters import (contact_key, normalize_contact_parameters,
                                  parameters_for_contact)
from .paint import apply_paint, blocked_by_paint, normalize_paint
from .collisions import segment_distances

CROSS = ndi.generate_binary_structure(2, 1)


@dataclass
class ColumnField:
    """Run-length occupancy of the placed model on a coarse analysis grid.

    ``lo``/``hi`` are half-open layer indices per column, stored CSR-style so a
    column's runs are ``lo[ptr[c]:ptr[c+1]]``. Runs are ascending and disjoint.
    """
    grid: RasterGrid
    z0: float
    dz: float
    layers: int
    ptr: np.ndarray
    lo: np.ndarray
    hi: np.ndarray
    islands: list = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    first_material: np.ndarray | None = None
    #: Per run, whether the empty space immediately ABOVE it ever reaches the
    #: exterior. A contact on the underside of run r sits in the gap above run
    #: r-1; runs with index 0 sit above the open plate side.
    gap_exterior: np.ndarray | None = None
    #: Shaft capsules already emitted in this routing pass (a
    #: :class:`CapsuleIndex`). Later candidates that intersect one (except
    #: at an endpoint / planned brace joint) are skipped or rerouted.
    occupied_capsules: 'CapsuleIndex' = field(default_factory=lambda: CapsuleIndex())
    #: Contact tips routed in this pass, junction to contact at the contact
    #: radius: the capsule the collision audit tests a tip edge with.
    tip_capsules: 'CapsuleIndex' = field(default_factory=lambda: CapsuleIndex())

    def __post_init__(self):
        # Layer index of the lowest material in each column, or ``layers`` when
        # the column is empty. A column is free to the plate below layer k
        # exactly when this value is at least k, which makes the routing test a
        # single array lookup instead of a run search.
        if self.first_material is None:
            first = np.full(self.grid.width * self.grid.height, self.layers, dtype=np.int32)
            counts = np.diff(self.ptr)
            occupied = np.flatnonzero(counts > 0)
            if len(occupied):
                first[occupied] = self.lo[self.ptr[occupied]]
            self.first_material = first.reshape(self.grid.height, self.grid.width)

    def column(self, row, col):
        return int(row) * self.grid.width + int(col)

    def index_of(self, x, y):
        c = int(math.floor((x - self.grid.x0) / self.grid.dx))
        r = int(math.floor((y - self.grid.y0) / self.grid.dy))
        if not (0 <= c < self.grid.width and 0 <= r < self.grid.height):
            return None
        return r * self.grid.width + c

    def layer_of(self, z):
        return int(math.floor((z - self.z0) / self.dz))

    def z_of(self, index):
        return self.z0 + index * self.dz

    def runs(self, column):
        start, stop = int(self.ptr[column]), int(self.ptr[column + 1])
        return self.lo[start:stop], self.hi[start:stop]

    def reachable(self, column, layer_index):
        """True when the empty space just below ``layer_index`` drains outside.

        A contact inside a sealed cavity can be neither reached nor removed, so
        no support may be routed to it however printable the route looks.
        """
        if self.gap_exterior is None:
            return True
        start, stop = int(self.ptr[column]), int(self.ptr[column + 1])
        lo = self.lo[start:stop]
        position = int(np.searchsorted(lo, layer_index, side='right'))
        if position <= 1:
            return True  # open plate-side air below the lowest run
        return bool(self.gap_exterior[start + position - 2])

    def blocked(self, column, lo_index, hi_index):
        """True when any run overlaps the half-open layer span."""
        lo, hi = self.runs(column)
        if not len(lo) or hi_index <= lo_index:
            return False
        position = np.searchsorted(lo, hi_index, side='left')
        return bool(position > 0 and hi[position - 1] > lo_index)

    def top_below(self, column, index):
        """Highest run top that is at or below ``index``; None when free."""
        lo, hi = self.runs(column)
        position = np.searchsorted(hi, index, side='right')
        return int(hi[position - 1]) if position else None


#: Largest margin, in mm, the column field keeps around the part for branches.
BRANCH_MARGIN_CAP_MM = 12.0


def build_column_field(triangles, bounds, settings, *, pitch_mm=None, budget=None,
                       cancel=None, progress=no_progress):
    """Raster the placed model once and keep only per-column runs and islands."""
    from . import _native
    budget = budget or ResourceBudget(**settings['resources'])
    cancel = cancel or CancellationToken()
    bounds = np.asarray(bounds, dtype=float)
    printer_pitch = min(settings['printer']['pixel_pitch_mm'])
    pitch = float(pitch_mm) if pitch_mm else max(printer_pitch, min(settings['support']['spacing_mm'] / 20.0, 0.15))
    dz = float(settings['process']['layer_height_mm'])
    # Past the footprint by a branch's whole reach, so a contact on an edge
    # over lower material can still branch out to free plate beside the part.
    # Capped: a coarse spacing would otherwise grow the field quadratically
    # for branches that long routes rarely use.
    support = settings['support']
    reach = min(BRANCH_MARGIN_CAP_MM,
                2 * float(support['spacing_mm']) + float(support['pillar_diameter_mm']) / 2
                + float(support['support_clearance_mm']))
    margin = 2 + int(math.ceil(reach / pitch))
    x0 = bounds[0][0] - margin * pitch
    y0 = bounds[0][1] - margin * pitch
    width = int(math.ceil((bounds[1][0] - bounds[0][0]) / pitch)) + 2 * margin
    height = int(math.ceil((bounds[1][1] - bounds[0][1]) / pitch)) + 2 * margin
    grid = RasterGrid(width, height, x0, y0, pitch, pitch)
    layers = max(1, int(math.ceil((bounds[1][2] - 1e-9) / dz)))
    budget.require(width * height * 40 + len(triangles) * 80 + 128 * 1024**2, 'support column analysis')
    raster = _native.Rasterizer(np.asarray(triangles), cancel.check)
    previous = np.zeros(width * height, dtype=bool)
    open_columns, open_layers, close_columns, close_layers, close_nodes = [], [], [], [], []
    islands, odd_rows, negative = [], 0, 0
    started = time.monotonic()
    from .validation import VoidForest
    forest = VoidForest(pitch * pitch * dz, budget)
    for index in range(layers):
        cancel.check()
        result = raster.slice(bounds[0][2] + (index + 0.5) * dz if bounds[0][2] > 0 else (index + 0.5) * dz,
                              width, height, x0, y0, pitch, pitch, cancel.check, 'nonzero')
        odd_rows += result['odd_rows']
        negative += result['negative_winding_crossings']
        mask = result['mask'] != 0
        flat = mask.ravel()
        opened = np.flatnonzero(flat & ~previous)
        closed = np.flatnonzero(~flat & previous)
        if len(opened):
            open_columns.append(opened)
            open_layers.append(np.full(len(opened), index, dtype=np.int32))
        empty_labels, empty_ids = forest.add(result['mask'], index, cancel)
        if len(closed):
            close_columns.append(closed)
            close_layers.append(np.full(len(closed), index, dtype=np.int32))
            # The component a column falls into the moment its run ends is the
            # empty region directly above that run.
            close_nodes.append(empty_ids[empty_labels.ravel()[closed]])
        if len(opened):
            labels, count = ndi.label(mask, CROSS)
            if count:
                overlap = np.bincount(labels.ravel()[previous], minlength=count + 1)
                for component in np.flatnonzero(overlap[1:] == 0) + 1:
                    pixels = np.argwhere(labels == component)
                    row, col = pixels[len(pixels) // 2]
                    islands.append({'layer': index, 'z_mm': bounds[0][2] + index * dz if bounds[0][2] > 0 else index * dz,
                                    'pixels': int(len(pixels)),
                                    'position_mm': grid.xy(int(row), int(col))})
        previous = flat
        progress('support_analysis', index + 1, layers)
    remaining = np.flatnonzero(previous)
    if len(remaining):
        close_columns.append(remaining)
        close_layers.append(np.full(len(remaining), layers, dtype=np.int32))
        # Air beyond the last layer is open, so those gaps drain by definition.
        close_nodes.append(np.full(len(remaining), -1, dtype=np.int64))
    voids = forest.finish()

    def _stack(columns, values):
        if not columns:
            return np.empty(0, np.int64), np.empty(0, np.int32)
        return np.concatenate(columns).astype(np.int64), np.concatenate(values)

    opened_c, opened_k = _stack(open_columns, open_layers)
    closed_c, closed_k = _stack(close_columns, close_layers)
    order = np.lexsort((opened_k, opened_c))
    opened_c, opened_k = opened_c[order], opened_k[order]
    nodes = np.concatenate(close_nodes).astype(np.int64) if close_nodes else np.empty(0, np.int64)
    order = np.lexsort((closed_k, closed_c))
    closed_c, closed_k, nodes = closed_c[order], closed_k[order], nodes[order]
    exterior = np.ones(len(nodes), dtype=bool)
    for position, node in enumerate(nodes):
        if node >= 0:
            exterior[position] = bool(forest.exterior[forest.find(int(node))])
    if len(opened_c) != len(closed_c) or not np.array_equal(opened_c, closed_c):
        raise VoxelMillError('support_analysis', 'Column run bookkeeping did not balance')
    counts = np.bincount(opened_c, minlength=width * height)
    ptr = np.zeros(width * height + 1, dtype=np.int64)
    np.cumsum(counts, out=ptr[1:])
    metrics = {'analysis_pitch_mm': pitch, 'layer_height_mm': dz, 'layers': layers,
               'columns': width * height, 'runs': int(len(opened_c)),
               'open_contour_rows': odd_rows, 'negative_winding_crossings': negative,
               'raster_islands': len(islands), 'sealed_gaps': int((~exterior).sum()),
               'enclosed_void_volume_mm3': voids['volume_mm3'],
               'seconds': time.monotonic() - started}
    return ColumnField(grid, bounds[0][2] if bounds[0][2] > 0 else 0.0, dz, layers, ptr,
                       opened_k.astype(np.int32), closed_k.astype(np.int32), islands, metrics,
                       gap_exterior=exterior)


def downward_contacts(triangles, settings, *, cancel=None, progress=no_progress,
                      max_lattice_faces=200000):
    """Samples on downward faces shallower than the configured overhang angle.

    ``overhang_angle_deg`` is measured from the plate: a face inclined at alpha
    has vertical normal component ``-cos(alpha)``, so a face needs support
    exactly when ``alpha`` is below the setting. A vertical wall (alpha = 90)
    never qualifies; a horizontal ceiling (alpha = 0) always does.
    """
    cancel = cancel or CancellationToken()
    support = settings['support']
    limit = math.cos(math.radians(float(support['overhang_angle_deg'])))
    spacing = float(support['spacing_mm'])
    points, areas = [], 0.0
    for start in range(0, len(triangles), 65536):
        cancel.check()
        chunk = np.asarray(triangles[start:start + 65536], dtype=np.float64)
        normals = np.cross(chunk[:, 1] - chunk[:, 0], chunk[:, 2] - chunk[:, 0])
        norm = np.linalg.norm(normals, axis=1)
        valid = norm > 0
        unit_z = np.zeros(len(chunk))
        unit_z[valid] = normals[valid, 2] / norm[valid]
        selected = valid & (unit_z < -limit)
        if not selected.any():
            continue
        faces = chunk[selected]
        areas += float(norm[selected].sum() / 2)
        # Explicit elementwise sums, not mean() or matmul: those round
        # differently across NumPy/BLAS builds and CPUs, and thinning rounds
        # samples to spacing cells, so a one-ulp change moved contacts.
        points.append((faces[:, 0] + faces[:, 1] + faces[:, 2]) / 3.0)
        # A face wider than the sample pitch needs a lattice of samples, not a
        # centroid: a single flat underside is often one pair of triangles, and
        # sampling it once leaves its whole perimeter unsupported. The pitch is
        # a fraction of the spacing so coverage can be measured, and contacts
        # chosen, to within a small part of a contact's reach.
        points.extend(_face_lattices(faces, sample_pitch_mm(settings), max_lattice_faces, cancel))
        if support.get('contour_supports'):
            contour = _perimeter_samples(faces, spacing)
            if len(contour):
                points.append(contour)
        progress('overhang_scan', min(start + 65536, len(triangles)), len(triangles))
    if support.get('boundary_supports'):
        boundary = _open_boundary_samples(triangles, spacing)
        if len(boundary):
            points.append(boundary)
    if not points:
        return np.empty((0, 3)), areas
    return np.concatenate(points), areas


#: Downward faces are sampled at this fraction of the contact spacing.
SAMPLE_PITCH_FRACTION = 1 / 8
#: Largest lattice (steps per edge) laid on one face.
MAX_FACE_STEPS = 64


def sample_pitch_mm(settings):
    """Distance between downward-face samples for the current spacing."""
    return float(settings['support']['spacing_mm']) * SAMPLE_PITCH_FRACTION


def _face_lattices(faces, pitch, max_faces, cancel):
    """Barycentric lattices on faces whose longest edge exceeds ``pitch``.

    Faces are grouped by step count so each group is one vectorized product.
    Lattice points use explicit weighted sums (see ``downward_contacts``).
    """
    faces = np.asarray(faces, dtype=np.float64).reshape(-1, 3, 3)
    edges = np.stack([np.linalg.norm(faces[:, 1] - faces[:, 0], axis=1),
                      np.linalg.norm(faces[:, 2] - faces[:, 1], axis=1),
                      np.linalg.norm(faces[:, 0] - faces[:, 2], axis=1)], axis=1).max(axis=1)
    steps = np.minimum(MAX_FACE_STEPS, np.ceil(edges / pitch)).astype(np.int64)
    big = np.flatnonzero(steps > 1)[:max_faces]
    out = []
    for count in np.unique(steps[big]):
        cancel.check()
        chosen = faces[big[steps[big] == count]]
        lattice = np.array([(i, j, count - i - j) for i in range(count + 1)
                            for j in range(count - i + 1)], dtype=np.float64) / count
        w0, w1, w2 = lattice[:, 0][None, :, None], lattice[:, 1][None, :, None], lattice[:, 2][None, :, None]
        out.append((w0 * chosen[:, None, 0] + w1 * chosen[:, None, 1]
                    + w2 * chosen[:, None, 2]).reshape(-1, 3))
    return out


def _perimeter_samples(faces, spacing):
    """Samples along edges that belong to only one downward face (the contour).

    Edges are matched on vertices rounded to 1e-5 mm, regardless of direction.
    Samples come out in face order, then edge order within a face, each
    segment walked from its first vertex as the face lists it.
    """
    faces = np.asarray(faces, dtype=np.float64).reshape(-1, 3, 3)
    if not len(faces):
        return np.empty((0, 3))
    starts = faces.reshape(-1, 3)                       # edge i of face f: f*3 + i
    ends = faces[:, [1, 2, 0]].reshape(-1, 3)
    ra, rb = np.round(starts, 5), np.round(ends, 5)
    # Undirected key: the lexicographically smaller rounded endpoint first.
    differs = ra != rb
    first = np.argmax(differs, axis=1)
    rows = np.arange(len(ra))
    swap = differs.any(axis=1) & (ra[rows, first] > rb[rows, first])
    keys = np.where(swap[:, None], np.hstack([rb, ra]), np.hstack([ra, rb]))
    _, inverse, counts = np.unique(keys, axis=0, return_inverse=True, return_counts=True)
    single = counts[inverse.reshape(-1)] == 1
    if not single.any():
        return np.empty((0, 3))
    return _sample_segments(starts[single], ends[single], spacing)


def _sample_segments(starts, ends, spacing):
    """Points every ``spacing`` or closer along each segment, both ends included, in order."""
    lengths = np.linalg.norm(ends - starts, axis=1)
    steps = np.maximum(1, np.ceil(lengths / max(float(spacing), 1e-9)).astype(np.int64))
    per = steps + 1
    owner = np.repeat(np.arange(len(steps)), per)
    local = np.arange(int(per.sum())) - np.repeat(np.cumsum(per) - per, per)
    # np.linspace(0, 1, n): arange(n) * (1 / (n - 1)), with the last value exactly 1.
    ts = local * (1.0 / steps[owner])
    ts[np.cumsum(per) - 1] = 1.0
    return (1.0 - ts)[:, None] * starts[owner] + ts[:, None] * ends[owner]


def _open_boundary_samples(triangles, spacing, min_z=0.2):
    """Samples along open mesh boundary edges that sit above the plate."""
    from .ops import _directed_boundary_edges
    tris = np.asarray(triangles, dtype=np.float64).reshape(-1, 3, 3)
    if not len(tris):
        return np.empty((0, 3))
    rounded = np.round(tris.reshape(-1, 3), 5)
    uniq, inverse = np.unique(rounded, axis=0, return_inverse=True)
    directed, _count = _directed_boundary_edges(inverse.reshape(-1, 3))
    edges = np.asarray(directed, dtype=np.int64).reshape(-1, 2)
    pa, pb = uniq[edges[:, 0]], uniq[edges[:, 1]]
    above = (pa[:, 2] + pb[:, 2]) / 2 >= min_z
    if not above.any():
        return np.empty((0, 3))
    return _sample_segments(pa[above], pb[above], spacing)


def _cells(points, spacing):
    """XY spacing cells. Z is ignored so a tilted face cannot stack a forest."""
    pts = np.asarray(points, dtype=float).reshape(-1, 3)
    if not len(pts):
        return np.empty((0, 2), dtype=np.int64)
    return np.rint(pts[:, :2] / spacing).astype(np.int64)


def contact_reach_mm(settings):
    """Farthest a downward point may sit from its nearest contact.

    The smaller of the spacing and the growth-span limit less the tip radius,
    less the sampling pitch's own uncertainty, so a surface point between two
    samples is covered too and the first layer of an overhang never grows
    past ``max_span_mm`` from a tip.
    """
    support = settings['support']
    spacing = float(support['spacing_mm'])
    span = float(support['max_span_mm']) - float(support['contact_diameter_mm']) / 2
    pitch = sample_pitch_mm(settings)
    return max(pitch, min(spacing, span) - pitch * 0.6)


def _hex_nodes(xy, spacing):
    """Nearest node of a hexagonal lattice with ``spacing`` between neighbours."""
    row_pitch = spacing * math.sqrt(3) / 2
    base = np.floor(xy[:, 1] / row_pitch).astype(np.int64)
    best = best_i = best_j = None
    for j in (base - 1, base, base + 1):
        shift = (j & 1) * (spacing / 2)
        i = np.rint((xy[:, 0] - shift) / spacing).astype(np.int64)
        node = np.stack([i * spacing + shift, j * row_pitch], axis=1)
        gap = np.hypot(xy[:, 0] - node[:, 0], xy[:, 1] - node[:, 1])
        if best is None:
            best, best_i, best_j = gap, i, j
        else:
            closer = gap < best
            best = np.where(closer, gap, best)
            best_i = np.where(closer, i, best_i)
            best_j = np.where(closer, j, best_j)
    return best_i, best_j, best


def _thin(candidates, mandatory, spacing, reach=None):
    """Choose automatic contacts from dense samples; mandatory always kept.

    Contacts sit on a hexagonal XY lattice at ``spacing``: in each lattice
    cell and ``spacing``-tall Z band, the sample nearest the node is taken, so
    stacked and sloped surfaces each get their own. Picks nearer than half a
    spacing to an earlier (lower) one are dropped. A repair pass then adds a
    contact at every sample still farther than ``reach`` from all contacts,
    lowest and farthest first, which is what guarantees coverage at rims and
    on features smaller than a lattice cell. Mandatory contacts (raster
    islands, island-guard extras, manual/paint enforcers) bypass the density
    cap and count towards coverage.
    """
    from scipy.spatial import cKDTree
    mandatory = np.asarray(mandatory, dtype=float).reshape(-1, 3)
    candidates = np.asarray(candidates, dtype=float).reshape(-1, 3)
    if not len(candidates):
        return mandatory
    reach = float(spacing if reach is None else reach)
    i, j, gap = _hex_nodes(candidates[:, :2], spacing)
    band = np.floor(candidates[:, 2] / spacing).astype(np.int64)
    # Nearest the node first, then lowest, then input order: a total order,
    # so the choice never depends on sort stability or the platform.
    order = np.lexsort((np.arange(len(candidates)), candidates[:, 2], gap, band, j, i))
    keys = np.stack([i[order], j[order], band[order]], axis=1)
    first = np.ones(len(order), dtype=bool)
    first[1:] = np.any(keys[1:] != keys[:-1], axis=1)
    # A node far from any sample belongs to a neighbouring surface patch's
    # rim; leave that area to the repair pass rather than planting a tip on
    # the very edge.
    picks = order[first & (gap[order] <= spacing * 0.5)]
    picks = picks[np.lexsort((picks, candidates[picks, 2]))]
    chosen = []
    kept = list(mandatory)
    if len(picks):
        tree = cKDTree(candidates[picks])
        neighbours = tree.query_ball_point(candidates[picks], spacing * 0.5)
        blocked = np.zeros(len(picks), dtype=bool)
        if len(mandatory):
            near = cKDTree(mandatory).query(candidates[picks], distance_upper_bound=spacing * 0.5)[0]
            blocked |= np.isfinite(near)
        for index in range(len(picks)):
            if blocked[index]:
                continue
            chosen.append(picks[index])
            for other in neighbours[index]:
                if other > index:
                    blocked[other] = True
    kept.extend(candidates[chosen])
    kept = np.asarray(kept, dtype=float).reshape(-1, 3)
    distance = (cKDTree(kept).query(candidates)[0] if len(kept)
                else np.full(len(candidates), np.inf))
    uncovered = np.flatnonzero(distance > reach)
    added = []
    if len(uncovered):
        pitch = max(reach / 8, 1e-6)
        order = uncovered[np.lexsort((uncovered, -distance[uncovered],
                                      np.floor(candidates[uncovered, 2] / pitch)))]
        cells = {}
        cell = reach
        for index in order:
            point = candidates[index]
            key = tuple(np.floor(point / cell).astype(np.int64))
            hit = False
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for dz in (-1, 0, 1):
                        for other in cells.get((key[0] + dx, key[1] + dy, key[2] + dz), ()):
                            if np.dot(other - point, other - point) <= reach * reach:
                                hit = True
                                break
                        if hit:
                            break
                    if hit:
                        break
                if hit:
                    break
            if hit:
                continue
            cells.setdefault(key, []).append(point)
            added.append(index)
    automatic = np.concatenate([candidates[np.sort(np.asarray(chosen, dtype=np.int64))],
                                candidates[np.sort(np.asarray(added, dtype=np.int64))]])
    automatic = automatic[np.lexsort((automatic[:, 1], automatic[:, 0], automatic[:, 2]))]
    return np.concatenate((mandatory, automatic)) if len(mandatory) else automatic


@dataclass
class SupportPlan:
    graph: SupportGraph
    feet: np.ndarray
    solids: list
    diagnostics: list
    metrics: dict


def _free_to_plate(field, column, top_index, clearance):
    row, col = divmod(int(column), field.grid.width)
    return bool(field.first_material[row, col] >= max(0, top_index - clearance))


def _exclude_spheres(contact, penetration, break_point, extra=()):
    """Tip/anchor volumes the shaft capsule must not treat as collisions."""
    radius = max(float(penetration), float(break_point) / 2)
    spheres = [(np.asarray(contact, dtype=float), radius)]
    for item in extra:
        if item is None:
            continue
        spheres.append((np.asarray(item[0], dtype=float), float(item[1])))
    return spheres


def _segment_clear(field, start, end, clearance, samples=16, radius=0.0, exclude=None):
    """Capsule clearance against the column runs of the placed model.

    ``clearance`` is still in analysis layers for callers that used the old
    centerline sampler; a nonzero ``radius`` (mm) is added to that envelope.
    """
    clearance_mm = float(clearance) * float(field.dz) + float(radius)
    return _brace_clear(field, start, end, 0.0, clearance_mm, exclude=exclude)


def _shaft_clear(field, start, end, radius, clearance_mm, cancel=None, exclude=None):
    """True when the shaft capsule misses the model (intended contacts excluded)."""
    return _brace_clear(field, start, end, radius, clearance_mm, cancel=cancel, exclude=exclude)


class CapsuleIndex:
    """Routed shaft capsules, bucketed by XY cell for overlap queries.

    Each capsule is filed under every cell its XY bounding box, grown by its
    radius, touches. Two capsules can only come within ``r1 + r2`` in 3-D if
    their XY boxes, each grown by its own radius, overlap, so a query that
    reads the cells under the candidate's grown box sees every capsule that
    could possibly hit it. Routing used to scan every capsule for every
    candidate, which is quadratic in the number of contacts.
    """

    def __init__(self, cell_mm=3.0):
        self.cell = max(float(cell_mm), 1e-3)
        self.capsules = []
        self._buckets = {}
        # Positions taken out for good (support_routing.kill_capsule). They
        # keep their place, so positions held elsewhere stay valid.
        self.dead = set()

    def __len__(self):
        return len(self.capsules)

    def __iter__(self):
        if not self.dead:
            return iter(self.capsules)
        return (capsule for position, capsule in enumerate(self.capsules)
                if position not in self.dead)

    def _cells(self, low, high):
        i0, j0 = (int(math.floor(v / self.cell)) for v in low)
        i1, j1 = (int(math.floor(v / self.cell)) for v in high)
        for i in range(i0, i1 + 1):
            for j in range(j0, j1 + 1):
                yield i, j

    def add(self, start, end, radius):
        start, end = np.asarray(start, dtype=float), np.asarray(end, dtype=float)
        radius = float(radius)
        index = len(self.capsules)
        self.capsules.append((start, end, radius))
        low = np.minimum(start[:2], end[:2]) - radius
        high = np.maximum(start[:2], end[:2]) + radius
        for cell in self._cells(low, high):
            self._buckets.setdefault(cell, []).append(index)

    def near(self, points, radius):
        """Capsules, in insertion order, that could lie within reach of ``points``."""
        points = np.asarray(points, dtype=float).reshape(-1, 3)
        low = points[:, :2].min(axis=0) - float(radius)
        high = points[:, :2].max(axis=0) + float(radius)
        found = set()
        for cell in self._cells(low, high):
            found.update(self._buckets.get(cell, ()))
        return [self.capsules[index] for index in sorted(found)]


def _hits_occupied(field, start, end, radius, clearance=0.0, skip=(), index=None):
    """True when this capsule overlaps an already-routed shaft along its length.

    Exact segment distance over the whole length. A pair joined on purpose,
    a T-joint or a shared foot, has an endpoint of one lying on the other's
    axis, and is not an overlap. Parallel shafts that share a run are
    overlaps wherever they meet, including near an elbow. Capsules in
    ``skip`` (compared by identity) are ones the caller joins on purpose.
    ``index`` replaces the field's own shaft index.
    """
    start, end = np.asarray(start, dtype=float), np.asarray(end, dtype=float)
    axis = end - start
    length = math.sqrt(float(axis @ axis))
    if length < 1e-10:
        return False
    index = field.occupied_capsules if index is None else index
    others = index.near(np.stack([start, end]), float(radius) + float(clearance))
    if skip:
        others = [item for item in others if not any(item is other for other in skip)]
    if not others:
        return False
    low = np.array([item[0] for item in others], dtype=float)
    high = np.array([item[1] for item in others], dtype=float)
    limit = float(radius) + float(clearance) + np.array([item[2] for item in others], dtype=float)
    count = len(others)
    starts, ends = np.broadcast_to(start, (count, 3)), np.broadcast_to(end, (count, 3))
    gaps = segment_distances(starts, ends, low, high)
    hit = gaps < limit - 1e-9
    if not hit.any():
        return False
    # A joint only touches near the joint: trim the joined end by the radii
    # and test again, so a shaft that continues along the other is still hit.
    unit = axis / length
    for which, point in ((0, start), (1, end)):
        here = np.broadcast_to(point, (count, 3))
        joined = hit & (segment_distances(here, here, low, high) < 1e-6)
        if not joined.any():
            continue
        trim = np.minimum(limit, length)[:, None] * unit[None, :]
        rest_start = starts + trim if which == 0 else starts
        rest_end = ends if which == 0 else ends - trim
        hit &= ~joined | (segment_distances(rest_start, rest_end, low, high) < limit - 1e-9)
    for other in (low, high):
        joined = hit & (segment_distances(other, other, starts, ends) < 1e-6)
        if joined.any():
            hit &= ~joined | ~_joint_only(starts, ends, low, high, other, limit)
    return bool(hit.any())


def _joint_only(starts, ends, low, high, joint, limit):
    """Whether the other capsule touches this one only within ``limit`` of ``joint``."""
    axis = high - low
    length = np.linalg.norm(axis, axis=1)
    unit = axis / np.maximum(length, 1e-12)[:, None]
    trim = np.minimum(limit, length)[:, None] * unit
    at_low = np.all(np.isclose(joint, low), axis=1)
    rest_low = np.where(at_low[:, None], low + trim, low)
    rest_high = np.where(at_low[:, None], high, high - trim)
    return segment_distances(rest_low, rest_high, starts, ends) >= limit - 1e-9


def _tip_capsules(base, contact, base_r, contact_r):
    """The capsule a tip reserves: its graph edge, junction to contact.

    The radius is the contact radius, exactly what the collision audit tests
    the ``tip`` edge with, so router and audit agree. The cone is wider at its
    base (``base_r``), but a neighbour grazing that base is a fusion between
    two supports, which the audit does not report either; reserving the whole
    cone rejected routes on real parts that both HEAD and the audit accept.
    """
    del base_r
    return [(tuple(float(v) for v in base), tuple(float(v) for v in contact), float(contact_r))]


def _hits_tips(field, start, end, radius, skip=()):
    """True when this capsule overlaps a routed contact tip.

    The rule is the collision audit's: the two radii, no clearance. A tip is
    fused into the model at its contact and is meant to be snapped off, so
    what must not happen is another support passing through it; a joint at
    an endpoint on the tip's axis is not an overlap, as for shafts.
    """
    tips = getattr(field, 'tip_capsules', None)
    if tips is None or not len(tips):
        return False
    return _hits_occupied(field, start, end, radius, 0.0, skip=skip, index=tips)


def _tip_blocked(field, start, end, radius):
    """Whether a new tip overlaps a routed shaft or tip (the audit's rule)."""
    return (_hits_occupied(field, start, end, radius, 0.0)
            or _hits_tips(field, start, end, radius))


def _mark_occupied(field, start, end, radius):
    field.occupied_capsules.add(start, end, radius)


def _fit_anchor_tips(gap, tip, anchor_length, min_tip, pillar_r):
    """Choose top/bottom tip lengths and whether a full-diameter middle fits.

    VoxelMill short-gap rule (not a bit-identical CHITUBOX transcription): a
    model-anchor run may swell to ``pillar_diameter_mm`` only when the gap
    fits a full top tip, a full bottom tip, and a remaining middle at least
    as long as that diameter. Shorter gaps stay a thin point-to-point; both
    ends remain a ball+cone, shortened no further than ``min_tip_length_mm``.
    """
    gap, tip, anchor_length, min_tip, pillar_r = (float(v) for v in
        (gap, tip, anchor_length, min_tip, pillar_r))
    if gap < 2 * min_tip:
        return None
    full = tip + anchor_length
    real_middle = 2 * pillar_r
    if gap >= full + real_middle:
        return tip, anchor_length, True
    if gap >= full:
        return tip, anchor_length, False
    # Prefer the configured bottom length; shorten the top down to min_tip,
    # then the bottom if the gap still cannot hold both.
    bottom = min(anchor_length, gap - min_tip)
    top = gap - bottom
    if top < min_tip - 1e-12 or bottom < min_tip - 1e-12:
        return None
    return top, bottom, False


#: The island guard's ``island_handling`` screen for the routing it is running.
_ISLAND_SCREEN = contextvars.ContextVar('voxelmill_island_screen', default=None)


@contextlib.contextmanager
def island_screen_scope(screen):
    """Make ``screen`` the island screen of every :func:`plan_supports` call inside."""
    token = _ISLAND_SCREEN.set(screen)
    try:
        yield screen
    finally:
        _ISLAND_SCREEN.reset(token)


def select_contacts(triangles, field, settings, *, cancel=None, progress=no_progress,
                    extra_contacts=(), removed_contacts=(), removal_radius_mm=None,
                    paint=None, object_groups=None, keepouts=None, correction_contacts=(),
                    context=None, island_screen=None):
    """Choose contact points. Returns ``(contacts, metrics)``.

    Automatic candidates come from downward faces and from raster island births.
    ``extra_contacts`` are kept unconditionally, which is what a correction pass
    and a manual GUI edit both need; ``removed_contacts`` suppress automatic ones
    within ``removal_radius_mm`` so a deletion survives a regeneration.
    Painted blockers drop automatic samples (and their coverage requirement);
    painted enforcers become extra contacts. A removal or a painted blocker
    outranks island correction too: ``correction_contacts`` (the part of
    ``extra_contacts`` the island guard added, not the user's own) and raster
    island births near a removed contact are not re-added, and are reported as
    ``islands_left_by_removal``. A birth inside a blocked region (paint, or a
    keep-out that blocks contacts) follows ``support.island_policy_in_blocked``.
    ``object_groups`` samples each part with its own support overlay, then the
    combined field still routes and validates the whole plate.
    ``context``, a dict, receives what screening later island contacts the
    same way needs (see :class:`IncrementalPlanner`). ``island_screen`` is
    the island guard's ``island_handling`` screen (see
    :func:`_screen_island_births`); None screens as ``island_handling.mode =
    off`` always has.
    """
    cancel = cancel or CancellationToken()
    paint = normalize_paint(paint)
    override_records = []
    keepout_blocked = 0
    if object_groups:
        sample_blocks, candidate_blocks, spacings, enforced_blocks = [], [], [], []
        downward_area = 0.0
        automatic_any = False
        paint_metrics = {'blocked_marks': 0, 'enforced_marks': 0, 'samples_blocked': 0,
                         'enforced_contacts': 0, 'automatic': False, 'block_wins_over_enforce': True}
        from .contact_parameters import PERSONAL_FIELDS
        for group in object_groups:
            group_settings = group['settings']
            spacing = float(group_settings['support']['spacing_mm'])
            spacings.append(spacing)
            samples, area = downward_contacts(
                group['triangles'], group_settings, cancel=cancel, progress=progress)
            samples, enforced, group_paint = apply_paint(samples, paint, spacing)
            samples, enforced, blocked_count = _drop_keepout_contacts(samples, enforced, keepouts)
            keepout_blocked += blocked_count
            paint_metrics['blocked_marks'] = group_paint['blocked_marks']
            paint_metrics['enforced_marks'] = group_paint['enforced_marks']
            paint_metrics['samples_blocked'] += group_paint['samples_blocked']
            paint_metrics['enforced_contacts'] += group_paint['enforced_contacts']
            original = int(len(samples) + group_paint['samples_blocked'] + blocked_count)
            if original:
                area *= len(samples) / original
            sample_blocks.append(samples)
            downward_area += area
            enforced_blocks.append(enforced)
            if group_settings['support']['automatic']:
                automatic_any = True
                thinned = _thin(samples, [], spacing, contact_reach_mm(group_settings))
                candidate_blocks.append(thinned)
                keys = tuple(group.get('override_keys') or ())
                params = {key: group_settings['support'][key]
                          for key in keys if key in PERSONAL_FIELDS}
                if params:
                    for point in np.asarray(thinned, dtype=float).reshape(-1, 3):
                        override_records.append({
                            'position_mm': [float(value) for value in point],
                            'parameters': dict(params)})
        samples = (np.concatenate(sample_blocks) if sample_blocks
                   else np.empty((0, 3)))
        candidates = (np.concatenate(candidate_blocks) if candidate_blocks
                      else np.empty((0, 3)))
        enforced = (np.concatenate(enforced_blocks) if enforced_blocks
                    else np.empty((0, 3)))
        spacing = min(spacings) if spacings else float(settings['support']['spacing_mm'])
    else:
        spacing = float(settings['support']['spacing_mm'])
        automatic_any = bool(settings['support']['automatic'])
        # Sample the downward faces even when automatic selection is off. They
        # are what coverage is measured against, and a manual-only run is
        # exactly when an uncovered overhang is likely, so the check must still
        # be answerable.
        samples, downward_area = downward_contacts(
            triangles, settings, cancel=cancel, progress=progress)
        samples, enforced, paint_metrics = apply_paint(samples, paint, spacing)
        samples, enforced, keepout_blocked = _drop_keepout_contacts(samples, enforced, keepouts)
        original = int(len(samples) + paint_metrics['samples_blocked'] + keepout_blocked)
        if original:
            downward_area *= len(samples) / original
        candidates = samples if automatic_any else np.empty((0, 3))
    samples_truncated = None
    if island_screen is not None:
        # An island the policy truncates is removed, so its downward faces
        # need no contact and no coverage either.
        keep = island_screen.keeps_samples(samples, float(field.grid.dx))
        samples_truncated = int((~keep).sum())
        if samples_truncated:
            downward_area *= float(keep.sum()) / len(samples)
            samples = samples[keep]
            if len(candidates):
                candidates = candidates[island_screen.keeps_samples(candidates, float(field.grid.dx))]
    removal_radius = float(removal_radius_mm if removal_radius_mm is not None else spacing / 2)
    removed = np.asarray(list(removed_contacts), dtype=float).reshape(-1, 3)
    pixel_area = float(field.grid.dx * field.grid.dy)
    births = []
    if automatic_any:
        births = [(np.array([*island['position_mm'], island['z_mm']]), 'raster_island',
                   island.get('pixels')) for island in field.islands]
    else:
        candidates = np.empty((0, 3))
    correction_keys = {contact_key(point) for point in correction_contacts}
    births.extend((np.asarray(point, dtype=float), 'correction', None)
                  for point in correction_contacts)
    mandatory, birth_report = _screen_island_births(
        births, pixel_area, removed, removal_radius, paint, spacing, keepouts,
        settings['support'].get('island_policy_in_blocked', 'support'),
        screen=island_screen, pitch_mm=float(field.grid.dx))
    # Births the island policy supports beside a removed contact, which the
    # removal radius below must not take away again.
    shielded = np.asarray(birth_report.pop('_protected', ()), dtype=float).reshape(-1, 3)
    override_anchors = birth_report.pop('_override_anchors', [])
    mandatory.extend(np.asarray(point, dtype=float) for point in extra_contacts
                     if contact_key(point) not in correction_keys)
    mandatory.extend(np.asarray(point, dtype=float) for point in enforced)
    # The same island found by two scans differs only in float noise; one
    # contact is enough, and two would route (or fail) twice.
    unique, seen = [], set()
    for point in mandatory:
        key = contact_key(point)
        if key not in seen:
            seen.add(key)
            unique.append(point)
    mandatory = unique
    contacts = _thin(candidates, mandatory, spacing, contact_reach_mm(settings))
    kept = np.asarray([point for point in extra_contacts
                       if contact_key(point) not in correction_keys], dtype=float).reshape(-1, 3)
    if len(removed) and len(contacts):
        radius = removal_radius
        from scipy.spatial import cKDTree
        near = cKDTree(removed).query(contacts, distance_upper_bound=radius)[0]
        survives = ~np.isfinite(near)
        if len(kept):
            protected = cKDTree(kept).query(contacts, distance_upper_bound=1e-9)[0]
            survives |= np.isfinite(protected)
        if len(shielded):
            survives |= np.isfinite(cKDTree(shielded).query(contacts, distance_upper_bound=1e-9)[0])
        contacts = contacts[survives]
    metrics = {'downward_face_area_mm2': downward_area, 'downward_samples': int(len(samples)),
               'manual_contacts': int(len(kept)), 'suppressed_contacts': int(len(removed)),
               'paint': paint_metrics, 'object_contact_parameters': override_records,
               'object_groups': int(len(object_groups) if object_groups else 0),
               'density_exempt_positions': [list(map(float, point)) for point in mandatory],
               'keepout_samples_blocked': int(keepout_blocked),
               **birth_report}
    if samples_truncated is not None:
        metrics['truncated_island_samples'] = samples_truncated
    if override_anchors:
        # Private: plan_supports hands these to the router and drops the key.
        metrics['_override_anchors'] = override_anchors
    if keepouts:
        fine = keepouts.fine_tip_only(contacts) if len(contacts) else np.zeros(0, dtype=bool)
        known = {contact_key(point) for point in birth_report['fine_tip_contacts']}
        metrics['fine_tip_contacts'] = list(birth_report['fine_tip_contacts']) + [
            [float(v) for v in point] for point in contacts[fine] if contact_key(point) not in known]
    metrics.update(contact_coverage(samples, contacts, settings, downward_area,
                                    removed=removed, removal_radius_mm=removal_radius))
    if context is not None:
        context.update({'samples': samples, 'downward_area_mm2': downward_area, 'removed': removed,
                        'removal_radius_mm': removal_radius, 'paint': paint, 'spacing_mm': spacing,
                        'pixel_area_mm2': pixel_area, 'island_screen': island_screen,
                        'field_pitch_mm': float(field.grid.dx)})
    return contacts, metrics


def _drop_keepout_contacts(samples, enforced, keepouts):
    """Remove samples and painted enforcers that a keep-out forbids contacts on."""
    if not keepouts:
        return samples, enforced, 0
    blocked_count = 0
    if len(samples):
        blocked = keepouts.blocks_contact(samples)
        blocked_count = int(blocked.sum())
        samples = samples[~blocked]
    if len(enforced):
        enforced = enforced[~keepouts.blocks_contact(enforced)]
    return samples, enforced, blocked_count


def _screen_island_births(births, pixel_area_mm2, removed, radius, paint, spacing, keepouts, policy,
                          screen=None, pitch_mm=None):
    """Apply the user's decisions to island correction.

    ``births`` is ``(position, source, pixels)``. A birth within ``radius`` of
    a removed contact is dropped and listed: a removal is a decision, and an
    island it leaves is for the user to see, not for the guard to undo. A birth
    in a painted blocker or a contact keep-out follows ``policy``. Returns the
    contacts to keep (as a list of points, in input order, deduplicated at
    contact-key resolution) and the report entries.

    ``screen`` (``island_guard.IslandScreen``, ``island_handling`` active)
    decides per island instead: a birth of a truncate-class island gets no
    contact and is listed in ``islands_truncated``; a birth in a blocked
    region takes the blocked policy its island's decision maps to
    (:meth:`IslandScreen.blocked_policy`) rather than ``policy``; and with
    ``removed_contacts_as_keepouts`` a birth near a removed contact, at the
    removed position itself included, is treated as one in a keepout: the
    island's decision may truncate it or, past the keep-out cap, support it
    with the override tip. Such births
    come back under ``_protected`` so the removal radius does not drop them
    again. With ``keepout_override_anchors`` on, the births supported despite
    their keepout (:meth:`IslandScreen.overrides_keepout`) come back under
    ``_override_anchors``: the router lets their supports anchor on blocked
    paint and keep-outs too. ``pitch_mm`` is the column field's pitch, which a
    field birth is matched to an island region with.
    """
    report = {'islands_left_by_removal': [], 'islands_in_blocked': [],
              'islands_skipped_in_blocked': [], 'fine_tip_contacts': [],
              'island_policy_in_blocked': policy}
    if screen is not None:
        report['islands_truncated'] = []
        report['_protected'] = []
        report['_override_anchors'] = []
    if not births:
        return [], report
    points = np.stack([b[0] for b in births])
    near_removed = np.zeros(len(points), dtype=bool)
    if len(removed):
        from scipy.spatial import cKDTree
        near_removed = np.isfinite(cKDTree(removed).query(points, distance_upper_bound=radius)[0])
    in_blocked = blocked_by_paint(points, paint, spacing)
    if keepouts:
        in_blocked |= keepouts.blocks_contact(points)
    verdicts = [None] * len(births)
    if screen is not None:
        verdicts = screen.verdicts(points, [b[1] for b in births], pitch_mm=pitch_mm)
    seen, accepted = set(), []
    for index, (point, source, pixels) in enumerate(births):
        key = contact_key(point)
        if key in seen:
            continue
        seen.add(key)
        entry = {'position_mm': [float(v) for v in point], 'source': source,
                 'area_mm2': None if pixels is None else float(pixels) * pixel_area_mm2}
        verdict = verdicts[index]
        if verdict is not None and verdict.action == 'truncate':
            report['islands_truncated'].append({**entry, 'reason': verdict.reason})
            continue
        blocked = bool(in_blocked[index])
        if near_removed[index]:
            if screen is None or not screen.removed_as_keepouts:
                report['islands_left_by_removal'].append(entry)
                continue
            blocked = True
            report['_protected'].append(entry['position_mm'])
        if blocked:
            effective = policy if screen is None else screen.blocked_policy(verdict, policy)
            if screen is not None:
                entry['policy'] = effective
            report['islands_in_blocked'].append(entry)
            if effective == 'skip':
                report['islands_skipped_in_blocked'].append(entry)
                continue
            if effective == 'fine_tip':
                report['fine_tip_contacts'].append(entry['position_mm'])
            if (screen is not None and screen.override_anchors
                    and screen.overrides_keepout(verdict)):
                report['_override_anchors'].append(entry['position_mm'])
        accepted.append(np.asarray(point, dtype=float))
    return accepted, report


#: Most uncovered regions, and removed contacts per region, listed in a coverage record.
COVERAGE_REGIONS_LISTED = 20
COVERAGE_REMOVED_LISTED = 10
#: Most removed positions kept in the metrics for the overhang cross-reference.
COVERAGE_REMOVED_KEPT = 5000


def _valid_removals(removed, samples, radius_mm):
    """Removed contacts that sat on the downward faces, which are the only ones that explain a gap.

    A removal can only have suppressed a candidate contact if a downward
    sample lies within the removal radius of it; a position elsewhere (a
    stale file after the part moved, say) explains nothing.
    """
    removed = np.asarray(removed if removed is not None else (), dtype=float).reshape(-1, 3)
    if not len(removed) or not len(samples):
        return np.empty((0, 3))
    from scipy.spatial import cKDTree
    near = cKDTree(samples).query(removed)[0]
    return removed[near <= float(radius_mm) + 1e-9]


def _cluster_samples(points, link_mm):
    """Single-linkage groups of ``points`` on a grid of ``link_mm`` cells (26-connected)."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    from scipy.spatial import cKDTree
    cell = max(float(link_mm), 1e-6)
    keys = np.floor(points / cell).astype(np.int64)
    unique, inverse = np.unique(keys, axis=0, return_inverse=True)
    inverse = np.asarray(inverse).reshape(-1)
    if len(unique) > 1:
        pairs = np.asarray(sorted(cKDTree(unique).query_pairs(np.sqrt(3.0) + 1e-6)), dtype=np.int64)
    else:
        pairs = np.empty((0, 2), dtype=np.int64)
    n = len(unique)
    graph = coo_matrix((np.ones(len(pairs)), (pairs[:, 0], pairs[:, 1])) if len(pairs)
                       else (np.ones(0), (np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.int64))),
                       shape=(n, n))
    _, labels = connected_components(graph, directed=False)
    return labels[inverse]


def _uncovered_regions(samples, distance, explained, removed, gap_limit, per_sample_area):
    """Regions of uncovered samples, worst (largest) first, with what explains each."""
    from scipy.spatial import cKDTree
    uncovered = np.flatnonzero(distance > gap_limit)
    points = samples[uncovered]
    labels = _cluster_samples(points, gap_limit)
    regions = []
    for label in np.unique(labels):
        members = uncovered[labels == label]
        group = samples[members]
        involved = np.empty((0, 3))
        if len(removed):
            near = cKDTree(group).query(removed)[0] <= gap_limit + 1e-9
            involved = removed[near]
        count_explained = int(explained[members].sum())
        regions.append({
            'centroid_mm': [round(float(v), 3) for v in group.mean(axis=0)],
            'bbox_mm': {'min': [round(float(v), 3) for v in group.min(axis=0)],
                        'max': [round(float(v), 3) for v in group.max(axis=0)]},
            'samples': int(len(members)),
            'area_mm2': round(float(len(members) * per_sample_area), 3),
            'area_explained_by_removals_mm2': round(float(count_explained * per_sample_area), 3),
            'max_gap_mm': (round(float(distance[members].max()), 3)
                           if np.isfinite(distance[members].max()) else None),
            'removed_contacts_involved': int(len(involved)),
            'removed_contact_positions_mm': [[round(float(v), 3) for v in point]
                                             for point in involved[:COVERAGE_REMOVED_LISTED]],
            'explained_by_removals': bool(count_explained == len(members)),
        })
    regions.sort(key=lambda region: (-region['area_mm2'], region['centroid_mm']))
    return regions


def contact_coverage(samples, contacts, settings, downward_area_mm2, *, removed=None,
                     removal_radius_mm=None):
    """How far the downward faces sit from a contact, and what each one carries.

    Coverage is the distance from every sampled downward face point to its
    nearest contact; the load is that face area divided among contacts by
    nearest assignment. Both are geometric: they say a contact was placed within
    reach of an overhang and how much area leans on it, never that the resulting
    pillar is strong enough. That needs calibration against real prints.

    ``removed`` are the contacts the user deleted. An uncovered sample is
    *explained by removals* when it would be within the gap limit of the
    survivors plus those removed contacts. When every uncovered sample is
    explained the coverage is ``warn`` ("accepted by user removals"), not
    ``fail``; any sample the removals do not explain keeps it ``fail``. Every
    uncovered sample is also grouped into regions (``uncovered_regions``).
    """
    support = settings['support']
    spacing = float(support['spacing_mm'])
    gap_limit = float(support['max_contact_gap_mm']) or spacing
    load_limit = float(support['max_contact_load_mm2']) or 4 * spacing ** 2
    samples = np.asarray(samples, dtype=float).reshape(-1, 3)
    contacts = np.asarray(contacts, dtype=float).reshape(-1, 3)
    result = {'coverage_gap_limit_mm': gap_limit, 'contact_load_limit_mm2': load_limit,
              'coverage_basis': 'sampled downward faces; geometric reach, not strength'}
    if not len(samples):
        return {**result, 'coverage': 'not_applicable', 'anchor_load': 'not_applicable'}
    radius = float(removal_radius_mm if removal_radius_mm is not None else spacing / 2)
    valid = _valid_removals(removed, samples, radius)
    removed_count = int(len(np.asarray(removed if removed is not None else (), dtype=float)
                            .reshape(-1, 3)))
    per_sample_area = float(downward_area_mm2) / len(samples)
    from scipy.spatial import cKDTree
    if len(contacts):
        distance, nearest = cKDTree(contacts).query(samples)
    elif len(valid):
        distance, nearest = np.full(len(samples), np.inf), None
    else:
        return {**result, 'coverage': 'fail', 'anchor_load': 'not_applicable',
                'uncovered_samples': int(len(samples)), 'uncovered_fraction': 1.0,
                'max_contact_gap_mm': None, 'coverage_reason': 'no contacts for downward samples'}
    uncovered_mask = distance > gap_limit
    uncovered = int(uncovered_mask.sum())
    # Always present, so a later pass that closes the gaps overwrites an earlier record.
    coverage_extra = {'uncovered_area_mm2': 0.0, 'uncovered_area_explained_by_removals_mm2': 0.0,
                      'uncovered_samples_explained_by_removals': 0, 'removed_contacts': removed_count,
                      'removed_contacts_involved': 0, 'uncovered_regions_total': 0,
                      'uncovered_regions': [], 'uncovered_regions_truncated': False,
                      'removed_contacts_mm': []}
    status = 'fail' if uncovered else 'pass'
    if uncovered:
        if len(valid):
            with_removed = cKDTree(np.vstack([contacts, valid]) if len(contacts) else valid)
            explained = uncovered_mask & (with_removed.query(samples)[0] <= gap_limit)
        else:
            explained = np.zeros(len(samples), dtype=bool)
        regions = _uncovered_regions(samples, distance, explained, valid, gap_limit,
                                     per_sample_area)
        involved = np.empty((0, 3))
        if len(valid):
            involved_mask = cKDTree(samples[uncovered_mask]).query(valid)[0] <= gap_limit + 1e-9
            involved = valid[involved_mask]
        explained_count = int(explained.sum())
        if removed_count and explained_count == uncovered:
            status = 'warn'
        coverage_extra.update({
            'uncovered_area_mm2': round(uncovered * per_sample_area, 3),
            'uncovered_area_explained_by_removals_mm2': round(explained_count * per_sample_area, 3),
            'uncovered_samples_explained_by_removals': explained_count,
            'removed_contacts_involved': int(len(involved)),
            'uncovered_regions_total': len(regions),
            'uncovered_regions': regions[:COVERAGE_REGIONS_LISTED],
            'uncovered_regions_truncated': len(regions) > COVERAGE_REGIONS_LISTED,
            'coverage_reason': ('accepted by user removals' if status == 'warn' else
                                'some downward area is out of reach of every contact and of every '
                                'removed contact'),
        })
    if len(valid):
        coverage_extra['removed_contacts_mm'] = [[round(float(v), 4) for v in point]
                                                 for point in valid[:COVERAGE_REMOVED_KEPT]]
    if nearest is not None:
        carried = np.bincount(nearest, minlength=len(contacts))
        per_contact = carried * per_sample_area
        overloaded = int((per_contact > load_limit).sum())
        load = {'max_contact_load_mm2_actual': float(per_contact.max()),
                'overloaded_contacts': overloaded,
                'anchor_load': 'fail' if overloaded else 'pass'}
    else:
        load = {'anchor_load': 'not_applicable'}
    finite = distance[np.isfinite(distance)]
    return {**result,
            'max_contact_gap_mm': float(distance.max()) if np.isfinite(distance.max()) else None,
            'mean_contact_gap_mm': float(finite.mean()) if len(finite) else None,
            'uncovered_samples': uncovered,
            'uncovered_fraction': uncovered / len(samples),
            'coverage': status,
            **coverage_extra,
            **load}


#: Steepest surface a model anchor may land on, from horizontal. Material
#: that rises from the landing point no faster than this is the surface the
#: anchor embeds in, as a tip does on a slope; anything steeper is a wall.
ANCHOR_MAX_SLOPE_DEG = 60.0


def _model_anchor_clear(field, column, x, y, surface_z, length, depth, radius, clearance, cancel,
                        top_radius=None):
    """Bound a new bottom connector on the existing column analysis grid.

    The lower endpoint must stay in the central column's immediately preceding
    material run. Above that surface the connector, a taper from ``radius`` at
    the surface to ``top_radius`` at ``length``, plus XY clearance must be
    empty, except for the landing surface itself rising under the anchor no
    steeper than ``ANCHOR_MAX_SLOPE_DEG``. Only as accurate as the column
    lattice.
    """
    low, high = field.runs(column)
    # surface_z was produced by z_of(run_top); floor can lose one index on
    # a floating-point round trip (for example 43 * .05 / .05).
    top = int(round((surface_z - field.z0) / field.dz))
    position = int(np.searchsorted(high, top, side='right')) - 1
    if position < 0 or surface_z - depth < field.z_of(low[position]) - 1e-9:
        return False
    if not length:
        return True
    bottom_r = float(radius)
    top_r = bottom_r if top_radius is None else float(top_radius)
    grid = field.grid
    reach = max(bottom_r, top_r) + float(clearance)
    slope = math.tan(math.radians(ANCHOR_MAX_SLOPE_DEG))
    c0 = max(0, int(math.floor((x - reach - grid.x0) / grid.dx)))
    c1 = min(grid.width, int(math.ceil((x + reach - grid.x0) / grid.dx)))
    r0 = max(0, int(math.floor((y - reach - grid.y0) / grid.dy)))
    r1 = min(grid.height, int(math.ceil((y + reach - grid.y0) / grid.dy)))
    last = int(math.ceil((surface_z + length - field.z0) / field.dz - 1e-9))
    # The landing height was sampled at the centre of the anchor's own cell,
    # so slopes are measured from there, not from the contact point.
    home_row, home_col = divmod(int(column), grid.width)
    home_x = grid.x0 + (home_col + .5) * grid.dx
    home_y = grid.y0 + (home_row + .5) * grid.dy
    for row in range(r0, r1):
        cancel.check()
        for col in range(c0, c1):
            # Distance to the nearest point of this cell, not its center.
            dx = max(grid.x0 + col * grid.dx - x, x - (grid.x0 + (col + 1) * grid.dx), 0.)
            dy = max(grid.y0 + row * grid.dy - y, y - (grid.y0 + (row + 1) * grid.dy), 0.)
            distance = math.hypot(dx, dy)
            if distance > reach:
                continue
            lows, highs = field.runs(field.column(row, col))
            # Column tops are sampled at cell centres, so the slope allowance
            # is measured there; the nearest-point distance still decides
            # whether the connector reaches the cell at all.
            centre = math.hypot(grid.x0 + (col + .5) * grid.dx - home_x,
                                grid.y0 + (row + .5) * grid.dy - home_y)
            rise = top + 1 + int(math.floor(centre * slope / field.dz + 1e-9))
            for run_lo, run_hi in zip(lows.tolist(), highs.tolist()):
                if run_lo >= last or run_hi <= top:
                    continue
                if run_lo <= rise and run_hi <= rise:
                    # The landing surface itself, rising no steeper than the
                    # limit all the way to its top. A run that climbs past the
                    # limit anywhere is a wall, even beyond the anchor's reach.
                    continue
                seg_lo, seg_hi = max(run_lo, top), min(run_hi, last)
                if seg_hi <= seg_lo:
                    continue
                height = (seg_hi - top) * field.dz
                taper = bottom_r + (top_r - bottom_r) * min(1.0, height / length)
                if distance <= taper + float(clearance):
                    return False
    return True


def _plate_route(field, column, contact_index, point, base_z, spec, spacing, clearance_mm,
                 branch_attempts, usable_shaft, exempt, model_shaft_clear=None, evidence=None):
    """A route from one contact's tip base to the plate.

    Returns ``(kind, anchor, elbow, skipped)``: kind is ``'vertical'`` (a free
    column), ``'branched'`` (an angled run to a free column at
    ``support.pillar_angle_deg``), or None when neither exists. ``skipped``
    means the free column already carries a shaft, so a density-exempt-free
    contact is dropped rather than woven around it.

    ``evidence``, when given, is filled with what decided the route: why the
    contact's own column was not a vertical (``plate``) and how far the branch
    search got (``branch``). It is what an unroutable diagnostic explains.
    """
    x, y, _z = point
    pillar_r, clearance = spec.pillar_r, spec.clearance
    if evidence is None:
        evidence = {}
    if model_shaft_clear is None:
        def model_shaft_clear(start, end, radius):
            return True
    branch_tangent = spec.branch_tangent
    _usable_shaft = usable_shaft
    plate_kind = plate_anchor = plate_elbow = None
    # A free column is a vertical plate route. Capsule-testing that run
    # against neighbouring cells treats local curvature (a sphere) as a
    # collision and forces a 45 deg branch that then fails drainage. The
    # hole-clip case is an angled shaft; those still use _usable_shaft.
    if _free_to_plate(field, column, contact_index, clearance):
        occupied = _hits_occupied(field, (x, y, 0.0), (x, y, base_z), pillar_r, clearance_mm)
        if occupied and not exempt:
            # A second vertical on top of an existing shaft. Skip it rather
            # than weaving a 45 deg branch that fails drainage.
            return None, None, None, True
        # The central column being free is not enough: a contact on a part's
        # edge would stand its pillar half inside the wall below. Test the
        # pillar's own radius, without clearance, so curvature beside the
        # tip (excluded around it) still allows a vertical.
        if _hits_tips(field, (x, y, 0.0), (x, y, base_z), pillar_r):
            # Another contact's tip stands in this column: the pillar would
            # pass through it. Not a density skip; the contact still needs one.
            evidence['plate'] = {'blocked_by': 'existing_tip'}
        elif model_shaft_clear((x, y, 0.0), (x, y, base_z), pillar_r):
            plate_kind, plate_anchor = 'vertical', (x, y, 0.0)
        else:
            evidence['plate'] = {'blocked_by': 'wall_beside_pillar',
                                 'pillar_diameter_mm': 2 * pillar_r}
    else:
        row, col = divmod(int(column), field.grid.width)
        below = field.top_below(column, contact_index)
        plate = {'blocked_by': 'model_below' if below is not None else 'contact_inside_material',
                 'material_from_z_mm': round(field.z_of(int(field.first_material[row, col])), 4)}
        if below is not None:
            plate['material_top_z_mm'] = round(field.z_of(below), 4)
        evidence['plate'] = plate
    if plate_kind is None:
        best = None
        radius = max(1, int(math.ceil(min(2 * spacing, max(0.0, base_z)) / field.grid.dx)))
        branch = evidence['branch'] = {
            'tip_base_z_mm': round(base_z, 4),
            'search_radius_mm': round(min(2 * spacing, max(0.0, base_z)), 4),
            'free_columns': 0, 'within_angle': 0, 'tested': 0,
            'blocked_near_elbow': 0, 'shaft_blocked': 0}
        row, col = divmod(column, field.grid.width)
        r0, r1 = max(0, row - radius), min(field.grid.height, row + radius + 1)
        c0, c1 = max(0, col - radius), min(field.grid.width, col + radius + 1)
        window = field.first_material[r0:r1, c0:c1] >= max(0, contact_index - clearance)
        if window.any():
            rows, cols = np.nonzero(window)
            px = field.grid.x0 + (cols + c0 + .5) * field.grid.dx
            py = field.grid.y0 + (rows + r0 + .5) * field.grid.dy
            lateral = np.hypot(px - x, py - y)
            # A branch runs at support.pillar_angle_deg from horizontal, so
            # reaching sideways by `lateral` costs `lateral * tan(angle)` of
            # drop. At the historical 45 degrees that is one lateral
            # distance; a steeper angle buys stiffness and costs reach.
            drop = lateral * branch_tangent
            usable = (lateral > 1e-9) & (lateral <= 2 * spacing) & (drop < base_z)
            branch['free_columns'] = int(np.count_nonzero((lateral > 1e-9) & (lateral <= 2 * spacing)))
            branch['within_angle'] = int(np.count_nonzero(usable))
            tested = 0
            limit = max(int(branch_attempts) * 8, 256)
            # Stable: equal distances (symmetric cells) must resolve the same way
            # on every NumPy build, or the same part routes differently.
            for pick in np.argsort(np.where(usable, lateral, np.inf), kind='stable'):
                if not usable[pick] or tested >= limit:
                    break
                nx, ny, distance = float(px[pick]), float(py[pick]), float(lateral[pick])
                elbow_z = base_z - float(drop[pick])
                # Cheap reject: a vertical run whose neighbourhood is occupied
                # below the elbow cannot be a plate branch.
                if elbow_z > 1e-9:
                    br = int(math.floor((ny - field.grid.y0) / field.grid.dy))
                    bc = int(math.floor((nx - field.grid.x0) / field.grid.dx))
                    reach_cells = max(1, int(math.ceil(
                        (pillar_r + clearance_mm) / min(field.grid.dx, field.grid.dy))))
                    elbow_index = max(0, field.layer_of(elbow_z))
                    rr0, rr1 = max(0, br - reach_cells), min(field.grid.height, br + reach_cells + 1)
                    cc0, cc1 = max(0, bc - reach_cells), min(field.grid.width, bc + reach_cells + 1)
                    if np.any(field.first_material[rr0:rr1, cc0:cc1] < elbow_index):
                        branch['blocked_near_elbow'] += 1
                        continue
                tested += 1
                angled = ((nx, ny, elbow_z), (x, y, base_z))
                vertical = ((nx, ny, 0.0), (nx, ny, elbow_z))
                if (_usable_shaft(*angled, pillar_r)
                        and (elbow_z <= 1e-9 or _usable_shaft(*vertical, pillar_r))):
                    best = (distance, nx, ny, elbow_z)
                    break
                branch['shaft_blocked'] += 1
            branch['tested'] = tested
        if best is not None:
            plate_kind = 'branched'
            plate_anchor = (best[1], best[2], 0.0)
            plate_elbow = (best[1], best[2], best[3])
    return plate_kind, plate_anchor, plate_elbow, False


def _model_anchor_candidate(field, column, contact_index, point, spec, support, clearance_mm,
                            grid_pad, exclude, cancel, *, info=None):
    """A route down to model material directly below the contact.

    Returns ``(anchor, small, rejected)``: ``anchor`` is the surface point to
    land on, or None; ``small`` says it is a small model-to-model pillar;
    ``rejected`` says a candidate existed but did not fit or collided.

    ``info``, when given, records why: ``why`` names the failed test and
    ``gap_mm`` / ``surface_z_mm`` the material below.
    """
    if info is None:
        info = {}
    x, y, z = point
    small_mode, small_r, small_limit = spec.small_mode, spec.small_r, spec.small_limit
    tip, min_tip, pillar_r, contact_r = spec.tip, spec.min_tip, spec.pillar_r, spec.contact_r
    anchor_length, anchor_depth = spec.anchor_length, spec.anchor_depth
    rejected = False
    below = field.top_below(column, contact_index)
    model_anchor = None
    candidate_small = False
    if below is None:
        info['why'] = 'no_material_below'
        return model_anchor, candidate_small, rejected
    anchor_z = field.z_of(below)
    gap = z - anchor_z
    info['gap_mm'] = round(gap, 4)
    info['surface_z_mm'] = round(anchor_z, 4)
    candidate_small = small_mode == 'model' and small_r > 0 and 1e-9 < gap <= small_limit
    min_anchor_gap = (2 * min_tip) if anchor_length else min_tip
    info['min_gap_mm'] = round(min_anchor_gap, 4)
    # With support.short_gap_pillars (the anatomical class), a gap too short
    # for two tip cones, even at min_tip_length_mm, gets one solid
    # pillar-radius cylinder fused into both surfaces. Otherwise it gets
    # nothing (tip_no_fit) or, for an island, a contact-diameter stub, and the
    # slice plane through a one-layer gap stays dark, so the island survives
    # (found on a CT-derived pilot part). Off by default because it welds the
    # two surfaces: a slot or hinge clearance would print shut. Longer gaps
    # keep the documented thin point-to-point of _fit_anchor_tips.
    short_gap = bool(support.get('short_gap_pillars', False) and not candidate_small
                     and anchor_length and 1e-9 < gap < 2 * min_tip)
    if short_gap:
        info['short_gap'] = True
        grid_reach = pillar_r + grid_pad
        middle_lo, middle_hi = anchor_z + grid_reach, z - grid_reach
        middle_ok = (middle_hi - middle_lo <= 1e-9 or _shaft_clear(
            field, (x, y, middle_lo), (x, y, middle_hi), pillar_r, 0.0, cancel,
            exclude + [((x, y, anchor_z), grid_reach)]))
        in_way = _tip_blocked(field, (x, y, anchor_z - anchor_depth), (x, y, z), pillar_r)
        if middle_ok and not in_way:
            model_anchor = (x, y, anchor_z)
        else:
            rejected = True
            info['why'] = 'shaft_blocked' if not middle_ok else 'existing_support'
    elif candidate_small:
        low_runs, high_runs = field.runs(column)
        at_top = int(np.searchsorted(high_runs, field.layer_of(z), side='right'))
        upper_fits = (at_top < len(low_runs) and field.z_of(low_runs[at_top]) <= z + 1e-9 and
                      z + support['small_pillar_upper_depth_mm'] <= field.z_of(high_runs[at_top]) + 1e-9)
        if upper_fits and _model_anchor_clear(field, column, x, y, anchor_z, gap,
                support['small_pillar_lower_depth_mm'], small_r,
                support['support_clearance_mm'], cancel):
            if _tip_blocked(field, (x, y, anchor_z), (x, y, z), small_r):
                rejected = True
                info['why'] = 'existing_support'
            else:
                model_anchor = (x, y, anchor_z)
        else:
            rejected = True
            info['why'] = 'small_pillar_no_fit'
    elif gap >= min_anchor_gap:
        fitted = (_fit_anchor_tips(gap, tip, anchor_length, min_tip, pillar_r)
                  if anchor_length else (min(tip, gap), 0.0, True))
        if fitted is None:
            rejected = True
            info['why'] = 'tip_no_fit'
        else:
            fit_tip, fit_bottom, fit_full = fitted
            candidate_run = max(0., gap - fit_tip - fit_bottom)
            if not fit_full:
                candidate_r = small_r if small_r > 0 else contact_r
            elif small_mode == 'middle' and small_r > 0 and candidate_run <= small_limit:
                candidate_r = small_r
            else:
                candidate_r = pillar_r
            bottom_r = float(support['model_anchor_diameter_mm']) / 2 or candidate_r
            # Only the new connector is examined here; the historical
            # direct attachment remains unchanged when both dimensions are 0.
            if (not (fit_bottom or anchor_depth) or _model_anchor_clear(
                    field, column, x, y, anchor_z, fit_bottom, anchor_depth,
                    bottom_r, support['support_clearance_mm'], cancel,
                    top_radius=candidate_r)):
                middle_lo, middle_hi = anchor_z + fit_bottom, z - fit_tip
                extra_exclude = [((x, y, anchor_z),
                                  max(anchor_depth, support['break_point_diameter_mm'] / 2,
                                      candidate_r + clearance_mm + grid_pad))]
                exclude_both = exclude + extra_exclude
                middle_ok = (middle_hi - middle_lo <= 1e-9 or _shaft_clear(
                    field, (x, y, middle_lo), (x, y, middle_hi), candidate_r, clearance_mm,
                    cancel, exclude_both))
                occupied = (middle_hi - middle_lo > 1e-9 and _hits_occupied(
                    field, (x, y, middle_lo), (x, y, middle_hi), candidate_r, clearance_mm))
                # The shaft and the bottom connector, whose foot sits on the
                # same surface a neighbour's tip may touch, must miss every
                # routed tip (the collision audit's rule).
                tip_in_way = ((middle_hi - middle_lo > 1e-9 and _hits_tips(
                    field, (x, y, middle_lo), (x, y, middle_hi), candidate_r))
                    or (fit_bottom + anchor_depth > 1e-9 and _tip_blocked(
                        field, (x, y, anchor_z - anchor_depth), (x, y, anchor_z + fit_bottom),
                        bottom_r)))
                if middle_ok and not occupied and not tip_in_way:
                    model_anchor = (x, y, anchor_z)
                else:
                    rejected = True
                    info['why'] = ('shaft_blocked' if not middle_ok else
                                   'existing_support' if occupied else 'existing_tip')
            else:
                rejected = True
                info['why'] = _anchor_connector_why(field, column, anchor_z, anchor_depth)
    else:
        info['why'] = 'gap_too_short'
        rejected = bool(anchor_length)
    return model_anchor, candidate_small, rejected


def _anchor_connector_why(field, column, surface_z, depth):
    """Name why ``_model_anchor_clear`` refused a bottom connector."""
    low, high = field.runs(column)
    top = int(round((surface_z - field.z0) / field.dz))
    position = int(np.searchsorted(high, top, side='right')) - 1
    if position < 0 or surface_z - depth < field.z_of(low[position]) - 1e-9:
        return 'penetration_exceeds_material'
    return 'connector_blocked'


def _anchor_tip_base(field, column, contact_index, point, spec, support):
    """Tip base height of the model anchor a contact would get, or None.

    The same geometry ``_model_anchor_candidate`` chooses (the material
    directly below, a short-gap pillar, a small model pillar or a fitted
    top tip), without its collision tests. None means no anchor shape fits
    the material below, or there is none.
    """
    z = float(point[2])
    below = field.top_below(column, contact_index)
    if below is None:
        return None
    anchor_z = field.z_of(below)
    gap = z - anchor_z
    if gap <= 1e-9:
        return None
    if spec.small_mode == 'model' and spec.small_r > 0 and gap <= spec.small_limit:
        return anchor_z
    if support.get('short_gap_pillars', False) and spec.anchor_length and gap < 2 * spec.min_tip:
        return anchor_z
    if gap < ((2 * spec.min_tip) if spec.anchor_length else spec.min_tip):
        return None
    fitted = (_fit_anchor_tips(gap, spec.tip, spec.anchor_length, spec.min_tip, spec.pillar_r)
              if spec.anchor_length else (min(spec.tip, gap), 0.0, True))
    return None if fitted is None else z - fitted[0]


def stub_reach_mm(spec, field):
    """How far a stub may reach: no farther than a tip-and-anchor pair could not.

    A model anchor needs ``2 * min_tip_length_mm`` of gap (``min_tip`` with no
    bottom connector); a stub serves only material closer than that. The
    floor of two analysis-cell diagonals keeps the cells next to the
    contact's own within reach on a coarse grid.
    """
    need = 2 * spec.min_tip if spec.anchor_length else spec.min_tip
    return max(need, 2 * math.hypot(field.grid.dx, field.grid.dy))


def _model_stub(field, column, contact_index, point, spec, tips=None):
    """A thin rod from the contact into the nearest material printed before it.

    For island births and manual or correction contacts only, after every
    plate route and model anchor failed. On a sloped or near-vertical edge
    that is not aligned with the pixel grid, the printer raster can leave a
    one-pixel island that touches the layer below only at a corner. Its
    material below or beside is closer than a tip can span, so no pillar or
    anchor fits, and without the stub the island stays unsupported.

    Candidate targets are analysis cells within :func:`stub_reach_mm` of the
    contact whose column is solid on a layer below the contact's; the nearest
    wins, the contact's own column on a tie. The rod has the contact diameter,
    runs from ``penetration_mm`` above the contact to the target cell's centre
    sunk ``max(model_anchor_penetration_mm, penetration_mm)`` into that
    material, and that lower end must stay inside the same run. It must not
    overlap another routed shaft. ``support_clearance_mm`` is not added: the
    stub is shorter than a tip and fused to the part along its length, so
    there is no shaft to cut free beside it, and neighbouring islands on one
    edge sit closer together than two clearances. ``tips`` (a
    :class:`CapsuleIndex` of routed tips at their base radius) is avoided too.

    Returns ``(stub, why)``: ``stub`` is a dict or None, ``why`` says what
    refused it.
    """
    x, y, z = point
    grid = field.grid
    reach = stub_reach_mm(spec, field)
    depth = max(spec.anchor_depth, spec.penetration)
    row, col = divmod(int(column), grid.width)
    span = int(math.ceil(reach / min(grid.dx, grid.dy))) + 1
    candidates = []
    for r in range(max(0, row - span), min(grid.height, row + span + 1)):
        for c in range(max(0, col - span), min(grid.width, col + span + 1)):
            cx, cy = grid.x0 + (c + .5) * grid.dx, grid.y0 + (r + .5) * grid.dy
            lateral = 0.0 if (r, c) == (row, col) else math.hypot(cx - x, cy - y)
            if lateral > reach:
                continue
            lows, highs = field.runs(field.column(r, c))
            # The highest solid layer below the contact's own layer.
            position = int(np.searchsorted(lows, contact_index, side='left')) - 1
            if position < 0:
                continue
            top = min(int(highs[position]), contact_index)
            surface = field.z_of(top)
            distance = math.hypot(lateral, max(0.0, z - surface))
            if distance > reach:
                continue
            candidates.append((distance, (r, c) != (row, col), r, c, cx, cy, surface,
                               field.z_of(int(lows[position]))))
    if not candidates:
        return None, 'no_material_within_reach'
    why = 'stub_depth'
    for distance, _other, r, c, cx, cy, surface, run_bottom in sorted(candidates):
        if (r, c) == (row, col):
            cx, cy = x, y
        bottom = surface - depth
        if bottom < run_bottom - 1e-9:
            continue
        foot, top_point = (cx, cy, bottom), (x, y, z + spec.penetration)
        if _stub_hits(field, foot, (x, y, z), top_point, spec.contact_r, tips=tips):
            why = 'stub_crosses_support'
            continue
        return {'foot': foot, 'surface': (cx, cy, surface), 'top': top_point,
                'radius_mm': spec.contact_r,
                'length_mm': math.dist(foot, (x, y, z)) + spec.penetration,
                'reach_mm': distance}, None
    return None, why


def stub_solid(foot, contact, top, radius, segments=24):
    """The hull of three horizontal discs: at the foot, the contact and above it.

    The rod must hold the contact at the contact's own layer, not only near
    its top, so it runs foot to contact and then straight up by the
    penetration. Horizontal caps matter: a tilted round cylinder's lowest
    layer is a sliver at one side of its end cap, which can sit outside the
    material the stub was sunk into and print as a new island. With flat caps
    the lowest layer is the whole foot disc around the sampled solid point,
    and each layer above overlaps the one below.
    """
    import manifold3d as m
    angles = np.linspace(0.0, 2 * math.pi, int(segments), endpoint=False)
    ring = np.stack([np.cos(angles), np.sin(angles), np.zeros_like(angles)], axis=1) * float(radius)
    points = np.concatenate([ring + np.asarray(center, dtype=float)
                             for center in (foot, contact, top)])
    return m.Manifold.hull_points(points.tolist())


def _stub_hits(field, foot, contact, top, radius, skip=(), tips=None):
    """Whether a stub's two axis segments overlap a routed shaft or tip (no clearance)."""
    indexes = [field.occupied_capsules] + ([tips] if tips is not None else [])
    return any(_hits_occupied(field, start, end, radius, 0.0, skip=skip, index=index)
               for index in indexes for start, end in ((foot, contact), (contact, top)))


def _emit_stub(stub, order, point, graph, solids, field, records, local_parameters):
    """Add one stub's rod, graph nodes and edges, and reserve its capsule."""
    head = f'contact{order}'
    if local_parameters:
        graph.overrides.append({'contact': head, 'reason': 'effective_parameters',
                                'parameters': dict(local_parameters)})
    solids.append(stub_solid(stub['foot'], point, stub['top'], stub['radius_mm']))
    joined = stub.get('joins')
    if joined is None:
        foot = f'foot{order}'
        graph.nodes.extend([SupportNode(foot, list(stub['surface']), 'model_anchor'),
                            SupportNode(head, list(point), 'contact')])
    else:
        # Split the earlier stub at the junction, so the graph says the two
        # meet there on purpose. It may already be split; pick the piece
        # that holds the junction.
        foot = f'stub_joint{order}'
        junction_z = stub['foot'][2]
        graph.nodes.extend([SupportNode(foot, list(stub['foot']), 'junction'),
                            SupportNode(head, list(point), 'contact')])
        where = {node.id: node.position_mm for node in graph.nodes}

        def miss(item):
            low, high = sorted((where[item.start][2], where[item.end][2]))
            return abs(min(max(junction_z, low), high) - junction_z)

        old_edge = min(joined['edges'], key=miss)
        lower = SupportEdge(old_edge.start, foot, old_edge.radius_mm, old_edge.kind)
        upper = SupportEdge(foot, old_edge.end, old_edge.radius_mm, old_edge.kind)
        graph.edges[graph.edges.index(old_edge)] = lower
        graph.edges.append(upper)
        joined['edges'][joined['edges'].index(old_edge)] = lower
        joined['edges'].append(upper)
    edge = SupportEdge(foot, head, stub['radius_mm'], 'model_stub')
    graph.edges.append(edge)
    _mark_occupied(field, stub['foot'], point, stub['radius_mm'])
    _mark_occupied(field, point, stub['top'], stub['radius_mm'])
    capsules = field.occupied_capsules.capsules[-2:]
    # Stubs joined to one another are one lump fused to the part; a later
    # stub joining any of them may touch all of them.
    group = joined['group'] if joined is not None else []
    group.extend(capsules)
    records.append({'segments': ((stub['foot'], tuple(point)), (tuple(point), stub['top'])),
                    'edges': [edge], 'group': group})


def _record_shaft(records, start, end, edge, field):
    """Remember an emitted shaft segment so a mandatory contact may hang from it."""
    records.append({'pieces': [(tuple(float(v) for v in start), tuple(float(v) for v in end), edge)],
                    'group': [field.occupied_capsules.capsules[-1]],
                    'radius': float(edge.radius_mm)})


def _join_shaft(field, point, spec, support, shafts, cancel):
    """An angled tip from a routed shaft to a contact nothing else can reach.

    For island, manual and correction contacts only. When the contact stands
    beside another route's pillar, its own pillar and every branch from its
    tip base collide with that pillar, yet the geometry genuinely meets: the
    contact can hang from the pillar. The tip runs from a point on the shaft's
    axis, below the contact, whose free length beyond the shaft's surface is
    between ``min_tip_length_mm`` and ``tip_length_mm``, rising at least ``pillar_angle_deg``; it must
    miss the model beyond the contact itself, every other shaft and every
    tip, with the audit's no-clearance rule. Returns the nearest such joint,
    or None.
    """
    x, y, z = point
    here = np.array([x, y, z], dtype=float)
    reach, shortest, tangent = float(spec.tip), float(spec.min_tip), spec.branch_tangent
    exclude = _exclude_spheres((x, y, z), spec.penetration, support['break_point_diameter_mm'])
    best = None
    for record in shafts:
        cancel.check()
        for piece, (low, high, _edge) in enumerate(record['pieces']):
            low, high = np.asarray(low, dtype=float), np.asarray(high, dtype=float)
            if (min(low[2], high[2]) >= z or np.linalg.norm((low + high) / 2 - here)
                    > reach + np.linalg.norm(high - low) / 2 + record['radius']):
                continue
            for t in np.linspace(1.0, 0.0, 25):
                junction = low + (high - low) * t
                rise = z - junction[2]
                lateral = math.hypot(junction[0] - x, junction[1] - y)
                length = math.hypot(rise, lateral)
                # The tip leaves the shaft at its surface, so its free length
                # is measured from there.
                free = length - record['radius']
                if rise <= 0 or not shortest <= free <= reach or rise < lateral * tangent - 1e-9:
                    continue
                if best is not None and length >= best['length_mm']:
                    continue
                joint = tuple(float(v) for v in junction)
                if (_hits_occupied(field, joint, (x, y, z), spec.contact_r, 0.0, skip=record['group'])
                        or _hits_tips(field, joint, (x, y, z), spec.contact_r, skip=record['group'])
                        or not _shaft_clear(field, joint, (x, y, z), spec.contact_r, 0.0, cancel,
                                            exclude + [(junction, record['radius'])])):
                    continue
                best = {'junction': joint, 'record': record, 'piece': piece, 'length_mm': length,
                        'base_r': min(record['radius'], spec.tip_base_r)}
    return best


def _emit_joined_tip(joint, order, point, spec, support, graph, solids, field, records,
                     local_parameters):
    """Emit an angled tip hanging from a routed shaft; split that shaft's edge."""
    from .support_segments import tip_segment
    x, y, z = point
    head, name = f'contact{order}', f'tip_joint{order}'
    if local_parameters:
        graph.overrides.append({'contact': head, 'reason': 'effective_parameters',
                                'parameters': dict(local_parameters)})
    top = (x, y, z + spec.penetration)
    span = math.dist(joint['junction'], top)
    ball = float(support['break_point_diameter_mm'])
    solids.append(tip_segment(joint['junction'], top, max(joint['base_r'], spec.contact_r),
                              spec.contact_r, support['tip_shape'],
                              ball if ball and ball <= span else 0.0))
    graph.nodes.extend([SupportNode(name, list(joint['junction']), 'junction'),
                        SupportNode(head, [x, y, z], 'contact')])
    record = joint['record']
    low, high, old = record['pieces'][joint['piece']]
    lower = SupportEdge(old.start, name, old.radius_mm, old.kind)
    upper = SupportEdge(name, old.end, old.radius_mm, old.kind)
    graph.edges[graph.edges.index(old)] = lower
    graph.edges.append(upper)
    # Later joins onto this shaft land on whichever half holds them.
    record['pieces'][joint['piece']:joint['piece'] + 1] = [
        (low, joint['junction'], lower), (joint['junction'], high, upper)]
    edge = SupportEdge(name, head, spec.contact_r, 'tip')
    graph.edges.append(edge)
    field.tip_capsules.add(joint['junction'], (x, y, z), spec.contact_r)
    records.append({'segments': ((joint['junction'], (x, y, z)),), 'edges': [edge],
                    'group': [field.tip_capsules.capsules[-1]]})


def _join_stub(field, point, spec, stubs, tips=None):
    """A stub that joins an earlier stub or a routed tip instead of the model.

    Islands along one stepped edge can sit closer together than two stub
    radii, so the second stub would overlap the first; an island can also
    sit beside another contact's tip. A stub may then end on that support's
    axis, below the contact (printed before it) and within
    :func:`stub_reach_mm`, provided it overlaps nothing outside the group it
    joins. Returns ``(record, junction)``, or ``(None, None)``.
    """
    x, y, z = point
    reach = stub_reach_mm(spec, field)
    here = np.array([x, y, z], dtype=float)
    top = (x, y, z + spec.penetration)
    best = None
    for record in stubs:
        for low, high in record['segments']:
            low, high = np.asarray(low, dtype=float), np.asarray(high, dtype=float)
            axis = high - low
            length2 = float(axis @ axis)
            t = 0.0 if length2 < 1e-12 else float(np.clip((here - low) @ axis / length2, 0.0, 1.0))
            junction = low + axis * t
            # Printed before the contact: strictly below its layer.
            if junction[2] > z - field.dz / 2:
                if abs(axis[2]) < 1e-12:
                    continue
                t = min(t, (z - field.dz / 2 - low[2]) / axis[2])
                if t < 0:
                    continue
                junction = low + axis * t
            distance = float(np.linalg.norm(junction - here))
            if distance > reach or (best is not None and distance >= best[0]):
                continue
            if _stub_hits(field, tuple(junction), (x, y, z), top, spec.contact_r,
                          skip=record['group'], tips=tips):
                continue
            best = (distance, record, tuple(float(v) for v in junction))
    return (None, None) if best is None else (best[1], best[2])


#: Most model anchors listed one by one in the routing report.
MODEL_ANCHOR_LIST_CAP = 2000

#: What each unroutable reason asks the user to try, as ``support`` keys.
UNROUTABLE_SUGGESTIONS = {
    'policy_blocked': ('allow_part_to_part',),
    'tip_no_fit': ('min_tip_length_mm', 'model_anchor_length_mm', 'tip_length_mm'),
    'anchor_rejected:gap_too_short': ('min_tip_length_mm', 'model_anchor_length_mm'),
    'anchor_rejected:tip_no_fit': ('min_tip_length_mm', 'model_anchor_length_mm', 'tip_length_mm'),
    'anchor_rejected:connector_blocked': ('model_anchor_diameter_mm', 'model_anchor_length_mm',
                                          'support_clearance_mm'),
    'anchor_rejected:penetration_exceeds_material': ('model_anchor_penetration_mm',),
    'anchor_rejected:shaft_blocked': ('support_clearance_mm', 'pillar_diameter_mm',
                                      'small_pillar_diameter_mm'),
    'anchor_rejected:existing_support': ('spacing_mm', 'support_clearance_mm'),
    'anchor_rejected:existing_tip': ('spacing_mm', 'model_anchor_diameter_mm', 'tip_base_diameter_mm'),
    'tip_blocked': ('spacing_mm', 'tip_base_diameter_mm', 'tip_length_mm'),
    'anchor_rejected:small_pillar_no_fit': ('small_pillar_upper_depth_mm',
                                            'small_pillar_lower_depth_mm',
                                            'small_pillar_diameter_mm', 'small_pillar_mode'),
    'plate_blocked': ('spacing_mm', 'pillar_angle_deg', 'allow_part_to_part'),
    'branch_exhausted': ('pillar_angle_deg', 'support_clearance_mm', 'spacing_mm',
                         'allow_part_to_part'),
    'anchor_rejected:keepout': ('model_anchor_policy',),
    'model_anchor_forbidden': ('model_anchor_policy', 'max_route_bends', 'max_route_length_factor',
                               'min_route_angle_deg', 'join_trunks'),
}

_ANCHOR_WHY_TEXT = {
    'gap_too_short': ('model material {gap:.2f} mm below (surface at Z {surface:.2f}) is closer '
                      'than the {need:.2f} mm a tip and a bottom connector need'),
    'tip_no_fit': ('the {gap:.2f} mm gap to the material at Z {surface:.2f} cannot hold both '
                   'tips at their minimum length'),
    'connector_blocked': ('the bottom connector onto the material at Z {surface:.2f} would hit '
                          'a wall beside it'),
    'penetration_exceeds_material': ('the bottom connector would sink through the material at '
                                     'Z {surface:.2f}, which is thinner than '
                                     'model_anchor_penetration_mm'),
    'shaft_blocked': 'the shaft down to the material at Z {surface:.2f} would pass through the model',
    'existing_support': ('the shaft down to the material at Z {surface:.2f} would cross a '
                         'support already routed there'),
    'existing_tip': ("the support down to the material at Z {surface:.2f} would pass through "
                     "another contact's tip"),
    'small_pillar_no_fit': ('the small model pillar down to Z {surface:.2f} does not fit its '
                            'configured depths or clearance'),
    'keepout': 'the material at Z {surface:.2f} lies in a keep-out that forbids anchors',
}

#: Why a deferred contact's plate levels failed, in words.
_ROUTE_WHY_TEXT = {
    'blocked_by_model': 'no downward path to the plate clears the model',
    'out_of_lcd': 'the only downward paths reach the plate outside the printable area',
    'too_long': 'every downward path is longer than max_route_length_factor allows',
    'too_many_bends': 'every downward path needs more than max_route_bends bends',
    'collides_supports': 'every downward path crosses a support already routed',
    'budget': 'the route search ran out of route_node_budget',
}


_STUB_WHY_TEXT = {
    'no_material_within_reach': 'no material printed before it lies within {reach:.2f} mm to fuse a stub to',
    'stub_depth': 'the material within {reach:.2f} mm is too thin to sink a stub into',
    'stub_crosses_support': 'a stub to the material within {reach:.2f} mm would cross another support',
    'keepout': 'the material within {reach:.2f} mm lies in a keep-out that forbids anchors',
}


def explain_unroutable(evidence, support, *, policy_refused=False, fit_failed=False,
                       anchor_forbidden=False):
    """Name why a contact has no route, in words and as data.

    Returns ``(reason, message, details)``. ``reason`` is one of
    ``policy_blocked``, ``tip_no_fit``, ``anchor_rejected:<why>``,
    ``model_anchor_forbidden`` (``model_anchor_policy`` is ``forbid`` and
    every plate level failed), ``plate_blocked`` or ``branch_exhausted``;
    ``details`` carries the plate,
    branch and anchor evidence, the obstructing height where there is one, and
    ``suggest``, the support settings worth changing.
    """
    plate = dict(evidence.get('plate') or {})
    branch = dict(evidence.get('branch') or {})
    anchor = {key: value for key, value in (evidence.get('anchor') or {}).items() if key != 'stub'}
    why = anchor.get('why')
    radius = branch.get('search_radius_mm', 0.0)
    if plate.get('blocked_by') == 'model_below':
        plate_text = (f"model material under it from Z {plate['material_from_z_mm']:.2f} "
                      f"to Z {plate['material_top_z_mm']:.2f} blocks a vertical pillar")
    elif plate.get('blocked_by') == 'contact_inside_material':
        plate_text = ('its analysis-grid cell is already solid at the contact height (it sits on a '
                      f"wall or edge), with material down to Z {plate['material_from_z_mm']:.2f}")
    elif plate.get('blocked_by') == 'wall_beside_pillar':
        plate_text = 'a vertical pillar would stand inside the wall beside the contact'
    elif plate.get('blocked_by') == 'existing_tip':
        plate_text = "a vertical pillar would pass through another contact's tip"
    else:
        plate_text = 'no vertical pillar fits'
    if not branch.get('free_columns'):
        branch_text = f'no column within {radius:.1f} mm is free down to the plate'
    elif not branch.get('within_angle'):
        branch_text = (f"{branch['free_columns']} free column(s) within {radius:.1f} mm, but none "
                       'reachable at pillar_angle_deg before the plate')
    elif (plate.get('material_top_z_mm') is not None
          and plate['material_top_z_mm'] > branch.get('tip_base_z_mm', math.inf)):
        branch_text = (f"every angled branch would start at the tip base (Z "
                       f"{branch['tip_base_z_mm']:.2f}, one tip_length_mm below the contact), "
                       'which is inside that material')
    else:
        branch_text = (f"all {branch['within_angle']} angled branch(es) within {radius:.1f} mm "
                       'hit the model or another support')
    tip = evidence.get('tip') or {}
    if tip.get('blocked'):
        reason = 'tip_blocked'
        headline = ("its own tip, from Z {:.2f} up to the contact, would pass through a support or "
                    'tip routed before it'.format(tip.get('tip_base_z_mm', 0.0)))
    elif anchor_forbidden:
        reason = 'model_anchor_forbidden'
        why_route = (evidence.get('routing') or {}).get('multi_segment')
        headline = ('no plate route fits and model_anchor_policy forbids a support standing on '
                    'the model' + (f" ({_ROUTE_WHY_TEXT[why_route]})" if why_route in _ROUTE_WHY_TEXT
                                   else ''))
    elif policy_refused:
        reason = 'policy_blocked'
        headline = ('only a support standing on the model below fits here, and '
                    'allow_part_to_part is off')
    elif fit_failed:
        reason = 'tip_no_fit'
        headline = (f"the {anchor.get('gap_mm', 0.0):.2f} mm gap to the material below cannot hold "
                    'a top tip and a bottom connector at their minimum lengths')
    elif why and why != 'no_material_below':
        reason = f'anchor_rejected:{why}'
        headline = _ANCHOR_WHY_TEXT.get(why, 'the support onto the model below was rejected').format(
            gap=anchor.get('gap_mm', 0.0), surface=anchor.get('surface_z_mm', 0.0),
            need=anchor.get('min_gap_mm', 0.0))
    elif branch.get('within_angle'):
        reason = 'branch_exhausted'
        headline = branch_text
    else:
        reason = 'plate_blocked'
        headline = plate_text
    parts = [headline]
    for text in (plate_text, branch_text):
        if text != headline:
            parts.append(text)
    stub = dict(evidence.get('stub') or {})
    if stub:
        parts.append(_STUB_WHY_TEXT.get(stub.get('why'), 'no stub fits').format(
            reach=stub.get('reach_mm', 0.0)))
    message = 'No route: ' + '; '.join(parts) + '.'
    suggest = [key for key in UNROUTABLE_SUGGESTIONS.get(reason, ())
               if key in support and not (key == 'allow_part_to_part' and support[key])]
    details = {'reason': reason, 'plate': plate, 'branch': branch, 'anchor': anchor,
               'suggest': suggest}
    if stub:
        details['stub'] = stub
    if evidence.get('routing'):
        details['routing'] = dict(evidence['routing'])
    obstruction = anchor.get('surface_z_mm', plate.get('material_top_z_mm'))
    if obstruction is not None:
        details['obstruction_z_mm'] = obstruction
    return reason, message, details


@dataclass(frozen=True)
class ContactSpec:
    """Support dimensions for one contact, after any per-contact override."""
    pillar_r: float
    contact_r: float
    tip_base_r: float
    small_r: float
    small_limit: float
    small_mode: str
    branch_tangent: float
    tip: float
    min_tip: float
    penetration: float
    anchor_length: float
    anchor_depth: float
    clearance: int      # support_clearance_mm in analysis layers, at least one


def _contact_spec(support, field):
    pillar_r = float(support['pillar_diameter_mm']) / 2
    return ContactSpec(
        pillar_r=pillar_r,
        contact_r=float(support['contact_diameter_mm']) / 2,
        # The tip cone's lower radius is its own parameter. It defaulted to the
        # pillar radius, and in the known-good CHITUBOX profile the two are
        # equal, which is exactly why conflating them went unnoticed.
        tip_base_r=(float(support['tip_base_diameter_mm']) / 2
                    if support['tip_base_diameter_mm'] else pillar_r),
        small_r=float(support['small_pillar_diameter_mm']) / 2,
        small_limit=float(support['small_pillar_max_length_mm']),
        small_mode=support['small_pillar_mode'],
        branch_tangent=math.tan(math.radians(float(support['pillar_angle_deg']))),
        tip=float(support['tip_length_mm']),
        min_tip=float(support['min_tip_length_mm']),
        penetration=float(support['penetration_mm']),
        anchor_length=float(support['model_anchor_length_mm']),
        anchor_depth=float(support['model_anchor_penetration_mm']),
        clearance=max(1, int(math.ceil(float(support['support_clearance_mm']) / field.dz))))


def _unroutable_record(position, reason, details, keepouts):
    """One unroutable contact for the report, with the protected region that refused it.

    ``protection`` is set only where the evidence shows a candidate that passed
    every geometric test and was refused by a region alone: a model anchor that
    fit (``anchor_rejected:keepout``) on blocked paint or a keep-out whose mode
    forbids anchors. The anchor lands on the surface below the contact.
    """
    record = {'position_mm': [round(float(v), 4) for v in position], 'reason': reason}
    surface = (details.get('anchor') or {}).get('surface_z_mm')
    if reason == 'anchor_rejected:keepout' and keepouts is not None and surface is not None:
        region = keepouts.blocking_region((float(position[0]), float(position[1]), float(surface)))
        if region is not None:
            record['protection'] = {'level': 'model_anchor', 'region': region}
    return record


def route_contacts(contacts, field, settings, *, cancel=None, branch_attempts=8, max_diagnostics=256,
                   contact_parameters=(), density_exempt=(), keepouts=None, anchor_override=()):
    """Route given contacts to the plate or to already-printed model material.

    Under ``support.model_anchor_policy`` ``allow`` (the default) this is the
    historical order: a vertical, a single elbow, and a model anchor whenever
    neither fits or ``part_to_part_avoidance`` prefers it. Under
    ``last_resort`` and ``forbid`` a contact neither simple shape reaches is
    deferred until every simple route is placed. It then tries a
    multi-segment plate route (:mod:`.support_routing`), a short link to a
    plate-rooted trunk (``support.join_trunks``), and only then a model anchor
    (``last_resort``); under ``forbid`` it is reported unroutable instead.
    ``keepouts`` (a :class:`~voxelmill.keepout.KeepOuts`) keeps anchors from
    landing in, and shafts from passing through, its anchor-mode regions.
    ``anchor_override`` are contacts (island births supported despite their
    keepout, ``island_handling.keepout_override_anchors``) whose model anchor
    or stub may land in those regions anyway; every geometric test still
    applies, and each such landing is listed under
    ``override_anchors_on_keepout``.
    Returns ``(SupportPlan, raft)``; :class:`SupportRouter` is the same
    routing kept open for more contacts.
    """
    router = SupportRouter(contacts, field, settings, cancel=cancel, branch_attempts=branch_attempts,
                           max_diagnostics=max_diagnostics, contact_parameters=contact_parameters,
                           density_exempt=density_exempt, keepouts=keepouts,
                           anchor_override=anchor_override)
    router.route_all()
    return router.finish()


#: How many times a support moved for a new island contact may in turn move
#: another support (VM-140).
ISLAND_CASCADE_DEPTH = 2
#: Moved and removed contacts listed one by one in an island pass's report.
ISLAND_POSITIONS_LISTED = 200
#: Anchors landed in a keep-out by island_handling.keepout_override_anchors,
#: listed one by one in the support metrics; the count is never capped.
OVERRIDE_ANCHORS_LISTED = 64


class SupportRouter:
    """One plate's routing, kept open so island contacts can be added to it.

    ``route_all`` routes the contacts it was built with, exactly as
    :func:`route_contacts` always has, and ``finish`` builds trees, braces,
    the base and the report on copies of the routed state. With ``track``,
    every contact's emitted geometry and counts are filed under it, and
    ``add_contacts`` routes new contacts without routing the rest again: it
    removes automatic contacts the new ones make superfluous, moves only the
    supports in a new support's way, and routes those again. The state lives
    in the closures of :func:`_build_router`.
    """

    def __init__(self, contacts, field, settings, *, cancel=None, branch_attempts=8,
                 max_diagnostics=256, contact_parameters=(), density_exempt=(), keepouts=None,
                 track=False, anchor_override=()):
        self._api = _build_router(contacts, field, settings, cancel=cancel,
                                  branch_attempts=branch_attempts, max_diagnostics=max_diagnostics,
                                  contact_parameters=contact_parameters,
                                  density_exempt=density_exempt, keepouts=keepouts, track=track,
                                  anchor_override=anchor_override)

    def route_all(self):
        """Route the contacts the router was built with."""
        self._api['route_all']()

    def finish(self, brace=True):
        """``(SupportPlan, raft)`` for everything routed so far.

        ``brace=False`` leaves the cross braces out (the plan's metrics say
        ``braces_deferred``); a later ``finish()`` braces the same routed
        state, so the final plan is the one a single ``finish()`` gives.
        """
        return self._api['finish'](brace)

    def add_contacts(self, points, *, parameters=(), senior=(), anchor_override=()):
        """Route island contacts into the routed plate; returns what changed.

        ``parameters`` are contact parameter rows for the new contacts.
        ``senior`` are contact keys a full routing would route before the new
        contacts (raster island births, earlier island contacts): the new
        ones never move those. ``anchor_override`` are new contacts that may
        anchor in a keep-out (see :func:`route_contacts`). Needs a router
        built with ``track``.
        """
        return self._api['add_contacts'](points, parameters=parameters, senior=senior,
                                         anchor_override=anchor_override)

    def contact_points(self):
        """Every contact the plate was asked to support and still keeps."""
        return self._api['contact_points']()

    def check(self):
        """A list of inconsistencies in the routed state; empty when it is sound."""
        return self._api['check']()


def _build_router(contacts, field, settings, *, cancel, branch_attempts, max_diagnostics,
                  contact_parameters, density_exempt, keepouts, track, anchor_override=()):
    """The routing state and its steps, as closures; see :class:`SupportRouter`."""
    cancel = cancel or CancellationToken()
    # An empty KeepOuts is the same as none: the default path stays untouched.
    keepouts = keepouts if keepouts else None
    global_support = settings['support']
    normalized_parameters = normalize_contact_parameters(contact_parameters, settings)
    started = time.monotonic()
    field.occupied_capsules = CapsuleIndex(settings['support']['spacing_mm'])
    field.tip_capsules = CapsuleIndex(settings['support']['spacing_mm'])
    # The field carries the indexes the shaft and tip tests read. Another
    # routing on the same field replaces them, so a router used again puts
    # its own back first.
    own_indexes = (field.occupied_capsules, field.tip_capsules)
    exempt_keys = {contact_key(point) for point in density_exempt}
    # Contacts whose anchor may land in a keep-out (island_handling
    # keepout_override_anchors) and the anchors that did, for the report.
    anchor_override_keys = {contact_key(point) for point in anchor_override}
    override_landings = []
    spacing = float(global_support['spacing_mm'])
    base_spec = _contact_spec(global_support, field)
    contacts = np.asarray(contacts, dtype=float).reshape(-1, 3)
    diagnostics, solids = [], []
    graph = SupportGraph()
    routed_graph = graph
    counts = {'requested': len(contacts), 'next_order': len(contacts)}
    feet, pillars, foot_radii = [], [], []
    routed = {'vertical': 0, 'branched': 0, 'model_anchor': 0}
    failures = sealed = shortened = small_pillars = policy_blocked = 0
    density_skipped = 0
    unroutable_positions = []
    routed_automatic = []
    tree_jobs = []
    heights = []
    tips_used = []
    anchor_rejected = 0
    anchor_rejections = {}
    anchor_examples = []
    small_models = 0
    short_gaps = 0
    stubs = 0
    stub_records = []
    shaft_records = []
    tips_joined = 0
    tip_index = field.tip_capsules
    duplicates = 0
    failure_reasons = {}
    seen_keys = set()
    matched_override_keys = set()
    deferred_stubs = []
    policy = global_support.get('model_anchor_policy', 'allow')
    # Every plate-first step below is gated on this, so 'allow' routes
    # exactly as before. part_to_part_avoidance, which weighs a plate route
    # against a shorter model anchor, applies only under 'allow': the other
    # policies never trade a plate route for an anchor.
    plate_first = policy != 'allow'
    join_trunks = plate_first and bool(global_support.get('join_trunks', False))
    # VM-120: a deferred contact fenced in by its neighbours' simple routes
    # may move up to UNFENCE_MAX_MOVES of them. What each simple route
    # emitted is kept so it can be taken out again.
    unfence = plate_first and bool(global_support.get('unfence_plate_routes', False))
    # A plate contact may hang from a neighbour's plate pillar by a short
    # post and an angled link instead of standing on its own pillar.
    branch = bool(global_support.get('branch_to_neighbours', False))
    branch_post = float(global_support.get('branch_post_length_mm', 2.0))
    branch_tangent = math.tan(math.radians(float(global_support.get('branch_angle_deg', 45.0))))
    # 1.5 spacings across, so the link itself is longer by the slope.
    branch_reach = 1.5 * spacing * math.hypot(1.0, branch_tangent)
    simple_routes = {}
    simple_owner = {}
    tombstoned = []
    max_per_trunk = int(global_support.get('max_contacts_per_trunk', 4))
    route_tangent = math.tan(math.radians(
        float(global_support.get('min_route_angle_deg', 0) or 0)
        or float(global_support['pillar_angle_deg'])))
    pending = []
    levels = {'multi_segment': 0, 'trunk_join': 0}
    anchor_reasons = {}
    anchor_list = []
    contact_details = {}
    route_stats = {'deferred': 0, 'searched': 0, 'found': 0, 'verified': 0, 're_searched': 0,
                   'conflicts': 0, 'expansions': 0, 'trunk_links': 0, 'search_seconds': 0.0,
                   'commit_seconds': 0.0, 'failures': {}, 'verify_failures': {}, 'workers': 1,
                   'lattice': None}
    if plate_first:
        route_stats['plate_tip_blocked'] = 0
        route_stats['plate_tip_in_model'] = 0
    if policy == 'last_resort':
        route_stats.update({'anchors_reserved': 0, 'anchors_released': 0, 'anchors_kept': 0})
    if unfence:
        route_stats['unfence'] = {'attempts': 0, 'kept': 0, 'kept_without_moves': 0,
                                  'neighbours_moved': 0,
                                  'neighbours_to_multi_segment': 0, 'anchors_recovered': 0,
                                  'unroutable_recovered': 0, 'no_route': 0, 'too_many_moves': 0,
                                  'verify_failed': 0, 'restored': 0, 'expansions': 0,
                                  'seconds': 0.0}
    lattice_box = {}
    trunks = {}
    trunk_index = CapsuleIndex(spacing)
    trunk_owner = {}

    # Every failure with its reason and, where a protected region refused a
    # route that otherwise fit, which region: the display_model island check
    # reads it. Kept only under that profile, so other reports are unchanged.
    unroutable_records = ([] if (settings.get('validation') or {}).get('profile') == 'display_model'
                          else None)

    def record_failure(position, evidence, support, *, policy_refused=False, fit_failed=False,
                       anchor_forbidden=False):
        # Internal overhangs inside a porous part are genuinely unreachable;
        # they are counted in full and sampled in the diagnostics.
        nonlocal failures
        reason, message, details = explain_unroutable(
            evidence, support, policy_refused=policy_refused, fit_failed=fit_failed,
            anchor_forbidden=anchor_forbidden)
        failure_reasons[reason] = failure_reasons.get(reason, 0) + 1
        unroutable_positions.append(list(position))
        if unroutable_records is not None:
            unroutable_records.append(_unroutable_record(position, reason, details, keepouts))
        if len(diagnostics) < max_diagnostics:
            diagnostics.append(Diagnostic('support_unroutable', message, severity='warning',
                                          position_mm=list(position), details=details))
        failures += 1

    def route_blocked(start, end):
        """Whether a shaft axis passes through a keep-out that forbids routes."""
        test = getattr(keepouts, 'blocks_route', None) if keepouts is not None else None
        if test is None:
            return False
        count = max(2, int(math.ceil(math.dist(start, end) / 0.25)) + 1)
        t = np.linspace(0.0, 1.0, count)[:, None]
        points = np.asarray(start, dtype=float) + (np.asarray(end, dtype=float)
                                                   - np.asarray(start, dtype=float)) * t
        return bool(np.asarray(test(points), dtype=bool).any())

    def anchor_blocked(point):
        test = getattr(keepouts, 'blocks_anchor', None) if keepouts is not None else None
        if test is None:
            return False
        return bool(np.asarray(test(np.asarray([point], dtype=float)), dtype=bool).reshape(-1)[0])

    def anchor_refused(point, key):
        """Whether a keep-out refuses a model anchor or stub landing at ``point``.

        A contact in ``anchor_override_keys`` is an island supported despite its
        keepout; its anchor may land there too (note_anchor reports it).
        """
        return keepouts is not None and key not in anchor_override_keys and anchor_blocked(point)

    def register_trunk(records, trunk):
        """File plate-rooted shaft records so a later contact may link to them."""
        for record in records:
            trunks[id(record)] = trunk
            trunk['capsules'].extend(record['group'][:1])
            for low, high, _edge in record['pieces']:
                trunk_index.add(low, high, record['radius'])
                trunk_owner[id(trunk_index.capsules[-1])] = record

    def note_anchor(order, point, anchor_point, evidence, foot=None, plate_existed=False):
        """Count a model anchor and keep its record for the report.

        Under 'allow' the reason is the policy itself; otherwise it is why the
        multi-segment search failed, or a blocked tip when the contact never
        reached the plate levels at all.
        """
        if plate_first:
            failed = dict(evidence.get('routing') or {})
            if evidence.get('tip'):
                failed.setdefault('tip', 'blocked')
            reason = failed.get('multi_segment') or ('collides_supports' if 'tip' in failed
                                                     else 'blocked_by_model')
        else:
            failed, reason = {}, 'policy_allow'
        anchor_reasons[reason] = anchor_reasons.get(reason, 0) + 1
        if plate_first:
            contact_details[f'contact{order}'] = {'routing_level': 'model_anchor',
                                                  'anchor_reason': reason}
        if anchor_override_keys and keepouts is not None and contact_key(point) in anchor_override_keys:
            region = keepouts.blocking_region(tuple(float(v) for v in anchor_point))
            if region is not None:
                override_landings.append({
                    'contact_mm': [round(float(v), 4) for v in point],
                    'anchor_mm': [round(float(v), 4) for v in anchor_point],
                    'region': region['kind']})
        if len(anchor_list) < MODEL_ANCHOR_LIST_CAP:
            entry = {'contact_mm': [round(float(v), 4) for v in point],
                     'plate_xy_mm': None if foot is None else [round(float(v), 4) for v in foot[:2]],
                     'anchor_mm': [round(float(v), 4) for v in anchor_point],
                     'reason': reason, 'level_failures': failed}
            if not plate_first:
                entry['plate_route_existed'] = bool(plate_existed)
            anchor_list.append(entry)

    def search_pending():
        """Build the lattice once and search every deferred contact on it, in parallel."""
        from .support_routing import RouteLattice
        clock = time.monotonic()
        top = max(item['point'][2] for item in pending)
        lattice = RouteLattice(field, settings, top, keepouts=keepouts, cancel=cancel,
                               release=set(simple_owner) if unfence else None)
        lattice_box['lattice'] = lattice
        lattice_box['marked'] = (len(field.occupied_capsules), len(tip_index))
        workers = ResourceBudget(**settings['resources']).workers
        searchable = []
        for item in pending:
            item['tip_in_model'] = plate_tip_in_model(item['point'], item['base_z'])
            if item['tip_in_model']:
                route_stats['plate_tip_in_model'] += 1
                continue
            item['zone_extra'] = own_anchor_nodes(lattice, item.get('anchor_record'))
            searchable.append(item)
        jobs = [route_job(item) for item in searchable]
        found = iter(lattice.search_all(jobs, workers=workers))
        results = [{'status': 'failed', 'reason': 'blocked_by_model', 'expansions': 0}
                   if item['tip_in_model'] else next(found) for item in pending]
        route_stats['workers'] = int(workers)
        # Added up, so a plate that took contacts in more than one call
        # reports every search.
        route_stats['searched'] += len(jobs)
        route_stats['found'] += sum(result['status'] == 'found' for result in results)
        route_stats['expansions'] += sum(int(result.get('expansions', 0)) for result in results)
        route_stats['lattice'] = lattice.metrics
        route_stats['search_seconds'] = round(route_stats['search_seconds'] + time.monotonic() - clock, 4)
        return results

    def route_job(item):
        support, base_z = item['support'], item['base_z']
        return (item['point'], base_z, item['zone_radius'], int(support['max_route_bends']),
                float(support['max_route_length_factor']) * base_z,
                int(support['route_node_budget']), item['zone_extra'])

    def plate_tip_in_model(point, base_z):
        """Whether model material lies in the contact's column within the full plate tip.

        A shelf between the contact and its plate tip base would be crossed by
        the tip itself. The lattice and the route check both treat the tip
        column as the contact's own, so neither sees it: the route found then
        fails at its first segment, or passes with its tip through the shelf.
        Measured as a model anchor measures its gap (VM-139).
        """
        x, y, z = (float(v) for v in point)
        column = field.index_of(x, y)
        if column is None:
            return False
        below = field.top_below(column, field.layer_of(z))
        return below is not None and field.z_of(below) > float(base_z) + 1e-9

    def own_anchor_nodes(lattice, record):
        """Lattice nodes only the contact's own provisional anchor blocks: its search may use them."""
        if record is None:
            return None
        released = ([(*field.occupied_capsules.capsules[p], False) for p in record['shafts']]
                    + [(*tip_index.capsules[p], True) for p in record['tips']])
        if not released:
            return None
        own = {id(field.occupied_capsules.capsules[p]) for p in record['shafts']}
        own |= {id(tip_index.capsules[p]) for p in record['tips']}
        ends = np.array([end for item in released for end in item[:2]], dtype=float)
        query = (max(lattice.mark_reach(item[2], item[3]) for item in released)
                 + lattice.mark_reach(0.0, False) + lattice.mark_reach(0.0, True))
        kept = [(*capsule, False) for capsule in field.occupied_capsules.near(ends, query)
                if id(capsule) not in own]
        kept += [(*capsule, True) for capsule in tip_index.near(ends, query) if id(capsule) not in own]
        return frozenset(lattice.release_nodes(released, kept)) or None

    def sync_overlay(lattice):
        """Mark every shaft and tip committed since the lattice was built."""
        shafts, tips = lattice_box['marked']
        for start, end, radius in field.occupied_capsules.capsules[shafts:]:
            lattice.mark(start, end, radius)
        for start, end, radius in tip_index.capsules[tips:]:
            lattice.mark(start, end, radius, tip=True)
        lattice_box['marked'] = (len(field.occupied_capsules), len(tip_index))

    def emit_tip(order, point, base_z, spec, support, run_r, shaft_mark, exempt, length, details):
        """The tip, its reservation and bookkeeping for a plate-first route.

        The same tip, shoulder and limits as an angled branch's.
        """
        from .support_segments import tip_segment, shoulder_joint
        x, y, z = point
        head = f'contact{order}'
        tip_edge = SupportEdge(f'joint{order}', head, spec.contact_r, 'tip', details=dict(details))
        graph.edges.append(tip_edge)
        tip_span = float(z + spec.penetration - base_z)
        ball = support['break_point_diameter_mm']
        top_ball = ball if ball and ball <= tip_span else 0.0
        solids.append(tip_segment((x, y, base_z), (x, y, z + spec.penetration), spec.tip_base_r,
                                  spec.contact_r, support['tip_shape'], top_ball))
        tip_group = []
        for start, end, radius in _tip_capsules((x, y, base_z), (x, y, z), spec.tip_base_r,
                                                spec.contact_r):
            tip_index.add(start, end, radius)
            tip_group.append(tip_index.capsules[-1])
        stub_records.append({'segments': (((x, y, base_z), (x, y, z)),), 'edges': [tip_edge],
                             'group': tip_group})
        for record in shaft_records[shaft_mark:]:
            record['group'].extend(tip_group)
        solids.append(shoulder_joint((x, y, base_z), run_r, min(spec.tip_base_r, spec.contact_r),
                                     tip_span))
        tips_used.append(spec.tip)
        if not exempt:
            routed_automatic.append((x, y, z))
        heights.append(length)
        contact_details[head] = dict(details)
        slenderness = length / (2 * run_r) if run_r > 0 else math.inf
        if slenderness > float(support['max_slenderness']):
            if len(diagnostics) < max_diagnostics:
                diagnostics.append(Diagnostic('support_slenderness',
                                              'Pillar exceeds the configured slenderness limit (heuristic)',
                                              severity='warning', position_mm=[x, y, z],
                                              details={'slenderness': slenderness,
                                                       'limit': float(support['max_slenderness'])}))
            graph.overrides.append({'contact': head, 'reason': 'slenderness', 'value': slenderness})

    def emit_route(order, point, base_z, points, spec, support, local_parameters, exempt):
        """Build a verified multi-segment plate route: shafts, elbows, foot and tip."""
        from .support_segments import elbow_sphere
        x, y, z = point
        run_r = spec.pillar_r
        details = {'routing_level': 'multi_segment'}
        foot, junction, head = f'foot{order}', f'joint{order}', f'contact{order}'
        if local_parameters:
            graph.overrides.append({'contact': head, 'reason': 'effective_parameters',
                                    'parameters': dict(local_parameters)})
        names = ([junction] + [f'elbow{order}_{index}' for index in range(1, len(points) - 1)]
                 + [foot])
        graph.nodes.append(SupportNode(foot, [float(v) for v in points[-1]], 'foot',
                                       details=dict(details)))
        for name, position in zip(names[1:-1], points[1:-1]):
            graph.nodes.append(SupportNode(name, [float(v) for v in position], 'elbow',
                                           details=dict(details)))
        graph.nodes.append(SupportNode(junction, [x, y, base_z], 'junction', details=dict(details)))
        graph.nodes.append(SupportNode(head, [x, y, z], 'contact', details=dict(details)))
        shaft_mark = len(shaft_records)
        # From the foot up, as a branched route's edges run.
        for index in range(len(points) - 2, -1, -1):
            lower, upper = points[index + 1], points[index]
            edge = SupportEdge(names[index + 1], names[index], run_r, 'branched',
                               details=dict(details))
            graph.edges.append(edge)
            solids.append(cylinder_between(lower, upper, run_r))
            _mark_occupied(field, lower, upper, run_r)
            _record_shaft(shaft_records, lower, upper, edge, field)
        for position in points[1:-1]:
            solids.append(elbow_sphere(position, run_r))
        if join_trunks:
            register_trunk(shaft_records[shaft_mark:], {'load': 1, 'radius': run_r, 'capsules': []})
        length = sum(math.dist(a, b) for a, b in zip(points, points[1:]))
        emit_tip(order, point, base_z, spec, support, run_r, shaft_mark, exempt, length, details)
        feet.append((float(points[-1][0]), float(points[-1][1])))
        foot_radii.append(run_r)

    def find_trunk_link(point, base_z, spec, exclude, clearance_mm, *, reach=None, tangent=None):
        """The shortest printable link from a tip base down onto a loaded-below-limit trunk.

        Returns ``(link, None)`` or ``(None, why)``. The link meets the trunk's
        axis, below the tip base, at least the route angle from horizontal and
        within two spacings; it must miss the model, every other support and
        every tip. A trunk already carrying ``max_contacts_per_trunk`` contacts,
        or thinner than the link, is not offered. ``base_z`` is the link's top;
        ``reach`` and ``tangent`` replace the two spacings and the route angle.
        """
        x, y, _z = point
        here = np.array([x, y, base_z], dtype=float)
        link_r = spec.pillar_r
        reach = 2 * spacing if reach is None else float(reach)
        route_slope = route_tangent if tangent is None else float(tangent)
        records, seen = [], set()
        for capsule in trunk_index.near(here[None, :], reach):
            record = trunk_owner[id(capsule)]
            if id(record) not in seen:
                seen.add(id(record))
                records.append(record)
        if not records:
            return None, 'no_trunk_in_reach'
        why = 'no_link_within_angle'
        candidates = []
        for rank, record in enumerate(records):
            trunk = trunks[id(record)]
            if trunk['load'] >= max_per_trunk:
                why = 'trunk_overloaded'
                continue
            if record['radius'] < link_r - 1e-9:
                why = 'trunk_too_thin'
                continue
            for piece, (low, high, _edge) in enumerate(record['pieces']):
                low, high = np.asarray(low, dtype=float), np.asarray(high, dtype=float)
                for t in np.linspace(0.95, 0.05, 19):
                    joint = low + (high - low) * t
                    rise = base_z - float(joint[2])
                    lateral = math.hypot(float(joint[0]) - x, float(joint[1]) - y)
                    length = math.hypot(rise, lateral)
                    if (rise <= 1e-6 or length > reach or length < link_r
                            or rise < lateral * route_slope - 1e-9):
                        continue
                    candidates.append((length, rank, piece, float(t), joint, record))
        if not candidates:
            return None, why
        candidates.sort(key=lambda item: item[:4])
        top = (x, y, base_z)
        for length, _rank, piece, _t, joint, record in candidates[:48]:
            cancel.check()
            joint = tuple(float(v) for v in joint)
            skip = trunks[id(record)]['capsules']
            if (not _shaft_clear(field, joint, top, link_r, clearance_mm, cancel, exclude)
                    or _hits_occupied(field, joint, top, link_r, clearance_mm, skip=skip)
                    or _hits_tips(field, joint, top, link_r) or route_blocked(joint, top)):
                continue
            return {'record': record, 'piece': piece, 'junction': joint, 'length_mm': length}, None
        return None, 'link_blocked'

    def emit_link(order, point, base_z, link, spec, support, local_parameters, exempt, post_z=None):
        """Hang a contact from a plate-rooted trunk: split the trunk edge, add the link.

        With ``post_z`` (a neighbour branch) a vertical post runs from the tip
        base down to ``post_z`` and the link starts there; the link is not
        offered to later contacts as a trunk.
        """
        from dataclasses import replace
        from .support_segments import elbow_sphere
        x, y, z = point
        record, piece, joint = link['record'], link['piece'], link['junction']
        details = {'routing_level': 'trunk_join' if post_z is None else 'neighbour_branch'}
        name, junction, head = f'trunk_joint{order}', f'joint{order}', f'contact{order}'
        if local_parameters:
            graph.overrides.append({'contact': head, 'reason': 'effective_parameters',
                                    'parameters': dict(local_parameters)})
        low, high, old = record['pieces'][piece]
        lower, upper = replace(old, end=name), replace(old, start=name)
        graph.edges[graph.edges.index(old)] = lower
        graph.edges.append(upper)
        record['pieces'][piece:piece + 1] = [(low, joint, lower), (joint, high, upper)]
        graph.nodes.extend([SupportNode(name, list(joint), 'junction', details=dict(details)),
                            SupportNode(junction, [x, y, base_z], 'junction', details=dict(details)),
                            SupportNode(head, [x, y, z], 'contact', details=dict(details))])
        link_r = spec.pillar_r
        shaft_mark = len(shaft_records)
        length = link['length_mm']
        if post_z is None:
            top = (x, y, base_z)
            edge = SupportEdge(name, junction, link_r, 'branched', details=dict(details))
            graph.edges.append(edge)
        else:
            top = (x, y, post_z)
            post = f'post{order}'
            graph.nodes.append(SupportNode(post, list(top), 'elbow', details=dict(details)))
            edge = SupportEdge(name, post, link_r, 'branched', details=dict(details))
            post_edge = SupportEdge(post, junction, link_r, 'branched', details=dict(details))
            graph.edges.extend([edge, post_edge])
            solids.append(cylinder_between(top, (x, y, base_z), link_r))
            solids.append(elbow_sphere(top, link_r))
            _mark_occupied(field, top, (x, y, base_z), link_r)
            _record_shaft(shaft_records, top, (x, y, base_z), post_edge, field)
            length += base_z - post_z
        solids.append(cylinder_between(joint, top, link_r))
        # Centred on the trunk's axis and no wider than it, so it fuses the
        # link into the trunk without changing the trunk's outline.
        solids.append(elbow_sphere(joint, link_r))
        _mark_occupied(field, joint, top, link_r)
        _record_shaft(shaft_records, joint, top, edge, field)
        trunk = trunks[id(record)]
        trunk['load'] += 1
        if post_z is None:
            register_trunk(shaft_records[shaft_mark:], trunk)
        emit_tip(order, point, base_z, spec, support, link_r, shaft_mark, exempt, length, details)

    foot_limit = (np.asarray(settings['printer']['build_mm'][:2], dtype=float) / 2
                  - float(settings['printer']['edge_clearance_mm']))

    def verify_route(points, spec, clearance_mm, exclude):
        """Full-resolution check of each segment; ``(None, None)`` or ``(reason, segment)``."""
        reach = np.abs(np.asarray(points, dtype=float)[:, :2]) + spec.pillar_r
        outside = np.flatnonzero((reach > foot_limit + 1e-9).any(axis=1))
        if len(outside):
            # The plate fit refuses anything in the edge-clearance band, and
            # raft autofit never trims a foot circle. A contact's own pillar
            # can be wider than the one the lattice assumed.
            index = max(1, int(outside[0]))
            return 'out_of_lcd', (points[index], points[index - 1])
        for index in range(len(points) - 1):
            lower, upper = points[index + 1], points[index]
            # The first segment leaves the tip base: tested without the tip
            # column's exclusion, against what the base already touches.
            clear = (_leaves_tip_clear(field, upper, lower, spec.pillar_r, clearance_mm, cancel)
                     if index == 0 else
                     _shaft_clear(field, lower, upper, spec.pillar_r, clearance_mm, cancel, exclude))
            if not clear:
                return 'blocked_by_model', (lower, upper)
            if (_hits_occupied(field, lower, upper, spec.pillar_r, clearance_mm)
                    or _hits_tips(field, lower, upper, spec.pillar_r)):
                return 'collides_supports', (lower, upper)
            if route_blocked(lower, upper):
                return 'keepout', (lower, upper)
        return None, None

    def shaft_tests(exclude, clearance_mm):
        """A contact's own shaft tests, as the main loop builds them, for a later reroute."""
        def usable(start, end, radius):
            if end[2] - start[2] <= 1e-9 and math.hypot(end[0] - start[0], end[1] - start[1]) <= 1e-9:
                return True
            if not _shaft_clear(field, start, end, radius, clearance_mm, cancel, exclude):
                return False
            if (_hits_occupied(field, start, end, radius, clearance_mm)
                    or _hits_tips(field, start, end, radius)):
                return False
            return keepouts is None or not route_blocked(start, end)

        def model_clear(start, end, radius):
            return (_shaft_clear(field, start, end, radius, 0.0, cancel, exclude)
                    and (keepouts is None or not route_blocked(start, end)))
        return usable, model_clear

    counters = ('small_pillars', 'short_gaps', 'small_models', 'shortened')

    def emission_marks():
        return {'solids': len(solids), 'nodes': len(graph.nodes), 'edges': len(graph.edges),
                'overrides': len(graph.overrides), 'diagnostics': len(diagnostics),
                'shafts': len(field.occupied_capsules), 'tips': len(tip_index),
                'shaft_records': len(shaft_records), 'stub_records': len(stub_records),
                'pillars': len(pillars), 'feet': len(feet), 'heights': len(heights),
                'tips_used': len(tips_used), 'automatic': len(routed_automatic),
                'trunk': len(trunk_index), 'anchor_examples': len(anchor_examples),
                'tree_jobs': len(tree_jobs), 'small_pillars': small_pillars, 'short_gaps': short_gaps,
                'small_models': small_models, 'shortened': shortened}

    def emission_record(order, marks, context):
        """What one contact emitted since ``marks``, so it can be taken out again."""
        now = emission_marks()
        record = {'order': order, 'context': context,
                  'ranges': {key: (marks[key], now[key]) for key in
                             ('solids', 'pillars', 'feet', 'heights', 'tips_used', 'automatic')},
                  'shafts': range(marks['shafts'], now['shafts']),
                  'tips': range(marks['tips'], now['tips']),
                  'trunk': range(marks['trunk'], now['trunk']),
                  'deltas': {key: now[key] - marks[key] for key in counters}}
        for key, values in emitted_lists():
            record[key] = values[marks[key]:]
        return record

    def emitted_lists():
        return (('nodes', graph.nodes), ('edges', graph.edges), ('overrides', graph.overrides),
                ('diagnostics', diagnostics), ('shaft_records', shaft_records),
                ('stub_records', stub_records), ('anchor_examples', anchor_examples),
                ('tree_jobs', tree_jobs))

    def remember_simple(order, marks, context):
        """Keep what one vertical or single-elbow route emitted, so unfencing can take it out."""
        record = simple_routes[order] = emission_record(order, marks, context)
        for position in record['shafts']:
            simple_owner[id(field.occupied_capsules.capsules[position])] = order

    def remove_emission(record):
        """Take a recorded route or anchor out of the plan. Its shafts are already retracted."""
        nonlocal small_pillars, short_gaps, small_models, shortened
        resume = None
        if track:
            # The removal is the owner's, wherever it happens.
            resume = switch_piece(record['order'])
        remove_items(record)
        routed[record['context']['kind']] -= 1
        deltas = record['deltas']
        small_pillars -= deltas['small_pillars']
        short_gaps -= deltas['short_gaps']
        small_models -= deltas['small_models']
        shortened -= deltas['shortened']
        simple_routes.pop(record['order'], None)
        tombstoned.append(record['order'])
        if track:
            # Gone for good: a later route search must not see them either.
            from .support_routing import kill_capsule
            for index, key in ((field.occupied_capsules, 'shafts'), (tip_index, 'tips'),
                               (trunk_index, 'trunk')):
                for position in record[key]:
                    kill_capsule(index, position)
            switch_back(resume)
            forget(record)

    def remove_items(record):
        """Take what ``record`` emitted out of the routed lists; tips and trunk links too."""
        from .support_routing import retract_capsule
        for key, (low, high) in record['ranges'].items():
            values = {'solids': solids, 'pillars': pillars, 'feet': feet, 'heights': heights,
                      'tips_used': tips_used, 'automatic': routed_automatic}[key]
            for index in range(low, high):
                values[index] = None
                if key == 'feet':
                    foot_radii[index] = None
        for key, values in emitted_lists():
            drop = {id(item) for item in record.get(key, ())}
            if drop:
                values[:] = [item for item in values if id(item) not in drop]
        for position in record['tips']:
            retract_capsule(tip_index, position)
        for position in record['trunk']:
            retract_capsule(trunk_index, position)

    def emit_simple(order, point, base_z, kind, anchor, elbow, spec, support, local_parameters,
                    exempt):
        """Emit a vertical or single-elbow plate route as the main loop does (a rerouted neighbour).

        A tree-supports vertical is emitted as a plain vertical.
        """
        nonlocal small_pillars
        from .support_segments import elbow_sphere, shoulder_joint, tip_segment
        x, y, z = point
        routed[kind] += 1
        contact_details[f'contact{order}'] = {'routing_level': kind}
        run_length = (elbow[2] + math.dist(elbow, (x, y, base_z)) if elbow is not None
                      else max(0., base_z - anchor[2]))
        if spec.small_mode == 'middle' and spec.small_r > 0 and run_length <= spec.small_limit:
            run_r = spec.small_r
            small_pillars += 1
        else:
            run_r = spec.pillar_r
        foot, junction, head = f'foot{order}', f'joint{order}', f'contact{order}'
        if local_parameters:
            graph.overrides.append({'contact': head, 'reason': 'effective_parameters',
                                    'parameters': dict(local_parameters)})
        graph.nodes.append(SupportNode(foot, [anchor[0], anchor[1], anchor[2]], 'foot'))
        graph.nodes.append(SupportNode(junction, [x, y, base_z], 'junction'))
        graph.nodes.append(SupportNode(head, [x, y, z], 'contact'))
        if elbow is None:
            shaft_edges = [SupportEdge(foot, junction, run_r, kind)]
        else:
            shaft_edges = [SupportEdge(foot, f'elbow{order}', run_r, kind),
                           SupportEdge(f'elbow{order}', junction, run_r, kind)]
        graph.edges.extend(shaft_edges)
        shaft_mark = len(shaft_records)
        tip_edge = SupportEdge(junction, head, spec.contact_r, 'tip')
        graph.edges.append(tip_edge)
        if elbow is not None:
            graph.nodes.append(SupportNode(f'elbow{order}', list(elbow), 'elbow'))
            if elbow[2] > 1e-9:
                solids.append(cylinder_between(anchor, elbow, run_r))
                pillars.append((anchor[0], anchor[1], elbow[2], run_r))
                _mark_occupied(field, anchor, elbow, run_r)
                _record_shaft(shaft_records, anchor, elbow, shaft_edges[0], field)
            solids.append(cylinder_between(elbow, (x, y, base_z), run_r))
            solids.append(elbow_sphere(elbow, run_r))
            _mark_occupied(field, elbow, (x, y, base_z), run_r)
            _record_shaft(shaft_records, elbow, (x, y, base_z), shaft_edges[1], field)
        elif base_z - anchor[2] > 1e-9:
            solids.append(cylinder_between((x, y, anchor[2]), (x, y, base_z), run_r))
            _mark_occupied(field, (x, y, anchor[2]), (x, y, base_z), run_r)
            _record_shaft(shaft_records, (x, y, anchor[2]), (x, y, base_z), shaft_edges[0], field)
            pillars.append((x, y, base_z, run_r))
        heights.append(run_length)
        tip_span = float(z + spec.penetration - base_z)
        ball = support['break_point_diameter_mm']
        top_ball = ball if ball and ball <= tip_span else 0.0
        solids.append(tip_segment((x, y, base_z), (x, y, z + spec.penetration), spec.tip_base_r,
                                  spec.contact_r, support['tip_shape'], top_ball))
        tip_group = []
        for start, end, radius in _tip_capsules((x, y, base_z), (x, y, z), spec.tip_base_r,
                                                spec.contact_r):
            tip_index.add(start, end, radius)
            tip_group.append(tip_index.capsules[-1])
        stub_records.append({'segments': (((x, y, base_z), (x, y, z)),), 'edges': [tip_edge],
                             'group': tip_group})
        for record in shaft_records[shaft_mark:]:
            record['group'].extend(tip_group)
        if join_trunks:
            register_trunk(shaft_records[shaft_mark:], {'load': 1, 'radius': run_r, 'capsules': []})
        if elbow is not None:
            solids.append(shoulder_joint((x, y, base_z), run_r, min(spec.tip_base_r, spec.contact_r),
                                         tip_span))
        tips_used.append(spec.tip)
        if not exempt:
            routed_automatic.append((x, y, z))
        feet.append((anchor[0], anchor[1]))
        foot_radii.append(spec.contact_r if kind == 'vertical' and base_z <= 1e-9 else run_r)
        slenderness = run_length / (2 * run_r) if run_r > 0 else math.inf
        if slenderness > float(support['max_slenderness']):
            if len(diagnostics) < max_diagnostics:
                diagnostics.append(Diagnostic('support_slenderness',
                                              'Pillar exceeds the configured slenderness limit (heuristic)',
                                              severity='warning', position_mm=[x, y, z],
                                              details={'slenderness': slenderness,
                                                       'limit': float(support['max_slenderness'])}))
            graph.overrides.append({'contact': head, 'reason': 'slenderness', 'value': slenderness})

    def released_nodes(lattice, records, skip_own):
        """Lattice nodes only these simple routes' shafts block."""
        occupied = field.occupied_capsules
        released = [(*occupied.capsules[position], False) for record in records
                    for position in record['shafts']]
        if not released:
            return set()
        skip = ({id(occupied.capsules[position]) for record in records
                 for position in record['shafts']} if skip_own else set())
        ends = np.array([end for item in released for end in item[:2]], dtype=float)
        query = (max(lattice.mark_reach(item[2], False) for item in released)
                 + lattice.mark_reach(0.0, False) + lattice.mark_reach(0.0, True))
        kept = [(*capsule, False) for capsule in occupied.near(ends, query) if id(capsule) not in skip]
        kept += [(*capsule, True) for capsule in tip_index.near(ends, query)]
        return lattice.release_nodes(released, kept)

    def reroute_simple(record, lattice):
        """A new plate route for a neighbour whose shafts were taken out, or None.

        Tries the main loop's vertical and single elbow first, then a lattice
        route. A route found is filed in the shaft index for the trial.
        """
        from .support_routing import RESEARCH_WEIGHT, plant_foot, restore_capsule, retract_capsule
        context = record['context']
        point, base_z, spec = context['point'], context['base_z'], context['spec']
        support, clearance_mm = context['support'], context['clearance_mm']
        x, y, z = point
        for position in record['tips']:
            retract_capsule(tip_index, position)
        try:
            if any(_tip_blocked(field, start, end, radius) for start, end, radius in
                   _tip_capsules((x, y, base_z), (x, y, z), spec.tip_base_r, spec.contact_r)):
                return None
            usable, model_clear = shaft_tests(context['exclude'], clearance_mm)
            kind, anchor, elbow, skipped = _plate_route(
                field, context['column'], context['contact_index'], point, base_z, spec, spacing,
                clearance_mm, branch_attempts, usable, context['exempt'], model_clear, {})
            pieces = None
            if kind is not None and not skipped:
                run_length = (elbow[2] + math.dist(elbow, (x, y, base_z)) if elbow is not None
                              else max(0., base_z - anchor[2]))
                run_r = (spec.small_r if spec.small_mode == 'middle' and spec.small_r > 0
                         and run_length <= spec.small_limit else spec.pillar_r)
                pieces = ([(anchor, (x, y, base_z))] if elbow is None
                          else [(anchor, elbow), (elbow, (x, y, base_z))])
                plan = ('simple', kind, anchor, elbow)
                # The main loop lets an island's vertical share a column with
                # a shaft; a moved neighbour must not cross the new route.
                if any(math.dist(lower, upper) > 1e-9 and (
                        _hits_occupied(field, lower, upper, run_r, clearance_mm)
                        or _hits_tips(field, lower, upper, run_r)) for lower, upper in pieces):
                    pieces = None
            if pieces is None:
                sync_overlay(lattice)
                result = lattice.search(
                    point, base_z, zone_radius=context['zone_radius'],
                    max_bends=int(support['max_route_bends']),
                    max_length=float(support['max_route_length_factor']) * base_z,
                    budget=int(support['route_node_budget']), use_overlay=True,
                    weight=RESEARCH_WEIGHT, released=released_nodes(lattice, [record], False))
                route_stats['unfence']['expansions'] += int(result.get('expansions', 0))
                if result['status'] != 'found':
                    return None
                planted = plant_foot(result['points'], spec.pillar_r)
                why, _segment = verify_route(planted, spec, clearance_mm, context['exclude'])
                if why is not None:
                    return None
                run_r = spec.pillar_r
                pieces = list(zip(planted[1:], planted[:-1]))
                plan = ('route', planted)
        finally:
            for position in record['tips']:
                restore_capsule(tip_index, position)
        for lower, upper in pieces:
            if math.dist(lower, upper) > 1e-9:
                field.occupied_capsules.add(lower, upper, run_r)
        return plan

    def unfence_contact(order, point, base_z, spec, support, local_parameters, exempt, exclude,
                        clearance_mm, stage, anchor_test, held=None):
        """Route a fenced deferred contact by moving the simple routes in its way (VM-120).

        The contact is searched again on the lattice with every vertical and
        single-elbow shaft taken out, at a higher cost through them. When the
        route found crosses at most UNFENCE_MAX_MOVES of those routes, they
        are taken out, the route is checked at full resolution, and each one
        is routed again (vertical, elbow, then a lattice route). The change is
        kept only when every moved neighbour reaches the plate; otherwise
        every index and the overlay are put back as they were. Returns True
        when the contact got its plate route.
        """
        from .support_routing import (RESEARCH_WEIGHT, UNFENCE_MAX_MOVES, drop_capsules, plant_foot,
                                      restore_capsule, retract_capsule)
        stats = route_stats['unfence']
        lattice = lattice_box['lattice']
        occupied = field.occupied_capsules
        x, y, z = point
        clock = time.monotonic()
        stats['attempts'] += 1
        try:
            sync_overlay(lattice)
            result = lattice.search(
                point, base_z, zone_radius=stage['zone_radius'],
                max_bends=int(support['max_route_bends']),
                max_length=float(support['max_route_length_factor']) * base_z,
                budget=int(support['route_node_budget']), use_overlay=True,
                weight=RESEARCH_WEIGHT, unfenced=True, zone_extra=stage.get('zone_extra'))
            stats['expansions'] += int(result.get('expansions', 0))
            if result['status'] != 'found':
                stats['no_route'] += 1
                return False
            planted = plant_foot(result['points'], spec.pillar_r)
            pieces = list(zip(planted[1:], planted[:-1]))
            # The simple routes the route actually crosses at full resolution.
            owners = set()
            for lower, upper in pieces:
                for capsule in occupied.near(np.array([lower, upper], dtype=float),
                                             spec.pillar_r + clearance_mm):
                    owner = simple_owner.get(id(capsule))
                    if owner is not None and owner in simple_routes:
                        owners.add(owner)
            moved = []
            for owner in sorted(owners):
                record = simple_routes[owner]
                local = CapsuleIndex(spacing)
                for position in record['shafts']:
                    local.add(*occupied.capsules[position])
                if any(_hits_occupied(field, lower, upper, spec.pillar_r, clearance_mm, index=local)
                       for lower, upper in pieces):
                    moved.append(record)
            # A trunk another contact hangs from cannot move.
            fixed = any(trunks.get(id(item), {'load': 1})['load'] > 1
                        for record in moved for item in record['shaft_records'])
            if len(moved) > UNFENCE_MAX_MOVES or fixed:
                stats['too_many_moves'] += 1
                return False
            moved.sort(key=lambda record: record['order'])
            would_anchor = held is not None or anchor_test()
            for record in moved:
                for position in record['shafts']:
                    retract_capsule(occupied, position)
            why, _segment = verify_route(planted, spec, clearance_mm, exclude)
            plans = []
            if why is None:
                # The trial: the new route and each rerouted neighbour are
                # filed in the indexes and the overlay, then taken out again.
                snapshot, marked = lattice.snapshot_overlay(), lattice_box['marked']
                shafts_before, tips_before = len(occupied), len(tip_index)
                for lower, upper in pieces:
                    occupied.add(lower, upper, spec.pillar_r)
                for start, end, radius in _tip_capsules((x, y, base_z), (x, y, z), spec.tip_base_r,
                                                        spec.contact_r):
                    tip_index.add(start, end, radius)
                for record in moved:
                    plan = reroute_simple(record, lattice)
                    if plan is None:
                        break
                    plans.append(plan)
                drop_capsules(occupied, len(occupied) - shafts_before)
                drop_capsules(tip_index, len(tip_index) - tips_before)
                lattice.restore_overlay(snapshot)
                lattice_box['marked'] = marked
            if why is not None or len(plans) < len(moved):
                for record in moved:
                    for position in record['shafts']:
                        restore_capsule(occupied, position)
                stats['verify_failed' if why is not None else 'restored'] += 1
                return False
            for record in moved:
                remove_emission(record)
            release_anchor(held)
            emit_route(order, point, base_z, planted, spec, support, local_parameters, exempt)
            routed['branched'] += 1
            levels['multi_segment'] += 1
            for record, plan in zip(moved, plans):
                context = record['context']
                resume = switch_piece(record['order']) if track else None
                if plan[0] == 'simple':
                    emit_simple(record['order'], context['point'], context['base_z'], plan[1],
                                plan[2], plan[3], context['spec'], context['support'],
                                context['local_parameters'], context['exempt'])
                else:
                    emit_route(record['order'], context['point'], context['base_z'], plan[1],
                               context['spec'], context['support'], context['local_parameters'],
                               context['exempt'])
                    routed['branched'] += 1
                    levels['multi_segment'] += 1
                    stats['neighbours_to_multi_segment'] += 1
                if track:
                    switch_back(resume)
            stats['kept'] += 1
            stats['kept_without_moves'] += int(not moved)
            stats['neighbours_moved'] += len(moved)
            stats['anchors_recovered' if would_anchor else 'unroutable_recovered'] += 1
            return True
        finally:
            stats['seconds'] = round(stats['seconds'] + time.monotonic() - clock, 4)

    def hold_anchor(order, point, anchor_point, provisional, evidence, support, zone_radius):
        """Defer a contact whose provisional anchor was just emitted to the plate levels."""
        record = emission_record(order, provisional['marks'], {'kind': 'model_anchor'})
        route_stats['anchors_reserved'] += 1
        # The plate route starts at the plate tip base, not the anchor's.
        plate_base = max(0.0, float(point[2]) - float(support['tip_length_mm']))
        pending.append({'order': order, 'point': point, 'base_z': plate_base, 'support': support,
                        'evidence': evidence, 'tip_positions': [], 'zone_radius': zone_radius,
                        'plate_tip': provisional['own_tip'], 'full_tip': False, 'levels': {},
                        'anchor_record': record, 'anchor_point': tuple(anchor_point)})

    def release_anchor(record):
        """A plate level succeeded: take the contact's provisional anchor out."""
        if record is not None:
            remove_emission(record)
            route_stats['anchors_released'] += 1

    def _route_one(order, point, stage):
        """Route one contact, or finish a deferred one (``stage``)."""
        nonlocal failures, sealed, density_skipped, anchor_rejected, policy_blocked, shortened
        nonlocal small_pillars, small_models, short_gaps, duplicates
        cancel.check()
        key = contact_key(point)
        if stage is None:
            if key in seen_keys:
                # The same point twice (an island the correction loop found
                # again on a second scan) would route twice, or fail twice.
                duplicates += 1
                return
            seen_keys.add(key)
            if track:
                live[order] = {'point': tuple(float(v) for v in point), 'key': key,
                               'exempt': key in exempt_keys}
        local_parameters = parameters_for_contact(normalized_parameters, point)
        if key in normalized_parameters.by_position:
            matched_override_keys.add(key)
        support = dict(global_support)
        support.update(local_parameters)
        spec = _contact_spec(support, field)
        pillar_r, contact_r, tip_base_r = spec.pillar_r, spec.contact_r, spec.tip_base_r
        small_r, small_limit, small_mode = spec.small_r, spec.small_limit, spec.small_mode
        tip, min_tip = spec.tip, spec.min_tip
        penetration, anchor_length, anchor_depth = spec.penetration, spec.anchor_length, spec.anchor_depth
        x, y, z = (float(v) for v in point)
        column = field.index_of(x, y)
        if column is None:
            diagnostics.append(Diagnostic('support_outside_analysis',
                                          'Contact fell outside the analysis grid', position_mm=[x, y, z]))
            failures += 1
            return
        contact_index = field.layer_of(z)
        if not field.reachable(column, contact_index):
            if len(diagnostics) < max_diagnostics:
                diagnostics.append(Diagnostic(
                    'support_in_sealed_cavity',
                    'Contact lies in empty space that never reaches the exterior; no support there '
                    'could be reached or removed', severity='warning', position_mm=[x, y, z]))
            sealed += 1
            return
        # Too close to the plate for a full tapered tip means the cone simply
        # starts at the plate; the contact is still reached.
        tip_used = tip
        base_z = max(0.0, z - tip)
        kind = None
        anchor = None
        elbow = None
        is_small_model = False
        bottom_used = 0.0
        full_middle = True
        exempt = key in exempt_keys
        clearance_mm = float(support['support_clearance_mm'])
        # The shaft capsule inflates by radius+clearance past the junction, which
        # would otherwise reject the intended tip sitting in the model.
        grid_pad = math.hypot(field.grid.dx, field.grid.dy) / 2
        contact_pad = pillar_r + clearance_mm + grid_pad
        # Local curvature next to a tip (a sphere, a fillet) sits in the
        # neighbouring analysis cells. Treat the tip plus a pad around the
        # junction as intended contact, not a shaft collision. A hole halfway
        # down the pillar is still a collision.
        extra = []
        lo, hi = base_z - contact_pad, z + max(penetration, support['break_point_diameter_mm'] / 2)
        for step in range(7):
            extra.append(((x, y, lo + (hi - lo) * step / 6), contact_pad))
        exclude = _exclude_spheres(
            (x, y, z), penetration, support['break_point_diameter_mm'], extra=extra)

        # Called only within this iteration, so the late-bound loop variables
        # below are the current contact's.
        def _usable_shaft(start, end, radius):
            if end[2] - start[2] <= 1e-9 and math.hypot(end[0] - start[0], end[1] - start[1]) <= 1e-9:
                return True
            if not _shaft_clear(field, start, end, radius, clearance_mm, cancel, exclude):  # noqa: B023
                return False
            if (_hits_occupied(field, start, end, radius, clearance_mm)  # noqa: B023
                    or _hits_tips(field, start, end, radius)):
                return False
            return keepouts is None or not route_blocked(start, end)

        def _model_shaft_clear(start, end, radius):
            return (_shaft_clear(field, start, end, radius, 0.0, cancel, exclude)  # noqa: B023
                    and (keepouts is None or not route_blocked(start, end)))

        if stage is None:
            evidence = {}
            plate_kind, plate_anchor, plate_elbow, skipped = _plate_route(
                field, column, contact_index, (x, y, z), base_z, spec, spacing, clearance_mm,
                branch_attempts, _usable_shaft, exempt, _model_shaft_clear, evidence)
        else:
            # A deferred contact already failed both simple shapes; only
            # more supports have been placed since, so they stay failed.
            evidence = stage['evidence']
            plate_kind = plate_anchor = plate_elbow = None
            skipped = False
        if skipped:
            density_skipped += 1
            return
        if plate_kind is not None:
            kind, anchor, elbow = plate_kind, plate_anchor, plate_elbow
            if branch and stage is None and base_z - branch_post > 1e-9 and not any(
                    _tip_blocked(field, start, end, radius) for start, end, radius in
                    _tip_capsules((x, y, base_z), (x, y, z), tip_base_r, contact_r)):
                post_z = base_z - branch_post
                post_clear = (_shaft_clear(field, (x, y, post_z), (x, y, base_z), pillar_r,
                                           clearance_mm, cancel, exclude)
                              and not _hits_occupied(field, (x, y, post_z), (x, y, base_z), pillar_r,
                                                     clearance_mm)
                              and not _hits_tips(field, (x, y, post_z), (x, y, base_z), pillar_r)
                              and not route_blocked((x, y, post_z), (x, y, base_z)))
                link = (find_trunk_link((x, y, z), post_z, spec, exclude, clearance_mm,
                                        reach=branch_reach, tangent=branch_tangent)[0]
                        if post_clear else None)
                if link is not None:
                    emit_link(order, (x, y, z), base_z, link, spec, support, local_parameters,
                              exempt, post_z=post_z)
                    pin_link(order, link)
                    routed['branched'] += 1
                    levels['neighbour_branch'] = levels.get('neighbour_branch', 0) + 1
                    return
        provisional = None
        if plate_first and kind is None and stage is None:
            # Defer to the plate levels, after every simple route.
            own_tip = _tip_capsules((x, y, base_z), (x, y, z), tip_base_r, contact_r)
            if any(_tip_blocked(field, start, end, radius) for start, end, radius in own_tip):
                evidence['tip'] = {'blocked': True, 'tip_base_z_mm': round(base_z, 4),
                                   'route': 'deferred'}
            elif policy == 'forbid':
                # No anchor to fall back on: the tip column is fixed by the
                # contact, so the plate tip is reserved now and later routes
                # keep out of it as they would of an emitted tip.
                positions = []
                for start, end, radius in own_tip:
                    positions.append(len(tip_index))
                    tip_index.add(start, end, radius)
                pending.append({'order': order, 'point': (x, y, z), 'base_z': base_z,
                                'support': support, 'evidence': evidence,
                                'tip_positions': positions, 'zone_radius': contact_pad,
                                'plate_tip': own_tip, 'full_tip': True, 'levels': {}})
                return
            else:
                # last_resort: the anchor is decided below exactly as allow
                # decides it, in the same order, and emitted as a provisional
                # anchor that holds its tip, shaft and connector. The plate
                # levels run later and release it only for a plate route that
                # verifies, so a contact allow anchors is never left
                # unroutable. With no anchor that fits, nothing is reserved:
                # a plate route or trunk link checks its full tip when it is
                # emitted (VM-130).
                provisional = {'marks': emission_marks(), 'own_tip': own_tip,
                               'stats': (anchor_rejected, dict(anchor_rejections), policy_blocked)}
        if stage is not None:
            from .support_routing import RESEARCH_WEIGHT, UNFENCE_REASONS, plant_foot, retract_capsule
            for position in stage['tip_positions']:
                retract_capsule(tip_index, position)
            held = stage.get('anchor_record')
            if held is not None:
                # The contact's own provisional anchor must not block its
                # plate route; it is put back if no plate level succeeds.
                for position in held['shafts']:
                    retract_capsule(field.occupied_capsules, position)
                for position in held['tips']:
                    retract_capsule(tip_index, position)
            clock = time.monotonic()
            lattice = lattice_box['lattice']
            result = stage['search']
            points = None
            # A reserved anchor tip can be shorter than the plate tip. A plate
            # route or trunk link needs the full tip, which a support routed
            # since the deferral may cross, so it is checked before either is
            # emitted; the anchor is the fallback then.
            plate_tip_free = stage['full_tip'] or not any(
                _tip_blocked(field, start, end, radius) for start, end, radius in stage['plate_tip'])
            for attempt in range(2):
                if result.get('points'):
                    stage['nearest_foot'] = result['points'][-1]
                if result['status'] != 'found':
                    why_route = result['reason']
                    break
                planted = plant_foot(result['points'], spec.pillar_r)
                why_route, segment = verify_route(planted, spec, clearance_mm, exclude)
                if why_route is None:
                    points = planted
                    break
                route_stats['conflicts'] += 1
                failed = route_stats['verify_failures']
                failed[why_route] = failed.get(why_route, 0) + 1
                if attempt:
                    break
                # Re-search once against everything committed since the
                # parallel search, and off the segment that failed.
                route_stats['re_searched'] += 1
                sync_overlay(lattice)
                result = lattice.search(
                    (x, y, z), base_z, zone_radius=stage['zone_radius'],
                    max_bends=int(support['max_route_bends']),
                    max_length=float(support['max_route_length_factor']) * base_z,
                    budget=int(support['route_node_budget']), use_overlay=True,
                    blocked=lattice.nodes_along(*segment), weight=RESEARCH_WEIGHT,
                    zone_extra=stage.get('zone_extra'))
                route_stats['expansions'] += int(result.get('expansions', 0))
            tip_refused = points is not None and not plate_tip_free
            if tip_refused:
                points, why_route = None, 'collides_supports'
            if points is not None:
                route_stats['verified'] += 1
                release_anchor(held)
                emit_route(order, (x, y, z), base_z, points, spec, support, local_parameters, exempt)
                routed['branched'] += 1
                levels['multi_segment'] += 1
                route_stats['commit_seconds'] += time.monotonic() - clock
                return
            stage['levels']['multi_segment'] = why_route
            route_stats['failures'][why_route] = route_stats['failures'].get(why_route, 0) + 1
            if stage.get('tip_in_model'):
                # No plate level can build the full tip through the shelf.
                stage['levels']['tip'] = 'plate_tip_in_model'
            if join_trunks and not stage.get('tip_in_model'):
                link, why_link = find_trunk_link((x, y, z), base_z, spec, exclude, clearance_mm)
                if link is not None and not plate_tip_free:
                    tip_refused = True
                    link, why_link = None, 'plate_tip_blocked'
                if link is not None:
                    release_anchor(held)
                    emit_link(order, (x, y, z), base_z, link, spec, support, local_parameters, exempt)
                    pin_link(order, link)
                    routed['branched'] += 1
                    levels['trunk_join'] += 1
                    route_stats['trunk_links'] += 1
                    route_stats['commit_seconds'] += time.monotonic() - clock
                    return
                stage['levels']['trunk_join'] = why_link
            elif join_trunks:
                stage['levels']['trunk_join'] = 'plate_tip_in_model'
            if tip_refused:
                route_stats['plate_tip_blocked'] += 1
                stage['levels']['tip'] = 'plate_tip_blocked'
            if unfence and plate_tip_free and not stage.get('tip_in_model') and why_route in UNFENCE_REASONS:
                def anchor_test():
                    if policy != 'last_resort':
                        return False
                    found, _small, _rejected = _model_anchor_candidate(
                        field, column, contact_index, (x, y, z), spec, support, clearance_mm,  # noqa: B023
                        grid_pad, exclude, cancel, info={})  # noqa: B023
                    return found is not None and not anchor_refused(found, key)  # noqa: B023
                if unfence_contact(order, (x, y, z), base_z, spec, support, local_parameters,
                                   exempt, exclude, clearance_mm, stage, anchor_test, held):
                    route_stats['commit_seconds'] += time.monotonic() - clock
                    return
            evidence['routing'] = dict(stage['levels'])
            route_stats['commit_seconds'] += time.monotonic() - clock
            if held is not None:
                # No plate level: the provisional anchor stands, as allow placed it.
                from .support_routing import restore_capsule
                for position in held['shafts']:
                    restore_capsule(field.occupied_capsules, position)
                for position in held['tips']:
                    restore_capsule(tip_index, position)
                route_stats['anchors_kept'] += 1
                note_anchor(order, (x, y, z), stage['anchor_point'], evidence,
                            foot=stage.get('nearest_foot'))
                return
        # Evaluate a model anchor even when a plate branch exists. At zero
        # avoidance both candidates compete on total centerline length; at one
        # the historical plate-first order is preserved exactly. A plate
        # candidate whose capsule hit the model or an existing shaft already
        # fell through, so this is "the other of plate vs model".
        anchor_info = evidence['anchor'] = {}
        if plate_first and (kind is not None or policy == 'forbid'):
            # Outside 'allow' a plate route is never traded for an anchor,
            # and under 'forbid' there is no anchor to weigh.
            model_anchor, candidate_small, rejected = None, False, False
        else:
            model_anchor, candidate_small, rejected = _model_anchor_candidate(
                field, column, contact_index, (x, y, z), spec, support, clearance_mm, grid_pad,
                exclude, cancel, info=anchor_info)
            if model_anchor is not None and anchor_refused(model_anchor, key):
                model_anchor, rejected = None, True
                anchor_info['why'] = 'keepout'
        short_gap = model_anchor is not None and bool(anchor_info.get('short_gap'))
        anchor_rejected += int(rejected)
        if rejected:
            why = anchor_info.get('why', 'rejected')
            anchor_rejections[why] = anchor_rejections.get(why, 0) + 1
        policy_refused = False
        if model_anchor is not None:
            if not support['allow_part_to_part']:
                if kind is None:
                    policy_blocked += 1
                    policy_refused = True
            else:
                plate_length = (math.inf if kind is None else
                                (elbow[2] + math.dist(elbow, (x, y, base_z)) + tip
                                 if elbow is not None else z))
                avoidance = float(support['part_to_part_avoidance'])
                choose_model = kind is None or (avoidance < 1 and
                    z - model_anchor[2] < plate_length * (1 - avoidance))
                if choose_model:
                    kind, anchor, elbow = 'model_anchor', model_anchor, None
                    is_small_model = candidate_small
                    gap = z - anchor[2]
                    if short_gap:
                        pass  # one solid pillar across the gap, emitted below
                    elif not is_small_model and anchor_length:
                        fitted = _fit_anchor_tips(gap, tip, anchor_length, min_tip, pillar_r)
                        if fitted is None:
                            kind = None
                        else:
                            tip_used, bottom_used, full_middle = fitted
                            base_z = z - tip_used
                            if abs(tip_used - tip) > 1e-9:
                                shortened += 1
                    elif not is_small_model and gap <= tip:
                        tip_used, base_z = gap, anchor[2]
                        shortened += 1
        tip_conflict = False
        short_gap = short_gap and kind == 'model_anchor'
        if kind is not None and not is_small_model and not short_gap:
            # The tip base the emitted tip will have (see top_base below).
            thin_run = small_r if small_r > 0 else contact_r
            top_base = thin_run if (kind == 'model_anchor' and not full_middle) else tip_base_r
            if any(_tip_blocked(field, start, end, radius) for start, end, radius in
                   _tip_capsules((x, y, base_z), (x, y, z), top_base, contact_r)):
                # This contact's own tip would pass through a support routed
                # before it. The column is fixed by the contact, so no other
                # plate or anchor route moves the tip; only a stub can help.
                tip_conflict = True
                evidence['tip'] = {'blocked': True, 'tip_base_z_mm': round(base_z, 4),
                                   'route': kind}
                kind = None
        if provisional is not None and kind is None and not tip_conflict:
            # No anchor fits, as under allow: defer to the plate levels with
            # nothing reserved. The anchor is weighed again after them, so
            # this evaluation's counts are taken back.
            anchor_rejected, saved_rejections, policy_blocked = provisional['stats']
            anchor_rejections.clear()
            anchor_rejections.update(saved_rejections)
            pending.append({'order': order, 'point': (x, y, z), 'base_z': base_z,
                            'support': support, 'evidence': evidence, 'tip_positions': [],
                            'zone_radius': contact_pad, 'plate_tip': provisional['own_tip'],
                            'full_tip': False, 'levels': {}})
            return
        if kind is None and exempt and (model_anchor is None or tip_conflict):
            # An island (or a manual/correction contact) may never be dropped.
            # When nothing else fits it is fused to the material beside or
            # below it, after every other contact, lowest first, so a stub
            # never has to cross one placed above it.
            deferred_stubs.append((z, order, (x, y, z), column, contact_index, spec, support,
                                   local_parameters, evidence))
            return
        if kind is None:
            record_failure((x, y, z), evidence, support, policy_refused=policy_refused,
                           fit_failed=model_anchor is not None and not policy_refused,
                           anchor_forbidden=policy == 'forbid' and not evidence.get('tip'))
            return
        routed[kind] += 1
        if kind == 'model_anchor' and provisional is None:
            note_anchor(order, (x, y, z), anchor, evidence,
                        foot=(stage or {}).get('nearest_foot'), plate_existed=plate_kind is not None)
        elif plate_first:
            contact_details[f'contact{order}'] = {'routing_level': kind}
        if short_gap:
            from .support_segments import short_gap_pillar
            head, foot = f'contact{order}', f'foot{order}'
            if local_parameters:
                graph.overrides.append({'contact': head, 'reason': 'effective_parameters',
                                        'parameters': dict(local_parameters)})
            solids.append(short_gap_pillar(anchor, (x, y, z), pillar_r, penetration))
            graph.nodes.extend([SupportNode(foot, list(anchor), 'model_anchor'),
                                SupportNode(head, [x, y, z], 'contact')])
            graph.edges.append(SupportEdge(foot, head, pillar_r, 'model_anchor'))
            _mark_occupied(field, anchor, (x, y, z), pillar_r)
            if not exempt:
                routed_automatic.append((x, y, z))
            heights.append(z - anchor[2])
            short_gaps += 1
            if len(anchor_examples) < max_diagnostics:
                anchor_examples.append({'contact': head, 'surface_z_mm': anchor[2],
                                        'bottom_z_mm': anchor[2] - penetration,
                                        'junction_z_mm': z, 'diameter_mm': 2 * pillar_r,
                                        'short_gap': True})
            if provisional is not None:
                hold_anchor(order, (x, y, z), anchor, provisional, evidence, support, contact_pad)
            return
        if is_small_model:
            from .support_segments import small_model_pillar
            if local_parameters:
                graph.overrides.append({'contact': f'contact{order}', 'reason': 'effective_parameters',
                                        'parameters': dict(local_parameters)})
            solids.append(small_model_pillar(anchor, (x, y, z), small_r,
                          support['small_pillar_shape'], support['small_pillar_upper_depth_mm'],
                          support['small_pillar_lower_depth_mm']))
            foot, head = f'foot{order}', f'contact{order}'
            graph.nodes.extend([SupportNode(foot, list(anchor), 'model_anchor'),
                                SupportNode(head, [x, y, z], 'contact')])
            graph.edges.append(SupportEdge(foot, head, small_r, 'small_model'))
            _mark_occupied(field, anchor, (x, y, z), small_r)
            if not exempt:
                routed_automatic.append((x, y, z))
            small_pillars += 1
            small_models += 1
            heights.append(gap)
            slenderness = gap / (2 * small_r)
            if slenderness > float(support['max_slenderness']):
                if len(diagnostics) < max_diagnostics:
                    diagnostics.append(Diagnostic('support_slenderness',
                        'Small model pillar exceeds the configured slenderness limit (heuristic)',
                        severity='warning', position_mm=[x, y, z],
                        details={'slenderness': slenderness, 'limit': float(support['max_slenderness'])}))
                graph.overrides.append({'contact': head, 'reason': 'slenderness', 'value': slenderness})
            if provisional is not None:
                hold_anchor(order, (x, y, z), anchor, provisional, evidence, support, contact_pad)
            return
        marks = (emission_marks() if unfence and stage is None and kind in ('vertical', 'branched')
                 and not (kind == 'vertical' and support['tree_supports'] and base_z > 1e-9)
                 else None)
        # A short run may use the thinner pillar class. The length is known
        # before any geometry or graph edge is emitted, so the choice is made
        # once and the whole pillar, elbow included, is built at that radius.
        run_length = (elbow[2] + math.dist(elbow, (x, y, base_z)) if elbow is not None
                      else max(0., base_z - anchor[2] - (bottom_used if kind == 'model_anchor' else 0.)))
        if kind == 'model_anchor' and not full_middle:
            run_r = small_r if small_r > 0 else contact_r
            if small_r > 0:
                small_pillars += 1
        elif small_mode == 'middle' and small_r > 0 and run_length <= small_limit:
            run_r = small_r
            small_pillars += 1
        else:
            run_r = pillar_r
        foot = f'foot{order}'
        junction = f'joint{order}'
        head = f'contact{order}'
        if local_parameters:
            graph.overrides.append({'contact': head, 'reason': 'effective_parameters',
                                    'parameters': dict(local_parameters)})
        graph.nodes.append(SupportNode(foot, [anchor[0], anchor[1], anchor[2]],
                                       'foot' if kind != 'model_anchor' else 'model_anchor'))
        graph.nodes.append(SupportNode(junction, [x, y, base_z], 'junction'))
        graph.nodes.append(SupportNode(head, [x, y, z], 'contact'))
        middle_start = foot
        if kind == 'model_anchor' and bottom_used:
            middle_start = f'anchor_joint{order}'
            graph.nodes.append(SupportNode(middle_start, [x, y, anchor[2] + bottom_used], 'anchor_junction'))
            graph.edges.append(SupportEdge(foot, middle_start,
                               float(support['model_anchor_diameter_mm']) / 2 or run_r, 'bottom'))
        if elbow is None:
            shaft_edges = [SupportEdge(middle_start, junction, run_r, kind)]
        else:
            shaft_edges = [SupportEdge(middle_start, f'elbow{order}', run_r, kind),
                           SupportEdge(f'elbow{order}', junction, run_r, kind)]
        graph.edges.extend(shaft_edges)
        shaft_mark = len(shaft_records)
        tip_edge = SupportEdge(junction, head, contact_r, 'tip')
        graph.edges.append(tip_edge)
        from .support_segments import tip_segment, elbow_sphere
        if elbow is not None:
            graph.nodes.append(SupportNode(f'elbow{order}', list(elbow), 'elbow'))
            if elbow[2] > 1e-9:
                solids.append(cylinder_between(anchor, elbow, run_r))
                # Branched vertical runs brace with plate pillars.
                pillars.append((anchor[0], anchor[1], elbow[2], run_r))
                _mark_occupied(field, anchor, elbow, run_r)
                _record_shaft(shaft_records, anchor, elbow, shaft_edges[0], field)
            solids.append(cylinder_between(elbow, (x, y, base_z), run_r))
            solids.append(elbow_sphere(elbow, run_r))
            _mark_occupied(field, elbow, (x, y, base_z), run_r)
            _record_shaft(shaft_records, elbow, (x, y, base_z), shaft_edges[1], field)
            length = run_length
        else:
            length = run_length
            middle_z = anchor[2]
            if kind == 'model_anchor':
                middle_z += bottom_used
                if bottom_used:
                    bottom_contact_r = float(support['model_anchor_diameter_mm']) / 2 or contact_r
                    bottom_span = bottom_used + anchor_depth
                    bottom_ball = (support['break_point_diameter_mm']
                                   if support['break_point_diameter_mm'] <= bottom_span else 0.0)
                    bottom_base = run_r if support['model_anchor_shape'] == 'cone' else bottom_contact_r
                    solids.append(tip_segment(
                        (x, y, middle_z), (x, y, anchor[2] - anchor_depth),
                        bottom_base, bottom_contact_r, support['model_anchor_shape'], bottom_ball))
                    collar_h = min(bottom_used + anchor_depth, z + penetration - middle_z) * .01
                    collar_r = min(bottom_contact_r, bottom_base, run_r, tip_base_r, contact_r) * .5
                    if collar_h > 1e-9 and collar_r > 1e-9:
                        solids.append(cylinder_between((x, y, middle_z - collar_h),
                                                      (x, y, middle_z + collar_h), collar_r))
                else:
                    middle_z -= anchor_depth
                if len(anchor_examples) < max_diagnostics:
                    anchor_examples.append({'contact': head, 'surface_z_mm': anchor[2],
                        'bottom_z_mm': anchor[2] - anchor_depth,
                        'junction_z_mm': anchor[2] + bottom_used,
                        'diameter_mm': float(support['model_anchor_diameter_mm']) or run_r * 2})
            if base_z - middle_z > 1e-9:
                if kind == 'vertical' and support['tree_supports'] and base_z > 1e-9:
                    tree_jobs.append({'x': x, 'y': y, 'base_z': base_z, 'run_r': run_r,
                                      'middle_z': middle_z, 'order': order,
                                      'tip_radius': min(tip_base_r, contact_r),
                                      'tip_span': float(z + penetration - base_z)})
                    # Reserve the vertical: it is what a tree falls back to,
                    # and later routes must not be woven through it.
                    _mark_occupied(field, (x, y, middle_z), (x, y, base_z), run_r)
                    # The tree that replaces it must not collide with its own
                    # reservation, only with everything else.
                    tree_jobs[-1]['capsule'] = field.occupied_capsules.capsules[-1]
                else:
                    solids.append(cylinder_between((x, y, middle_z), (x, y, base_z), run_r))
                    _mark_occupied(field, (x, y, middle_z), (x, y, base_z), run_r)
                    _record_shaft(shaft_records, (x, y, middle_z), (x, y, base_z), shaft_edges[0], field)
                    if kind == 'vertical':
                        pillars.append((x, y, base_z, run_r))
        heights.append(length)
        tip_span = float(z + penetration - base_z)
        top_ball = (support['break_point_diameter_mm']
                    if support['break_point_diameter_mm'] and support['break_point_diameter_mm'] <= tip_span
                    else 0.0)
        top_base = run_r if (kind == 'model_anchor' and not full_middle) else tip_base_r
        solids.append(tip_segment((x, y, base_z), (x, y, z + penetration), top_base, contact_r,
                                  support['tip_shape'], top_ball))
        # Reserve the tip, so later shafts, anchors, trees, braces and stubs
        # keep out of it and later tips do not cross it.
        tip_group = []
        for start, end, radius in _tip_capsules((x, y, base_z), (x, y, z), top_base, contact_r):
            tip_index.add(start, end, radius)
            tip_group.append(tip_index.capsules[-1])
        stub_records.append({'segments': (((x, y, base_z), (x, y, z)),), 'edges': [tip_edge],
                             'group': tip_group})
        if tree_jobs and tree_jobs[-1]['order'] == order:
            tree_jobs[-1]['tip_capsules'] = tip_group
        # A contact's tip and its own shaft are one support: a tip hanging
        # from that shaft may touch both.
        for record in shaft_records[shaft_mark:]:
            record['group'].extend(tip_group)
        if (join_trunks or branch) and kind != 'model_anchor':
            register_trunk(shaft_records[shaft_mark:], {'load': 1, 'radius': run_r, 'capsules': []})
        if elbow is not None:
            from .support_segments import shoulder_joint
            solids.append(shoulder_joint((x, y, base_z), run_r, min(top_base, contact_r), tip_span))
        tips_used.append(tip_used)
        if not exempt:
            routed_automatic.append((x, y, z))
        if kind != 'model_anchor':
            if not (kind == 'vertical' and support['tree_supports'] and base_z > 1e-9):
                feet.append((anchor[0], anchor[1]))
                foot_radii.append(contact_r if kind == 'vertical' and base_z <= 1e-9 else run_r)
        slenderness = length / (2 * run_r) if run_r > 0 else math.inf
        if slenderness > float(support['max_slenderness']):
            if len(diagnostics) < max_diagnostics:
                diagnostics.append(Diagnostic('support_slenderness',
                                          'Pillar exceeds the configured slenderness limit (heuristic)',
                                              severity='warning', position_mm=[x, y, z],
                                              details={'slenderness': slenderness,
                                                       'limit': float(support['max_slenderness'])}))
            graph.overrides.append({'contact': head, 'reason': 'slenderness', 'value': slenderness})
        if provisional is not None:
            hold_anchor(order, (x, y, z), anchor, provisional, evidence, support, contact_pad)
        if marks is not None:
            remember_simple(order, marks, {
                'point': (x, y, z), 'column': column, 'contact_index': contact_index,
                'base_z': base_z, 'spec': spec, 'support': support,
                'local_parameters': local_parameters, 'exempt': exempt,
                'clearance_mm': clearance_mm, 'exclude': exclude, 'zone_radius': contact_pad,
                'kind': kind})

    def _place_stub(item):
        """Fuse one deferred mandatory contact to a shaft, a stub or the model, or fail it."""
        nonlocal stubs, tips_joined, policy_blocked
        _z, order, point, column, contact_index, spec, support, local_parameters, evidence = item
        cancel.check()
        if plate_first:
            # Hanging from a shaft leaves no new mark on the model, so outside
            # 'allow' it is tried before any stub, and under 'forbid' alone.
            joint = _join_shaft(field, point, spec, support, shaft_records, cancel)
            if joint is not None:
                _emit_joined_tip(joint, order, point, spec, support, graph, solids, field,
                                 stub_records, local_parameters)
                pin(order, joint['record'], *(item[2] for item in joint['record']['pieces'][
                    joint['piece']:joint['piece'] + 2]), f'tip_joint{order}')
                routed['branched'] += 1
                levels['trunk_join'] += 1
                tips_joined += 1
                heights.append(joint['length_mm'])
                contact_details[f'contact{order}'] = {'routing_level': 'trunk_join'}
                return
            if policy == 'forbid':
                record_failure(point, evidence, support, anchor_forbidden=not evidence.get('tip'))
                return
        stub, why = _model_stub(field, column, contact_index, point, spec, tips=tip_index)
        if stub is not None and anchor_refused(stub['surface'], contact_key(point)):
            stub, why = None, 'keepout'
        if stub is None:
            joined, junction = _join_stub(field, point, spec, stub_records, tips=tip_index)
            if joined is not None:
                top_point = (point[0], point[1], point[2] + spec.penetration)
                stub = {'foot': junction, 'surface': junction, 'top': top_point,
                        'radius_mm': spec.contact_r,
                        'length_mm': math.dist(junction, point) + spec.penetration,
                        'joins': joined}
        if stub is None and not plate_first:
            # A pillar or anchor shaft beside the contact: hang the contact
            # from it with an angled tip. This is not a model anchor, so
            # allow_part_to_part does not apply.
            joint = _join_shaft(field, point, spec, support, shaft_records, cancel)
            if joint is not None:
                _emit_joined_tip(joint, order, point, spec, support, graph, solids, field,
                                 stub_records, local_parameters)
                pin(order, joint['record'], *(item[2] for item in joint['record']['pieces'][
                    joint['piece']:joint['piece'] + 2]), f'tip_joint{order}')
                routed['branched'] += 1
                tips_joined += 1
                heights.append(joint['length_mm'])
                return
        if stub is None:
            evidence['stub'] = {'why': why, 'reach_mm': round(stub_reach_mm(spec, field), 4)}
            record_failure(point, evidence, support)
            return
        if not support['allow_part_to_part']:
            policy_blocked += 1
            record_failure(point, evidence, support, policy_refused=True)
            return
        routed['model_anchor'] += 1
        stubs += 1
        note_anchor(order, point, stub['surface'], evidence)
        _emit_stub(stub, order, point, graph, solids, field, stub_records, local_parameters)
        if stub.get('joins') is not None:
            name = f'stub_joint{order}'
            pin(order, stub['joins'], next(edge for edge in stub['joins']['edges'] if edge.end == name),
                next(edge for edge in stub['joins']['edges'] if edge.start == name), name)
        heights.append(stub['length_mm'])
        if len(anchor_examples) < max_diagnostics:
            anchor_examples.append({'contact': f'contact{order}', 'surface_z_mm': stub['surface'][2],
                                    'bottom_z_mm': stub['foot'][2], 'junction_z_mm': point[2],
                                    'diameter_mm': 2 * stub['radius_mm'], 'stub': True,
                                    'length_mm': round(stub['length_mm'], 4)})

    def _routed_copies():
        """Copies of the routed lists, without what a removed route left as None."""
        return tuple([item for item in values if item is not None]
                     for values in (solids, pillars, feet, foot_radii, heights, tips_used,
                                    routed_automatic, tree_jobs, diagnostics))

    def _finish(brace=True):
        """Trees, braces, the base and the report, on copies of the routed state.

        The routed state is left as it is, so contacts can be added and the
        plan finished again.
        """
        field.occupied_capsules, field.tip_capsules = own_indexes
        (solids, pillars, feet, foot_radii, heights, tips_used, routed_automatic, tree_jobs,
         diagnostics) = _routed_copies()
        graph = SupportGraph(nodes=list(routed_graph.nodes), edges=list(routed_graph.edges),
                             overrides=list(routed_graph.overrides))
        # Everything below describes the run as configured, not the last contact:
        # per-contact overrides applied only inside the loop.
        support = global_support
        pillar_r, tip_base_r = base_spec.pillar_r, base_spec.tip_base_r
        anchor_length, anchor_depth = base_spec.anchor_length, base_spec.anchor_depth
        small_r, small_limit, small_mode = base_spec.small_r, base_spec.small_limit, base_spec.small_mode
        tip, min_tip = base_spec.tip, base_spec.min_tip
        unmatched = [row for row in normalized_parameters
                      if contact_key(row['position_mm']) not in matched_override_keys]
        for row in unmatched[:max_diagnostics]:
            diagnostics.append(Diagnostic('contact_parameters_unmatched',
                'Authored contact parameters did not match a routed contact; orientation or coordinates may have changed',
                severity='warning', position_mm=list(row['position_mm']), details={'parameters': row['parameters']}))
        tree_metrics = _emit_tree_supports(tree_jobs, solids, pillars, feet, foot_radii,
                                           field, settings, cancel=cancel, graph=graph)
        brace_evidence = {'collision_rejected': 0}
        braces = (_brace(pillars, settings, solids, field=field, evidence=brace_evidence,
                         cancel=cancel, graph=graph, feet=feet, foot_radii=foot_radii)
                  if support['auto_bracing'] and brace else 0)
        raft = None
        base = build_base(feet, settings, pillar_r, foot_radii=foot_radii, cancel=cancel)
        raft = base['solid']
        if not feet and counts['requested']:
            diagnostics.append(Diagnostic('support_no_feet',
                                          'Every routed support anchors on the model; no base was generated',
                                          severity='warning'))
        if contact_details:
            # On the contact node and its tip; shaft edges carry their own where
            # this pass built them (braces split them into plain halves).
            for node in graph.nodes:
                if node.kind == 'contact' and node.id in contact_details:
                    node.details = dict(contact_details[node.id])
            for edge in graph.edges:
                if edge.kind == 'tip' and edge.end in contact_details:
                    edge.details = dict(contact_details[edge.end])
        routing_levels = {'vertical': routed['vertical'],
                          'branched': (routed['branched'] - levels['multi_segment'] - levels['trunk_join']
                                       - levels.get('neighbour_branch', 0)),
                          'multi_segment': levels['multi_segment'], 'trunk_join': levels['trunk_join'],
                          **({'neighbour_branch': levels.get('neighbour_branch', 0)} if branch else {}),
                          'model_anchor': routed['model_anchor'], 'unroutable': failures}
        plate_routing = {'policy': policy, 'join_trunks': join_trunks,
                         'max_contacts_per_trunk': max_per_trunk,
                         **{key: (round(value, 4) if isinstance(value, float) else value)
                            for key, value in copy.deepcopy(route_stats).items()}}
        metrics = {
            'contacts_requested': int(counts['requested']),
            'contacts_routed': int(sum(routed.values())),
            'contacts_failed': failures,
            'unroutable_positions': list(unroutable_positions),
            'unroutable_reasons': dict(sorted(failure_reasons.items())),
            **({} if unroutable_records is None else {'unroutable_records': list(unroutable_records)}),
            'contacts_duplicate': duplicates,
            'tips_joined_to_supports': tips_joined,
            'contacts_dropped_attached': 0,
            'tree': tree_metrics,
            'contacts_in_sealed_cavities': sealed,
            'routing': dict(routed),
            'routing_levels': routing_levels,
            'plate_routing': plate_routing,
            'model_anchor_policy': policy,
            'model_anchors': list(anchor_list),
            'model_anchors_capped_at': MODEL_ANCHOR_LIST_CAP,
            # Only island_handling.keepout_override_anchors adds this.
            **({'override_anchors_on_keepout': {
                'count': len(override_landings),
                'examples': [dict(item) for item in override_landings[:OVERRIDE_ANCHORS_LISTED]],
                'examples_capped_at': OVERRIDE_ANCHORS_LISTED}} if override_landings else {}),
            # The two reasons for which a plate route past the model exists but
            # supports already placed, or the node budget, stood in the way.
            **({'plate_reachable_but_anchored': anchor_reasons.get('collides_supports', 0)
                + anchor_reasons.get('budget', 0)} if plate_first else {}),
            # Contacts allow would have anchored (a provisional anchor was held)
            # that ended neither on the plate nor on that anchor. 0 by design.
            **({'anchorable_but_unroutable': route_stats['anchors_reserved']
                - route_stats['anchors_released'] - route_stats['anchors_kept']}
               if policy == 'last_resort' else {}),
            'allow_part_to_part': support['allow_part_to_part'],
            'part_to_part_avoidance': support['part_to_part_avoidance'],
            'contacts_blocked_by_policy': policy_blocked,
            'contact_parameters': {'authored': len(normalized_parameters),
                                   'matched': len(matched_override_keys),
                                   'unmatched': len(unmatched)},
            'model_anchor': {'shape': support['model_anchor_shape'] if anchor_length else 'direct',
                             'length_mm': anchor_length, 'penetration_mm': anchor_depth,
                             'diameter_mm': float(support['model_anchor_diameter_mm']),
                             'diameter_basis': 'configured endpoint diameter; 0 derives the chosen middle diameter',
                             'candidates_rejected': anchor_rejected,
                             'rejections': dict(sorted(anchor_rejections.items())),
                             'reasons': dict(sorted(anchor_reasons.items())),
                             'short_gap_pillars': short_gaps,
                             'stubs': stubs,
                             'stub_basis': ('island, manual or correction contacts with no other route, '
                                            'fused by one rod of contact diameter to material printed '
                                            'before them within a tip-and-anchor gap'),
                             'examples': list(anchor_examples),
                             'examples_capped_at': max_diagnostics,
                             'clearance_basis': 'column-grid footprint and central-column penetration; not exact surface clearance'},
            'contacts_skipped_density': int(density_skipped),
            'contacts_with_shortened_tip': int(shortened),
            'min_tip_used_mm': min(tips_used, default=0.0),
            'tip_length_mm': tip,
            'min_tip_length_mm': min_tip,
            'braces': braces,
            **({'braces_deferred': True} if support['auto_bracing'] and not brace else {}),
            'braces_collision_rejected': brace_evidence['collision_rejected'],
            'brace_diameter_mm': float(support['brace_diameter_mm']) or pillar_r,
            'brace_max_distance_mm': (float(support['brace_max_distance_mm'])
                                      or spacing * 1.5),
            'braces_capped': brace_evidence.get('capped', False),
            'brace_candidates_examined': brace_evidence.get('examined', 0),
            'brace_origins_examined': brace_evidence.get('origins_examined', 0),
            'brace_spacing_mm': brace_geometry(settings, pillar_r)[0],
            'brace_max_length_mm': brace_geometry(settings, pillar_r)[1],
            'brace_geometry': f"downward {support['brace_angle_deg']:g} degrees; origins descend from full-width shoulders",
            **{key: support[key] for key in ('brace_destination', 'brace_pattern',
                'brace_branches_per_node', 'brace_angle_deg', 'brace_min_height_mm', 'brace_azimuth_deg')},
            'brace_rejections': {key: value for key, value in brace_evidence.items()
                                 if key.endswith('_rejected')},
            'brace_new_feet': brace_evidence.get('new_feet', 0),
            'unbraced': unbraced_lengths(graph),
            'tip_base_diameter_mm': tip_base_r * 2,
            'pillar_angle_deg': float(support['pillar_angle_deg']),
            'small_pillars': int(small_pillars),
            'small_model_pillars': small_models,
            'small_pillar': {'mode': small_mode, 'shape': support['small_pillar_shape'],
                             'diameter_mm': small_r * 2, 'max_length_mm': small_limit,
                             'upper_depth_mm': support['small_pillar_upper_depth_mm'],
                             'lower_depth_mm': support['small_pillar_lower_depth_mm'],
                             'selection_basis': ('whole surface-to-surface gap, model anchors only'
                                                 if small_mode == 'model' else 'middle centerline length'),
                             'enabled': bool(small_r and small_limit)},
            'base': base['record'],
            'raster_islands': len(field.islands),
            'spacing_mm': spacing,
            'overhang_angle_deg': float(support['overhang_angle_deg']),
            'max_pillar_length_mm': max(heights, default=0.0),
            'diagnostics_capped_at': max_diagnostics,
            'mechanics': 'configured heuristic limits; not a strength proof',
            'seconds': time.monotonic() - started,
            'analysis': field.metrics,
        }
        graph.diagnostics = [d.__dict__ for d in diagnostics]
        return SupportPlan(graph, np.asarray(feet, dtype=float).reshape(-1, 2), solids, diagnostics, metrics), raft

    def route_one(order, point, stage):
        if not track:
            _route_one(order, point, stage)
            return
        piece_open(order)
        try:
            _route_one(order, point, stage)
        finally:
            piece_close()
        if order in live:
            # Which part of the routing placed it: the simple routes come
            # first, the plate levels after all of them.
            live[order]['phase'] = 'simple' if stage is None else 'deferred'

    def run_deferred():
        """The plate levels for every contact deferred since the last call."""
        if not pending:
            return
        route_stats['deferred'] += len(pending)
        for item, result in zip(list(pending), search_pending()):
            item['search'] = result
            route_one(item['order'], item['point'], item)
        pending.clear()

    def place_stubs():
        """Mandatory contacts nothing else reached, lowest first."""
        items = sorted(deferred_stubs, key=lambda item: item[:2])
        deferred_stubs.clear()
        for item in items:
            if not track:
                _place_stub(item)
                continue
            piece_open(item[1])
            try:
                _place_stub(item)
            finally:
                piece_close()
            if item[1] in live:
                live[item[1]]['phase'] = 'stub'

    def route_all():
        for order, point in enumerate(contacts):
            route_one(order, point, None)
        run_deferred()
        place_stubs()
        if track:
            baseline['nodes_less_routed'] = contact_nodes_less_routed()
            if policy == 'last_resort':
                baseline['anchors_unaccounted'] = (route_stats['anchors_reserved']
                                                   - route_stats['anchors_released']
                                                   - route_stats['anchors_kept'])

    # --- Island contacts added to a routed plate (VM-140) -------------------
    # With ``track``, everything emitted and every count changed is filed
    # under the contact it belongs to, in pieces. A piece opens when a contact
    # starts routing and closes when it is done. Taking a route out (a
    # released provisional anchor, a neighbour moved by unfencing) and
    # emitting a moved neighbour belong to that other contact: the open piece
    # is closed first and reopened after, so a piece never spans either.
    ledger = {}
    open_pieces = []
    live = {}
    hangers = {}
    item_owner = {}
    capsule_owner = {}
    baseline = {}
    stat_names = ('failures', 'sealed', 'density_skipped', 'anchor_rejected', 'policy_blocked',
                  'shortened', 'small_pillars', 'small_models', 'short_gaps', 'stubs', 'tips_joined')
    stat_groups = {'routed': routed, 'levels': levels, 'anchor_reasons': anchor_reasons,
                   'failure_reasons': failure_reasons, 'anchor_rejections': anchor_rejections}
    #: Counts a report lists only while they are above zero.
    sparse_groups = ('anchor_reasons', 'failure_reasons', 'anchor_rejections')
    route_counts = ('anchors_reserved', 'anchors_released', 'anchors_kept', 'plate_tip_blocked')

    def report_lists():
        return (('anchor_list', anchor_list), ('override_landings', override_landings),
                ('unroutable_positions', unroutable_positions),
                ('unroutable_records', unroutable_records if unroutable_records is not None else []))

    def stat_snapshot():
        scalars = (failures, sealed, density_skipped, anchor_rejected, policy_blocked, shortened,
                   small_pillars, small_models, short_gaps, stubs, tips_joined)
        snapshot = {('scalar', name): value for name, value in zip(stat_names, scalars)}
        for group, values in stat_groups.items():
            for key, value in values.items():
                snapshot[(group, key)] = value
        for key in route_counts:
            if key in route_stats:
                snapshot[('route', key)] = route_stats[key]
        return snapshot

    def stat_apply(delta, sign):
        nonlocal failures, sealed, density_skipped, anchor_rejected, policy_blocked, shortened
        nonlocal small_pillars, small_models, short_gaps, stubs, tips_joined
        scalar = {name: sign * delta.get(('scalar', name), 0) for name in stat_names}
        failures += scalar['failures']
        sealed += scalar['sealed']
        density_skipped += scalar['density_skipped']
        anchor_rejected += scalar['anchor_rejected']
        policy_blocked += scalar['policy_blocked']
        shortened += scalar['shortened']
        small_pillars += scalar['small_pillars']
        small_models += scalar['small_models']
        short_gaps += scalar['short_gaps']
        stubs += scalar['stubs']
        tips_joined += scalar['tips_joined']
        for (group, key), value in delta.items():
            if group == 'scalar':
                continue
            if group == 'route':
                route_stats[key] += sign * value
                continue
            values = stat_groups[group]
            values[key] = values.get(key, 0) + sign * value
            if group in sparse_groups and not values[key]:
                del values[key]

    def piece_open(order):
        open_pieces.append({'order': order, 'marks': emission_marks(), 'stats': stat_snapshot(),
                            'lists': {name: len(values) for name, values in report_lists()}})

    def piece_close():
        piece = open_pieces.pop()
        order = piece['order']
        record = emission_record(order, piece['marks'], {'kind': None})
        file_splits(piece, record)
        now = stat_snapshot()
        before = piece['stats']
        delta = {key: now.get(key, 0) - before.get(key, 0) for key in set(now) | set(before)}
        delta = {key: value for key, value in delta.items() if value}
        lists = {name: values[piece['lists'][name]:] for name, values in report_lists()}
        emitted = (any(record[key] for key, _values in emitted_lists())
                   or any(high > low for low, high in record['ranges'].values())
                   or len(record['shafts']) or len(record['tips']) or len(record['trunk']))
        if not (emitted or delta or any(lists.values())):
            return
        ledger.setdefault(order, []).append({'record': record if emitted else None,
                                             'stats': delta, 'lists': lists,
                                             'loads': piece.get('loads', [])})
        for item in record['shaft_records'] + record['stub_records']:
            item_owner[id(item)] = order
        for index, key in ((field.occupied_capsules, 'shafts'), (tip_index, 'tips')):
            for position in record[key]:
                capsule_owner[id(index.capsules[position])] = order

    def switch_piece(order):
        """Close the open piece and open one for ``order``; what to pass to :func:`switch_back`."""
        previous = open_pieces[-1]['order'] if open_pieces else None
        if open_pieces:
            piece_close()
        piece_open(order)
        return previous

    def switch_back(previous):
        piece_close()
        if previous is not None:
            piece_open(previous)

    def forget(record):
        """A route taken out by the routing itself: its owner's pieces no longer hold it."""
        nodes = {id(node) for node in record['nodes']}
        solids_range = range(*record['ranges']['solids'])
        for piece in ledger.get(record['order'], ()):
            held = piece['record']
            if held is None:
                continue
            low, high = held['ranges'].get('solids', (0, 0))
            if (any(id(node) in nodes for node in held['nodes'])
                    or (high > low and (low in solids_range or solids_range.start in range(low, high)))):
                piece['record'] = None

    def pin(order, host, lower, upper, node, trunk=None):
        """``order`` hangs from ``host`` (a shaft or stub record), splitting one of its edges.

        The split (``lower``, ``upper`` and the junction ``node``) is filed
        with the host's support: it stays when the hanging contact is taken
        out, a junction with nothing branching off, and goes with the host.
        ``trunk`` is the host's trunk whose load the hanging contact adds to.
        Taking a host out takes out everything hanging from it.
        """
        if not track:
            return
        owner = item_owner.get(id(host))
        if owner is None or owner == order:
            return
        open_pieces[-1].setdefault('splits', []).append((owner, lower, upper, node))
        if trunk is not None:
            open_pieces[-1].setdefault('loads', []).append(trunk)
        hangers.setdefault(owner, set()).add(order)

    def pin_link(order, link):
        record, piece = link['record'], link['piece']
        pin(order, record, record['pieces'][piece][2], record['pieces'][piece + 1][2],
            f'trunk_joint{order}', trunks.get(id(record)))

    def group_of(order):
        """A contact and every contact hanging from it, directly or not, in contact order."""
        seen, todo = {order}, [order]
        while todo:
            for other in hangers.get(todo.pop(), ()):
                if other not in seen and other in live:
                    seen.add(other)
                    todo.append(other)
        return sorted(seen)

    def file_splits(piece, record):
        """Move the host-owned halves of split edges out of a hanging contact's record."""
        for owner, lower, upper, node in piece.get('splits', ()):
            edges = {id(lower), id(upper)}
            record['edges'] = [edge for edge in record['edges'] if id(edge) not in edges]
            split_nodes = [item for item in record['nodes'] if item.id == node]
            record['nodes'] = [item for item in record['nodes'] if item.id != node]
            host = {'order': owner, 'ranges': {}, 'shafts': range(0), 'tips': range(0),
                    'trunk': range(0), 'nodes': split_nodes, 'edges': [lower, upper]}
            for key, _values in emitted_lists():
                host.setdefault(key, [])
            ledger.setdefault(owner, []).append({'record': host, 'stats': {},
                                                 'lists': {name: [] for name, _ in report_lists()}})

    def capsules_of(order):
        """``(shafts, tips)`` capsules a contact has in place."""
        shafts, tips = [], []
        for piece in ledger.get(order, ()):
            record = piece['record']
            if record is None:
                continue
            shafts.extend(field.occupied_capsules.capsules[p] for p in record['shafts']
                          if p not in field.occupied_capsules.dead)
            tips.extend(tip_index.capsules[p] for p in record['tips'] if p not in tip_index.dead)
        return shafts, tips

    def set_aside(orders, back=False):
        """Take the supports of ``orders`` out of the indexes for a while, or put them back."""
        from .support_routing import restore_capsule, retract_capsule
        step = restore_capsule if back else retract_capsule
        for order in orders:
            for piece in ledger.get(order, ()):
                record = piece['record']
                if record is None:
                    continue
                for index, key in ((field.occupied_capsules, 'shafts'), (tip_index, 'tips'),
                                   (trunk_index, 'trunk')):
                    for position in record[key]:
                        if position not in index.dead:
                            step(index, position)

    def drop(order):
        """Take a contact out of the plate entirely: geometry, counts and report entries."""
        from .support_routing import kill_capsule
        for piece in ledger.pop(order, ()):
            record = piece['record']
            if record is not None:
                for index, key in ((field.occupied_capsules, 'shafts'), (tip_index, 'tips'),
                                   (trunk_index, 'trunk')):
                    for position in record[key]:
                        kill_capsule(index, position)
                remove_items(record)
                for item in record['shaft_records']:
                    trunks.pop(id(item), None)
                    item_owner.pop(id(item), None)
                for item in record['stub_records']:
                    item_owner.pop(id(item), None)
            stat_apply(piece['stats'], -1)
            for trunk in piece.get('loads', ()):
                trunk['load'] -= 1
            for name, values in report_lists():
                gone = {id(item) for item in piece['lists'][name]}
                if gone:
                    values[:] = [item for item in values if id(item) not in gone]
        contact_details.pop(f'contact{order}', None)
        simple_routes.pop(order, None)
        hangers.pop(order, None)
        for others in hangers.values():
            others.discard(order)
        info = live.pop(order, None)
        if info is not None:
            seen_keys.discard(info['key'])
        return info

    def plate_routed(order):
        """Whether a contact's simple routing ended on the plate."""
        delta = {}
        for piece in ledger.get(order, ()):
            for key, value in piece['stats'].items():
                delta[key] = delta.get(key, 0) + value
        return (delta.get(('routed', 'vertical'), 0) + delta.get(('routed', 'branched'), 0) > 0
                and not delta.get(('routed', 'model_anchor'), 0))

    def clashes(order, shafts, tips):
        """Whether a contact's support comes within clearance of the given capsules."""
        own_shafts, own_tips = CapsuleIndex(spacing), CapsuleIndex(spacing)
        for capsule in shafts:
            own_shafts.add(*capsule)
        for capsule in tips:
            own_tips.add(*capsule)
        other_shafts, other_tips = capsules_of(order)
        for start, end, radius in other_shafts:
            if (_hits_occupied(field, start, end, radius, clearance_all, index=own_shafts)
                    or _hits_occupied(field, start, end, radius, 0.0, index=own_tips)):
                return True
        return any(_hits_occupied(field, start, end, radius, 0.0, index=own_shafts)
                   or _hits_occupied(field, start, end, radius, 0.0, index=own_tips)
                   for start, end, radius in other_tips)

    clearance_all = float(global_support['support_clearance_mm'])
    # Farthest an elbow or a neighbour branch reaches from its contact, and
    # the supports beside it.
    priority_reach = (2 * spacing + 2 * (base_spec.pillar_r + clearance_all)
                      + max(branch_reach, base_spec.tip))

    def route_first(order, point, depth, protected, moved, senior):
        """Route ``order`` before the movable supports around it; returns those it displaced.

        The supports near the contact that it outranks are set aside while
        its vertical, elbow or neighbour branch is chosen. When it gets one
        of those, the set-aside supports it now clashes with are taken out
        and returned to be routed again; the others are put back unchanged.
        Anything else (a model anchor, a deferral to the plate levels, a
        stub) is routed again with every support in place. Contacts that
        hang from one another move together or not at all.
        """
        if depth >= ISLAND_CASCADE_DEPTH:
            route_one(order, point, None)
            return []
        centre = np.asarray([point], dtype=float)
        near = {capsule_owner.get(id(capsule)) for index in (field.occupied_capsules, tip_index)
                for capsule in index.near(centre, priority_reach)}

        def may_move(other):
            # Only supports a full routing would place after this contact's
            # simple route: for a new contact, everything but the senior
            # contacts' simple routes (the plate levels and stubs come after
            # every simple route); for a moved one, the contacts after it in
            # contact order.
            info = live[other]
            return (other != order and other not in protected and other not in moved
                    and not (info['key'] in senior and info.get('phase') == 'simple')
                    and (depth == 0 or other > order))

        # A contact can hang from one routed after it, so two groups can
        # meet; they are merged and move together.
        groups = []
        for other in sorted(other for other in near if other is not None and other in live):
            group = set(group_of(other))
            for known in [known for known in groups if known & group]:
                groups.remove(known)
                group |= known
            groups.append(group)
        groups = [sorted(group) for group in groups if all(may_move(member) for member in group)]
        eligible = [member for group in groups for member in group]
        if not eligible:
            route_one(order, point, None)
            return []
        pending_mark, stub_mark = len(pending), len(deferred_stubs)
        set_aside(eligible)
        try:
            route_one(order, point, None)
        finally:
            set_aside(eligible, back=True)
        if order not in live:
            return []
        if (len(pending) == pending_mark and len(deferred_stubs) == stub_mark
                and plate_routed(order)):
            shafts, tips = capsules_of(order)
            displaced = []
            for group in groups:
                if any(clashes(member, shafts, tips) for member in group):
                    displaced.extend((member, drop(member)['point']) for member in group)
            return displaced
        del pending[pending_mark:]
        del deferred_stubs[stub_mark:]
        drop(order)
        route_one(order, point, None)
        return []

    def add_contacts(points, *, parameters=(), senior=(), anchor_override=()):
        nonlocal normalized_parameters
        from collections import deque
        if not track:
            raise VoxelMillError('internal_error', 'add_contacts needs a router built with track=True')
        clock = time.monotonic()
        field.occupied_capsules, field.tip_capsules = own_indexes
        report = {'contacts_requested': len(points), 'contacts_added': 0, 'duplicates': 0,
                  'removed_superfluous': 0, 'supports_moved': 0,
                  'moved_by_unfence': 0, 'cascade_depth': 0, 'moved_by_depth': {},
                  'removed_positions': [], 'moved_positions': []}
        known = {contact_key(row['position_mm']) for row in normalized_parameters}
        parameters = [row for row in parameters if contact_key(row['position_mm']) not in known]
        if parameters:
            normalized_parameters = normalize_contact_parameters(
                list(normalized_parameters) + parameters, settings)
        new, keys = [], set()
        for point in points:
            point = tuple(float(v) for v in point)
            key = contact_key(point)
            if key in seen_keys or key in keys:
                report['duplicates'] += 1
                continue
            keys.add(key)
            new.append(point)
        exempt_keys.update(keys)
        anchor_override_keys.update(contact_key(point) for point in anchor_override)
        regroup = []
        if new:
            # An automatic contact within half a spacing of a new one is what
            # contact selection would have thinned away had the new one been
            # mandatory from the start. The new one sits where the island
            # was born, so it is the one kept. Contacts joined to it are
            # routed again.
            from scipy.spatial import cKDTree
            others = sorted(order for order, info in live.items() if not info['exempt'])
            if others:
                distance = cKDTree(np.asarray(new, dtype=float)).query(
                    np.asarray([live[order]['point'] for order in others], dtype=float),
                    distance_upper_bound=spacing * 0.5)[0]
                superfluous = {order for order, gap in zip(others, distance) if np.isfinite(gap)}
                for order in sorted(superfluous):
                    if order not in live:
                        continue
                    for member in group_of(order):
                        where = drop(member)['point']
                        if member not in superfluous:
                            regroup.append((member, where))
                            continue
                        counts['requested'] -= 1
                        report['removed_superfluous'] += 1
                        if len(report['removed_positions']) < ISLAND_POSITIONS_LISTED:
                            report['removed_positions'].append([round(v, 4) for v in where])
        unfence_before = route_stats['unfence']['neighbours_moved'] if unfence else 0
        queue, protected, moved = deque(), set(), set()
        senior = set(senior)
        for point in new:
            order = counts['next_order']
            counts['next_order'] += 1
            counts['requested'] += 1
            protected.add(order)
            queue.append((order, point, 0))
        for order, point in regroup:
            if order not in moved:
                moved.add(order)
                if len(report['moved_positions']) < ISLAND_POSITIONS_LISTED:
                    report['moved_positions'].append([round(v, 4) for v in point])
                queue.append((order, point, 1))
        while queue:
            order, point, depth = queue.popleft()
            for other, where in route_first(order, point, depth, protected, moved, senior):
                moved.add(other)
                if len(report['moved_positions']) < ISLAND_POSITIONS_LISTED:
                    report['moved_positions'].append([round(v, 4) for v in where])
                level = str(depth + 1)
                report['moved_by_depth'][level] = report['moved_by_depth'].get(level, 0) + 1
                report['cascade_depth'] = max(report['cascade_depth'], depth + 1)
                queue.append((other, where, depth + 1))
        run_deferred()
        place_stubs()
        report['contacts_added'] = sum(1 for order in protected if order in live)
        report['supports_moved'] = len(moved)
        if unfence:
            report['moved_by_unfence'] = route_stats['unfence']['neighbours_moved'] - unfence_before
        report['seconds'] = round(time.monotonic() - clock, 4)
        return report

    def contact_points():
        return [live[order]['point'] for order in sorted(live)]

    def contact_nodes_less_routed():
        return sum(node.kind == 'contact' for node in graph.nodes) - sum(routed.values())

    def check():
        problems = []
        if contact_nodes_less_routed() != baseline.get('nodes_less_routed', 0):
            problems.append('contact nodes and routed counts disagree')
        for name, value in zip(stat_names, (failures, sealed, density_skipped, anchor_rejected,
                                            policy_blocked, shortened, small_pillars, small_models,
                                            short_gaps, stubs, tips_joined)):
            if value < 0:
                problems.append(f'{name} is negative')
        for group, values in stat_groups.items():
            if any(value < 0 for value in values.values()):
                problems.append(f'{group} has a negative count')
        if policy == 'last_resort':
            held = (route_stats['anchors_reserved'] - route_stats['anchors_released']
                    - route_stats['anchors_kept'])
            if held != baseline.get('anchors_unaccounted', 0):
                problems.append('a provisional anchor is unaccounted for')
        if open_pieces:
            problems.append('a routing piece was left open')
        return problems

    return {'route_all': route_all, 'finish': _finish, 'add_contacts': add_contacts,
            'contact_points': contact_points, 'check': check}


def _emit_tree_supports(jobs, solids, pillars, feet, foot_radii, field, settings, *, cancel=None, graph=None):
    """Replace nearby vertical shafts with one trunk and branches.

    Clusters whose trunk column is not free, or whose branches collide, keep
    independent pillars. Tips are already emitted; this only owns the shafts.
    """
    cancel = cancel or CancellationToken()
    support = settings['support']
    if not jobs or not support.get('tree_supports'):
        for job in jobs:
            solids.append(cylinder_between((job['x'], job['y'], job['middle_z']),
                                           (job['x'], job['y'], job['base_z']), job['run_r']))
            pillars.append((job['x'], job['y'], job['base_z'], job['run_r']))
            feet.append((job['x'], job['y']))
            foot_radii.append(job['run_r'])
        return {'enabled': bool(support.get('tree_supports')), 'clusters': 0,
                'trunks': 0, 'contacts_in_trees': 0, 'kept_independent': len(jobs),
                'trunk_diameter_mm': float(support.get('trunk_diameter_mm', 0.0)),
                'fallbacks': {}, 'trunk_limited_clusters': 0}
    spacing = float(support['spacing_mm'])
    radius = float(support['tree_cluster_mm']) or 2 * spacing
    points = np.array([[job['x'], job['y']] for job in jobs], dtype=float)
    from scipy.spatial import cKDTree
    tree = cKDTree(points)
    assigned = np.full(len(jobs), -1, dtype=int)
    clusters = []
    for index in range(len(jobs)):
        cancel.check()
        if assigned[index] >= 0:
            continue
        members = [int(i) for i in tree.query_ball_point(points[index], radius)]
        label = len(clusters)
        for member in members:
            if assigned[member] < 0:
                assigned[member] = label
        clusters.append([member for member in members if assigned[member] == label])
    trunks = independent = 0
    contacts_in_trees = 0
    fallbacks = {}
    trunk_limited = 0
    clearance_mm = float(support['support_clearance_mm'])
    branch_tangent = math.tan(math.radians(float(support['pillar_angle_deg'])))
    trunk_setting_r = float(support.get('trunk_diameter_mm', 0.0)) / 2
    # Shafts a new tree must not touch: every other contact's vertical run
    # (routing already cleared those against each other) and the trees
    # accepted so far. A tree is new geometry the router never saw.
    verticals = [((job['x'], job['y'], 0.0), (job['x'], job['y'], job['base_z']), job['run_r'])
                 for job in jobs]
    accepted = []

    def tree_hits(segments, members):
        """Whether a tree comes within clearance of another shaft or tree."""
        others = [capsule for index, capsule in enumerate(verticals) if index not in members]
        others += accepted
        if others:
            low = np.array([capsule[0] for capsule in others], dtype=float)
            high = np.array([capsule[1] for capsule in others], dtype=float)
            radii = np.array([capsule[2] for capsule in others], dtype=float)
            for start, end, r in segments:
                count = len(others)
                gaps = segment_distances(np.broadcast_to(np.asarray(start, dtype=float), (count, 3)),
                                         np.broadcast_to(np.asarray(end, dtype=float), (count, 3)),
                                         low, high)
                if np.any(gaps < radii + r + clearance_mm - 1e-9):
                    return True
        # Every other routed shaft: angled branches, model anchors, stubs.
        # The members' own reserved verticals are what the tree replaces.
        skip = [jobs[index]['capsule'] for index in members if jobs[index].get('capsule') is not None]
        own_tips = [capsule for index in members for capsule in jobs[index].get('tip_capsules', ())]
        return any(_hits_occupied(field, start, end, r, clearance_mm, skip=skip)
                   or _hits_tips(field, start, end, r, skip=own_tips)
                   for start, end, r in segments)

    def trunk_blocked(tx, ty, trunk_top, trunk_r):
        """Why a trunk of this radius does not fit, or None."""
        if trunk_top <= trunk_r:
            return 'trunk_too_short'
        if field.index_of(tx, ty) is None:
            return 'trunk_outside_field'
        if not _brace_clear(field, (tx, ty, 0.0), (tx, ty, trunk_top), trunk_r, clearance_mm, cancel):
            return 'trunk_hits_model'
        return None

    def keep_independent(group, reason):
        nonlocal independent
        if reason is not None:
            fallbacks[reason] = fallbacks.get(reason, 0) + len(group)
        for job in group:
            solids.append(cylinder_between((job['x'], job['y'], job['middle_z']),
                                           (job['x'], job['y'], job['base_z']), job['run_r']))
            pillars.append((job['x'], job['y'], job['base_z'], job['run_r']))
            feet.append((job['x'], job['y']))
            foot_radii.append(job['run_r'])
            independent += 1

    for members in clusters:
        group = [jobs[i] for i in members]
        if len(group) < 2:
            keep_independent(group, None)    # nothing to cluster with
            continue
        tx, ty = float(np.mean([job['x'] for job in group])), float(np.mean([job['y'] for job in group]))
        # Leave enough rise for every branch to meet the configured angle.
        trunk_top = min(job['base_z'] - math.hypot(job['x'] - tx, job['y'] - ty)
                        * branch_tangent for job in group)
        branch_r = max(job['run_r'] for job in group)
        # support.trunk_diameter_mm, never thinner than the branches it carries.
        run_r = max(trunk_setting_r, branch_r)
        reason = trunk_blocked(tx, ty, trunk_top, run_r)
        if reason is None:
            for job in group:
                if not _brace_clear(field, (tx, ty, trunk_top),
                                    (job['x'], job['y'], job['base_z']),
                                    job['run_r'], clearance_mm, cancel):
                    reason = 'branch_hits_model'
                    break
        tree_segments = [((tx, ty, 0.0), (tx, ty, trunk_top), run_r)] + [
            ((tx, ty, trunk_top), (job['x'], job['y'], job['base_z']), job['run_r'])
            for job in group]
        if reason is None and tree_hits(tree_segments, set(members)):
            reason = 'hits_support'
        if reason is not None:
            # Say when only the thicker trunk was in the way, so the report
            # points at trunk_diameter_mm rather than at the geometry.
            if run_r > branch_r + 1e-12 and reason in ('trunk_too_short', 'trunk_hits_model',
                                                       'hits_support'):
                thin = [((tx, ty, 0.0), (tx, ty, trunk_top), branch_r)] + tree_segments[1:]
                if (trunk_blocked(tx, ty, trunk_top, branch_r) is None
                        and not tree_hits(thin, set(members))
                        and all(_brace_clear(field, (tx, ty, trunk_top),
                                             (job['x'], job['y'], job['base_z']),
                                             job['run_r'], clearance_mm, cancel) for job in group)):
                    reason = 'trunk_diameter'
                    trunk_limited += 1
            keep_independent(group, reason)
            continue
        accepted.extend(tree_segments)
        solids.append(cylinder_between((tx, ty, 0.0), (tx, ty, trunk_top), run_r))
        pillars.append((tx, ty, trunk_top, run_r))
        feet.append((tx, ty))
        foot_radii.append(run_r)
        from .support_segments import elbow_sphere
        solids.append(elbow_sphere((tx, ty, trunk_top), run_r))
        for job in group:
            if math.hypot(job['x'] - tx, job['y'] - ty) > 1e-9:
                solids.append(cylinder_between((tx, ty, trunk_top),
                                               (job['x'], job['y'], job['base_z']), job['run_r']))
            elif job['base_z'] - trunk_top > 1e-9:
                solids.append(cylinder_between((tx, ty, trunk_top),
                                               (tx, ty, job['base_z']), job['run_r']))
        from .support_segments import shoulder_joint
        for job in group:
            solids.append(shoulder_joint((job['x'], job['y'], job['base_z']), job['run_r'],
                job.get('tip_radius', min(job['run_r'], float(support['contact_diameter_mm']) / 2)),
                job.get('tip_span', float(support['tip_length_mm']))))
        if graph is not None:
            old_feet = {f"foot{job['order']}" for job in group}
            graph.nodes[:] = [node for node in graph.nodes if node.id not in old_feet]
            graph.edges[:] = [edge for edge in graph.edges if edge.start not in old_feet]
            foot_id, joint_id = f'tree_foot{trunks}', f'tree_joint{trunks}'
            graph.nodes.extend([SupportNode(foot_id, [tx, ty, 0.0], 'foot'),
                                SupportNode(joint_id, [tx, ty, trunk_top], 'junction')])
            graph.edges.append(SupportEdge(foot_id, joint_id, run_r, 'tree_trunk'))
            for job in group:
                graph.edges.append(SupportEdge(joint_id, f"joint{job['order']}",
                                               job['run_r'], 'tree_branch'))
        trunks += 1
        contacts_in_trees += len(group)
    return {'enabled': True, 'clusters': len(clusters), 'trunks': trunks,
            'contacts_in_trees': contacts_in_trees, 'kept_independent': independent,
            'trunk_diameter_mm': 2 * trunk_setting_r,
            'trunk_basis': 'max(trunk_diameter_mm, the thickest branch diameter) per tree',
            'fallbacks': dict(sorted(fallbacks.items())),
            'fallback_basis': ('contacts kept on independent pillars, by why their cluster did not '
                               'become a tree; trunk_diameter means a trunk as thick as its '
                               'branches would have fitted'),
            'trunk_limited_clusters': trunk_limited}


def unbraced_lengths(graph):
    """Longest run of each vertical pillar between brace joints, foot and top.

    A pillar's buckling risk grows with the square of its unsupported length
    over its diameter, so the worst run, and that run over the pillar's
    diameter (its slenderness), say how well a plate is braced. A pillar is a
    chain of vertical edges joined end to end at one XY position; one that
    stands on the model is reported apart, because bracing only grounds a
    model pillar through its own bottom connector when
    support.brace_model_pillars is enabled, never through the plate.
    """
    positions = {node.id: np.asarray(node.position_mm, dtype=float) for node in graph.nodes}
    kinds = {node.id: node.kind for node in graph.nodes}
    parent = {}

    def find(name):
        while parent.setdefault(name, name) != name:
            parent[name] = parent[parent[name]]
            name = parent[name]
        return name

    vertical = []
    for edge in graph.edges:
        if edge.kind not in ('vertical', 'branched', 'tree_trunk', 'bottom', 'model_anchor'):
            continue
        a, b = positions.get(edge.start), positions.get(edge.end)
        if a is None or b is None or np.hypot(*(a[:2] - b[:2])) > 1e-6 or abs(a[2] - b[2]) < 1e-9:
            continue
        vertical.append(edge)
        parent[find(edge.start)] = find(edge.end)
    chains = {}
    for edge in vertical:
        chain = chains.setdefault(find(edge.start), {'z': [], 'braced': set(), 'radius': 0.0,
                                                     'anchored': False})
        chain['radius'] = max(chain['radius'], float(edge.radius_mm))
        chain['anchored'] |= edge.kind in ('bottom', 'model_anchor')
        for name in (edge.start, edge.end):
            chain['z'].append(float(positions[name][2]))
            if kinds[name] == 'brace_junction':
                chain['braced'].add(round(float(positions[name][2]), 6))
    result = {'basis': 'longest vertical run between brace joints, the foot and the top of each '
                       'pillar; pillars standing on the model are braced only when '
                       'support.brace_model_pillars is enabled'}
    for label, anchored in (('plate', False), ('model', True)):
        runs = []
        for chain in chains.values():
            if chain['anchored'] != anchored:
                continue
            stops = sorted({min(chain['z']), max(chain['z']), *chain['braced']})
            gap = max(upper - lower for lower, upper in zip(stops, stops[1:]))
            runs.append((gap, gap / (2 * chain['radius']), bool(chain['braced'])))
        if not runs:
            result[label] = {'pillars': 0}
            continue
        gaps = np.array([run[0] for run in runs])
        ratios = np.array([run[1] for run in runs])
        result[label] = {'pillars': len(runs), 'braced_pillars': int(sum(run[2] for run in runs)),
                         'max_mm': round(float(gaps.max()), 3),
                         'median_mm': round(float(np.median(gaps)), 3),
                         'max_slenderness': round(float(ratios.max()), 2)}
    return result


def brace_geometry(settings, pillar_radius):
    """Vertical shoulder-to-shoulder interval and maximum actual branch length."""
    del pillar_radius
    support = settings['support']
    return float(support['brace_spacing_mm']), float(support['brace_max_length_mm'])


#: Contact diameter of a fine tip. Smaller than any default contact, so a fine
#: tip is a real reduction; the tip length drops to ``min_tip_length_mm``.
FINE_TIP_CONTACT_MM = 0.25


def fine_tip_parameters(settings):
    """Per-contact overrides that make the smallest tip the settings allow.

    A break-point ball has to fit inside the tip and penetration, so with one
    set it shrinks to fit the shorter tip, and never below the contact.
    """
    support = settings['support']
    tip = float(support['min_tip_length_mm'])
    contact = min(float(support['contact_diameter_mm']), FINE_TIP_CONTACT_MM)
    result = {'tip_length_mm': tip, 'contact_diameter_mm': contact}
    ball = float(support['break_point_diameter_mm'])
    if ball:
        fits = tip + float(support['penetration_mm'])
        result['break_point_diameter_mm'] = max(contact, min(ball, fits))
    return result


def plan_supports(triangles, bounds, settings, *, field=None, budget=None, cancel=None,
                  progress=no_progress, extra_contacts=(), removed_contacts=(),
                  branch_attempts=8, max_diagnostics=256, contact_parameters=(),
                  paint=None, object_groups=None, keepouts=None, correction_contacts=(),
                  planner_out=None, island_screen=None):
    """Detect, route and size supports. Returns ``(SupportPlan, raft_or_None)``.

    ``keepouts`` is a :class:`~voxelmill.keepout.KeepOuts`; painted blockers
    also keep model anchors out of their marks. ``correction_contacts`` are the
    members of ``extra_contacts`` that island correction added, which a removed
    contact or a blocked region can veto (the rest are the user's own).
    ``planner_out``, a list, receives an :class:`IncrementalPlanner` that adds
    island contacts to this plan later without routing the rest again; the
    plan itself is the same either way.

    ``island_screen`` (``island_guard.IslandScreen``) applies
    ``island_handling`` to island births: truncate-class islands get no
    contact (``islands_truncated``) and keepout islands take their decision's
    tip. When None, the screen the island guard published for the routing it
    is running (:func:`island_screen_scope`) is used, so a caller's ``replan``
    needs no change; with neither, births are screened as before.
    """
    if island_screen is None:
        island_screen = _ISLAND_SCREEN.get()
    plan, raft, planner = _plan_supports(
        triangles, bounds, settings, field=field, budget=budget, cancel=cancel, progress=progress,
        extra_contacts=extra_contacts, removed_contacts=removed_contacts,
        branch_attempts=branch_attempts, max_diagnostics=max_diagnostics,
        contact_parameters=contact_parameters, paint=paint, object_groups=object_groups,
        keepouts=keepouts, correction_contacts=correction_contacts,
        track=planner_out is not None, island_screen=island_screen)
    if planner_out is not None:
        planner_out.append(planner)
    return plan, raft


def _plan_supports(triangles, bounds, settings, *, field=None, budget=None, cancel=None,
                   progress=no_progress, extra_contacts=(), removed_contacts=(),
                   branch_attempts=8, max_diagnostics=256, contact_parameters=(),
                   paint=None, object_groups=None, keepouts=None, correction_contacts=(),
                   track=False, island_screen=None):
    cancel = cancel or CancellationToken()
    budget = budget or ResourceBudget(**settings['resources'])
    if field is None:
        field = build_column_field(triangles, bounds, settings, budget=budget, cancel=cancel,
                                   progress=progress)
    context = {} if track else None
    contacts, selection = select_contacts(triangles, field, settings, cancel=cancel, progress=progress,
                                          extra_contacts=extra_contacts,
                                          removed_contacts=removed_contacts, paint=paint,
                                          object_groups=object_groups, keepouts=keepouts,
                                          correction_contacts=correction_contacts, context=context,
                                          island_screen=island_screen)
    records = list(contact_parameters)
    extra_records = selection.pop('object_contact_parameters', []) or []
    selection['object_override_contacts'] = len(extra_records)
    fine = fine_tip_parameters(settings)
    if fine:
        extra_records = list(extra_records) + [
            {'position_mm': list(point), 'parameters': dict(fine)}
            for point in selection.get('fine_tip_contacts') or ()]
    if extra_records:
        seen = {contact_key(row['position_mm']) for row in records}
        merged = list(records)
        for row in extra_records:
            key = contact_key(row['position_mm'])
            if key not in seen:
                merged.append(row)
                seen.add(key)
        records = normalize_contact_parameters(merged, settings)
    # A painted blocker keeps a model anchor off its marks as well as a contact.
    anchor_blocks = keepouts
    marks = normalize_paint(paint)['blocked']
    if marks:
        from .keepout import KeepOuts
        anchor_blocks = KeepOuts.from_marks(
            marks, float(settings['support']['spacing_mm']) / 2).merged(keepouts)
    options = dict(cancel=cancel, branch_attempts=branch_attempts, max_diagnostics=max_diagnostics,
                   contact_parameters=records,
                   density_exempt=selection.get('density_exempt_positions') or (),
                   keepouts=anchor_blocks,
                   anchor_override=selection.pop('_override_anchors', None) or ())
    if track:
        router = SupportRouter(contacts, field, settings, track=True, **options)
        router.route_all()
        plan, raft = router.finish()
    else:
        plan, raft = route_contacts(contacts, field, settings, **options)
    plan.metrics.update(selection)
    protected = [tuple(point) for point in extra_contacts]
    protected.extend((*island['position_mm'], island['z_mm']) for island in field.islands)
    if settings['support']['drop_attached_unroutable']:
        apply_attached_unroutable_drops(plan, triangles, settings, protected=protected,
                                        slack_mm=math.hypot(field.grid.dx, field.grid.dy),
                                        cancel=cancel)
    planner = None
    if track:
        # Contacts a full routing places before any new island contact.
        senior = {contact_key((*island['position_mm'], island['z_mm'])) for island in field.islands}
        senior.update(contact_key(point) for point in correction_contacts)
        context.update({'triangles': triangles, 'field': field, 'settings': settings,
                        'cancel': cancel, 'keepouts': keepouts, 'selection': selection,
                        'protected': protected, 'senior': senior})
        planner = IncrementalPlanner(router, context)
    return plan, raft, planner


class IncrementalPlanner:
    """Adds island contacts to a routed plate (``support.island_incremental``, VM-140).

    Each call screens the new contacts as contact selection screens island
    contacts (a removed contact or a blocked region may veto them), routes
    them into the plate with :meth:`SupportRouter.add_contacts`, and builds
    the plan again from the routed state: trees, braces, base and report.
    Supports the new contacts leave alone keep their routes.
    """

    def __init__(self, router, context):
        self.router = router
        self.context = context
        self.last_report = {}

    def extend(self, points, defer_bracing=None):
        """``(plan, raft, report)`` with ``points`` added as island contacts.

        ``defer_bracing`` (default ``support.island_defer_bracing``) leaves the
        cross braces out of the returned plan, which an island scan does not
        need: braces keep clear of the model and touch only supports. The
        report then carries ``bracing_deferred`` and :meth:`finish_bracing`
        returns the braced plan of the same routed state (VM-143).
        """
        context = self.context
        settings, selection = context['settings'], context['selection']
        support = settings['support']
        births = [(np.asarray(point, dtype=float), 'correction', None) for point in points]
        accepted, screened = _screen_island_births(
            births, context['pixel_area_mm2'], context['removed'], context['removal_radius_mm'],
            context['paint'], context['spacing_mm'], context['keepouts'],
            support.get('island_policy_in_blocked', 'support'),
            screen=context.get('island_screen'), pitch_mm=context.get('field_pitch_mm'))
        screened.pop('_protected', None)
        override_anchors = screened.pop('_override_anchors', None) or ()
        for key in ('islands_left_by_removal', 'islands_in_blocked', 'islands_skipped_in_blocked',
                    'fine_tip_contacts', 'islands_truncated'):
            if key in screened:
                selection[key] = list(selection.get(key) or []) + list(screened[key])
        accepted = [tuple(float(v) for v in point) for point in accepted]
        fine_points = [tuple(point) for point in screened['fine_tip_contacts']]
        keepouts = context['keepouts']
        if keepouts and accepted:
            known = {contact_key(point) for point in fine_points}
            for point, fine_only in zip(accepted, keepouts.fine_tip_only(np.asarray(accepted))):
                if fine_only and contact_key(point) not in known:
                    fine_points.append(point)
                    selection['fine_tip_contacts'].append([float(v) for v in point])
        fine = fine_tip_parameters(settings)
        parameters = ([{'position_mm': list(point), 'parameters': dict(fine)} for point in fine_points]
                      if fine else [])
        selection['density_exempt_positions'] = (list(selection.get('density_exempt_positions') or [])
                                                 + [list(point) for point in accepted])
        report = self.router.add_contacts(accepted, parameters=parameters, senior=context['senior'],
                                          anchor_override=override_anchors)
        context['senior'] = context['senior'] | {contact_key(point) for point in accepted}
        report['vetoed'] = len(points) - len(accepted)
        problems = self.router.check()
        report['consistent'] = not problems
        if problems:
            report['problems'] = problems
        if defer_bracing is None:
            defer_bracing = bool(support.get('island_defer_bracing', True))
        defer_bracing = bool(defer_bracing and support['auto_bracing'])
        context['protected'] = list(context['protected']) + accepted
        if defer_bracing:
            report['bracing_deferred'] = True
        plan, raft = self._package(report, brace=not defer_bracing)
        if defer_bracing:
            # The island loop takes this callable out of the report (it is not
            # data) and calls it once, when no more contacts will be added.
            report['_finish_bracing'] = self.finish_bracing
        return plan, raft, report

    def finish_bracing(self):
        """``(plan, raft)`` for the routed state with its cross braces, packaged as ``extend`` does."""
        self.last_report['bracing_deferred'] = False
        return self._package(self.last_report, brace=True)

    def _package(self, report, *, brace):
        """Finish the routed state and attach what an island pass reports."""
        context = self.context
        settings, field, selection = context['settings'], context['field'], context['selection']
        support = settings['support']
        self.last_report = report
        plan, raft = self.router.finish(brace)
        selection.update(contact_coverage(context['samples'], np.asarray(
            self.router.contact_points(), dtype=float).reshape(-1, 3), settings,
            context['downward_area_mm2'], removed=context['removed'],
            removal_radius_mm=context['removal_radius_mm']))
        plan.metrics.update(copy.deepcopy(selection))
        if support['drop_attached_unroutable']:
            apply_attached_unroutable_drops(plan, context['triangles'], settings,
                                            protected=context['protected'],
                                            slack_mm=math.hypot(field.grid.dx, field.grid.dy),
                                            cancel=context['cancel'])
        plan.metrics['island_incremental'] = report
        return plan, raft


def attached_reach_mm(settings):
    """How close material one layer below must be for a contact to count as attached.

    Within a pillar's radius plus clearance of a wall no pillar can be routed
    anyway, and the overhang there cantilevers less than a pillar's width from
    material that is already printed.
    """
    support = settings['support']
    pillar = float(support['pillar_diameter_mm']) / 2
    tip_base = float(support.get('tip_base_diameter_mm') or 0.0) / 2
    return max(pillar, tip_base) + float(support['support_clearance_mm'])


def attached_below(triangles, contacts, settings, *, cancel=None, slack_mm=0.0):
    """Printer-pitch occupancy one layer below each contact, within ``attached_reach_mm``.

    The router uses a coarser analysis grid, so a sample on a near-vertical wall
    can sit just outside the occupied cell and still rest on material that the
    layer analysis will treat as connected, and a sample beside a wall has no
    room for a pillar. This asks on the printer lattice ``raster_connectivity``
    uses. Measurement, then a drop decision in
    ``apply_attached_unroutable_drops``; it does not emit geometry.
    ``slack_mm`` widens the reach by the routing grid's cell, whose clearance
    tests block that much earlier than the exact distance.
    """
    from . import _native

    cancel = cancel or CancellationToken()
    contacts = np.asarray(list(contacts), dtype=float).reshape(-1, 3)
    height = float(settings['process']['layer_height_mm'])
    if not len(contacts):
        return []
    from .geometry import triangle_bounds
    bounds = triangle_bounds(np.asarray(triangles))
    grid = RasterGrid.for_bounds(bounds, settings, crop=True)
    order = sorted(range(len(contacts)), key=lambda i: contacts[i][2])
    raster = _native.Rasterizer(np.asarray(triangles, dtype=np.float32), cancel.check)
    reach = attached_reach_mm(settings) + float(slack_mm)
    reach_cols = max(1, int(math.ceil(reach / grid.dx)) + 1)
    reach_rows = max(1, int(math.ceil(reach / grid.dy)) + 1)
    results = [None] * len(contacts)
    cache_index, cache_mask = None, None
    for position in order:
        cancel.check()
        x, y, z = (float(v) for v in contacts[position])
        index = max(0, int(math.floor(z / height)))
        below = index - 1
        if below < 0:
            results[position] = False
            continue
        if cache_index != below:
            cache_mask = raster.slice((below + 0.5) * height, grid.width, grid.height,
                                      grid.x0, grid.y0, grid.dx, grid.dy,
                                      cancel.check, 'nonzero')['mask']
            cache_index = below
        col = int(math.floor((x - grid.x0) / grid.dx))
        row = int(math.floor((y - grid.y0) / grid.dy))
        if not (0 <= row < grid.height and 0 <= col < grid.width):
            results[position] = False
            continue
        r0, r1 = max(0, row - reach_rows), min(grid.height, row + reach_rows + 1)
        c0, c1 = max(0, col - reach_cols), min(grid.width, col + reach_cols + 1)
        window = cache_mask[r0:r1, c0:c1] != 0
        if window.any():
            rows, cols = np.nonzero(window)
            px = grid.x0 + (cols + c0 + .5) * grid.dx
            py = grid.y0 + (rows + r0 + .5) * grid.dy
            # One pixel of slack keeps the historical 3x3 neighbourhood inside.
            limit = reach + math.hypot(grid.dx, grid.dy)
            results[position] = bool(np.any((px - x) ** 2 + (py - y) ** 2 <= limit * limit))
        else:
            results[position] = False
    return results


def apply_attached_unroutable_drops(plan, triangles, settings, *, protected=(), cancel=None,
                                    slack_mm=0.0):
    """Reclassify unroutable contacts that already rest on printed material.

    Island births and manual/correction contacts in ``protected`` stay failed.
    True free overhangs stay failed. Coverage is left against the original
    selection so attached wall samples do not become uncovered by the drop.
    """
    positions = list(plan.metrics.get('unroutable_positions') or [])
    if not positions:
        plan.metrics['contacts_dropped_attached'] = 0
        return plan
    protected_keys = {contact_key(point) for point in protected}
    attached = attached_below(triangles, positions, settings, cancel=cancel, slack_mm=slack_mm)
    dropped_keys = set()
    kept = []
    for point, is_attached in zip(positions, attached):
        key = contact_key(point)
        if is_attached and key not in protected_keys:
            dropped_keys.add(key)
        else:
            kept.append(point)
    if not dropped_keys:
        plan.metrics['contacts_dropped_attached'] = 0
        return plan
    plan.metrics['unroutable_positions'] = kept
    plan.metrics['contacts_failed'] = int(plan.metrics.get('contacts_failed', 0)) - len(dropped_keys)
    plan.metrics['contacts_dropped_attached'] = len(dropped_keys)
    rewritten = []
    for diagnostic in plan.diagnostics:
        if (diagnostic.code == 'support_unroutable'
                and contact_key(diagnostic.position_mm) in dropped_keys):
            rewritten.append(Diagnostic(
                'support_dropped_attached',
                'Unroutable contact already has material one printer layer below; no pillar emitted',
                severity='warning', position_mm=list(diagnostic.position_mm),
                details={'basis': 'printer-pitch material one layer below within the attach reach',
                         'attach_reach_mm': attached_reach_mm(settings),
                         'reason': 'near-vertical or already-attached surface'}))
        else:
            rewritten.append(diagnostic)
    for key in dropped_keys:
        if not any(d.code == 'support_dropped_attached' and contact_key(d.position_mm) == key
                   for d in rewritten):
            rewritten.append(Diagnostic(
                'support_dropped_attached',
                'Unroutable contact already has material one printer layer below; no pillar emitted',
                severity='warning', position_mm=list(key),
                details={'basis': 'printer-pitch material one layer below within the attach reach',
                         'attach_reach_mm': attached_reach_mm(settings)}))
    plan.diagnostics[:] = rewritten
    plan.graph.diagnostics = [d.__dict__ for d in plan.diagnostics]
    return plan


def _brace_clear(field, start, end, radius, clearance, cancel=None, exclude=None):
    """Conservative capsule clearance against occupied column-grid cells.

    Examine every XY cell intersecting the strut plus clearance and every Z
    layer its section spans. This uses the existing analysis lattice, whose
    sub-grid limitations remain; it is not a mechanical strength proof.
    ``exclude`` is an optional list of ``(center, radius)`` spheres for the
    intended tip/anchor volumes, so a real contact is not rejected.
    """
    reach = float(radius) + float(clearance)
    cancel = cancel or CancellationToken()
    cancel.check()
    grid = field.grid
    start = np.asarray(start, dtype=float)
    end = np.asarray(end, dtype=float)
    x0, x1 = min(start[0], end[0]) - reach, max(start[0], end[0]) + reach
    y0, y1 = min(start[1], end[1]) - reach, max(start[1], end[1]) + reach
    c0 = max(0, int(math.floor((x0 - grid.x0) / grid.dx)))
    c1 = min(grid.width, int(math.ceil((x1 - grid.x0) / grid.dx)))
    r0 = max(0, int(math.floor((y0 - grid.y0) / grid.dy)))
    r1 = min(grid.height, int(math.ceil((y1 - grid.y0) / grid.dy)))
    if c1 <= c0 or r1 <= r0:
        return True
    rows, cols = np.meshgrid(np.arange(r0, r1), np.arange(c0, c1), indexing='ij')
    rows, cols = rows.ravel(), cols.ravel()
    px = grid.x0 + (cols + .5) * grid.dx
    py = grid.y0 + (rows + .5) * grid.dy
    direction = end[:2] - start[:2]
    length2 = float(direction @ direction)
    allowance = reach + math.hypot(grid.dx, grid.dy) / 2
    pad = np.full(len(px), reach)
    if length2 <= 1e-20:
        lateral = np.hypot(px - start[0], py - start[1])
        keep = lateral <= allowance
        t0 = np.zeros(len(px))
        t1 = np.ones(len(px))
        # A vertical capsule's end caps reach only sqrt(r^2 - d^2) past its
        # ends at lateral distance d; padding every cell by the full radius
        # made a shaft standing on a surface collide with that surface.
        nearest = np.maximum(0.0, lateral - math.hypot(grid.dx, grid.dy) / 2)
        pad = np.sqrt(np.maximum(0.0, reach ** 2 - np.minimum(nearest, reach) ** 2))
    else:
        t = ((px - start[0]) * direction[0] + (py - start[1]) * direction[1]) / length2
        distance2 = (px - (start[0] + t * direction[0])) ** 2 + (py - (start[1] + t * direction[1])) ** 2
        keep = distance2 <= allowance ** 2
        span = np.sqrt(np.maximum(0.0, allowance ** 2 - distance2) / length2)
        t0, t1 = np.maximum(0.0, t - span), np.minimum(1.0, t + span)
        keep &= t0 <= t1
    if not keep.any():
        return True
    rows, cols, px, py, t0, t1 = rows[keep], cols[keep], px[keep], py[keep], t0[keep], t1[keep]
    pad = pad[keep]
    z_a = start[2] + t0 * (end[2] - start[2])
    z_b = start[2] + t1 * (end[2] - start[2])
    z_lo, z_hi = np.minimum(z_a, z_b) - pad, np.maximum(z_a, z_b) + pad
    # Every cell whose runs meet the swept Z range, ignoring exclusions: the
    # common case is none, and then nothing below needs a Python loop.
    lo_q = np.maximum(0, np.floor((z_lo - field.z0) / field.dz).astype(np.int64))
    hi_q = np.floor((z_hi - field.z0) / field.dz).astype(np.int64) + 1
    columns = rows * grid.width + cols
    first, stop = field.ptr[columns].astype(np.int64), field.ptr[columns + 1].astype(np.int64)
    counts = stop - first
    hit = np.zeros(len(columns), dtype=bool)
    live = (hi_q > lo_q) & (counts > 0)
    for step in range(int(counts[live].max()) if live.any() else 0):
        index = first + step
        valid = live & (index < stop)
        safe = np.where(valid, index, 0)
        hit |= valid & (field.lo[safe] < hi_q) & (field.hi[safe] > lo_q)
    if not hit.any():
        return True
    if not exclude:
        return False
    for position in np.flatnonzero(hit):
        cancel.check()
        for part_lo, part_hi in _outside_exclude(px[position], py[position], z_lo[position],
                                                 z_hi[position], exclude):
            lo = max(0, field.layer_of(part_lo))
            hi = field.layer_of(part_hi) + 1
            if hi > lo and field.blocked(int(columns[position]), lo, hi):
                return False
    return True


def _outside_exclude(x, y, z_lo, z_hi, exclude):
    """Parts of ``[z_lo, z_hi]`` in column ``(x, y)`` outside every exclusion sphere.

    Each sphere removes only its own chord through the column, so material
    below or above an intended tip is still seen by the shaft passing it.
    """
    spans = [(z_lo, z_hi)]
    for center, radius in exclude or ():
        dx, dy = x - float(center[0]), y - float(center[1])
        half2 = float(radius) ** 2 - dx * dx - dy * dy
        if half2 < 0:
            continue
        half = math.sqrt(half2)
        cut_lo, cut_hi = float(center[2]) - half, float(center[2]) + half
        kept = []
        for lo, hi in spans:
            if cut_hi <= lo or cut_lo >= hi:
                kept.append((lo, hi))
                continue
            if lo < cut_lo:
                kept.append((lo, cut_lo))
            if cut_hi < hi:
                kept.append((cut_hi, hi))
        spans = kept
        if not spans:
            break
    return spans


def _leaves_tip_clear(field, base, end, radius, clearance, cancel=None):
    """Whether a shaft leaving a tip base for ``end`` keeps its clearance.

    The first segment of a plate route starts at the contact's own tip
    base. Material near that base is the tip's own business: the base
    junction is there in any route. The segment passes when every material
    cell within ``radius + clearance`` of its axis (plus half a cell
    diagonal, as :func:`_brace_clear` pads) is no closer to the axis than to
    the tip base. So the shaft may leave a wall the tip stands beside but
    may not approach anything the tip base does not already touch. No
    exclusion column applies here: a shelf under the base or a wall the
    segment turns toward counts in full (VM-139).
    """
    if cancel is not None:
        cancel.check()
    grid = field.grid
    base = np.asarray(base, dtype=float)
    end = np.asarray(end, dtype=float)
    allowance = float(radius) + float(clearance) + math.hypot(grid.dx, grid.dy) / 2
    low = np.minimum(base, end) - allowance
    high = np.maximum(base, end) + allowance
    c0 = max(0, int(math.floor((low[0] - grid.x0) / grid.dx)))
    c1 = min(grid.width, int(math.ceil((high[0] - grid.x0) / grid.dx)))
    r0 = max(0, int(math.floor((low[1] - grid.y0) / grid.dy)))
    r1 = min(grid.height, int(math.ceil((high[1] - grid.y0) / grid.dy)))
    if c1 <= c0 or r1 <= r0:
        return True
    rows, cols = np.meshgrid(np.arange(r0, r1), np.arange(c0, c1), indexing='ij')
    columns = (rows * grid.width + cols).ravel()
    px = (grid.x0 + (cols.ravel() + .5) * grid.dx)
    py = (grid.y0 + (rows.ravel() + .5) * grid.dy)
    k_low = max(0, field.layer_of(low[2]))
    k_high = field.layer_of(high[2]) + 1
    first = field.ptr[columns].astype(np.int64)
    counts = field.ptr[columns + 1].astype(np.int64) - first
    owner, k_from, k_to = [], [], []
    for step in range(int(counts.max()) if len(counts) else 0):
        valid = step < counts
        index = np.where(valid, first + step, 0)
        lo = np.maximum(field.lo[index].astype(np.int64), k_low)
        hi = np.minimum(field.hi[index].astype(np.int64), k_high)
        keep = valid & (hi > lo)
        owner.append(np.flatnonzero(keep))
        k_from.append(lo[keep])
        k_to.append(hi[keep])
    if not owner:
        return True
    owner, k_from, k_to = np.concatenate(owner), np.concatenate(k_from), np.concatenate(k_to)
    if not len(owner):
        return True
    lengths = k_to - k_from
    which = np.repeat(owner, lengths)
    layers = np.repeat(k_from - np.cumsum(lengths) + lengths, lengths) + np.arange(int(lengths.sum()))
    points = np.stack((px[which], py[which], field.z0 + (layers + .5) * field.dz), axis=1)
    axis = end - base
    length2 = float(axis @ axis)
    t = (np.zeros(len(points)) if length2 <= 1e-20
         else np.clip(((points - base) @ axis) / length2, 0.0, 1.0))
    to_axis = np.linalg.norm(points - (base + t[:, None] * axis), axis=1)
    to_base = np.linalg.norm(points - base, axis=1)
    return not bool(((to_axis < allowance) & (to_axis < to_base - 1e-9)).any())


def _cone_intersections(origin, start, end, tangent=1.0):
    """Points on a segment meeting a cone with rise/run equal to tangent."""
    offset, direction = start - origin, end - start
    # Plain float sums, not `@`: a BLAS dot picks a CPU-specific kernel, and c
    # cancels near the cone, so one ulp there moved a root and a brace end.
    t2 = tangent * tangent
    ox, oy, oz = (float(v) for v in offset)
    dx, dy, dz = (float(v) for v in direction)
    a = t2 * dx * dx + t2 * dy * dy - dz * dz
    b = 2 * (t2 * ox * dx + t2 * oy * dy - oz * dz)
    c = t2 * ox * ox + t2 * oy * oy - oz * oz
    if abs(a) < 1e-12:
        roots = [-c / b] if abs(b) > 1e-12 else ([0., 1.] if abs(c) < 1e-10 else [])
    else:
        discriminant = b * b - 4 * a * c
        if discriminant < -1e-10:
            return []
        root = math.sqrt(max(0., discriminant))
        roots = [(-b - root) / (2 * a), (-b + root) / (2 * a)]
    points = []
    for t in roots:
        if -1e-9 <= t <= 1 + 1e-9:
            point = start + min(1., max(0., t)) * direction
            if origin[2] - point[2] > 1e-6:
                points.append(point)
    return points


def _brace_base_clear(field, bounds, clearance, cancel):
    """Conservatively reject model material in a new base's full envelope."""
    low, high = bounds[0] - clearance, bounds[1] + clearance
    grid = field.grid
    c0 = max(0, int(math.floor((low[0] - grid.x0) / grid.dx)))
    c1 = min(grid.width, int(math.ceil((high[0] - grid.x0) / grid.dx)))
    r0 = max(0, int(math.floor((low[1] - grid.y0) / grid.dy)))
    r1 = min(grid.height, int(math.ceil((high[1] - grid.y0) / grid.dy)))
    z0, z1 = max(0, field.layer_of(low[2])), field.layer_of(high[2]) + 1
    for row in range(r0, r1):
        cancel.check()
        for col in range(c0, c1):
            if field.blocked(row * grid.width + col, z0, z1):
                return False
    return True


def _origin_entry(level, point, owner, low, high, radius):
    """Heap entry for a brace origin: highest level first, then X, Y and owner.

    Pillars on one lattice tie in level and in X or Y, and ordering on the raw
    floats let one ulp of rounding reorder them. The key rounds to 1e-6 mm.
    """
    level, x, y = float(level), float(point[0]), float(point[1])
    key = (round(-level, 6), round(x, 6), round(y, 6), owner)
    return key, -level, x, y, owner, tuple(low), tuple(high), float(radius)


def _brace(pillars, settings, solids, limit=20000, *, field=None, evidence=None,
           cancel=None, graph=None, feet=None, foot_radii=None):
    """Grow configurable grounded branches downward, preserving the primary shafts.

    Only shaft edges reachable from plate feet without passing through a model
    contact are admitted. Every accepted branch joins that grounded network or
    adds a checked plate foot. Origin and destination junctions split graph
    edges, so graph connectivity describes the emitted solids.

    With ``support.brace_model_pillars`` on, a model-anchored pillar's own
    bottom connector also seeds grounding, so its vertical shaft is admitted
    the same way a plate foot admits a plate pillar's shaft; see the comments
    at the shaft-edge filter below for what stays excluded either way.
    """
    import heapq
    support = settings['support']
    cancel = cancel or CancellationToken()
    cancel.check()
    evidence = evidence if evidence is not None else {}
    for key in ('collision_rejected', 'support_collision_rejected', 'bounds_rejected', 'foot_rejected',
                'length_rejected', 'spacing_rejected', 'ungrounded_rejected',
                'no_destination_rejected', 'pattern_rejected', 'duplicate_rejected',
                'examined', 'origins_examined', 'new_feet'):
        evidence.setdefault(key, 0)
    evidence.setdefault('capped', False)
    radius = float(support['pillar_diameter_mm']) / 2
    interval, max_length = brace_geometry(settings, radius)
    if interval <= 0 or max_length <= 0:
        return 0
    max_distance = float(support['brace_max_distance_mm']) or float(support['spacing_mm']) * 1.5
    destination_mode = support['brace_destination']
    pattern = support['brace_pattern']
    quota = support['brace_branches_per_node']
    tangent = math.tan(math.radians(support['brace_angle_deg']))
    azimuth = math.radians(support['brace_azimuth_deg'])
    minimum_height = support['brace_min_height_mm']
    connections = []
    used_rays = {}
    clearance = float(support['support_clearance_mm'])
    foot_envelopes = FootEnvelopeCache(settings, radius)
    build = np.asarray(settings['printer']['build_mm'], dtype=float)
    margin = float(settings['printer']['edge_clearance_mm'])
    lower = np.array([-build[0] / 2 + margin, -build[1] / 2 + margin, 0.])
    upper = np.array([build[0] / 2 - margin, build[1] / 2 - margin, build[2]])
    feet = feet if feet is not None else []
    foot_radii = foot_radii if foot_radii is not None else []
    if graph is None:
        graph = SupportGraph()
        for index, pillar in enumerate(pillars):
            x, y, height = pillar[:3]
            r = pillar[3] if len(pillar) > 3 else radius
            graph.nodes.extend([SupportNode(f'bf{index}', [x, y, 0.], 'foot'),
                                SupportNode(f'bj{index}', [x, y, height], 'junction')])
            graph.edges.append(SupportEdge(f'bf{index}', f'bj{index}', r))
    nodes = {node.id: node for node in graph.nodes}
    # A part contact is never an edge in the grounding walk, even when primary
    # part-to-part routing is enabled. This also excludes disconnected shafts.
    #
    # 'model_anchor' is the kind route_contacts gives the vertical (or angled)
    # shaft of a pillar that anchors on the model, not just its buried bottom
    # connector -- the two share a kind because both come from the same route.
    # brace_model_pillars lets that shaft into the grounding walk too, seeded
    # below from the top of the pillar's own bottom connector rather than from
    # a plate foot. 'small_model' (a whole thin model-to-model pillar) is left
    # excluded unconditionally: its one edge runs directly between a buried
    # 'model_anchor' foot and the top 'contact' node, so admitting it would
    # always mean grounding through a contact -- exactly what this walk must
    # never do, with or without the option. A model pillar with no separate
    # bottom connector (bottom_used == 0) has the same shape for the same
    # reason: its shaft edge starts at the buried 'model_anchor' node itself,
    # which the node-kind filter below excludes regardless of the option.
    admit_model_pillars = bool(support.get('brace_model_pillars', False))
    excluded_shaft_kinds = (('tip', 'bottom', 'small_model') if admit_model_pillars
                            else ('tip', 'bottom', 'small_model', 'model_anchor'))
    shaft_edges = [edge for edge in graph.edges
                   if edge.kind not in excluded_shaft_kinds
                   and nodes[edge.start].kind not in ('contact', 'model_anchor')
                   and nodes[edge.end].kind not in ('contact', 'model_anchor')]
    grounded = {node.id for node in graph.nodes
                if node.kind == 'foot' and abs(node.position_mm[2]) <= 1e-8}
    if admit_model_pillars:
        # 'anchor_junction' is the node route_contacts places at the top of a
        # model pillar's own bottom connector, above its buried foot -- the
        # same role a plate foot plays for a plate-grounded pillar.
        grounded.update(node.id for node in graph.nodes if node.kind == 'anchor_junction')
    remaining = list(shaft_edges)
    admitted = []
    while remaining:
        cancel.check()
        found = [edge for edge in remaining if edge.start in grounded or edge.end in grounded]
        if not found:
            break
        for edge in found:
            grounded.update((edge.start, edge.end))
            admitted.append(edge)
            remaining.remove(edge)
    # Edges kept out of shaft_edges above (model_anchor with the option off,
    # or the node-kind exclusions that always apply) are rejected for being
    # ungrounded by construction; a model_anchor edge admitted into
    # shaft_edges and then into admitted must not also be counted here.
    shaft_edge_ids = {id(edge) for edge in shaft_edges}
    evidence['ungrounded_rejected'] += len(remaining) + sum(
        edge.kind in ('model_anchor', 'small_model') and id(edge) not in shaft_edge_ids
        for edge in graph.edges)
    segments, origins, connected = [], [], {}
    # The two edges of a routed elbow, plate or model, are one primary
    # support. Carry its shoulder schedule and shared-connection interval
    # through that elbow.
    owners = list(range(len(admitted)))
    for index, edge in enumerate(admitted):
        if edge.kind not in ('branched', 'model_anchor', 'vertical'):
            continue
        for previous, other in enumerate(admitted[:index]):
            if other.kind == edge.kind and {edge.start, edge.end} & {other.start, other.end}:
                owners[index] = owners[previous]
                break
    # A neighbour branch hangs from its receiving trunk: its link and post are
    # part of that trunk's structure, so a brace touching them adds no new
    # connection and is not a collision. Collision tests skip such relatives.
    relatives = {}
    node_owners = {}
    for owner, edge in zip(owners, admitted):
        for name in (edge.start, edge.end):
            node_owners.setdefault(name, {}).setdefault(edge.kind == 'branched', set()).add(owner)
    for by_kind in node_owners.values():
        for branch_owner in by_kind.get(True, ()):
            for trunk_owner in by_kind.get(False, ()):
                relatives.setdefault(branch_owner, set()).add(trunk_owner)
                relatives.setdefault(trunk_owner, set()).add(branch_owner)
    shoulders = {}
    for owner, edge in zip(owners, admitted):
        shoulders[owner] = max(shoulders.get(owner, 0.), nodes[edge.start].position_mm[2],
                               nodes[edge.end].position_mm[2])
    # Minimum origin height is measured above each owner's own grounding
    # point, not the absolute plate height. A plate-grounded owner's foot
    # already sits at Z=0, so this reproduces the old plate-relative check
    # exactly. A model-standing owner's foot may sit well above Z=0 (partway
    # up the model), and measuring from the plate there would silently exempt
    # the pillar's whole height from the minimum instead of applying it
    # locally to its own run, which is what "minimum height above the
    # support's own base" is meant to mean.
    owner_floor = {}
    for owner, edge in zip(owners, admitted):
        floor = min(nodes[edge.start].position_mm[2], nodes[edge.end].position_mm[2])
        owner_floor[owner] = min(owner_floor.get(owner, floor), floor)
    for owner, edge in zip(owners, admitted):
        start, end = (np.asarray(nodes[name].position_mm, dtype=float)
                      for name in (edge.start, edge.end))
        if end[2] < start[2]:
            start, end = end, start
        if end[2] - start[2] <= 1e-8:
            continue
        segments.append({'start': start, 'end': end, 'edge': edge, 'owners': {owner}})
        connected.setdefault(owner, [])
        top = shoulders[owner]
        if top - interval >= top:
            raise VoxelMillError('invalid_support', 'Brace spacing is too small to advance the height')
        level = top - max(0, math.ceil((top - end[2] - 1e-8) / interval)) * interval
        if level <= start[2] + 1e-6:
            continue
        point = start + (end - start) * ((level - start[2]) / (end[2] - start[2]))
        heapq.heappush(origins, _origin_entry(level, point, owner, start, end, edge.radius_mm))
    added = 0

    def close_interval(owners, z):
        def same_interval(owner, previous):
            if pattern == 'single':
                return abs(z - previous) < interval - 1e-8
            # Alternating and X patterns share shoulder-derived level bands.
            # Counting an incoming lower end against the next level would
            # suppress every second alternating diagonal.
            band = lambda height: math.floor((shoulders[owner] - height + 1e-8) / interval)
            return band(z) == band(previous)
        return any(sum(any(same_interval(owner, height) for height in previous)
                       for previous in connected.get(owner, ())) >= quota for owner in owners)

    def near_other(start, end, r, skip):
        # A capsule check, not a centreline one: a diagonal or foot stem that
        # passes beside another support fuses with it as surely as one that
        # crosses its axis, and the graph would never record that joint.
        start, end = np.asarray(start, dtype=float), np.asarray(end, dtype=float)
        # Contact tips are not brace segments; a brace must still miss them.
        if field is not None and _hits_tips(field, start, end, r):
            return True
        skip = skip.union(*(relatives.get(owner, ()) for owner in skip))
        others = [segment for segment in segments if not segment['owners'] & skip]
        if not others:
            return False
        low = np.array([segment['start'] for segment in others])
        high = np.array([segment['end'] for segment in others])
        reach = np.array([segment['edge'].radius_mm for segment in others]) + r + clearance
        gaps = segment_distances(np.broadcast_to(start, low.shape), np.broadcast_to(end, low.shape),
                                  low, high)
        return bool(np.any(gaps < reach - 1e-7))

    def attempt():
        cancel.check()
        if evidence['examined'] >= limit:
            evidence['capped'] = True
            return False
        evidence['examined'] += 1
        return True

    def inside(start, end, r):
        # Conservative capsule envelope includes every cylinder vertex.
        return bool(np.all(np.minimum(start, end) - r >= lower - 1e-8)
                    and np.all(np.maximum(start, end) + r <= upper + 1e-8))

    def split(segment, point):
        edge = segment['edge']
        for name in (edge.start, edge.end):
            if np.linalg.norm(point - nodes[name].position_mm) < 1e-7:
                return name
        name = f'brace_joint{len(nodes)}'
        node = SupportNode(name, point.tolist(), 'brace_junction')
        nodes[name] = node
        graph.nodes.append(node)
        graph.edges.remove(edge)
        # Both halves keep the edge's tree id and routing details.
        first = replace(edge, end=name)
        second = replace(edge, start=name)
        graph.edges.extend((first, second))
        segments.pop(next(index for index, item in enumerate(segments) if item is segment))
        for replacement in (first, second):
            segments.append({'start': np.asarray(nodes[replacement.start].position_mm),
                             'end': np.asarray(nodes[replacement.end].position_mm),
                             'edge': replacement, 'owners': segment['owners']})
        return name

    def segment_at(owner, point):
        for segment in segments:
            if owner not in segment['owners'] or segment['edge'].kind == 'brace':
                continue
            a, b = segment['start'], segment['end']
            if abs(np.linalg.norm(point - a) + np.linalg.norm(point - b) - np.linalg.norm(b - a)) < 1e-6:
                return segment
        return None

    def duplicate(owner, target_owners, z, destination_z):
        return any(((owner in first and target_owners & second
                     and abs(z - high) < interval - 1e-8)
                    or (owner in second and target_owners & first
                        and abs(destination_z - high) < interval - 1e-8))
                   for first, second, high in connections)

    def allowed_direction(origin, destination, level):
        if pattern != 'alternating' or state['rescue']:
            return True
        delta = destination[:2] - origin[:2]
        rotated = np.array([math.cos(azimuth), math.sin(azimuth)])
        forward = float(delta @ rotated)
        if abs(forward) < 1e-8:
            forward = float(delta @ np.array([-rotated[1], rotated[0]]))
        return forward * (-1 if level % 2 else 1) > 1e-8

    def reciprocal(origin, destination, owner, target):
        # Paired Xs need two complete, parallel vertical shaft spans. Tree or
        # elbow spans that do not have this geometry are rejected explicitly.
        if target['edge'].kind == 'brace' or len(target['owners']) != 1:
            return None
        target_owner = next(iter(target['owners']))
        high = np.array([*destination[:2], origin[2]])
        low = np.array([*origin[:2], destination[2]])
        for who, a, b in ((owner, origin, low), (target_owner, high, destination)):
            midpoint = (a + b) / 2
            if any(segment_at(who, point) is None for point in (a, midpoint, b)):
                return None
        # A reciprocal diagonal cannot bypass a different grounded shaft.
        distance = float(np.linalg.norm(low - high))
        direction = (low - high) / distance
        for segment in segments:
            if segment['owners'] & {owner, target_owner}:
                continue
            for point in _cone_intersections(high, segment['start'], segment['end'], tangent):
                delta = point - high
                if (np.linalg.norm(delta) < distance - 1e-7
                        and np.linalg.norm(delta / np.linalg.norm(delta) - direction) < 1e-7):
                    return None
        return high, low, target_owner

    # In the rescue pass (below) an origin is tried once, not stepped down its
    # shaft, and neither the alternating direction nor the target's own
    # connection quota may veto it; every clearance check still applies.
    state = {'rescue': False}

    def drain():
        nonlocal added
        while origins:
            cancel.check()
            if evidence['origins_examined'] >= limit:
                evidence['capped'] = True
                return False
            evidence['origins_examined'] += 1
            _, negative_z, x, y, owner, lo_tuple, hi_tuple, shaft_r = heapq.heappop(origins)
            z = -negative_z
            lo, hi = np.asarray(lo_tuple), np.asarray(hi_tuple)
            origin = lo + (hi - lo) * ((z - lo[2]) / (hi[2] - lo[2]))
            next_z = z - interval
            if not state['rescue'] and next_z > lo[2] + 1e-6:
                next_point = lo + (hi - lo) * ((next_z - lo[2]) / (hi[2] - lo[2]))
                heapq.heappush(origins, _origin_entry(next_z, next_point, owner, lo_tuple, hi_tuple, shaft_r))
            if z - owner_floor.get(owner, 0.) < minimum_height - 1e-8:
                continue
            level = round((shoulders[owner] - z) / interval)
            if close_interval({owner}, z):
                evidence['spacing_rejected'] += 1
                continue
            for _ in range(quota):
                if close_interval({owner}, z):
                    break
                strut_r = float(support['brace_diameter_mm']) / 2 or shaft_r * .5
                candidates = []
                ray_key = (owner, tuple(origin))
                previous_rays = used_rays.setdefault(ray_key, [])
                for index, segment in enumerate(segments):
                    if index % 64 == 0:
                        cancel.check()
                    if destination_mode == 'base' or owner in segment['owners']:
                        continue
                    a, b = segment['start'], segment['end']
                    if np.linalg.norm(np.maximum(np.maximum(np.minimum(a[:2], b[:2]) - origin[:2],
                                                           origin[:2] - np.maximum(a[:2], b[:2])), 0)) > max_distance:
                        continue
                    for point in _cone_intersections(origin, a, b, tangent):
                        distance = float(np.linalg.norm(point - origin))
                        if np.linalg.norm(point[:2] - origin[:2]) <= max_distance + 1e-8:
                            candidates.append((distance, index, tuple(point)))
                # Keep the first centerline crossing on each downward ray, even when
                # its spacing interval is occupied: continuing through it would add an
                # unrecorded junction and bypass shared-connection suppression.
                rays = []
                first_candidates = []
                # Neighbours on a lattice tie in distance; rounding to 1e-7 mm
                # keeps an ulp from reordering them, and the index breaks the tie.
                for candidate in sorted(candidates, key=lambda item: (round(item[0], 7), item[1])):
                    delta = np.asarray(candidate[2]) - origin
                    direction = delta / candidate[0]
                    if any(np.linalg.norm(direction - ray) < 1e-7 for ray in rays):
                        continue
                    rays.append(direction)
                    first_candidates.append(candidate)
                accepted = None
                reverse = None
                for distance, index, destination in first_candidates:
                    if not attempt():
                        return False
                    segment = segments[index]
                    destination = np.asarray(destination)
                    if not allowed_direction(origin, destination, level):
                        evidence['pattern_rejected'] += 1
                        continue
                    direction = (destination - origin) / distance
                    if (any(np.linalg.norm(direction - ray) < 1e-7 for ray in previous_rays)
                            or duplicate(owner, segment['owners'], z, destination[2])):
                        evidence['duplicate_rejected'] += 1
                        continue
                    strut_r = (float(support['brace_diameter_mm']) / 2
                               or min(shaft_r, segment['edge'].radius_mm) * .5)
                    if distance > max_length + 1e-8:
                        evidence['length_rejected'] += 1
                        continue
                    if not state['rescue'] and close_interval(segment['owners'], destination[2]):
                        evidence['spacing_rejected'] += 1
                        continue
                    destination = np.asarray(destination)
                    if not inside(origin, destination, strut_r):
                        evidence['bounds_rejected'] += 1
                        continue
                    if field is not None and not _brace_clear(field, origin, destination, strut_r, clearance, cancel):
                        evidence['collision_rejected'] += 1
                        continue
                    if near_other(origin, destination, strut_r, {owner} | segment['owners']):
                        evidence['support_collision_rejected'] += 1
                        continue
                    if pattern == 'x':
                        if not attempt():
                            return False
                        reverse = reciprocal(origin, destination, owner, segment)
                        if reverse is None:
                            evidence['pattern_rejected'] += 1
                            continue
                        high, low, target_owner = reverse
                        if close_interval({target_owner}, high[2]) or close_interval({owner}, low[2]):
                            evidence['spacing_rejected'] += 1
                            continue
                        if not inside(high, low, strut_r):
                            evidence['bounds_rejected'] += 1
                            continue
                        if field is not None and not _brace_clear(field, high, low, strut_r, clearance, cancel):
                            evidence['collision_rejected'] += 1
                            continue
                        if near_other(high, low, strut_r, {owner, target_owner}):
                            evidence['support_collision_rejected'] += 1
                            continue
                    accepted = (destination, segment)
                    break
                if accepted is None and destination_mode != 'supports':
                    reverse = None
                    # A short vertical landing stem keeps the entire diagonal cylinder
                    # above Z=0, including its tilted end disc. It joins the configured
                    # base and is also valid with bare feet (base_type=none).
                    strut_r = float(support['brace_diameter_mm']) / 2 or shaft_r * .5
                    landing_z = strut_r
                    drop = z - landing_z
                    travel = drop / tangent
                    if drop > 1e-6 and math.hypot(travel, drop) <= max_length + 1e-8:
                        for spoke in (0, 8, 4, 12, 2, 10, 6, 14, 1, 9, 5, 13, 3, 11, 7, 15):
                            angle = azimuth + spoke * (2 * math.pi / 16)
                            if not attempt():
                                return False
                            destination = np.array([origin[0] + travel * math.cos(angle),
                                                    origin[1] + travel * math.sin(angle), landing_z])
                            direction = (destination - origin) / np.linalg.norm(destination - origin)
                            if any(np.linalg.norm(direction - ray) < 1e-7 for ray in previous_rays):
                                evidence['duplicate_rejected'] += 1
                                continue
                            if not allowed_direction(origin, destination, level):
                                evidence['pattern_rejected'] += 1
                                continue
                            # Existing intersections already failed their policy or
                            # clearance checks above. A new foot must not pass through
                            # one of them and silently make an extra connection.
                            crossing = False
                            for segment in segments:
                                if owner in segment['owners']:
                                    continue
                                for point in _cone_intersections(origin, segment['start'], segment['end'], tangent):
                                    delta = point - origin
                                    if (np.linalg.norm(delta) < np.linalg.norm(destination - origin) - 1e-7
                                            and np.linalg.norm(delta / np.linalg.norm(delta) - direction) < 1e-7):
                                        crossing = True
                                        break
                                if crossing:
                                    break
                            if crossing:
                                evidence['spacing_rejected'] += 1
                                continue
                            if not inside(origin, destination, strut_r):
                                evidence['bounds_rejected'] += 1
                                continue
                            bottom = np.array([*destination[:2], 0.])
                            bounds = foot_envelopes.bounds(destination[:2], strut_r, cancel)
                            if bounds is not None:
                                if np.any(bounds[0] < lower - 1e-8) or np.any(bounds[1] > upper + 1e-8):
                                    evidence['foot_rejected'] += 1
                                    continue
                                if field is not None and not _brace_base_clear(field, bounds, clearance, cancel):
                                    evidence['foot_rejected'] += 1
                                    continue
                            if field is not None and (not _brace_clear(field, origin, destination, strut_r, clearance, cancel)
                                    or not _brace_clear(field, bottom, destination, strut_r, clearance, cancel)):
                                evidence['collision_rejected'] += 1
                                continue
                            if (near_other(origin, destination, strut_r, {owner})
                                    or near_other(bottom, destination, strut_r, {owner})):
                                evidence['support_collision_rejected'] += 1
                                continue
                            accepted = (destination, None)
                            break
                    elif drop > 1e-6:
                        evidence['length_rejected'] += 1
                if accepted is None:
                    evidence['no_destination_rejected'] += 1
                    break
                destination, target = accepted
                origin_segment = segment_at(owner, origin)
                if origin_segment is None:
                    evidence['ungrounded_rejected'] += 1
                    break
                origin_id = split(origin_segment, origin)
                if target is None:
                    foot_id, destination_id = f'brace_foot{added}', f'brace_landing{added}'
                    bottom = [*destination[:2], 0.]
                    for node in (SupportNode(foot_id, bottom, 'foot'),
                                 SupportNode(destination_id, destination.tolist(), 'brace_junction')):
                        graph.nodes.append(node)
                        nodes[node.id] = node
                    stem = SupportEdge(foot_id, destination_id, strut_r, 'brace_foot')
                    graph.edges.append(stem)
                    solids.append(cylinder_between(bottom, destination, strut_r))
                    feet.append(tuple(destination[:2]))
                    foot_radii.append(strut_r)
                    evidence['new_feet'] += 1
                    owners = {owner}
                    segments.append({'start': np.asarray(bottom), 'end': destination,
                                     'edge': stem, 'owners': owners})
                else:
                    connections.append(({owner}, set(target['owners']), z))
                    destination_id = split(target, destination)
                    owners = {owner} | target['owners']
                    for target_owner in target['owners']:
                        connected[target_owner].append((float(destination[2]),))
                connected[owner].append((z,))
                edge = SupportEdge(origin_id, destination_id, strut_r, 'brace')
                graph.edges.append(edge)
                segments.append({'start': origin, 'end': destination, 'edge': edge, 'owners': owners})
                solids.append(cylinder_between(origin, destination, strut_r))
                previous_rays.append((destination - origin) / np.linalg.norm(destination - origin))
                added += 1
                if reverse is not None:
                    high, low, target_owner = reverse
                    # Both diagonals are checked before changing geometry. The crossing
                    # is a shared graph junction, not two unrecorded overlapping edges.
                    center = (origin + destination) / 2
                    center_id = split(segments[-1], center)
                    high_id = split(segment_at(target_owner, high), high)
                    low_id = split(segment_at(owner, low), low)
                    for first, second in ((high_id, center_id), (center_id, low_id)):
                        cross_edge = SupportEdge(first, second, strut_r, 'brace')
                        graph.edges.append(cross_edge)
                        segments.append({'start': np.asarray(nodes[first].position_mm),
                                         'end': np.asarray(nodes[second].position_mm),
                                         'edge': cross_edge, 'owners': owners})
                    solids.append(cylinder_between(high, low, strut_r))
                    # An X is one connection group per neighbour and interval. Use the
                    # upper endpoints for scheduling both supports consistently.
                    connected[target_owner][-1] = (z, float(destination[2]))
                    connected[owner][-1] = (z, float(low[2]))
                    added += 1
        return True

    if not drain():
        return added
    # A pillar in a dense row can end up with no brace over most of its
    # height: every neighbour already has its one connection per interval
    # from its own origins, and the alternating rule forbids the rest. Retry
    # such a run at its schedule levels with those two rules relaxed. Seen on
    # the bracket, where one pillar stood 25.9 mm unbraced beside neighbours
    # braced every 5 mm.
    state['rescue'] = True
    for owner in sorted(shoulders):
        floor, top = owner_floor.get(owner, 0.), shoulders[owner]
        joints = [height for entry in connected.get(owner, ()) for height in entry]
        stops = sorted({floor, top, *joints})
        for lower_z, upper_z in zip(stops, stops[1:]):
            if upper_z - lower_z <= 2 * interval + 1e-8:
                continue
            level = top - math.ceil((top - upper_z + 1e-8) / interval) * interval
            while level > lower_z + 1e-6:
                if level - floor >= minimum_height - 1e-8:
                    for segment in segments:
                        if owner not in segment['owners'] or segment['edge'].kind in ('brace', 'brace_foot'):
                            continue
                        lo, hi = sorted((segment['start'], segment['end']), key=lambda point: point[2])
                        if lo[2] + 1e-6 < level < hi[2] - 1e-6:
                            point = lo + (hi - lo) * ((level - lo[2]) / (hi[2] - lo[2]))
                            heapq.heappush(origins, _origin_entry(level, point, owner, lo, hi,
                                                                  segment['edge'].radius_mm))
                            break
                level -= interval
    drain()
    return added


#: Unroutable positions listed in the ``incomplete_support_routes`` diagnostic.
INCOMPLETE_EXAMPLES = 16


def _reasons_after_drops(plan):
    """Unroutable counts by reason for the contacts still failed after drops."""
    reasons = {}
    for diagnostic in plan.diagnostics:
        if diagnostic.code == 'support_unroutable':
            reason = (diagnostic.details or {}).get('reason', 'unknown')
            reasons[reason] = reasons.get(reason, 0) + 1
    # Diagnostics are capped; the metric counted every failure before drops.
    failed = int(plan.metrics.get('contacts_failed', 0) or 0)
    listed = sum(reasons.values())
    if failed > listed:
        reasons['not_itemized'] = failed - listed
    return dict(sorted(reasons.items()))


COVERAGE_KEYS = (
    'uncovered_samples', 'uncovered_fraction', 'max_contact_gap_mm', 'coverage_gap_limit_mm',
    'coverage_basis', 'uncovered_area_mm2', 'uncovered_area_explained_by_removals_mm2',
    'uncovered_samples_explained_by_removals', 'removed_contacts', 'removed_contacts_involved',
    'uncovered_regions_total', 'uncovered_regions', 'uncovered_regions_truncated')


def _point_text(point):
    return '(' + ', '.join(f'{float(v) + 0.0:.1f}'.replace('-0.0', '0.0') for v in point) + ')'


def coverage_diagnostic(metrics, *, accepted):
    """The ``support_coverage`` diagnostic, naming where the gaps are and what explains them.

    ``accepted`` is the case where every uncovered sample lies beside a contact
    the user removed: a warning, since the user chose that, with the regions
    and the removals listed so the choice stays visible. Otherwise it is an
    error that lists what the removals do not explain.
    """
    details = {key: metrics.get(key) for key in COVERAGE_KEYS}
    regions = list(metrics.get('uncovered_regions') or [])
    limit = float(metrics.get('coverage_gap_limit_mm') or 0.0)
    area = metrics.get('uncovered_area_mm2')
    fraction = float(metrics.get('uncovered_fraction') or 0.0)
    removed_involved = int(metrics.get('removed_contacts_involved') or 0)
    explained_area = float(metrics.get('uncovered_area_explained_by_removals_mm2') or 0.0)
    if area is None or not regions:
        text = 'Downward faces lie farther from a contact than the configured gap'
        position = None
        if area is None:
            # Evidence stored by 0.7.0 or older (reslice reuses it): it has no
            # region breakdown and cannot tell gaps left by removed contacts
            # from real ones.
            text += ('. This coverage record predates region reporting; run prepare on the '
                     'project (or Compute attachments in the editor and save) to see where the '
                     'gaps are and whether contacts you removed explain them')
    else:
        shown = ', '.join(_point_text(r['centroid_mm']) for r in regions[:3])
        text = (f'{float(area):.1f} mm2 ({fraction * 100:.1f}%) of downward area lies more than '
                f'{limit:.1f} mm from a contact')
        if accepted:
            text += (f'; all of it is next to {removed_involved} contact(s) you removed, at '
                     f'{shown}. Accepted by user removals.')
        else:
            rest = [r for r in regions if not r['explained_by_removals']]
            unexplained = max(float(area) - explained_area, 0.0)
            text += f'; {unexplained:.1f} mm2 of it is not explained by removed contacts'
            if rest:
                text += ', at ' + ', '.join(_point_text(r['centroid_mm']) for r in rest[:3])
            if removed_involved:
                text += f'; the rest ({explained_area:.1f} mm2) is next to {removed_involved} removed contact(s)'
            text += '.'
        position = [float(v) for v in regions[0]['centroid_mm']]
        if not accepted:
            worst = [r for r in regions if not r['explained_by_removals']]
            if worst:
                position = [float(v) for v in worst[0]['centroid_mm']]
    actions = []
    if removed_involved:
        actions.append('restore the removed contacts next to the listed regions')
    actions.extend(['paint an enforcer on the listed regions',
                    f'raise support.max_contact_gap_mm (now {limit:g} mm)',
                    'use the display_model validation profile with validation.min_support_coverage'])
    details['suggested_actions'] = actions
    details['accepted_by_user_removals'] = bool(accepted)
    return Diagnostic('support_coverage', text, severity='warning' if accepted else 'error',
                      position_mm=position, details=details)


def apply_support_validation(report, plan, settings):
    """Carry routing evidence into export decisions, including capped failures.

    Slenderness and brace evidence remain mechanical heuristics. Failed requested
    routes are blockers even if raster overlap happens to connect the whole part.
    """
    report.diagnostics.extend(plan.diagnostics)
    failed = plan.metrics.get('contacts_failed', 0)
    sealed = plan.metrics.get('contacts_in_sealed_cavities', 0)
    report.checks['support_routes'] = 'fail' if failed or sealed else 'pass'
    report.metrics['supports'] = plan.metrics
    if failed or sealed:
        positions = list(plan.metrics.get('unroutable_positions') or [])
        reasons = _reasons_after_drops(plan)
        summary = ', '.join(f'{count} {reason}' for reason, count in
                            sorted(reasons.items(), key=lambda item: (-item[1], item[0])))
        parts = []
        if failed:
            parts.append(f'{failed} contact(s) have no route' + (f' ({summary})' if summary else ''))
        if sealed:
            parts.append(f'{sealed} lie in sealed cavities')
        report.diagnostics.append(Diagnostic(
            'incomplete_support_routes',
            'Some requested contacts could not be routed or removed: ' + '; '.join(parts),
            position_mm=[float(v) for v in positions[0]] if positions else None,
            details={'unroutable': failed, 'sealed': sealed, 'by_reason': reasons,
                     'positions_mm': [[round(float(v), 4) for v in point]
                                      for point in positions[:INCOMPLETE_EXAMPLES]],
                     'positions_truncated': len(positions) > INCOMPLETE_EXAMPLES}))
    slender = any(d.code == 'support_slenderness' for d in plan.diagnostics)
    report.checks['support_slenderness'] = 'warn' if slender else 'pass'
    coverage = plan.metrics.get('coverage', 'not_run')
    report.checks['support_coverage'] = coverage
    if coverage in ('fail', 'warn'):
        report.diagnostics.append(coverage_diagnostic(plan.metrics, accepted=coverage == 'warn'))
    load = plan.metrics.get('anchor_load', 'not_run')
    # A load limit is a geometric share of area, not a strength result, so an
    # exceedance is a warning until the pillar mechanics are calibrated.
    report.checks['support_anchor_load'] = 'warn' if load == 'fail' else load
    if load == 'fail':
        report.diagnostics.append(Diagnostic(
            'support_anchor_load', 'A contact carries more downward area than the configured limit',
            severity='warning',
            details={key: plan.metrics.get(key) for key in (
                'overloaded_contacts', 'max_contact_load_mm2_actual', 'contact_load_limit_mm2')}))
    return report
