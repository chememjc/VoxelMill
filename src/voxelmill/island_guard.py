"""Route, reslice and add attachments until no islands are left.

The CLI's ``prepare`` has always iterated: route, assemble, reslice, feed the
islands the reslice found back in as extra contacts, repeat. The editor routed
once, so the same geometry could keep islands in the editor that it would never
keep through the CLI. This is that loop on its own, so both callers can run it.

Rasterizing and labeling the whole panel five times is far too slow to do while
someone waits, so the middle passes rasterize only the neighborhood of the
pillars that were just added; nothing else changed. That crop is a convenience
and never a verdict: the first and last passes always scan the whole build, and
``islands_remaining`` and ``resolved`` come from that last full scan alone.

With ``island_handling.mode`` other than ``off`` each scan also tracks island
regions (``island_truncation.IslandTracker``) and classifies them with
:class:`~voxelmill.island_truncation.IslandPolicy`. A truncate-class island is
not work for this loop: it gets no contact and is not counted, and the final
raster removes it (``plan_truncation(final=True)``, done by the caller). One
extra scan of the model alone, before the first routing, finds the
truncate-class islands of the geometry itself so the routing never gives them a
contact either (:class:`IslandScreen`). Mode ``off`` runs none of this.
"""
from __future__ import annotations

import math
import time

import numpy as np

from .assembly import UnionLayerStream, assemble
from .contact_parameters import contact_key
from .contracts import CancellationToken, Canceled, ResourceBudget, no_progress
from .island_truncation import Decision, IslandPolicy, IslandTracker, _record
from .raster import RasterGrid, layers_for_top
from .validation import analyze_layers, occupancy_mask

# Floor on the XY padding around new pillars. A crop tight enough to shave a
# pillar's own footprint would spend the whole pass discarding edge components.
MIN_PAD_MM = 3.0
# Same cap ``pipeline.prepare`` puts on the contacts one pass may feed back.
MAX_FEEDBACK = 4000
# Islands kept as examples in a residual summary.
RESIDUAL_EXAMPLES = 20


def _crop_pad_mm(settings):
    support = settings['support']
    return max(float(support['spacing_mm']) * 4 + float(support['pillar_diameter_mm']), MIN_PAD_MM)


def local_window(contacts, settings, layer_count):
    """XY crop bounds and an inclusive absolute layer range around new contacts.

    The range starts at the plate because a pillar is only as supported as the
    material under it, and ends two layers above the highest new contact so the
    layer that lands on a tip and the one after it are both judged.
    """
    points = np.asarray(contacts, dtype=float).reshape(-1, 3)
    if not len(points):
        return None, None
    pad = _crop_pad_mm(settings)
    low, high = points.min(axis=0), points.max(axis=0)
    bounds = np.array([[low[0] - pad, low[1] - pad, 0.0],
                       [high[0] + pad, high[1] + pad, float(high[2])]], dtype=float)
    layer_height = float(settings['process']['layer_height_mm'])
    last = min(layer_count - 1, int(math.floor(float(high[2]) / layer_height)) + 2)
    return bounds, (0, last)


def island_thresholds(settings):
    """``(min_area_mm2, near_base_area_mm2, near_base_mm)``; all zero means every island counts."""
    support = settings['support']
    return (float(support.get('island_min_area_mm2', 0.0) or 0.0),
            float(support.get('island_near_base_area_mm2', 0.0) or 0.0),
            float(support.get('island_near_base_mm', 0.0) or 0.0))


def is_actionable(area_mm2, z_mm, thresholds, base_z_mm):
    """Whether an island is big enough, or low enough, that it should be corrected.

    The area clause is on when ``island_min_area_mm2`` is above zero and the
    near-base clause when ``island_near_base_mm`` is. With neither on, every
    island is actionable, which is what a run without thresholds always did.
    A speck of a few pixels in the middle of a model is a pixel of noise from
    the grid; the same speck at the base can still be where a print fails.
    """
    min_area, near_area, near_mm = thresholds
    if min_area <= 0 and near_mm <= 0:
        return True
    if min_area > 0 and area_mm2 >= min_area:
        return True
    return bool(near_mm > 0 and base_z_mm is not None and z_mm - base_z_mm <= near_mm
                and area_mm2 >= near_area)


def _lowest_model_z(union):
    """Lowest z of the model group (not the raft), or of the whole build as a fallback."""
    for group in union.groups:
        if group.name == 'model' and len(group.triangles):
            return float(np.min(np.asarray(group.triangles)[..., 2]))
    return float(np.asarray(union.bounds, dtype=float).reshape(2, 3)[0][2])


