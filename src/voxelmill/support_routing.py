"""Multi-segment plate routes on a coarse clearance lattice.

A contact that ended on a model anchor (or unroutable) can often still reach
the plate by a longer path around the model: out from under a dome, past the
rim of a pit. :class:`RouteLattice` builds a coarse 3-D grid of the placed
model from the column field's runs, blocked conservatively (a cell holding any
material at all, dilated by the same cylinder the full-resolution shaft test
sweeps), a count of the supports already routed through each node, and a
cost-to-go table from every node to the plate over the model alone. Bends are
counted only after the lattice path is pulled tight into straight segments,
because a staircase of lattice moves is one line once simplified.

Moves are monotone downward: every one drops at least one cell and keeps at
least the route angle from horizontal, so each segment prints without
support of its own. The lattice only proposes routes. ``route_contacts``
checks every segment at full resolution before it builds one.

The parallel search reads a lattice nobody changes while it runs, so a result
depends only on the contact and the grid, never on the worker count. Commits
and anchor removals then update the support counts in place, one contact at a
time, in contact order.
"""
from __future__ import annotations

from array import array
from concurrent.futures import ThreadPoolExecutor
import heapq
import math
import time

import numpy as np
from scipy import ndimage as ndi

#: Near-model penalty (mm): a move ending at clearance ``c`` costs its length
#: times ``1 + W / c``. Enough to keep a route off a surface it would mark or
#: fuse to, small enough that a short route near the model beats a long one.
NEAR_MODEL_WEIGHT_MM = 0.25
#: Second attempt's cost per direction change, in lattice cells. Used only
#: when the cheapest path still has too many bends once simplified.
BEND_PENALTY_CELLS = 6.0
#: Heuristic inflation. The cost-to-go table counts neither bends nor
#: supports, so an exact A* floods the whole free volume around a corridor
#: that supports block; on a 314-contact hall the re-searches alone took
#: 2.9 M expansions and 286 s before inflation.
SEARCH_WEIGHT = 2.0
BEND_WEIGHT = 2.0
#: How far past the column field, in mm, the lattice reaches for plate.
#: The field already keeps up to 12 mm around the part.
EXTRA_MARGIN_MM = 12.0
#: Cost-to-go offset for plate nodes in the edge-clearance band: reachable,
#: but not a place a foot may stand.
OUTSIDE_LCD = 1.0e6
#: XY border of blocked nodes, as wide as the longest lateral move, so a move
#: never needs a bounds check.
PAD = 4
#: Extra reach, in cells, around a routed support when it is counted on the
#: lattice. A chord between nodes can pass up to a half diagonal closer to a
#: support than any node it is sampled at; without a pad most proposed routes
#: through a field of thin tips failed their full-resolution check. Shafts get
#: less: a full pad closed the 2.1 mm gaps of a 3 mm row of pillars, which a
#: 0.9 mm route with 0.3 mm clearance passes at full resolution.
TIP_PAD_CELLS = 0.75
SHAFT_PAD_CELLS = 0.25
#: Re-searches after a segment fails its full-resolution check, each with the
#: failing segment's nodes blocked.
MAX_RESEARCHES = 3
#: Steps per lattice cell when a straight segment is tested against the grid.
LOS_STEPS_PER_CELL = 2

REASONS = ('blocked_by_model', 'out_of_lcd', 'too_long', 'too_many_bends',
           'collides_supports', 'budget')


def route_angle_deg(support):
    """Minimum route slope from horizontal; 0 follows ``pillar_angle_deg``."""
    angle = float(support.get('min_route_angle_deg', 0) or 0)
    return angle if angle > 0 else float(support['pillar_angle_deg'])


def lcd_bounds(settings):
    """XY box a plate foot may stand in: the build area minus ``edge_clearance_mm``.

    The same box ``_brace`` checks new feet against.
    """
    build = np.asarray(settings['printer']['build_mm'], dtype=float)
    margin = float(settings['printer']['edge_clearance_mm'])
    return (-build[0] / 2 + margin, -build[1] / 2 + margin,
            build[0] / 2 - margin, build[1] / 2 - margin), (build[0] / 2, build[1] / 2)


