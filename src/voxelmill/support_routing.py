"""Multi-segment plate routes on a coarse clearance lattice.

A contact whose own column and single elbow are both blocked can still reach
the plate by a longer path around the model: out from under a dome, past the
rim of a pit. :class:`RouteLattice` builds a coarse 3-D grid of the placed
model (from the column field's runs), dilated by the pillar radius plus
``support_clearance_mm`` and by the supports already routed, and a cost-to-go
table from every free node to the plate. The table is exact for the lattice's
own cost (length plus a near-model penalty), so the per-contact A* runs almost
straight down it; bends are counted only after the lattice path is pulled
tight into straight segments, because a staircase of lattice moves is one
line once simplified.

Moves are monotone downward: every one drops at least one cell and keeps at
least the route angle from horizontal, so each segment prints without
support of its own. The lattice only proposes routes. ``route_contacts``
checks every segment at full resolution before it builds one.

Everything here reads a lattice that does not change during the parallel
search, so a result depends only on the contact and the grid, never on the
worker count.
"""
from __future__ import annotations

from array import array
from concurrent.futures import ThreadPoolExecutor
import heapq
import math
import time

import numpy as np
from scipy import ndimage as ndi

from .contracts import ResourceBudget, VoxelMillError

#: Near-model penalty (mm): a move ending at clearance ``c`` costs its length
#: times ``1 + W / c``. Enough to keep a route off a surface it would mark or
#: fuse to, small enough that a short route near the model beats a long one.
NEAR_MODEL_WEIGHT_MM = 0.25
#: Second attempt's cost per direction change, in lattice cells. Used only
#: when the cheapest path still has too many bends once simplified.
BEND_PENALTY_CELLS = 6.0
#: Heuristic inflation for the bend-penalised attempt and for a re-search
#: against the overlay. The cost-to-go table counts neither bends nor routes
#: committed after it was built, so an exact A* there floods the whole free
#: volume around a blocked corridor; on a 314-contact hall the re-searches
#: alone took 2.9 M expansions and 286 s before inflation.
BEND_WEIGHT = 1.5
RESEARCH_WEIGHT = 2.0
#: How far past the column field, in mm, the lattice reaches for plate.
#: The field already keeps up to 12 mm around the part.
EXTRA_MARGIN_MM = 12.0
#: Cost-to-go offset for plate nodes in the edge-clearance band: reachable,
#: but not a place a foot may stand.
OUTSIDE_LCD = 1.0e6
#: Margin, past the pillar radius, between a plate route's foot and the usable
#: edge; above raft autofit's own inset (bases.AUTOFIT_INSET_MM).
FOOT_INSET_MM = 1e-4
#: XY border of blocked nodes, as wide as the longest lateral move, so a move
#: never needs a bounds check.
PAD = 4

#: Bytes per lattice node at the peak of a build: the occupancy, the
#: float64 distance transform with its int32 feature indices, the float32
#: clearance and cost factor, the padded byte maps and the cost-to-go table.
LATTICE_BYTES_PER_NODE = 48
#: How much coarser the lattice cell gets, once, when the lattice does not fit.
COARSEN_FACTOR = 1.5


def lattice_bytes(nz, ny, nx):
    """Peak bytes to build a lattice of ``nz * ny * nx`` nodes (padding included)."""
    return int(nz) * (int(ny) + 2 * PAD) * (int(nx) + 2 * PAD) * LATTICE_BYTES_PER_NODE
#: Extra reach, in cells, around a routed support when it is marked on the
#: lattice. A chord between nodes can pass up to a half diagonal closer to a
#: support than any node it is sampled at; without a pad most proposed routes
#: through a field of thin tips failed their full-resolution check. Shafts get
#: none: a pad closed the 2.1 mm gaps of a 3 mm row of pillars, which a 0.9 mm
#: route with 0.3 mm clearance passes at full resolution.
TIP_PAD_CELLS = 0.75
SHAFT_PAD_CELLS = 0.0
#: Extra clearance from the model, in lattice cells, a node needs to be free.
#: The lattice only proposes routes; a margin trades routes found for routes
#: that pass the full-resolution check.
MODEL_MARGIN_CELLS = 0.0
#: Steps per lattice cell when a straight segment is tested against the grid.
LOS_STEPS_PER_CELL = 2

REASONS = ('blocked_by_model', 'out_of_lcd', 'too_long', 'too_many_bends',
           'collides_supports', 'budget')