class _DecisionTracker(IslandTracker):
    """An :class:`IslandTracker` that keeps no runs and measures width only when asked.

    The guard needs decisions, never pixels, and a policy without
    ``small_max_width_mm`` never reads a width, so the per-layer distance
    transform is skipped there.
    """

    def __init__(self, grid, settings, policy, *, budget=None):
        super().__init__(grid, settings, collect_runs=False, budget=budget)
        handling = policy.handling
        self.need_width = bool(handling['truncate_small']) and float(handling['small_max_width_mm']) > 0

    def _widths(self, *args):
        return super()._widths(*args) if self.need_width else {}


class _FromFirstLit:
    """A layer stream that starts at its first layer with material.

    ``analyze_layers`` judges no island on the first layer it sees, so the
    model's own base counts as standing, as it does on its supports.
    """

    def __init__(self, stream):
        self.stream = stream

    def __iter__(self):
        started = False
        for layer in self.stream:
            if not started:
                if not occupancy_mask(layer.mask).any():
                    continue
                started = True
            yield layer

    def __getattr__(self, name):
        if name == 'stream':
            raise AttributeError(name)
        return getattr(self.stream, name)


def _birth_key(birth):
    return contact_key(birth[3])


def _summary(root, decision):
    """What the report lists for one truncate-class island."""
    birth = min(root.births, key=lambda item: item[:3])
    return {'reason': decision.reason, 'layer': int(root.birth_layer),
            'position_mm': [round(float(v), 4) for v in birth[3]],
            'depth_mm': None if math.isinf(root.depth_mm) else float(root.depth_mm),
            'volume_mm3': float(root.volume_mm3)}


class IslandScreen:
    """``island_handling`` decisions for the island births contact selection sees.

    Filled from the scan of the model alone (:func:`scan_model_islands`) and
    from every assembly scan of the guard, keyed by birth position at
    contact-key resolution, so a correction contact (an assembly island's
    birth position) finds its island's decision exactly. A column-field birth
    is on another grid; it is matched to the model scan's island regions by
    layer span (plus and minus one layer) and footprint, grown by two field
    cells and one printer pixel. A birth that falls in a support-class region
    is supported even when it also falls in a truncate-class one.
    ``supports._screen_island_births`` is the reader.
    """

    #: Birth points per region-matching block.
    CHUNK = 1024

    def __init__(self, policy, settings):
        self.policy = policy
        self.layer_height = float(settings['process']['layer_height_mm'])
        pitch = [float(v) for v in settings['printer']['pixel_pitch_mm']]
        self.printer_pitch = max(pitch)
        self.printer_diagonal = math.hypot(*pitch)
        self.removed_as_keepouts = bool(policy.handling['removed_contacts_as_keepouts'])
        self.override_anchors = bool(policy.handling.get('keepout_override_anchors', True))
        self.decisions = {}
        self.model_decisions = {}
        self._regions = np.empty((0, 6), dtype=float)
        self._region_decisions = []

    def register(self, roots, decisions, *, model=False):
        """Remember each root's decision under every one of its birth positions.

        The latest decision for a position wins; ``model`` also keeps it as
        the model scan's, which an assembly scan's cropped view cannot undo.
        """
        for root, decision in zip(roots, decisions):
            for birth in root.births:
                key = _birth_key(birth)
                self.decisions[key] = decision
                if model:
                    self.model_decisions[key] = decision

    def add_regions(self, roots, decisions, grid):
        """Island regions of the model scan, for births on another grid."""
        rows, kept = [], []
        for root, decision in zip(roots, decisions):
            x0 = grid.x0 + root.col_range[0] * grid.dx
            y0 = grid.y0 + root.row_range[0] * grid.dy
            x1 = grid.x0 + root.col_range[1] * grid.dx
            y1 = grid.y0 + (root.row_range[1] + 1) * grid.dy
            rows.append((x0, y0, x1, y1, root.z_range[0], root.z_range[1]))
            kept.append(decision)
        if rows:
            self._regions = np.concatenate((self._regions, np.asarray(rows, dtype=float)))
            self._region_decisions.extend(kept)

    def _match(self, points, pitch_mm, below, above):
        """Per point, the matching region (support-class first), or -1.

        A region spans its layers' centres from ``below`` under the first to
        ``above`` over the last, and its footprint grown by two ``pitch_mm``
        cells and one printer pixel.
        """
        points = np.asarray(points, dtype=float).reshape(-1, 3)
        chosen = np.full(len(points), -1, dtype=np.int64)
        if not len(points) or not len(self._regions):
            return chosen
        pitch = float(pitch_mm) if pitch_mm else self.printer_pitch
        grow = 2.0 * pitch + self.printer_diagonal
        regions = self._regions
        truncate = np.asarray([d.action == 'truncate' for d in self._region_decisions], dtype=bool)
        for at in range(0, len(points), self.CHUNK):
            p = points[at:at + self.CHUNK]
            hit = ((p[:, None, 0] >= regions[None, :, 0] - grow)
                   & (p[:, None, 0] <= regions[None, :, 2] + grow)
                   & (p[:, None, 1] >= regions[None, :, 1] - grow)
                   & (p[:, None, 1] <= regions[None, :, 3] + grow)
                   & (p[:, None, 2] >= regions[None, :, 4] - below)
                   & (p[:, None, 2] <= regions[None, :, 5] + above))
            # Support-class regions sort first, so they win a shared point.
            ranked = hit & ~truncate[None, :]
            first_support = np.where(ranked.any(axis=1), ranked.argmax(axis=1), -1)
            first_any = np.where(hit.any(axis=1), hit.argmax(axis=1), -1)
            chosen[at:at + len(p)] = np.where(first_support >= 0, first_support, first_any)
        return chosen

    def verdicts(self, points, sources=None, *, pitch_mm=None):
        """One :class:`~voxelmill.island_truncation.Decision` or None per birth point."""
        points = np.asarray(points, dtype=float).reshape(-1, 3)
        result = [self.decisions.get(contact_key(point)) for point in points]
        unknown = [index for index, verdict in enumerate(result) if verdict is None]
        if not unknown or not len(self._regions):
            return result
        # Layer z is the layer centre here and may be its bottom on the field.
        rise = 1.5 * self.layer_height
        for index, region in zip(unknown, self._match(points[unknown], pitch_mm, rise, rise).tolist()):
            if region >= 0:
                result[index] = self._region_decisions[region]
        return result

    def keeps_samples(self, points, pitch_mm=None):
        """False for downward-face samples on a truncate-class island of the model scan.

        A sample's z is its face's, at most half a layer under the region's
        first layer centre; the material over the region's last layer (the
        ceiling it joins) is not part of it.
        """
        points = np.asarray(points, dtype=float).reshape(-1, 3)
        chosen = self._match(points, pitch_mm, self.layer_height, 0.0)
        truncate = np.asarray([d.action == 'truncate' for d in self._region_decisions] or [False],
                              dtype=bool)
        return ~((chosen >= 0) & truncate[np.maximum(chosen, 0)])

    def blocked_policy(self, verdict, default):
        """The ``island_policy_in_blocked`` value for one birth in a blocked region.

        A keepout island's decision says how it is supported despite the
        keepout (``support`` or ``fine_tip``); an island only partly in a
        keepout keeps the global ``default`` for the births that are; a birth
        no island explains takes ``in_keepout``, or the override tip when that
        is ``truncate`` (its depth is unknown, so it is supported).
        """
        if verdict is not None and verdict.action == 'support':
            if verdict.override_keepout and verdict.tip in ('support', 'fine_tip'):
                return verdict.tip
            return default
        action = self.policy.in_keepout
        if action in ('support', 'fine_tip'):
            return action
        return self.policy.handling['keepout_override_tip']

    def overrides_keepout(self, verdict):
        """Whether a supported birth in a blocked region is supported despite the keepout.

        Mirrors :meth:`blocked_policy`: true for a keepout island's override
        decision (past ``keepout_max_depth_mm``, or physical mode) and for a
        birth no support decision explains, which is supported for the same
        reason. An island only partly in a keepout follows the global policy.
        """
        if verdict is not None and verdict.action == 'support':
            return bool(verdict.override_keepout)
        return True


