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
"""
from __future__ import annotations

import math
import time

import numpy as np

from .assembly import UnionLayerStream, assemble
from .contact_parameters import contact_key
from .contracts import CancellationToken, Canceled, ResourceBudget, no_progress
from .raster import RasterGrid
from .validation import analyze_layers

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


def scan_assembly_islands(union, settings, *, crop_bounds=None, layer_range=None,
                          budget=None, cancel=None, progress=no_progress):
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
    raster_seconds = time.monotonic() - started
    analyze_started = time.monotonic()
    # analyze_layers keeps 128 examples unless told otherwise, and every
    # island it does not name is an island this pass cannot correct. With
    # thousands born at once that cap, not the pass count, was what left
    # islands behind for the exported file to find.
    report = analyze_layers(stream, grid, settings, cancel=cancel, budget=budget,
                            progress=progress, track_voids=False, check_growth=False,
                            max_examples=MAX_FEEDBACK)
    analyze_seconds = time.monotonic() - analyze_started
    diagnostics = [d for d in report.diagnostics if d.code == 'raster_island' and d.position_mm]
    if local:
        diagnostics = [d for d in diagnostics if not d.details.get('touches_crop_edge')]
    count = int(report.metrics.get('island_components') or 0)
    on_edge = int(report.metrics.get('island_components_on_crop_edge') or 0)
    if local:
        count = max(0, count - on_edge)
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
    }


def route_without_islands(model, settings, *, replan, budget=None, cancel=None,
                          progress=no_progress, max_passes=None, extra_contacts=(), extend=None):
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
    """
    budget = budget or ResourceBudget(**settings['resources'])
    cancel = cancel or CancellationToken()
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
    totals = {'mode': 'incremental' if extend is not None else 'full', 'full_routings': 0,
              'incremental_routings': 0, 'fallbacks': [], 'contacts_added': 0,
              'supports_moved': 0, 'removed_superfluous': 0, 'cascade_depth': 0, 'seconds': 0.0}
    for attempt in range(1, max_passes + 1):
        cancel.check()
        # Routing is deterministic in its contacts, so a pass that added no
        # contact would route and assemble exactly the plate it already has.
        routing = None
        if planned_for != extra:
            started = time.monotonic()
            if extend is not None and planned_for is not None and extra[:len(planned_for)] == planned_for:
                routing = _extend_plan(extend, extra[len(planned_for):], totals)
                if not routing.get('fallback'):
                    plan, raft = routing.pop('plan'), routing.pop('raft')
            if routing is None or routing.get('fallback'):
                plan, raft = replan(extra)
                routing = {**(routing or {}), 'mode': 'full'}
                totals['full_routings'] += 1
            # Scans read only the raster groups; the exact union is built
            # once, below, for the plan that is actually returned.
            union = assemble(model, plan.solids, raft, budget=budget, cancel=cancel, exact=False)
            planned_for = list(extra)
            routing['seconds'] = round(time.monotonic() - started, 4)
            totals['seconds'] = round(totals['seconds'] + routing['seconds'], 4)
        bounds = np.asarray(union.bounds, dtype=float).reshape(2, 3)
        layer_count = max(0, math.ceil(bounds[1][2] / layer_height))
        window = (None, None)
        # The first pass has nothing to compare against and the last pass is the
        # verdict, so both scan everything. A middle pass crops only when the
        # pass before it actually added pillars; with nothing new to look at,
        # a local scan would be looking in the wrong place.
        if 1 < attempt < max_passes and added:
            window = local_window(added, settings, layer_count)
        record = scan_assembly_islands(union, settings, crop_bounds=window[0],
                                       layer_range=window[1], budget=budget, cancel=cancel,
                                       progress=progress)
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
    if record is not None and record['scan'] == 'local':
        confirm = scan_assembly_islands(union, settings, budget=budget, cancel=cancel,
                                        progress=progress)
        for item in confirm.get('island_details', ()):
            sizes[contact_key(item['position_mm'])] = item
        confirm['pass'] = len(passes) + 1
        confirm['contacts_added'] = 0
        confirm['confirms_pass'] = record['pass']
        confirm['stopped'] = 'confirmation'
        passes.append(confirm)
        record = confirm
    if plan is not None:
        union = assemble(model, plan.solids, raft, budget=budget, cancel=cancel)
    remaining = int(record['islands']) if record is not None else 0
    metrics = plan.metrics if plan is not None else {}
    for scanned in passes:
        # Sizes are kept for the vetoed list above; the per-island table would
        # only bloat every pass record in the report.
        scanned.pop('island_details', None)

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
    if not report.get('consistent', True):
        reason = 'inconsistent: ' + '; '.join(report.get('problems') or ())
        totals['fallbacks'].append(reason)
        return {'fallback': reason}
    totals['incremental_routings'] += 1
    for key in ('contacts_added', 'supports_moved', 'removed_superfluous'):
        totals[key] += int(report.get(key) or 0)
    totals['cascade_depth'] = max(totals['cascade_depth'], int(report.get('cascade_depth') or 0))
    routing = {'mode': 'incremental', **{key: report[key] for key in _PASS_KEYS if key in report}}
    return {**routing, 'plan': plan, 'raft': raft}