#: Cost factor on lattice nodes that only a released support blocks, so a
#: search that may pass through neighbours' shafts crosses as few as it can.
RELEASED_COST = 4.0
#: Unfencing (``support.unfence_plate_routes``, VM-120): the most neighbours
#: one contact may move, and which failed searches are worth trying.
UNFENCE_MAX_MOVES = 3
UNFENCE_REASONS = ('collides_supports', 'too_many_bends', 'too_long')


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


def plant_foot(points, radius):
    """End a route on the plate with a vertical foot.

    A lattice path may reach the plate on a diagonal move. The cylinder of an
    inclined last leg ends in a tilted disc that dips up to ``radius`` below
    z=0, so the supported union no longer fits the build volume. The leg is
    cut where it is ``radius`` above the plate (or at its upper end, if that
    is lower) and a vertical foot drops from there.
    """
    points = [tuple(float(v) for v in p) for p in points]
    if len(points) < 2:
        return points
    upper, foot = points[-2], points[-1]
    if math.hypot(upper[0] - foot[0], upper[1] - foot[1]) <= 1e-9:
        return points
    height = float(radius)
    if upper[2] <= height + 1e-9:
        return points[:-1] + [(upper[0], upper[1], foot[2])]
    t = height / (upper[2] - foot[2])
    knee = tuple(foot[i] + t * (upper[i] - foot[i]) for i in range(3))
    return points[:-1] + [knee, (knee[0], knee[1], foot[2])]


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


def retract_capsule(index, position):
    """Take capsule ``position`` out of a CapsuleIndex's spatial buckets.

    The capsule stays in ``index.capsules`` so identity references held
    elsewhere keep working; it is simply never returned by ``near`` again.
    Used for a deferred contact's reserved tip, which must not block its own
    route or anchor.
    """
    start, end, radius = index.capsules[position]
    low = np.minimum(start[:2], end[:2]) - radius
    high = np.maximum(start[:2], end[:2]) + radius
    for cell in index._cells(low, high):
        bucket = index._buckets.get(cell)
        if bucket and position in bucket:
            bucket.remove(position)


def restore_capsule(index, position):
    """Put a capsule taken out by :func:`retract_capsule` back in its buckets."""
    start, end, radius = index.capsules[position]
    low = np.minimum(start[:2], end[:2]) - radius
    high = np.maximum(start[:2], end[:2]) + radius
    for cell in index._cells(low, high):
        bucket = index._buckets.setdefault(cell, [])
        if position not in bucket:
            bucket.append(position)


def kill_capsule(index, position):
    """Take capsule ``position`` out for good: out of ``near`` and out of iteration.

    For a route removed from the plate. Its position stays taken, so
    positions recorded elsewhere stay valid.
    """
    retract_capsule(index, position)
    index.dead.add(position)


def drop_capsules(index, count):
    """Remove the last ``count`` capsules of a CapsuleIndex entirely (a trial undone)."""
    for _ in range(int(count)):
        retract_capsule(index, len(index.capsules) - 1)
        index.capsules.pop()


def _segment_distance(points, start, end):
    """Distance from each point to the segment ``start``-``end``."""
    start, end = np.asarray(start, dtype=float), np.asarray(end, dtype=float)
    axis = end - start
    length2 = float(axis @ axis)
    t = (np.zeros(len(points)) if length2 <= 1e-20
         else np.clip(((points - start) @ axis) / length2, 0.0, 1.0))
    return np.linalg.norm(points - (start + t[:, None] * axis), axis=1)