def _classify(tracker, policy):
    """``(roots, decisions, keepout sources)`` of one tracked scan."""
    roots = tracker.finish()
    blocked = policy.blocked(roots)
    decisions = [policy.classify(root, entry) for root, entry in zip(roots, blocked)]
    return roots, decisions, [sources for _, sources in blocked]


def scan_model_islands(model, settings, policy, *, screen=None, budget=None, cancel=None,
                       progress=no_progress):
    """Classify the islands of the model alone, standing on its own lowest layer.

    One rasterization of the model group on the printer lattice, tracked and
    classified. The truncate-class islands it finds are what contact
    selection must not support; ``screen`` receives every decision.
    """
    cancel = cancel or CancellationToken()
    budget = budget or ResourceBudget(**settings['resources'])
    started = time.monotonic()
    union = assemble(model, [], None, budget=budget, cancel=cancel, exact=False)
    bounds = np.asarray(union.bounds, dtype=float).reshape(2, 3)
    grid = RasterGrid.for_bounds(bounds, settings)
    layer_height = float(settings['process']['layer_height_mm'])
    layer_count = max(1, layers_for_top(bounds[1][2], layer_height))
    first = min(layer_count - 1, max(0, int(math.floor(bounds[0][2] / layer_height)) - 1))
    stream = UnionLayerStream(union.groups, bounds, settings, grid=grid,
                              layer_range=(first, layer_count - 1), budget=budget, cancel=cancel,
                              progress=progress)
    tracker = _DecisionTracker(grid, settings, policy, budget=budget)
    analyze_layers(_FromFirstLit(stream), grid, settings, cancel=cancel, budget=budget,
                   progress=progress, track_voids=False, check_growth=False, max_examples=0,
                   island_tracker=tracker)
    roots, decisions, _ = _classify(tracker, policy)
    if screen is not None:
        screen.register(roots, decisions, model=True)
        screen.add_regions(roots, decisions, grid)
    truncated = [_summary(root, d) for root, d in zip(roots, decisions) if d.action == 'truncate']
    reasons = {}
    for item in truncated:
        reasons[item['reason']] = reasons.get(item['reason'], 0) + 1
    return {'roots': len(roots), 'truncate_class': len(truncated),
            'support_class': len(roots) - len(truncated), 'truncation_reasons': reasons,
            'islands_truncated': truncated, 'layers_scanned': int(stream.scan_count),
            'seconds': round(time.monotonic() - started, 4)}