def lattice_moves(tangent):
    """``(di, dj, dk)`` cell moves, each dropping ``dk >= 1`` at slope ``>= tangent``.

    Sixteen lateral directions (every primitive offset within two cells), each
    at its shallowest legal drop and at twice its reach, plus a vertical step.
    Steeper lines are a staircase of these; simplification straightens them.
    """
    seen, moves = set(), []
    for di in range(-2, 3):
        for dj in range(-2, 3):
            if (di, dj) == (0, 0) or math.gcd(abs(di), abs(dj)) != 1:
                continue
            for scale in (1, 2):
                ldi, ldj = di * scale, dj * scale
                dk = max(1, int(math.ceil(math.hypot(ldi, ldj) * tangent - 1e-9)))
                common = math.gcd(math.gcd(abs(ldi), abs(ldj)), dk)
                key = (ldi // common, ldj // common, dk // common)
                if key not in seen:
                    seen.add(key)
                    moves.append(key)
    moves.append((0, 0, 1))
    return moves


def _intermediate(move):
    """Lattice offsets a move passes between its ends, rounded to nodes."""
    di, dj, dk = move
    steps = max(abs(di), abs(dj), dk)
    out = []
    for step in range(1, steps):
        t = step / steps
        point = (int(round(di * t)), int(round(dj * t)), int(round(dk * t)))
        if point != (0, 0, 0) and point != move and point not in out:
            out.append(point)
    return out


def restore_capsule(index, position):
    """Put a capsule taken out by :func:`retract_capsule` back in its buckets."""
    start, end, radius = index.capsules[position]
    low = np.minimum(start[:2], end[:2]) - radius
    high = np.maximum(start[:2], end[:2]) + radius
    for cell in index._cells(low, high):
        bucket = index._buckets.setdefault(cell, [])
        if position not in bucket:
            bucket.append(position)


def retract_capsule(index, position):
    """Take capsule ``position`` out of a CapsuleIndex's spatial buckets.

    The capsule stays in ``index.capsules`` so identity references held
    elsewhere keep working; it is simply never returned by ``near`` again.
    Used to take a model anchor's own shafts and tips out of the way while a
    plate route that would replace it is tested.
    """
    start, end, radius = index.capsules[position]
    low = np.minimum(start[:2], end[:2]) - radius
    high = np.maximum(start[:2], end[:2]) + radius
    for cell in index._cells(low, high):
        bucket = index._buckets.get(cell)
        if bucket and position in bucket:
            bucket.remove(position)


class RouteLattice:
    """The coarse grid: model clearance, support counts, cost-to-go and the search."""

    def __init__(self, field, settings, top_z, *, keepouts=None, cancel=None):
        started = time.monotonic()
        support = settings['support']
        self.cell = c = float(support['route_grid_mm'])
        self.pillar_r = float(support['pillar_diameter_mm']) / 2
        self.clearance_mm = float(support['support_clearance_mm'])
        self.tangent = math.tan(math.radians(route_angle_deg(support)))
        (lx0, ly0, lx1, ly1), (bx, by) = lcd_bounds(settings)
        grid = field.grid
        fx0, fy0 = grid.x0, grid.y0
        fx1, fy1 = grid.x0 + grid.width * grid.dx, grid.y0 + grid.height * grid.dy
        x0 = max(-bx, fx0 - EXTRA_MARGIN_MM)
        y0 = max(-by, fy0 - EXTRA_MARGIN_MM)
        x1 = min(bx, fx1 + EXTRA_MARGIN_MM)
        y1 = min(by, fy1 + EXTRA_MARGIN_MM)
        self.x0, self.y0 = x0, y0
        nx = max(1, int(math.floor((x1 - x0) / c)) + 1)
        ny = max(1, int(math.floor((y1 - y0) / c)) + 1)
        nz = max(2, int(math.ceil(float(top_z) / c)) + 2)
        self.shape = (nz, ny, nx)
        self.NX, self.NY = nx + 2 * PAD, ny + 2 * PAD
        self.plane = self.NX * self.NY
        occupied = self._model_occupancy(field, nz, ny, nx)
        if cancel is not None:
            cancel.check()
        # The full-resolution shaft test (_brace_clear) reads every column
        # within reach of the shaft's XY path over the height the shaft spans
        # there, padded by the reach: a cylinder in XY, not a sphere. A node is
        # free only when no occupied cell lies inside that cylinder, grown by
        # the cell's own half diagonal (material can sit anywhere in it) and
        # half a cell for chords between nodes. A sphere-shaped (Euclidean)
        # test let most proposed routes on a CT-derived part fail it.
        self.reach = (self.pillar_r + self.clearance_mm
                      + math.hypot(grid.dx, grid.dy) / 2)
        radius_xy = int(math.ceil((self.reach + c * (math.sqrt(0.5) + 0.5)) / c - 1e-9))
        radius_z = int(math.ceil((self.reach + c) / c - 1e-9))
        self.radius_xy, self.radius_z = radius_xy, radius_z
        di = np.arange(-radius_xy, radius_xy + 1)
        self.disc = ((di[:, None] ** 2 + di[None, :] ** 2) <= radius_xy ** 2)[None, :, :]
        model_free = ~self._dilate(occupied)
        # Read again around each tip (_zone), where the coarse grid is too coarse.
        self.field = field
        if occupied.any():
            clear = ndi.distance_transform_edt(~occupied, sampling=c).astype(np.float32)
        else:
            clear = np.full(occupied.shape, np.float32(1e3))
        del occupied
        keepout_nodes = 0
        if keepouts is not None and getattr(keepouts, 'blocks_route', None) is not None:
            candidates = np.flatnonzero(model_free.ravel())
            hit = np.zeros(len(candidates), dtype=bool)
            for chunk in range(0, len(candidates), 500_000):
                if cancel is not None:
                    cancel.check()
                part = candidates[chunk:chunk + 500_000]
                kk, rem = np.divmod(part, ny * nx)
                jj, ii = np.divmod(rem, nx)
                points = np.stack((x0 + ii * c, y0 + jj * c, kk * c), axis=1)
                hit[chunk:chunk + len(part)] = np.asarray(keepouts.blocks_route(points), dtype=bool)
            model_free.ravel()[candidates[hit]] = False
            keepout_nodes = int(hit.sum())
        xs = x0 + np.arange(nx) * c
        ys = y0 + np.arange(ny) * c
        goal = ((xs[None, :] >= lx0 - 1e-9) & (xs[None, :] <= lx1 + 1e-9)
                & (ys[:, None] >= ly0 - 1e-9) & (ys[:, None] <= ly1 + 1e-9))
        factor = (1.0 + NEAR_MODEL_WEIGHT_MM / np.maximum(clear, c)).astype(np.float32)
        del clear
        self.moves = lattice_moves(self.tangent)
        free_pad = self._pad(model_free, False)
        factor_pad = self._pad(factor, np.float32(1.0))
        # Over the model (and keep-outs) only: supports change as anchors are
        # replaced, and fewer obstacles keep the table a lower bound.
        cost_to_go = self._cost_to_go(free_pad, factor_pad, goal, cancel)
        self.free = free_pad.astype(np.uint8).tobytes()
        self.H = array('f')
        self.H.frombytes(cost_to_go.astype(np.float32).tobytes())
        del cost_to_go
        self.F = array('f')
        self.F.frombytes(factor_pad.astype(np.float32).tobytes())
        self.sup = array('H', bytes(2 * len(self.free)))
        self.sup_view = np.frombuffer(self.sup, dtype=np.uint16)
        for start, end, radius in field.occupied_capsules:
            self.mark(start, end, radius)
        for start, end, radius in field.tip_capsules:
            self.mark(start, end, radius, tip=True)
        plane = self.plane
        self.steps = []
        for move in self.moves:
            di_, dj_, dk_ = move
            offset = -dk_ * plane + dj_ * self.NX + di_
            inter = tuple(-ok * plane + oj * self.NX + oi for oi, oj, ok in _intermediate(move))
            length = c * math.sqrt(di_ * di_ + dj_ * dj_ + dk_ * dk_)
            self.steps.append((offset, dk_, length, inter, len(self.steps)))
        self.metrics = {'cell_mm': c, 'shape': [nz, ny, nx], 'nodes': int(nz * ny * nx),
                        'model_free_nodes': int(model_free.sum()),
                        'keepout_blocked_nodes': keepout_nodes, 'moves': len(self.moves),
                        'dilation_cells': [radius_xy, radius_z],
                        'route_angle_deg': round(math.degrees(math.atan(self.tangent)), 4),
                        'build_seconds': round(time.monotonic() - started, 4)}

    # --- construction -------------------------------------------------------

    def _model_occupancy(self, field, nz, ny, nx):
        """Coarse cells holding any model material: a max-pool over the field.

        A fine column is filed under every coarse cell its footprint
        overlaps, and a run under every cell its height range overlaps, so a
        septum thinner than a coarse cell still blocks the cell it is in.
        """
        c = self.cell
        grid = field.grid
        counts = np.diff(field.ptr)
        occupied = np.zeros((nz, ny, nx), dtype=bool)
        if not len(field.lo):
            return occupied
        columns = np.repeat(np.arange(len(counts), dtype=np.int64), counts)
        rows, cols = np.divmod(columns, grid.width)
        fx = grid.x0 + (cols + .5) * grid.dx - self.x0
        fy = grid.y0 + (rows + .5) * grid.dy - self.y0
        z_lo = field.z0 + field.lo.astype(np.float64) * field.dz
        z_hi = field.z0 + field.hi.astype(np.float64) * field.dz
        k_lo = np.maximum(0, np.ceil((z_lo - c / 2) / c - 1e-9)).astype(np.int64)
        k_hi = np.minimum(nz - 1, np.floor((z_hi + c / 2) / c + 1e-9)).astype(np.int64)
        size = (nz + 1) * ny * nx
        diff = np.zeros(size, dtype=np.int64)
        i_range = (np.floor((fx - grid.dx / 2) / c + .5).astype(np.int64),
                   np.floor((fx + grid.dx / 2) / c + .5).astype(np.int64))
        j_range = (np.floor((fy - grid.dy / 2) / c + .5).astype(np.int64),
                   np.floor((fy + grid.dy / 2) / c + .5).astype(np.int64))
        for ii in i_range:
            for jj in j_range:
                keep = (ii >= 0) & (ii < nx) & (jj >= 0) & (jj < ny) & (k_hi >= k_lo)
                base = jj[keep] * nx + ii[keep]
                diff += np.bincount(k_lo[keep] * ny * nx + base, minlength=size)
                diff -= np.bincount((k_hi[keep] + 1) * ny * nx + base, minlength=size)
        occupied[:] = np.cumsum(diff.reshape(nz + 1, ny, nx), axis=0)[:nz] > 0
        return occupied

    def _dilate(self, occupied):
        """Nodes within the shaft test's cylinder of any occupied cell."""
        blocked = ndi.maximum_filter1d(occupied, size=2 * self.radius_z + 1, axis=0,
                                       mode='constant')
        return ndi.binary_dilation(blocked, structure=self.disc)

    def _pad(self, values, fill):
        out = np.full((values.shape[0], self.NY, self.NX), fill, dtype=values.dtype)
        out[:, PAD:-PAD, PAD:-PAD] = values
        return out

    def _cost_to_go(self, free_pad, factor_pad, goal, cancel):
        """Cheapest lattice cost from every node to plate, layer by layer upward.

        Over the model only, so it is an admissible A* heuristic for any set
        of supports. In-LCD plate nodes cost 0; plate nodes in the edge band
        cost ``OUTSIDE_LCD``, which lets a failed search tell "plate only
        outside the LCD" from "no plate at all".
        """
        nz, NY, NX = free_pad.shape
        ny, nx = NY - 2 * PAD, NX - 2 * PAD
        H = np.full(free_pad.shape, np.inf, dtype=np.float32)
        inner = (slice(PAD, PAD + ny), slice(PAD, PAD + nx))
        plate = np.where(goal, np.float32(0.0), np.float32(OUTSIDE_LCD))
        H[0][inner] = np.where(free_pad[0][inner], plate, np.inf)
        c = self.cell
        plans = []
        for move in self.moves:
            di, dj, dk = move
            plans.append((di, dj, dk, np.float32(c * math.sqrt(di * di + dj * dj + dk * dk)),
                          _intermediate(move)))
        for k in range(1, nz):
            if cancel is not None:
                cancel.check()
            here = free_pad[k][inner]
            if not here.any():
                continue
            best = np.full((ny, nx), np.inf, dtype=np.float32)
            for di, dj, dk, length, inter in plans:
                if dk > k:
                    continue
                window = (slice(PAD + dj, PAD + dj + ny), slice(PAD + di, PAD + di + nx))
                candidate = H[k - dk][window] + length * factor_pad[k - dk][window]
                valid = free_pad[k - dk][window]
                for oi, oj, ok in inter:
                    valid = valid & free_pad[k - ok][PAD + oj:PAD + oj + ny, PAD + oi:PAD + oi + nx]
                np.minimum(best, np.where(valid, candidate, np.inf), out=best)
            H[k][inner] = np.where(here, best, np.inf)
        return H

    # --- supports -----------------------------------------------------------

    def _support_reach(self, radius, tip):
        if tip:
            return float(radius) + self.pillar_r + TIP_PAD_CELLS * self.cell
        return float(radius) + self.pillar_r + self.clearance_mm + SHAFT_PAD_CELLS * self.cell

    def capsule_nodes(self, start, end, radius, *, tip=False):
        """Flat ids of the nodes a routed shaft (or tip) blocks."""
        kk, jj, ii = self._nodes_near(start, end, self._support_reach(radius, tip))
        return (kk * self.NY + jj + PAD) * self.NX + ii + PAD

    def mark(self, start, end, radius, *, tip=False, delta=1):
        """Count (``delta=1``) or uncount (``-1``) one routed shaft or tip.

        Sequential only: the parallel search never runs while counts change.
        """
        flat = self.capsule_nodes(start, end, radius, tip=tip)
        if len(flat):
            values = self.sup_view[flat].astype(np.int32) + int(delta)
            self.sup_view[flat] = np.clip(values, 0, 65535).astype(np.uint16)

    def own_counts(self, shafts, tips):
        """How many times each node is counted by one contact's own supports."""
        own = {}
        for capsules, tip in ((shafts, False), (tips, True)):
            for start, end, radius in capsules:
                for n in self.capsule_nodes(start, end, radius, tip=tip).tolist():
                    own[n] = own.get(n, 0) + 1
        return own

    def nodes_along(self, start, end):
        """Flat ids of the nodes on a segment's axis, to keep a re-search off it."""
        kk, jj, ii = self._nodes_near(start, end, self.cell * 1.25)
        return set(((kk * self.NY + jj + PAD) * self.NX + ii + PAD).tolist())

    def _nodes_near(self, start, end, reach):
        nz, ny, nx = self.shape
        c = self.cell
        start, end = np.asarray(start, dtype=float), np.asarray(end, dtype=float)
        low = np.minimum(start, end) - reach
        high = np.maximum(start, end) + reach
        i0, i1 = max(0, int(math.floor((low[0] - self.x0) / c))), min(nx - 1, int(math.ceil((high[0] - self.x0) / c)))
        j0, j1 = max(0, int(math.floor((low[1] - self.y0) / c))), min(ny - 1, int(math.ceil((high[1] - self.y0) / c)))
        k0, k1 = max(0, int(math.floor(low[2] / c))), min(nz - 1, int(math.ceil(high[2] / c)))
        empty = np.empty(0, dtype=np.int64)
        if i1 < i0 or j1 < j0 or k1 < k0:
            return empty, empty, empty
        kk, jj, ii = np.meshgrid(np.arange(k0, k1 + 1), np.arange(j0, j1 + 1), np.arange(i0, i1 + 1),
                                 indexing='ij')
        points = np.stack((self.x0 + ii * c, self.y0 + jj * c, kk * c), axis=-1)
        axis = end - start
        length2 = float(axis @ axis)
        t = (np.zeros(points.shape[:-1]) if length2 <= 1e-20
             else np.clip(((points - start) @ axis) / length2, 0.0, 1.0))
        hit = np.linalg.norm(points - (start + t[..., None] * axis), axis=-1) < reach
        return kk[hit], jj[hit], ii[hit]

    # --- search -------------------------------------------------------------

    def _flat(self, i, j, k):
        return (k * self.NY + j + PAD) * self.NX + i + PAD

    def _coords(self, n):
        k, rest = divmod(n, self.plane)
        j, i = divmod(rest, self.NX)
        c = self.cell
        return (self.x0 + (i - PAD) * c, self.y0 + (j - PAD) * c, k * c)

    def _zone(self, x, y, base_z, exclude):
        """Nodes near the tip that the full-resolution test would let a shaft pass.

        ``route_contacts`` excludes spheres along the tip column from its
        shaft test: the surface the tip lands on is meant to be touched. The
        coarse grid cannot honour that, so around the tip the clearance is
        recomputed from the field's own columns, with each column's material
        cut by those spheres exactly as ``_outside_exclude`` cuts it. A node
        is kept when no remaining material lies within the shaft test's
        cylinder of it, plus half a cell for chords between nodes. Exempting a
        whole neighbourhood instead let most proposed routes on a CT-derived
        part fail their first segment; the coarse grid's own slack alone left
        most starts blocked.
        """
        if not exclude:
            return set()
        field = self.field
        grid = field.grid
        c = self.cell
        nz, ny, nx = self.shape
        centres = np.asarray([centre for centre, _radius in exclude], dtype=float).reshape(-1, 3)
        radii = np.asarray([radius for _centre, radius in exclude], dtype=float)
        reach = self.pillar_r + self.clearance_mm
        reach_xy = reach + math.hypot(grid.dx, grid.dy) / 2 + c / 2
        reach_z = reach + c / 2
        low = (centres - radii[:, None]).min(axis=0)
        high = (centres + radii[:, None]).max(axis=0)
        i0 = max(0, int(math.floor((low[0] - self.x0) / c)))
        i1 = min(nx - 1, int(math.ceil((high[0] - self.x0) / c)))
        j0 = max(0, int(math.floor((low[1] - self.y0) / c)))
        j1 = min(ny - 1, int(math.ceil((high[1] - self.y0) / c)))
        k0 = max(0, int(math.floor(low[2] / c)))
        k1 = min(nz - 1, int(math.ceil(high[2] / c)))
        if i1 < i0 or j1 < j0 or k1 < k0:
            return set()
        node_x = self.x0 + np.arange(i0, i1 + 1) * c
        node_y = self.y0 + np.arange(j0, j1 + 1) * c
        node_z = np.arange(k0, k1 + 1) * c
        c0 = max(0, int(math.floor((node_x[0] - reach_xy - grid.x0) / grid.dx)))
        c1 = min(grid.width, int(math.ceil((node_x[-1] + reach_xy - grid.x0) / grid.dx)) + 1)
        r0 = max(0, int(math.floor((node_y[0] - reach_xy - grid.y0) / grid.dy)))
        r1 = min(grid.height, int(math.ceil((node_y[-1] + reach_xy - grid.y0) / grid.dy)) + 1)
        z_low, z_high = node_z[0] - reach_z, node_z[-1] + reach_z
        rows, cols = np.meshgrid(np.arange(r0, r1), np.arange(c0, c1), indexing='ij')
        columns = (rows * grid.width + cols).ravel()
        first, stop = field.ptr[columns], field.ptr[columns + 1]
        counts = (stop - first).astype(np.int64)
        shape = (len(node_z), len(node_y), len(node_x))
        if not counts.sum():
            blocked = np.zeros(shape, dtype=bool)
        else:
            owner = np.repeat(np.arange(len(columns)), counts)
            index = np.repeat(first - np.cumsum(counts) + counts, counts) + np.arange(counts.sum())
            bottom = field.z0 + field.lo[index].astype(float) * field.dz
            top = field.z0 + field.hi[index].astype(float) * field.dz
            fx = grid.x0 + (cols.ravel()[owner] + .5) * grid.dx
            fy = grid.y0 + (rows.ravel()[owner] + .5) * grid.dy
            keep = (top >= z_low) & (bottom <= z_high)
            bottom, top = np.maximum(bottom[keep], z_low), np.minimum(top[keep], z_high)
            fx, fy = fx[keep], fy[keep]
            # Each sphere's chord through each run's column, swept in order of
            # its lower end, leaves the run's material outside every chord.
            d2 = (fx[:, None] - centres[None, :, 0]) ** 2 + (fy[:, None] - centres[None, :, 1]) ** 2
            half = np.sqrt(np.maximum(radii[None, :] ** 2 - d2, 0.0))
            inside = radii[None, :] ** 2 > d2
            cut_lo = np.where(inside, centres[None, :, 2] - half, np.inf)
            cut_hi = np.where(inside, centres[None, :, 2] + half, -np.inf)
            order = np.argsort(cut_lo, axis=1, kind='stable')
            cut_lo = np.take_along_axis(cut_lo, order, axis=1)
            cut_hi = np.take_along_axis(cut_hi, order, axis=1)
            cursor = bottom.copy()
            pieces_lo, pieces_hi, pieces_at = [], [], []
            for sphere in range(cut_lo.shape[1]):
                lo, hi = cut_lo[:, sphere], cut_hi[:, sphere]
                piece_hi = np.minimum(lo, top)
                ok = piece_hi > cursor
                pieces_lo.append(cursor[ok])
                pieces_hi.append(piece_hi[ok])
                pieces_at.append(np.flatnonzero(ok))
                cursor = np.where(np.isfinite(hi), np.maximum(cursor, hi), cursor)
            ok = top > cursor
            pieces_lo.append(cursor[ok])
            pieces_hi.append(top[ok])
            pieces_at.append(np.flatnonzero(ok))
            piece_lo, piece_hi = np.concatenate(pieces_lo), np.concatenate(pieces_hi)
            at = np.concatenate(pieces_at)
            if not len(at):
                blocked = np.zeros(shape, dtype=bool)
            else:
                px, py = fx[at], fy[at]
                layers = ((node_z[None, :] >= piece_lo[:, None] - reach_z)
                          & (node_z[None, :] <= piece_hi[:, None] + reach_z))
                near = (np.hypot(node_x[None, None, :] - px[:, None, None],
                                 node_y[None, :, None] - py[:, None, None]) <= reach_xy)
                blocked = (layers.T.astype(np.float32)
                           @ near.reshape(len(at), -1).astype(np.float32)).reshape(shape) > 0
        kk, jj, ii = np.nonzero(~blocked)
        flat = ((kk + k0) * self.NY + jj + j0 + PAD) * self.NX + ii + i0 + PAD
        free = self.free
        return {n for n in flat.tolist() if not free[n]}

    def search(self, point, base_z, *, exclude, max_bends, max_length, budget,
               own=None, blocked=(), weight=SEARCH_WEIGHT):
        """Best plate route for one contact, or why there is none.

        Returns a dict: ``status`` ``'found'`` with ``points`` (tip base first,
        plate foot last, straight segments between), or ``'failed'`` with a
        ``reason`` from :data:`REASONS`. ``own`` is :meth:`own_counts` of the
        contact's own anchor, which a replacement route may pass through;
        ``blocked`` is a set of extra nodes to avoid (a segment that failed
        its full-resolution check); ``exclude`` is the contact's own
        ``(centre, radius)`` spheres the full-resolution test ignores.
        """
        x, y, z = (float(v) for v in point)
        base_z = float(base_z)
        c = self.cell
        nz, ny, nx = self.shape
        i0 = int(round((x - self.x0) / c))
        j0 = int(round((y - self.y0) / c))
        if not (0 <= i0 < nx and 0 <= j0 < ny):
            return {'status': 'failed', 'reason': 'out_of_lcd', 'expansions': 0}
        lateral = math.hypot(self.x0 + i0 * c - x, self.y0 + j0 * c - y)
        k0 = min(nz - 1, int(math.floor((base_z - lateral * self.tangent) / c + 1e-9)))
        if k0 < 0:
            return {'status': 'failed', 'reason': 'blocked_by_model', 'expansions': 0}
        zone = self._zone(x, y, base_z, exclude)
        start = self._flat(i0, j0, k0)
        own = own or {}
        stats = {'expansions': 0, 'length_pruned': False, 'support_pruned': False,
                 'best_static': math.inf}
        attempts = [(0.0, weight)]
        if max_bends is not None:
            attempts.append((BEND_PENALTY_CELLS * c, max(weight, BEND_WEIGHT)))
        last = None
        for penalty, inflation in attempts:
            nodes = self._astar(start, k0, zone, penalty, max_length, budget - stats['expansions'],
                                own, blocked, stats, inflation)
            if nodes is None:
                break
            points = self.simplify([(x, y, base_z)] + [self._coords(n) for n in nodes],
                                   zone, own, blocked)
            length = sum(math.dist(a, b) for a, b in zip(points, points[1:]))
            bends = len(points) - 2
            last = {'points': points, 'length_mm': length, 'bends': bends}
            if length > max_length + 1e-6:
                return {'status': 'failed', 'reason': 'too_long', 'expansions': stats['expansions'],
                        **last}
            if max_bends is None or bends <= max_bends:
                return {'status': 'found', 'expansions': stats['expansions'], **last}
        if last is not None:
            return {'status': 'failed', 'reason': 'too_many_bends', 'expansions': stats['expansions'],
                    **last}
        if stats.get('budget'):
            reason = 'budget'
        elif stats['best_static'] < OUTSIDE_LCD:
            reason = 'too_long' if stats['length_pruned'] and not stats['support_pruned'] \
                else 'collides_supports'
        elif stats['best_static'] < math.inf:
            reason = 'out_of_lcd'
        else:
            reason = 'blocked_by_model'
        return {'status': 'failed', 'reason': reason, 'expansions': stats['expansions']}

    def _astar(self, start, k0, zone, penalty, max_length, budget, own, blocked, stats, weight):
        """Lattice A*; returns the node path or None. ``weight`` inflates the heuristic.

        The inner loop is written out by hand: it runs tens of millions of
        times on a large part, and a generator or closure per neighbour more
        than doubled the search time.
        """
        free, sup, H, F = self.free, self.sup, self.H, self.F
        c = self.cell
        steps = self.steps
        inf = math.inf
        outside = OUTSIDE_LCD
        support_pruned = False
        best_static = stats['best_static']

        def node_ok(n):
            return ((free[n] or n in zone) and n not in blocked
                    and (not sup[n] or sup[n] <= own.get(n, 0)))

        if not node_ok(start):
            return None
        h0 = H[start]
        if h0 == inf:
            if start not in zone:
                return None
            h0 = k0 * c
        if h0 >= outside:
            return None
        sequence = 0
        bends = penalty > 0
        first = start * 64 + 63 if bends else start
        heap = [(h0 * weight, h0, 0, first, start, k0, 0.0, 0.0, 63)]
        best = {first: 0.0}
        parent = {first: None}
        closed = set()
        expansions = stats['expansions']
        limit = expansions + budget
        found = None
        while heap:
            _f, h, _seq, state, n, k, g, glen, direction = heapq.heappop(heap)
            if state in closed:
                continue
            closed.add(state)
            if k == 0:
                # Only a free plate node inside the LCD is a foot.
                if H[n] != 0.0:
                    continue
                found = state
                break
            expansions += 1
            if expansions > limit:
                stats['budget'] = True
                break
            for offset, dk, length, inter, index in steps:
                if dk > k:
                    continue
                m = n + offset
                if (not free[m] and m not in zone) or m in blocked:
                    continue
                count = sup[m]
                if count and count > own.get(m, 0):
                    support_pruned = True
                    continue
                if inter:
                    ok = True
                    for o in inter:
                        q = n + o
                        count = sup[q]
                        if ((not free[q] and q not in zone) or q in blocked
                                or (count and count > own.get(q, 0))):
                            ok = False
                            break
                    if not ok:
                        continue
                k2 = k - dk
                glen2 = glen + length
                if glen2 + k2 * c > max_length + 1e-9:
                    stats['length_pruned'] = True
                    continue
                h2 = H[m]
                if h2 == inf:
                    if m not in zone:
                        continue
                    h2 = k2 * c
                elif h2 < best_static:
                    best_static = h2
                if h2 >= outside:
                    continue
                g2 = g + length * F[m]
                if bends and direction != 63 and direction != index:
                    g2 += penalty
                key = m * 64 + index if bends else m
                if key in closed or g2 >= best.get(key, inf):
                    continue
                best[key] = g2
                parent[key] = state
                sequence += 1
                heapq.heappush(heap, (g2 + weight * h2, h2, sequence, key, m, k2, g2, glen2, index))
        stats['expansions'] = expansions
        stats['best_static'] = best_static
        if support_pruned:
            stats['support_pruned'] = True
        if found is None:
            return None
        path = []
        state = found
        while state is not None:
            path.append(state // 64 if bends else state)
            state = parent[state]
        return path[::-1]

    def _visible(self, a, b, zone, own, blocked):
        """Whether the straight segment a-b stays on usable nodes and slopes enough."""
        a, b = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
        drop = a[2] - b[2]
        lateral = math.hypot(b[0] - a[0], b[1] - a[1])
        if drop < lateral * self.tangent - 1e-6 or drop < -1e-9:
            return False
        c = self.cell
        count = max(2, int(math.ceil(math.dist(a, b) / c * LOS_STEPS_PER_CELL)) + 1)
        t = np.linspace(0.0, 1.0, count)[:, None]
        points = a + (b - a) * t
        nz, ny, nx = self.shape
        ii = np.rint((points[:, 0] - self.x0) / c).astype(np.int64)
        jj = np.rint((points[:, 1] - self.y0) / c).astype(np.int64)
        kk = np.rint(points[:, 2] / c).astype(np.int64)
        if (ii < 0).any() or (ii >= nx).any() or (jj < 0).any() or (jj >= ny).any() or (kk < 0).any() \
                or (kk >= nz).any():
            return False
        flat = (kk * self.NY + jj + PAD) * self.NX + ii + PAD
        free, sup = self.free, self.sup
        for n in flat.tolist():
            count = sup[n]
            if ((not free[n] and n not in zone) or n in blocked
                    or (count and count > own.get(n, 0))):
                return False
        return True

    def simplify(self, points, zone, own=None, blocked=()):
        """Pull a lattice path tight: the farthest visible point, repeatedly.

        A chord between two points of a monotone path slopes at least as
        steeply as the shallowest move between them, so every chord kept is
        printable. The foot is put exactly on the plate.
        """
        own = own or {}
        points = [tuple(float(v) for v in p) for p in points]
        out = [points[0]]
        anchor = 0
        last = len(points) - 1
        while anchor < last:
            if self._visible(points[anchor], points[last], zone, own, blocked):
                reach = last
            else:
                low, high = anchor + 1, last
                reach = low
                while low <= high:
                    middle = (low + high) // 2
                    if self._visible(points[anchor], points[middle], zone, own, blocked):
                        reach, low = middle, middle + 1
                    else:
                        high = middle - 1
            out.append(points[reach])
            anchor = reach
        out[-1] = (out[-1][0], out[-1][1], 0.0)
        # Merge nearly collinear neighbours the visibility steps left apart.
        merged = [out[0]]
        for index in range(1, len(out) - 1):
            a, b, c = np.asarray(merged[-1]), np.asarray(out[index]), np.asarray(out[index + 1])
            u, v = b - a, c - b
            nu, nv = np.linalg.norm(u), np.linalg.norm(v)
            if nu > 1e-9 and nv > 1e-9 and float(u @ v) / (nu * nv) > math.cos(math.radians(2.0)) \
                    and self._visible(merged[-1], out[index + 1], zone, own, blocked):
                continue
            merged.append(out[index])
        merged.append(out[-1])
        return merged

    def search_all(self, jobs, *, workers=1):
        """Search every job ``(point, base_z, exclude, max_bends, max_length, budget, own)``.

        Threads share the lattice, which nothing changes while they run;
        results come back in job order, so the outcome does not depend on
        ``workers``.
        """
        def run(job):
            point, base_z, exclude, max_bends, max_length, budget, own = job
            return self.search(point, base_z, exclude=exclude, max_bends=max_bends,
                               max_length=max_length, budget=budget, own=own)
        workers = max(1, int(workers))
        if workers == 1 or len(jobs) < 2:
            return [run(job) for job in jobs]
        with ThreadPoolExecutor(max_workers=workers) as pool:
            return list(pool.map(run, jobs))