class RouteLattice:
    """The coarse clearance grid, its cost-to-go table, and the route search."""

    def __init__(self, field, settings, top_z, *, keepouts=None, cancel=None, release=None):
        """``release``, a set of shaft capsule ids (by ``id``), prepares the
        unfencing searches: a second free map with those shafts taken out,
        and what :meth:`release_nodes` needs. It changes no other result."""
        started = time.monotonic()
        support = settings['support']
        self.cell = c = float(support['route_grid_mm'])
        self.pillar_r = float(support['pillar_diameter_mm']) / 2
        self.clearance_mm = float(support['support_clearance_mm'])
        self.tangent = math.tan(math.radians(route_angle_deg(support)))
        (lx0, ly0, lx1, ly1), _build = lcd_bounds(settings)
        grid = field.grid
        fx0, fy0 = grid.x0, grid.y0
        fx1, fy1 = grid.x0 + grid.width * grid.dx, grid.y0 + grid.height * grid.dy
        # The plate fit refuses any part of the union in the edge-clearance
        # band, at every height, so no shaft or elbow may stand there either.
        edge = self.pillar_r + FOOT_INSET_MM
        x0 = max(lx0 + edge, fx0 - EXTRA_MARGIN_MM)
        y0 = max(ly0 + edge, fy0 - EXTRA_MARGIN_MM)
        x1 = min(lx1 - edge, fx1 + EXTRA_MARGIN_MM)
        y1 = min(ly1 - edge, fy1 + EXTRA_MARGIN_MM)
        self.x0, self.y0 = x0, y0
        # The lattice and its distance transform are priced before anything
        # is allocated. One that does not fit is built once more at 1.5x the
        # cell (a third of the nodes); one that still does not fit fails
        # ``memory_budget`` as any other oversized grid does.
        budget = ResourceBudget(**settings.get('resources', {}))
        coarsened = False
        while True:
            nx = max(1, int(math.floor((x1 - x0) / c)) + 1)
            ny = max(1, int(math.floor((y1 - y0) / c)) + 1)
            nz = max(2, int(math.ceil(float(top_z) / c)) + 2)
            try:
                budget.require(lattice_bytes(nz, ny, nx), 'route lattice')
                break
            except VoxelMillError as error:
                if error.code != 'memory_budget' or coarsened:
                    raise
                coarsened = True
                self.cell = c = c * COARSEN_FACTOR
        self.coarsened = coarsened
        self.shape = (nz, ny, nx)
        self.NX, self.NY = nx + 2 * PAD, ny + 2 * PAD
        self.plane = self.NX * self.NY
        occupied = self._model_occupancy(field, nz, ny, nx)
        if cancel is not None:
            cancel.check()
        # Vertical distances count for less than lateral ones. The shaft check
        # at full resolution tests each column under an inclined segment over
        # the whole height the segment spans within reach, so a segment at
        # slope tan(a) above a ledge needs about (1 + tan a) times the
        # clearance below it; a lattice route that ignored this would be
        # proposed only to be refused.
        squash = min(1.0, max(0.3, 1.0 / (1.0 + self.tangent)))
        if occupied.any():
            clear = ndi.distance_transform_edt(~occupied, sampling=(c * squash, c, c)).astype(
                np.float32) - c / 2
        else:
            clear = np.full(occupied.shape, np.float32(1e3))
        del occupied
        need = self.pillar_r + self.clearance_mm
        model_free = clear >= need + MODEL_MARGIN_CELLS * c
        supports = np.zeros(model_free.shape, dtype=bool)
        # Releasable shafts go in a raster of their own; ``supports`` is the
        # union of both, the same nodes as one raster of everything.
        releasable = np.zeros(model_free.shape, dtype=bool) if release is not None else None
        for capsules, extra in ((field.occupied_capsules, need), (field.tip_capsules, self.pillar_r)):
            pad = (TIP_PAD_CELLS if capsules is field.tip_capsules else SHAFT_PAD_CELLS) * c
            for capsule in capsules:
                start, end, radius = capsule
                target = (releasable if releasable is not None and capsules is field.occupied_capsules
                          and id(capsule) in release else supports)
                self._rasterize(target, start, end, float(radius) + extra + pad)
        unfenced = None
        if releasable is not None:
            unfenced = ~supports
            supports |= releasable
            del releasable
        keepout_nodes = 0
        if keepouts is not None and getattr(keepouts, 'blocks_route', None) is not None:
            candidates = np.flatnonzero(model_free.ravel())
            blocked = np.zeros(len(candidates), dtype=bool)
            for chunk in range(0, len(candidates), 500_000):
                if cancel is not None:
                    cancel.check()
                part = candidates[chunk:chunk + 500_000]
                kk, rem = np.divmod(part, ny * nx)
                jj, ii = np.divmod(rem, nx)
                points = np.stack((x0 + ii * c, y0 + jj * c, kk * c), axis=1)
                blocked[chunk:chunk + len(part)] = np.asarray(keepouts.blocks_route(points), dtype=bool)
            flat = model_free.ravel()
            flat[candidates[blocked]] = False
            keepout_nodes = int(blocked.sum())
        free = model_free & ~supports
        if unfenced is not None:
            unfenced &= model_free
        xs = x0 + np.arange(nx) * c
        ys = y0 + np.arange(ny) * c
        # The foot's own pillar must stay inside the usable area too: raft
        # autofit never trims a foot circle, so a foot whose centre is inside
        # but whose pillar crosses the edge clearance fails the plate fit.
        inset = self.pillar_r + FOOT_INSET_MM
        goal = ((xs[None, :] >= lx0 + inset - 1e-9) & (xs[None, :] <= lx1 - inset + 1e-9)
                & (ys[:, None] >= ly0 + inset - 1e-9) & (ys[:, None] <= ly1 - inset + 1e-9))
        factor = (1.0 + NEAR_MODEL_WEIGHT_MM / np.maximum(clear, c)).astype(np.float32)
        del clear
        self.moves = lattice_moves(self.tangent)
        free_pad = self._pad(free, False)
        model_pad = self._pad(model_free, False)
        factor_pad = self._pad(factor, np.float32(1.0))
        cost_to_go = self._cost_to_go(free_pad, factor_pad, goal, cancel)
        reach_model = self._reach(model_pad, cancel)
        self.free = free_pad.astype(np.uint8).tobytes()
        self.model_free = model_pad.astype(np.uint8).tobytes()
        self._relaxed = None
        if unfenced is not None:
            self.free = bytearray(self.free)
            unfenced_pad = self._pad(unfenced, False)
            self.free_unfenced = unfenced_pad.astype(np.uint8).tobytes()
            # Released nodes cost more, so an unfencing route crosses as few
            # neighbours as it can.
            self.F_unfenced = array('f')
            self.F_unfenced.frombytes(np.where(unfenced_pad & ~free_pad, factor_pad * np.float32(RELEASED_COST),
                                               factor_pad).astype(np.float32).tobytes())
            del unfenced, unfenced_pad
            self._goal_box = (lx0 + inset - 1e-9, lx1 - inset + 1e-9,
                              ly0 + inset - 1e-9, ly1 - inset + 1e-9)
        self.reach_model = reach_model.astype(np.uint8).tobytes()
        self.H = array('f')
        self.H.frombytes(cost_to_go.astype(np.float32).tobytes())
        self.F = array('f')
        self.F.frombytes(factor_pad.astype(np.float32).tobytes())
        self._overlay = bytearray(len(self.free))
        self.overlay = np.frombuffer(self._overlay, dtype=np.uint8)
        plane = self.plane
        self.steps = []
        for move in self.moves:
            di, dj, dk = move
            offset = -dk * plane + dj * self.NX + di
            inter = tuple(-ok * plane + oj * self.NX + oi for oi, oj, ok in _intermediate(move))
            length = c * math.sqrt(di * di + dj * dj + dk * dk)
            self.steps.append((offset, dk, length, inter, len(self.steps)))
        self.metrics = {'cell_mm': c, 'coarsened': coarsened, 'shape': [nz, ny, nx],
                        'nodes': int(nz * ny * nx),
                        'free_nodes': int(free.sum()), 'support_blocked_nodes': int((model_free & supports).sum()),
                        'keepout_blocked_nodes': keepout_nodes, 'moves': len(self.moves),
                        'route_angle_deg': round(math.degrees(math.atan(self.tangent)), 4),
                        'build_seconds': round(time.monotonic() - started, 4)}

    # --- construction -------------------------------------------------------

    def _model_occupancy(self, field, nz, ny, nx):
        """Coarse nodes whose cell holds any model material (a run of the field)."""
        c = self.cell
        grid = field.grid
        counts = np.diff(field.ptr)
        occupied = np.zeros((nz, ny, nx), dtype=bool)
        if not len(field.lo):
            return occupied
        columns = np.repeat(np.arange(len(counts), dtype=np.int64), counts)
        rows, cols = np.divmod(columns, grid.width)
        ii = np.rint((grid.x0 + (cols + .5) * grid.dx - self.x0) / c).astype(np.int64)
        jj = np.rint((grid.y0 + (rows + .5) * grid.dy - self.y0) / c).astype(np.int64)
        z_lo = field.z0 + field.lo.astype(np.float64) * field.dz
        z_hi = field.z0 + field.hi.astype(np.float64) * field.dz
        k_lo = np.maximum(0, np.ceil((z_lo - c / 2) / c - 1e-9)).astype(np.int64)
        k_hi = np.minimum(nz - 1, np.floor((z_hi + c / 2) / c + 1e-9)).astype(np.int64)
        keep = (ii >= 0) & (ii < nx) & (jj >= 0) & (jj < ny) & (k_hi >= k_lo)
        ii, jj, k_lo, k_hi = ii[keep], jj[keep], k_lo[keep], k_hi[keep]
        size = (nz + 1) * ny * nx
        base = jj * nx + ii
        diff = (np.bincount(k_lo * ny * nx + base, minlength=size)
                - np.bincount((k_hi + 1) * ny * nx + base, minlength=size))
        occupied[:] = np.cumsum(diff.reshape(nz + 1, ny, nx), axis=0)[:nz] > 0
        return occupied

    def _rasterize(self, target, start, end, reach):
        """Mark every node within ``reach`` of segment ``start``-``end`` in ``target``."""
        kk, jj, ii = self._nodes_near(start, end, reach)
        if len(kk):
            target[kk, jj, ii] = True

    def _pad(self, values, fill):
        out = np.full((values.shape[0], self.NY, self.NX), fill, dtype=values.dtype)
        out[:, PAD:-PAD, PAD:-PAD] = values
        return out

    def _cost_to_go(self, free_pad, factor_pad, goal, cancel):
        """Cheapest lattice cost from every node to plate, layer by layer upward.

        Exact for the search's own cost without bends, so it is an admissible
        and nearly perfect A* heuristic. In-LCD plate nodes cost 0; plate
        nodes in the edge band cost ``OUTSIDE_LCD``, which lets a failed
        search tell "plate only outside the LCD" from "no plate at all".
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
            inter = _intermediate(move)
            plans.append((di, dj, dk, np.float32(c * math.sqrt(di * di + dj * dj + dk * dk)), inter))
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

    def _reach(self, model_pad, cancel):
        """Nodes from which some monotone path reaches any plate node, model only."""
        nz, NY, NX = model_pad.shape
        ny, nx = NY - 2 * PAD, NX - 2 * PAD
        inner = (slice(PAD, PAD + ny), slice(PAD, PAD + nx))
        R = np.zeros(model_pad.shape, dtype=bool)
        R[0] = model_pad[0]
        for k in range(1, nz):
            if cancel is not None:
                cancel.check()
            here = model_pad[k][inner]
            if not here.any():
                continue
            hit = np.zeros((ny, nx), dtype=bool)
            for move in self.moves:
                di, dj, dk = move
                if dk > k:
                    continue
                window = (slice(PAD + dj, PAD + dj + ny), slice(PAD + di, PAD + di + nx))
                valid = R[k - dk][window]
                for oi, oj, ok in _intermediate(move):
                    valid = valid & model_pad[k - ok][PAD + oj:PAD + oj + ny, PAD + oi:PAD + oi + nx]
                hit |= valid
            R[k][inner] = here & hit
        return R

    # --- dynamic overlay ----------------------------------------------------

    def mark(self, start, end, radius, *, tip=False):
        """Block the nodes a newly committed shaft (or tip) occupies.

        Sequential commit only; the parallel search never reads the overlay.
        A tip keeps no clearance, as in the collision audit.
        """
        extra = self.pillar_r + (0.0 if tip else self.clearance_mm)
        pad = (TIP_PAD_CELLS if tip else SHAFT_PAD_CELLS) * self.cell
        kk, jj, ii = self._nodes_near(start, end, float(radius) + extra + pad)
        if len(kk):
            self.overlay[(kk * self.NY + jj + PAD) * self.NX + ii + PAD] = 1

    def mark_reach(self, radius, tip):
        """How far from a support's axis :meth:`mark` blocks nodes."""
        extra = self.pillar_r + (0.0 if tip else self.clearance_mm)
        pad = (TIP_PAD_CELLS if tip else SHAFT_PAD_CELLS) * self.cell
        return float(radius) + extra + pad

    def snapshot_overlay(self):
        return bytes(self._overlay)

    def restore_overlay(self, snapshot):
        self._overlay[:] = snapshot

    def release_nodes(self, released, kept):
        """Nodes that only the supports in ``released`` block.

        Both are lists of ``(start, end, radius, tip)``: ``released`` the
        supports a search may treat as gone, ``kept`` every other support
        near them. A node counts when it is clear of the model, of the
        overlay and of every kept support, at the reach the lattice was
        built with. Needs a lattice built with ``release``.
        """
        flat = []
        for start, end, radius, tip in released:
            kk, jj, ii = self._nodes_near(start, end, self.mark_reach(radius, tip))
            flat.append((kk * self.NY + jj + PAD) * self.NX + ii + PAD)
        if not flat:
            return set()
        flat = np.unique(np.concatenate(flat))
        model_free = np.frombuffer(self.model_free, dtype=np.uint8)
        keep = (model_free[flat] != 0) & (self.overlay[flat] == 0)
        flat = flat[keep]
        if not len(flat):
            return set()
        k, rest = np.divmod(flat, self.plane)
        j, i = np.divmod(rest, self.NX)
        c = self.cell
        points = np.stack((self.x0 + (i - PAD) * c, self.y0 + (j - PAD) * c, k * c), axis=1)
        keep = np.ones(len(flat), dtype=bool)
        for start, end, radius, tip in kept:
            keep &= _segment_distance(points, start, end) >= self.mark_reach(radius, tip)
        return set(flat[keep].tolist())

    def _relaxed_cost(self):
        """The cost-to-go table with every unreachable node above the plate
        given its height as an estimate, for searches through released nodes."""
        if self._relaxed is None:
            H = np.frombuffer(self.H, dtype=np.float32).reshape(-1, self.plane).copy()
            height = (np.arange(H.shape[0], dtype=np.float32) * np.float32(self.cell))[:, None]
            unknown = np.isinf(H)
            unknown[0] = False
            H = np.where(unknown, np.broadcast_to(height, H.shape), H)
            self._relaxed = array('f')
            self._relaxed.frombytes(H.astype(np.float32).tobytes())
        return self._relaxed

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

    def _zone(self, x, y, z, base, radius, tip_radius):
        """Nodes the model test does not apply to: the start column, the tip, the contact zone.

        ``radius`` is the contact zone (``tip_zone.py``) around the contact
        ``(x, y, z)``. Three parts, each padded by half a cell:

        * a vertical cylinder of that radius around the tip base, from one
          radius under the base up to it: the lattice prices vertical
          distance at less than lateral (``squash``), so the nodes right
          under a tip base beside a ledge look buried although the route out
          of them clears it. Cutting this off one cell under the base found
          2 more ear-slab routes but lost one the plate test found (VM-139);
        * the tip from ``base`` to the contact at up to ``tip_radius``,
          tested on its own (stepped capsules with clearance) before any
          search, possibly tilted;
        * the contact zone itself.

        Nothing here is accepted on the lattice's word: the full-resolution
        check tests every segment, the first included, with only the contact
        zone excluded (VM-139).
        """
        nz, ny, nx = self.shape
        c = self.cell
        bx, by, base_z = (float(v) for v in base)
        reach = float(radius) + c / 2
        flat = set()
        i0 = max(0, int(math.floor((bx - reach - self.x0) / c)))
        i1 = min(nx - 1, int(math.ceil((bx + reach - self.x0) / c)))
        j0 = max(0, int(math.floor((by - reach - self.y0) / c)))
        j1 = min(ny - 1, int(math.ceil((by + reach - self.y0) / c)))
        k0 = max(0, int(math.floor((base_z - reach) / c)))
        k1 = min(nz - 1, int(math.ceil(base_z / c)))
        for k in range(k0, k1 + 1):
            for j in range(j0, j1 + 1):
                for i in range(i0, i1 + 1):
                    if math.hypot(self.x0 + i * c - bx, self.y0 + j * c - by) <= reach:
                        flat.add(self._flat(i, j, k))
        contact = np.array([x, y, z], dtype=float)
        kk, jj, ii = self._nodes_near(np.array([bx, by, base_z]), contact, float(tip_radius) + c / 2)
        flat.update(((kk * self.NY + jj + PAD) * self.NX + ii + PAD).tolist())
        kk, jj, ii = self._nodes_near(contact, contact, reach)
        flat.update(((kk * self.NY + jj + PAD) * self.NX + ii + PAD).tolist())
        return flat

    def search(self, point, base_z, *, zone_radius, max_bends, max_length, budget,
               use_overlay=False, blocked=(), weight=1.0, released=None, unfenced=False,
               zone_extra=None, base_xy=None, tip_radius=None):
        """Best plate route for one contact, or why there is none.

        Returns a dict: ``status`` ``'found'`` with ``points`` (tip base first,
        plate foot last, straight segments between), or ``'failed'`` with a
        ``reason`` from :data:`REASONS`. ``use_overlay`` adds routes committed
        since the lattice was built; ``blocked`` is a set of extra nodes to
        avoid (a segment that failed its full-resolution check). ``weight`` > 1
        trades optimality for speed when the cost-to-go table no longer
        describes the grid (a re-search against the overlay).

        ``released`` (from :meth:`release_nodes`) are nodes to treat as free
        for this search only, at :data:`RELEASED_COST` times their cost. The
        cost-to-go table did not see them, so the search runs on a relaxed
        copy of it that estimates any node it cannot place by its height.
        ``unfenced`` searches the free map with every releasable shaft taken
        out (a lattice built with ``release``), on the same relaxed table.
        ``zone_extra`` are more nodes to treat like the contact's own tip zone:
        the ones only its own provisional anchor blocks. ``base_xy`` is the
        tip base of a tilted tip (default straight below ``point``) and
        ``tip_radius`` the tip's base radius (default the pillar radius).
        """
        options = {'base_xy': base_xy, 'tip_radius': tip_radius}
        if unfenced:
            saved = self.free, self.F
            self.free, self.F = self.free_unfenced, self.F_unfenced
            try:
                return self._search(point, base_z, zone_radius=zone_radius, max_bends=max_bends,
                                    max_length=max_length, budget=budget, use_overlay=use_overlay,
                                    blocked=blocked, weight=weight, cost=self._relaxed_cost(),
                                    zone_extra=zone_extra, **options)
            finally:
                self.free, self.F = saved
        if released:
            return self._search_released(point, base_z, released, zone_radius=zone_radius,
                                         max_bends=max_bends, max_length=max_length,
                                         budget=budget, use_overlay=use_overlay,
                                         blocked=blocked, weight=weight, zone_extra=zone_extra,
                                         **options)
        return self._search(point, base_z, zone_radius=zone_radius, max_bends=max_bends,
                            max_length=max_length, budget=budget, use_overlay=use_overlay,
                            blocked=blocked, weight=weight, zone_extra=zone_extra, **options)

    def _search_released(self, point, base_z, released, **options):
        free, F = self.free, self.F
        relaxed = self._relaxed_cost()
        nodes = sorted(released)
        saved = [(n, free[n], F[n], relaxed[n]) for n in nodes]
        gx0, gx1, gy0, gy1 = self._goal_box
        for n in nodes:
            x, y, z = self._coords(n)
            free[n] = 1
            F[n] = F[n] * RELEASED_COST
            if z <= 1e-9:
                relaxed[n] = 0.0 if gx0 <= x <= gx1 and gy0 <= y <= gy1 else OUTSIDE_LCD
            else:
                relaxed[n] = z
        try:
            return self._search(point, base_z, cost=relaxed, **options)
        finally:
            for n, was_free, factor, cost in saved:
                free[n], F[n], relaxed[n] = was_free, factor, cost

    def _search(self, point, base_z, *, zone_radius, max_bends, max_length, budget,
                use_overlay=False, blocked=(), weight=1.0, cost=None, zone_extra=None,
                base_xy=None, tip_radius=None):
        x, y, z = (float(v) for v in point)
        bx, by = (x, y) if base_xy is None else (float(base_xy[0]), float(base_xy[1]))
        base_z = float(base_z)
        c = self.cell
        nz, ny, nx = self.shape
        i0 = int(round((bx - self.x0) / c))
        j0 = int(round((by - self.y0) / c))
        if not (0 <= i0 < nx and 0 <= j0 < ny):
            return {'status': 'failed', 'reason': 'out_of_lcd', 'expansions': 0}
        lateral = math.hypot(self.x0 + i0 * c - bx, self.y0 + j0 * c - by)
        k0 = min(nz - 1, int(math.floor((base_z - lateral * self.tangent) / c + 1e-9)))
        if k0 < 0:
            return {'status': 'failed', 'reason': 'blocked_by_model', 'expansions': 0}
        zone = self._zone(x, y, z, (bx, by, base_z), zone_radius,
                          self.pillar_r if tip_radius is None else tip_radius)
        if zone_extra:
            zone |= zone_extra
        start = self._flat(i0, j0, k0)
        stats = {'expansions': 0, 'length_pruned': False, 'overlay_pruned': False,
                 'best_static': math.inf, 'reach_model': False}
        attempts = [(0.0, weight)]
        if max_bends is not None:
            attempts.append((BEND_PENALTY_CELLS * c, max(weight, BEND_WEIGHT)))
        last = None
        for penalty, inflation in attempts:
            nodes = self._astar(start, k0, zone, penalty, max_length, budget - stats['expansions'],
                                use_overlay, blocked, stats, inflation, cost)
            if nodes is None:
                break
            points = self.simplify([(bx, by, base_z)] + [self._coords(n) for n in nodes],
                                   zone, use_overlay, blocked)
            length = sum(math.dist(a, b) for a, b in zip(points, points[1:]))
            bends = len(points) - 2
            last = {'points': points, 'length_mm': length, 'bends': bends}
            if length > max_length + 1e-6:
                return {'status': 'failed', 'reason': 'too_long', 'expansions': stats['expansions'],
                        'foot': points[-1], **last}
            if max_bends is None or bends <= max_bends:
                return {'status': 'found', 'expansions': stats['expansions'], **last}
        if last is not None:
            return {'status': 'failed', 'reason': 'too_many_bends', 'expansions': stats['expansions'],
                    'foot': last['points'][-1], **last}
        if stats.get('budget'):
            reason = 'budget'
        elif stats['best_static'] < OUTSIDE_LCD:
            reason = 'too_long' if stats['length_pruned'] else 'collides_supports'
        elif stats['best_static'] < math.inf:
            reason = 'out_of_lcd'
        elif stats['reach_model'] or stats['overlay_pruned']:
            reason = 'collides_supports'
        else:
            reason = 'blocked_by_model'
        return {'status': 'failed', 'reason': reason, 'expansions': stats['expansions']}

    def _astar(self, start, k0, zone, penalty, max_length, budget, use_overlay, blocked, stats,
               weight=1.0, cost=None):
        """Lattice A*; returns the node path or None. ``weight`` inflates the heuristic.

        The inner loop is written out by hand: it runs tens of millions of
        times on a large part, and a generator or closure per neighbour more
        than doubled the search time.
        """
        free, H, F, reach = self.free, self.H if cost is None else cost, self.F, self.reach_model
        overlay = self._overlay if use_overlay else None
        c = self.cell
        steps = self.steps
        inf = math.inf
        outside = OUTSIDE_LCD
        pruned = False
        best_static = stats['best_static']
        reach_seen = stats['reach_model']

        def node_ok(n):
            if free[n] and (overlay is None or not overlay[n]) and n not in blocked:
                return True
            return n in zone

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
                if not (free[m] and (overlay is None or not overlay[m]) and m not in blocked):
                    if m not in zone:
                        if free[m]:
                            pruned = True
                        continue
                if inter:
                    ok = True
                    for o in inter:
                        q = n + o
                        if not (free[q] and (overlay is None or not overlay[q])
                                and q not in blocked) and q not in zone:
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
                    if reach[m]:
                        reach_seen = True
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
        stats['reach_model'] = reach_seen
        if pruned:
            stats['overlay_pruned'] = True
        if found is None:
            return None
        path = []
        state = found
        while state is not None:
            path.append(state // 64 if bends else state)
            state = parent[state]
        return path[::-1]

    def _visible(self, a, b, zone, use_overlay, blocked):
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
        free = self.free
        overlay = self._overlay if use_overlay else None
        for n in flat.tolist():
            if n in zone:
                continue
            if not free[n] or (overlay is not None and overlay[n]) or n in blocked:
                return False
        return True

    def simplify(self, points, zone, use_overlay=False, blocked=()):
        """Pull a lattice path tight: the farthest visible point, repeatedly.

        A chord between two points of a monotone path slopes at least as
        steeply as the shallowest move between them, so every chord kept is
        printable. The foot is put exactly on the plate.
        """
        points = [tuple(float(v) for v in p) for p in points]
        out = [points[0]]
        anchor = 0
        last = len(points) - 1
        while anchor < last:
            if self._visible(points[anchor], points[last], zone, use_overlay, blocked):
                reach = last
            else:
                low, high = anchor + 1, last
                reach = low
                while low <= high:
                    middle = (low + high) // 2
                    if self._visible(points[anchor], points[middle], zone, use_overlay, blocked):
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
                    and self._visible(merged[-1], out[index + 1], zone, use_overlay, blocked):
                continue
            merged.append(out[index])
        merged.append(out[-1])
        return merged

    def search_all(self, jobs, *, workers=1):
        """Search every job ``(point, base_z, zone_radius, max_bends, max_length, budget,
        zone_extra[, base_xy, tip_radius])``.

        Threads share the read-only lattice; results come back in job order,
        so the outcome does not depend on ``workers``.
        """
        def run(job):
            point, base_z, zone_radius, max_bends, max_length, budget, zone_extra = job[:7]
            base_xy, tip_radius = (tuple(job[7:9]) + (None, None))[:2]
            return self.search(point, base_z, zone_radius=zone_radius, max_bends=max_bends,
                               max_length=max_length, budget=budget, zone_extra=zone_extra,
                               base_xy=base_xy, tip_radius=tip_radius)
        workers = max(1, int(workers))
        if workers == 1 or len(jobs) < 2:
            return [run(job) for job in jobs]
        with ThreadPoolExecutor(max_workers=workers) as pool:
            return list(pool.map(run, jobs))