def _island_policy_pass(tracker, policy, screen, grid, local, diagnostics):
    """Classify one assembly scan's roots; return the work diagnostics and the tallies.

    In a local scan a root that reaches the crop edge is cut there, so it is
    never truncate-class (it stays the unknown it always was). A root whose
    every birth is a truncate-class birth of the model scan stays truncate-class
    whatever its cropped view says. Diagnostics of truncate-class roots are
    dropped, by birth position, or for a component that joined such a root
    without being its birth, by footprint (a support-class footprint wins).
    """
    roots, decisions, sources = _classify(tracker, policy)
    unknown = set()
    for slot, root in enumerate(roots):
        if screen is not None and decisions[slot].action != 'truncate':
            known = [screen.model_decisions.get(_birth_key(birth)) for birth in root.births]
            if known and all(d is not None and d.action == 'truncate' for d in known):
                decisions[slot] = known[0]
                continue
        if local and (root.row_range[0] <= 0 or root.col_range[0] <= 0
                      or root.row_range[1] >= grid.height - 1 or root.col_range[1] >= grid.width):
            decisions[slot] = Decision('support', flags=('crop_edge',))
            unknown.add(slot)
    if screen is not None:
        # A root cut by the crop is unknown; its births keep what was known.
        screen.register([root for slot, root in enumerate(roots) if slot not in unknown],
                        [d for slot, d in enumerate(decisions) if slot not in unknown])
    truncate_keys, footprints = set(), []
    for root, decision in zip(roots, decisions):
        if decision.action == 'truncate':
            truncate_keys.update((int(b[0]), _birth_key(b)) for b in root.births)
        footprints.append((root.birth_layer, root.last_layer, root.row_range, root.col_range,
                           decision.action == 'truncate'))
    birth_keys = {(int(b[0]), _birth_key(b)) for root in roots for b in root.births}

    def truncated_component(d):
        key = (int(d.layer), contact_key(d.position_mm))
        if key in truncate_keys:
            return True
        if key in birth_keys:
            return False
        col = int(round((d.position_mm[0] - grid.x0) / grid.dx - 0.5))
        row = int(round((d.position_mm[1] - grid.y0) / grid.dy - 0.5))
        inside = [cut for first, last, rows, cols, cut in footprints
                  if first <= d.layer <= last and rows[0] <= row <= rows[1] and cols[0] <= col < cols[1]]
        return bool(inside) and all(inside)
    work, dropped = [], 0
    matched = set()
    for d in diagnostics:
        if truncated_component(d):
            dropped += 1
            matched.add((int(d.layer), contact_key(d.position_mm)))
        else:
            work.append(d)
    # Births past the examples cap have no diagnostic but were counted.
    dropped += len(truncate_keys - matched)
    truncated, remaining, records, reasons = [], [], [], {}
    for ident, (root, decision, source) in enumerate(zip(roots, decisions, sources)):
        records.append(_record(ident, root, decision, source, grid))
        if decision.action == 'truncate':
            truncated.append(_summary(root, decision))
            reasons[decision.reason] = reasons.get(decision.reason, 0) + 1
        else:
            remaining.append(records[-1])
    return work, dropped, {'truncated': truncated, 'reasons': reasons, 'records': records,
                           'remaining': remaining}


def scan_assembly_islands(union, settings, *, crop_bounds=None, layer_range=None,
                          budget=None, cancel=None, progress=no_progress, policy=None, screen=None):
    """Label one assembly's islands, optionally over a cropped sub-volume.

    With no crop this is the same connectivity pass ``validate`` runs, minus
    void tracking. With a crop it answers the same question about part of the
    build and says so: a component that leaves the crop is cut off at the crop
    edge and would read as unsupported, so those components are dropped as
    unknown rather than counted. That is what makes a cropped scan usable at
    all, and why it can never be the last word.

    This also skips the growth/span check (``check_growth=False``): only
    ``island_components``, ``island_components_on_crop_edge`` and
    ``raster_island`` diagnostics are read out of the report below, and
    growth is a separate distance-transform pass over every layer pair that
    this function never looks at, on every one of the 1..max_passes+1 calls
    a `route_without_islands` search makes.

    With an active ``policy`` (``island_truncation.IslandPolicy``) the same
    pass tracks island regions and classifies them: truncate-class islands
    are left out of ``islands``, ``positions`` and the residual, and counted
    in ``islands_truncated`` and ``truncation_reasons`` instead. ``screen``
    (:class:`IslandScreen`) receives the decisions so contact selection can
    read them, and lends the model scan's truncate-class births.
    """
    cancel = cancel or CancellationToken()
    budget = budget or ResourceBudget(**settings['resources'])
    local = crop_bounds is not None or layer_range is not None
    bounds = np.asarray(union.bounds, dtype=float).reshape(2, 3)
    grid_bounds = bounds
    if crop_bounds is not None:
        crop = np.asarray(crop_bounds, dtype=float).reshape(2, 3)
        # Padding that runs past the assembly's own extent only buys empty
        # pixels, so a crop is never allowed to be larger than a full scan.
        grid_bounds = np.stack((np.maximum(crop[0], bounds[0]), np.minimum(crop[1], bounds[1])))
    grid = RasterGrid.for_bounds(grid_bounds, settings)
    # The stream still measures the build from the real assembly bounds, so a
    # cropped scan's layer indices stay the build's own layer indices.
    started = time.monotonic()
    stream = UnionLayerStream(union.groups, bounds, settings, grid=grid,
                              layer_range=layer_range, budget=budget, cancel=cancel,
                              progress=progress)
    tracker = (_DecisionTracker(grid, settings, policy, budget=budget)
               if policy is not None and policy.active else None)
    raster_seconds = time.monotonic() - started
    analyze_started = time.monotonic()
    # analyze_layers keeps 128 examples unless told otherwise, and every
    # island it does not name is an island this pass cannot correct. With
    # thousands born at once that cap, not the pass count, was what left
    # islands behind for the exported file to find.
    report = analyze_layers(stream, grid, settings, cancel=cancel, budget=budget,
                            progress=progress, track_voids=False, check_growth=False,
                            max_examples=MAX_FEEDBACK, island_tracker=tracker)
    analyze_seconds = time.monotonic() - analyze_started
    diagnostics = [d for d in report.diagnostics if d.code == 'raster_island' and d.position_mm]
    if local:
        diagnostics = [d for d in diagnostics if not d.details.get('touches_crop_edge')]
    count = int(report.metrics.get('island_components') or 0)
    on_edge = int(report.metrics.get('island_components_on_crop_edge') or 0)
    if local:
        count = max(0, count - on_edge)
    classified = None
    if tracker is not None:
        diagnostics, dropped, classified = _island_policy_pass(
            tracker, policy, screen, grid, local, diagnostics)
        count = max(0, count - dropped)
    thresholds = island_thresholds(settings)
    base_z = _lowest_model_z(union)
    pixel_area = float(grid.dx * grid.dy)
    details = []
    for d in diagnostics[:MAX_FEEDBACK]:
        area = float(d.details.get('pixels') or 0) * pixel_area
        position = tuple(float(v) for v in d.position_mm)
        details.append({'position_mm': list(position), 'area_mm2': area, 'layer': d.layer,
                        'actionable': is_actionable(area, position[2], thresholds, base_z)})
    # An island the examples cap did not name cannot be sized, so it counts as
    # actionable rather than being quietly waved through.
    non_actionable = sum(1 for item in details if not item['actionable'])
    positions = [tuple(item['position_mm']) for item in details if item['actionable']]
    total = count
    count = max(0, total - non_actionable)
    seconds = time.monotonic() - started
    extra = {}
    if classified is not None:
        extra = {'islands_truncated': len(classified['truncated']),
                 'truncation_reasons': dict(classified['reasons']),
                 # Read and removed by route_without_islands; too large for a pass record.
                 '_classified': classified}
    return {
        'scan': 'local' if local else 'full',
        'islands': count,
        'islands_total': total,
        'islands_non_actionable': non_actionable,
        'positions': positions,
        'positions_truncated': count > len(positions),
        'island_details': details,
        'residual': {'actionable': count, 'non_actionable': non_actionable,
                     'examples': sorted(details, key=lambda item: not item['actionable'])[:RESIDUAL_EXAMPLES]},
        'discarded_on_crop_edge': on_edge if local else 0,
        'layers_scanned': int(stream.scan_count),
        'layer_range': [int(stream.first_index), int(stream.last_index)],
        'grid': [int(grid.width), int(grid.height)],
        'crop_bounds_mm': None if crop_bounds is None else grid_bounds.tolist(),
        'islands_by_layer': sorted({int(d.layer) for d in diagnostics if d.layer is not None}),
        'seconds': seconds,
        'timing': {'raster': raster_seconds, 'analyze': analyze_seconds},
        **extra,
    }


def route_without_islands(model, settings, *, replan, budget=None, cancel=None,
                          progress=no_progress, max_passes=None, extra_contacts=(), extend=None,
                          paint=None, keepouts=None, removed_contacts=None, policy=None):
    """Plan supports, then add attachments under every island until none remain.

    ``replan(extra_contacts)`` returns ``(plan, raft)``; it is a callable so the
    caller keeps its own routing arguments (paint, per-object parameters, the
    column field it already built) instead of this function inventing them.
    ``max_passes`` defaults to ``support.max_island_passes``.

    Only actionable islands (see :func:`is_actionable`) are corrected and
    counted; the rest are reported in ``residual``. With
    ``support.island_until_converged`` the loop may use every pass up to the
    limit, and stops early once nothing actionable is left or the count has not
    fallen for two passes in a row; without it, one pass that does not improve
    ends the search, as it always has.

    The returned ``resolved`` is only ever true on the evidence of a full scan.
    When passes run out with islands left, that is reported as it is, with the
    count and the positions, rather than presented as a routing that worked.
    ``replan`` is called with the user's contacts and the contacts this loop
    added; a removal or a blocked region may veto the latter, and what it
    vetoed comes back in ``islands_left_by_removal`` and
    ``islands_skipped_in_blocked``.

    ``extend(new_contacts)``, when given, adds a pass's new contacts to the
    plan ``replan`` last returned and returns ``(plan, raft, report)``, or
    None when it cannot (``support.island_incremental``, VM-140). A report
    with ``consistent`` false, an error, or None falls back to ``replan``;
    the pass record says why.

    ``policy`` is the ``island_truncation.IslandPolicy`` to classify islands
    with; None builds one from ``settings['island_handling']`` and the
    keepout context ``paint``, ``keepouts`` (a ``keepout.KeepOuts``) and
    ``removed_contacts``, which should be what ``replan`` routes with. A policy
    that is not active (mode ``off``) changes nothing here. An active one adds
    a scan of the model alone before the first routing, publishes an
    :class:`IslandScreen` to every ``plan_supports`` call ``replan`` and
    ``extend`` make (``supports.island_screen_scope``), and counts only
    support-class islands as work: ``islands_remaining``, ``resolved`` and the
    no-progress guard ignore truncate-class ones. The result then also carries
    ``islands_truncated`` (one summary per truncate-class island of the last
    full scan), ``truncation_reasons``, ``island_records`` (every island of
    that scan, as ``island_truncation`` records), ``remaining_candidates``
    (its support-class islands, for ``plan_truncation(final=True)`` to decide),
    ``island_policy`` and ``island_handling`` (the model scan's summary).
    """
    budget = budget or ResourceBudget(**settings['resources'])
    cancel = cancel or CancellationToken()
    if policy is None:
        policy = IslandPolicy.from_settings(settings, paint=paint, keepouts=keepouts,
                                            removed_contacts=removed_contacts)
    screen, scan_options, model_scan = None, {}, None
    if policy.active:
        screen = IslandScreen(policy, settings)
        scan_options = {'policy': policy, 'screen': screen}
        if getattr(model, 'triangles', None) is not None:
            model_scan = scan_model_islands(model, settings, policy, screen=screen, budget=budget,
                                            cancel=cancel, progress=progress)

    def screened(call):
        # Only an active policy publishes a screen; off routes exactly as before.
        if screen is None or call is None:
            return call

        def run(*args):
            from .supports import island_screen_scope
            with island_screen_scope(screen):
                return call(*args)
        return run
    replan, extend = screened(replan), screened(extend)
    if max_passes is None:
        max_passes = settings['support'].get('max_island_passes', 5)
    max_passes = max(1, int(max_passes))
    layer_height = float(settings['process']['layer_height_mm'])
    extra = [tuple(float(v) for v in point) for point in extra_contacts]
    converged = bool(settings['support'].get('island_until_converged', False))
    patience = 2 if converged else 1
    stalled = 0
    passes, previous, added = [], {}, []
    sizes = {}
    plan = raft = union = record = None
    planned_for = None
    # Incremental passes may leave cross bracing out (VM-143); this builds it.
    finish_bracing = None
    totals = {'mode': 'incremental' if extend is not None else 'full', 'full_routings': 0,
              'incremental_routings': 0, 'fallbacks': [], 'contacts_added': 0,
              'supports_moved': 0, 'removed_superfluous': 0, 'cascade_depth': 0, 'seconds': 0.0}

    def reroute():
        """Route ``extra`` and rebuild the assembly; the pass record of that routing, or None."""
        nonlocal plan, raft, union, planned_for, finish_bracing
        # Routing is deterministic in its contacts, so a pass that added no
        # contact would route and assemble exactly the plate it already has.
        if planned_for == extra:
            return None
        routing = None
        started = time.monotonic()
        if extend is not None and planned_for is not None and extra[:len(planned_for)] == planned_for:
            routing = _extend_plan(extend, extra[len(planned_for):], totals)
            if not routing.get('fallback'):
                plan, raft = routing.pop('plan'), routing.pop('raft')
                finish_bracing = routing.pop('finish_bracing')
            routing.pop('finish_bracing', None)
        if routing is None or routing.get('fallback'):
            finish_bracing = None
            plan, raft = replan(extra)
            routing = {**(routing or {}), 'mode': 'full'}
            totals['full_routings'] += 1
        # Scans read only the raster groups; the exact union is built
        # once, below, for the plan that is actually returned.
        union = assemble(model, plan.solids, raft, budget=budget, cancel=cancel, exact=False)
        planned_for = list(extra)
        routing['seconds'] = round(time.monotonic() - started, 4)
        totals['seconds'] = round(totals['seconds'] + routing['seconds'], 4)
        return routing

    def settle():
        """Brace the plan a deferred pass left bare; True when it did."""
        nonlocal plan, raft, union, finish_bracing
        if finish_bracing is None:
            return False
        started = time.monotonic()
        plan, raft = finish_bracing()
        finish_bracing = None
        union = assemble(model, plan.solids, raft, budget=budget, cancel=cancel, exact=False)
        totals['bracing_seconds'] = round(time.monotonic() - started, 4)
        totals['bracing_deferred_passes'] = totals.get('bracing_deferred_passes', 0) + 1
        return True

    for attempt in range(1, max_passes + 1):
        cancel.check()
        routing = reroute()
        bounds = np.asarray(union.bounds, dtype=float).reshape(2, 3)
        layer_count = layers_for_top(bounds[1][2], layer_height)
        window = (None, None)
        # The first pass has nothing to compare against and the last pass is the
        # verdict, so both scan everything. A middle pass crops only when the
        # pass before it actually added pillars; with nothing new to look at,
        # a local scan would be looking in the wrong place.
        if 1 < attempt < max_passes and added:
            window = local_window(added, settings, layer_count)
        record = scan_assembly_islands(union, settings, crop_bounds=window[0],
                                       layer_range=window[1], budget=budget, cancel=cancel,
                                       progress=progress, **scan_options)
        record['pass'] = attempt
        record['contacts_added'] = 0
        if routing is not None:
            record['routing'] = routing
        for item in record.get('island_details', ()):
            sizes[contact_key(item['position_mm'])] = item
        passes.append(record)
        if not record['islands']:
            record['stopped'] = 'no_islands_found'
            break
        # Local counts cover part of the build and full counts cover all of it,
        # so the no-progress guard only compares a pass against the last pass
        # of the same kind. Comparing across kinds would read a smaller window
        # as progress.
        prior = previous.get(record['scan'])
        if prior is not None:
            stalled = stalled + 1 if record['islands'] >= prior else 0
            if stalled >= patience:
                record['stopped'] = 'no_progress'
                break
        previous[record['scan']] = record['islands']
        # Two scans of the same island differ in float noise (a crop moves
        # the grid origin), so compare at the contact-key resolution.
        known = {contact_key(point) for point in extra}
        added = []
        for point in record['positions']:
            key = contact_key(point)
            if key not in known:
                known.add(key)
                added.append(point)
        record['contacts_added'] = len(added)
        extra.extend(added)
    else:
        if record is not None:
            record['stopped'] = 'max_passes'
    # A cropped pass never gets the last word, even a clean one: it did not look
    # at the rest of the build.
    braced = settle()
    if record is not None and (record['scan'] == 'local' or braced):
        confirm = scan_assembly_islands(union, settings, budget=budget, cancel=cancel,
                                        progress=progress, **scan_options)
        for item in confirm.get('island_details', ()):
            sizes[contact_key(item['position_mm'])] = item
        confirm['pass'] = len(passes) + 1
        confirm['contacts_added'] = 0
        confirm['confirms_pass'] = record['pass']
        confirm['stopped'] = 'confirmation'
        if braced:
            confirm['braced'] = True
        passes.append(confirm)
        record = confirm
    fallback = None
    retries = int(policy.handling.get('keepout_fallback_passes', 0) or 0) if screen is not None else 0
    if retries and record is not None and record['scan'] == 'full':
        fallback = {'passes': 0, 'contacts_added': 0, 'islands_before': int(record['islands'])}
        for _ in range(retries):
            cancel.check()
            wanted = [item for item in (record.get('_classified') or {}).get('remaining', ())
                      if item.get('override')]
            known = {contact_key(point) for point in extra}
            fresh = []
            for item in wanted:
                # VM-150: the override contact found no route at the island's
                # first birth; try the island's other birth pixels.
                for point in item.get('birth_positions_mm') or ():
                    key = contact_key(point)
                    if key not in known:
                        known.add(key)
                        fresh.append(tuple(float(v) for v in point))
            if not fresh:
                break
            extra.extend(fresh)
            routing = reroute()
            retry = scan_assembly_islands(union, settings, budget=budget, cancel=cancel,
                                          progress=progress, **scan_options)
            for item in retry.get('island_details', ()):
                sizes[contact_key(item['position_mm'])] = item
            retry['pass'] = len(passes) + 1
            retry['contacts_added'] = len(fresh)
            retry['stopped'] = 'keepout_fallback'
            if routing is not None:
                retry['routing'] = routing
            passes.append(retry)
            record = retry
            fallback['passes'] += 1
            fallback['contacts_added'] += len(fresh)
        if settle():
            confirm = scan_assembly_islands(union, settings, budget=budget, cancel=cancel,
                                            progress=progress, **scan_options)
            for item in confirm.get('island_details', ()):
                sizes[contact_key(item['position_mm'])] = item
            confirm.update(braced=True, stopped='confirmation', confirms_pass=record['pass'],
                           contacts_added=0)
            confirm['pass'] = len(passes) + 1
            passes.append(confirm)
            record = confirm
        fallback['islands_after'] = int(record['islands'])
    if plan is not None:
        union = assemble(model, plan.solids, raft, budget=budget, cancel=cancel)
    remaining = int(record['islands']) if record is not None else 0
    metrics = plan.metrics if plan is not None else {}
    classified = record.get('_classified') if record is not None else None
    for scanned in passes:
        # Sizes are kept for the vetoed list above; the per-island table would
        # only bloat every pass record in the report.
        scanned.pop('island_details', None)
        scanned.pop('_classified', None)

    def sized(entries):
        # The contact that was vetoed was an island position, so the scan that
        # found it already measured it.
        result = []
        for entry in entries or ():
            found = sizes.get(contact_key(entry['position_mm']))
            area = entry['area_mm2'] if entry.get('area_mm2') is not None else (
                found['area_mm2'] if found else None)
            result.append({**entry, 'area_mm2': area})
        return result

    handling = {}
    if screen is not None:
        classified = classified or {'truncated': [], 'reasons': {}, 'records': [], 'remaining': []}
        handling = {
            'islands_truncated': classified['truncated'],
            'truncation_reasons': classified['reasons'],
            'island_records': classified['records'],
            'remaining_candidates': classified['remaining'],
            'island_policy': policy,
            'island_handling': {
                'mode': policy.mode,
                'keepout_fallback': fallback,
                'model_scan': model_scan,
                # Births contact selection gave no contact because they are truncate-class.
                'contacts_withheld': sized(metrics.get('islands_truncated')),
            },
        }
    return {
        'plan': plan,
        'raft': raft,
        'union': union,
        'contacts': list(extra),
        'passes': passes,
        'islands_remaining': remaining,
        'island_positions': list(record['positions']) if record is not None else [],
        'residual': dict(record.get('residual') or {'actionable': remaining, 'non_actionable': 0,
                                                    'examples': []}) if record is not None else
        {'actionable': 0, 'non_actionable': 0, 'examples': []},
        'islands_left_by_removal': sized(metrics.get('islands_left_by_removal')),
        'islands_in_blocked': sized(metrics.get('islands_in_blocked')),
        'islands_skipped_in_blocked': sized(metrics.get('islands_skipped_in_blocked')),
        'max_passes': max_passes,
        'resolved': bool(record is not None and record['scan'] == 'full' and not remaining),
        'routing': totals,
        **handling,
    }


#: What one incremental pass reports, from the planner's report.
_PASS_KEYS = ('contacts_requested', 'contacts_added', 'duplicates', 'vetoed', 'removed_superfluous',
              'supports_moved', 'moved_by_unfence', 'cascade_depth', 'moved_by_depth',
              'moved_positions', 'removed_positions')


def _extend_plan(extend, new_contacts, totals):
    """Add a pass's contacts to the routed plate; a record with ``fallback`` when it could not."""
    try:
        result = extend(list(new_contacts))
    except Exception as error:  # noqa: BLE001 - any failure falls back to a full routing
        if isinstance(error, Canceled):
            raise
        reason = f'{type(error).__name__}: {error}'
        totals['fallbacks'].append(reason)
        return {'fallback': reason}
    if result is None:
        totals['fallbacks'].append('no_router')
        return {'fallback': 'no_router'}
    plan, raft, report = result
    finalize = report.pop('_finish_bracing', None)
    if not report.get('consistent', True):
        reason = 'inconsistent: ' + '; '.join(report.get('problems') or ())
        totals['fallbacks'].append(reason)
        return {'fallback': reason}
    totals['incremental_routings'] += 1
    for key in ('contacts_added', 'supports_moved', 'removed_superfluous'):
        totals[key] += int(report.get(key) or 0)
    totals['cascade_depth'] = max(totals['cascade_depth'], int(report.get('cascade_depth') or 0))
    routing = {'mode': 'incremental', **{key: report[key] for key in _PASS_KEYS if key in report}}
    return {**routing, 'plan': plan, 'raft': raft, 'finish_bracing': finalize}
