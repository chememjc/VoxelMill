"""Validation profiles: which failing checks are only warnings for a given model class.

``strict`` (the default) changes nothing. ``display_model`` is for anatomical
and sculpted parts, where single-pixel voids, tiny air cells and a few
unroutable contacts are part of the shape rather than a defect. Each affected
check is downgraded from ``fail`` to ``warn`` only while it stays within its
stated threshold; beyond it the check still fails. Nothing here hides a
measurement: the report records the value measured and the threshold applied
for every check it looked at.

The rules, as agreed for CT-derived display parts:

- ``raster_connectivity`` (the island check) fails only on an island of at
  least ``support.island_min_area_mm2``, or of at least
  ``support.island_near_base_area_mm2`` within ``support.island_near_base_mm``
  of the model base, that is not inside blocked paint or a contact keep-out.
  These are the thresholds and exemptions island correction uses. An island
  is also exempt when a removed contact left it (``removed_contact``), or when
  island correction's contact on it was unroutable only because blocked paint
  or a keep-out refused a route that fit (``route_blocked_by_protection``).
  Smaller and exempt islands are warnings. Every island is listed with its
  tag. An island the diagnostics did not name cannot be sized and still fails.
- ``overlap`` is set by the same per-layer test as ``raster_connectivity``
  (a component with fewer than ``support.min_overlap_pixels`` on the layer
  below), so it takes the island check's result.
- ``enclosed_voids``: total sealed volume up to ``validation.void_max_total_mm3``;
  -1 means no limit.
- ``drainage_bottlenecks``: never fails unless
  ``validation.drainage_min_opening_mm2`` is above 0 and an opening is below
  it. Sealed volume is judged by ``enclosed_voids`` at printer pitch, not here
  at the coarse drainage pitch.
- ``support_routes``: unroutable contacts are accepted while the island check
  passes; ``validation.max_unroutable`` adds a count limit, and -1 means none.
- ``support_coverage``: ``validation.min_support_coverage``; 0 disables it.
"""
from __future__ import annotations

from .contracts import Diagnostic

#: Diagnostic codes each check raises as errors; they must drop to warnings with the check.
CHECK_DIAGNOSTICS = {
    'raster_connectivity': ('raster_island',),
    'overlap': ('raster_island',),
    'enclosed_voids': ('enclosed_voids',),
    'drainage_bottlenecks': ('drainage_bottleneck',),
    'support_routes': ('incomplete_support_routes',),
    'support_coverage': ('support_coverage',),
}

#: Islands (every tag) and drainage pockets listed in the record. The island
#: cap is the number of islands the layer analysis names under this profile,
#: so the list is complete unless the analysis itself was capped.
LISTED_ISLANDS = 4000
LISTED_POCKETS = 50

PASSING = ('pass', 'warn')


def _island_base(report):
    """The z the near-base rule measures from, and where it came from."""
    exemptions = report.metrics.get('island_exemptions') or {}
    if exemptions.get('base_z_mm') is not None:
        return float(exemptions['base_z_mm']), exemptions.get('base_source') or 'model'
    lowest = report.metrics.get('lowest_material_z_mm')
    if lowest is not None:
        return float(lowest), 'lowest_material'
    return None, 'unknown'


#: Exempt island tags, in the order they are tried; ``actionable`` fails.
ISLAND_TAGS = ('in_blocked', 'removed_contact', 'route_blocked_by_protection',
               'below_threshold')


def _island_tag(details, area, z, thresholds, base_z, pixel_area):
    from .island_guard import is_actionable
    if details.get('in_blocked'):
        return 'in_blocked'
    if details.get('removed_contact_mm') is not None:
        return 'removed_contact'
    if details.get('route_blocked_by') is not None:
        return 'route_blocked_by_protection'
    if pixel_area > 0 and not is_actionable(area, z, thresholds, base_z):
        return 'below_threshold'
    return 'actionable'


def _islands(report, settings):
    from .island_guard import island_thresholds
    thresholds = island_thresholds(settings)
    min_area, near_area, near_mm = thresholds
    base_z, base_source = _island_base(report)
    pitch = report.metrics.get('pixel_pitch_mm') or [0.0, 0.0]
    pixel_area = float(pitch[0]) * float(pitch[1])
    islands = [d for d in report.diagnostics if d.code == 'raster_island']
    total = int(report.metrics.get('island_components') or len(islands))
    listed = []
    for diagnostic in islands:
        details = diagnostic.details or {}
        area = float(details.get('pixels') or 0) * pixel_area
        z = float(diagnostic.position_mm[2]) if diagnostic.position_mm else 0.0
        tag = _island_tag(details, area, z, thresholds, base_z, pixel_area)
        entry = {'position_mm': diagnostic.position_mm, 'layer': diagnostic.layer,
                 'area_mm2': area, 'tag': tag}
        if tag == 'removed_contact':
            entry['removed_contact_mm'] = details['removed_contact_mm']
        elif tag == 'route_blocked_by_protection':
            entry['blocking_region'] = details['route_blocked_by']
            entry['route_reason'] = details.get('route_reason')
        listed.append(entry)
        if tag != 'actionable':
            diagnostic.severity = 'warning'
            diagnostic.details = {**details, 'display_model': tag}
    unnamed = max(0, total - len(islands))
    by_tag = {tag: sum(1 for item in listed if item['tag'] == tag)
              for tag in ('actionable', *ISLAND_TAGS)}
    by_tag['unnamed'] = unnamed
    listed.sort(key=lambda item: (item['tag'] != 'actionable', -item['area_mm2']))
    kept = listed[:LISTED_ISLANDS]
    omitted = {tag: by_tag[tag] - sum(1 for item in kept if item['tag'] == tag)
               for tag in ('actionable', *ISLAND_TAGS)}
    omitted['unnamed'] = unnamed
    failing = by_tag['actionable'] + unnamed
    detail = {
        'threshold': 'support.island_min_area_mm2', 'min_area_mm2': min_area,
        'near_base_area_mm2': near_area, 'near_base_mm': near_mm,
        'base_z_mm': base_z, 'base_source': base_source,
        'exemptions_known': 'island_exemptions' in report.metrics,
        'routing_evidence': (report.metrics.get('island_exemptions') or {}).get(
            'routing_evidence', 'not_recorded'),
        'islands': total, 'actionable': failing, 'unnamed': unnamed, 'by_tag': by_tag,
        'islands_listed': kept, 'listed_capped_at': LISTED_ISLANDS,
        'omitted_by_tag': {tag: count for tag, count in omitted.items() if count},
    }
    return not failing, detail


def _overlap(report, settings):
    island = report.checks.get('raster_connectivity')
    return island in PASSING, {
        'same_evidence_as': 'raster_connectivity', 'raster_connectivity': island,
        'note': 'overlap is the same per-layer test as raster_connectivity (a lit component '
                'with fewer than support.min_overlap_pixels on the layer below); it is not '
                'an overlap between parts, trees or exported components'}


def _enclosed_voids(report, settings):
    limits = settings.get('validation') or {}
    voids = report.metrics.get('enclosed_voids') or {}
    total = float(voids.get('volume_mm3') or 0.0)
    limit = float(limits['void_max_total_mm3'])
    # -1: the sealed cells are listed, never a failure (anatomy keeps its own).
    return limit < 0 or total <= limit, {'measured_total_mm3': total, 'count': voids.get('count'),
                            'threshold': 'void_max_total_mm3', 'limit_mm3': limit}


def _drainage(report, settings):
    limits = settings.get('validation') or {}
    drain = report.metrics.get('drainage') or {}
    floor = float(limits['drainage_min_opening_mm2'])
    listed = list(drain.get('drainage_chambers') or ())
    total = int(drain.get('drainage_chambers_total', len(listed)) or 0)
    smallest = min((float(c['opening_mm2']) for c in listed if 'opening_mm2' in c), default=None)
    pockets = [{'position_mm': c.get('position_mm'), 'opening_mm2': c.get('opening_mm2'),
                'volume_mm3': c.get('volume_mm3')} for c in listed[:LISTED_POCKETS]]
    detail = {'threshold': 'drainage_min_opening_mm2', 'limit_mm2': floor,
              'smallest_opening_mm2': smallest, 'chambers': total,
              'sealed_volume_mm3': float(drain.get('enclosed_volume_mm3') or 0.0),
              'sealed_volume_note': 'sealed volume at the drainage pitch is not a gate here; '
                                    'enclosed_voids judges sealed volume at printer pitch',
              'pockets': pockets, 'pockets_listed_capped_at': LISTED_POCKETS,
              'all_pockets_in': 'metrics.drainage.drainage_chambers'}
    if floor <= 0:
        return True, detail
    # A listing cut at its cap cannot prove every opening clears the floor.
    complete = len(listed) >= total
    return bool(complete and (smallest is None or smallest >= floor)), detail


def _routes(report, settings):
    limits = settings.get('validation') or {}
    supports = report.metrics.get('supports') or {}
    unroutable = int(supports.get('contacts_failed', 0) or 0) + int(
        supports.get('contacts_in_sealed_cavities', 0) or 0)
    limit = int(limits['max_unroutable'])
    island = report.checks.get('raster_connectivity')
    within_count = limit < 0 or unroutable <= limit
    return bool(within_count and island in PASSING), {
        'measured_unroutable': unroutable, 'threshold': 'max_unroutable', 'limit': limit,
        'raster_connectivity': island,
        'rule': 'accepted while the final raster leaves no actionable island'
                + ('' if limit < 0 else ' and the count is within the limit')}


def _coverage(report, settings):
    limits = settings.get('validation') or {}
    supports = report.metrics.get('supports') or {}
    uncovered = float(supports.get('uncovered_fraction', 0.0) or 0.0)
    covered = 1.0 - uncovered
    floor = float(limits['min_support_coverage'])
    return covered >= floor, {'measured_covered_fraction': covered, 'threshold': 'min_support_coverage',
                              'limit': floor,
                              'uncovered_area_mm2': supports.get('uncovered_area_mm2'),
                              'uncovered_area_explained_by_removals_mm2': supports.get(
                                  'uncovered_area_explained_by_removals_mm2'),
                              'removed_contacts_involved': supports.get('removed_contacts_involved'),
                              'uncovered_regions_total': supports.get('uncovered_regions_total')}


#: Evaluation order matters: overlap and support_routes read the island result.
EVALUATORS = {'raster_connectivity': _islands, 'overlap': _overlap,
              'enclosed_voids': _enclosed_voids, 'drainage_bottlenecks': _drainage,
              'support_routes': _routes, 'support_coverage': _coverage}

THRESHOLD_KEYS = ('void_max_total_mm3', 'drainage_min_opening_mm2', 'max_unroutable',
                  'min_support_coverage')
ISLAND_KEYS = ('island_min_area_mm2', 'island_near_base_area_mm2', 'island_near_base_mm')


def _match_records(points, records, tolerance_xy, tolerance_z):
    """For each island point, the protection of an unroutable contact placed on it, or None."""
    import numpy as np
    from scipy.spatial import cKDTree
    protected = [record for record in records or () if record.get('protection')]
    found = [None] * len(points)
    if not protected or not len(points):
        return found
    where = np.asarray([record['position_mm'] for record in protected], dtype=float)
    tree = cKDTree(where[:, :2])
    for index, point in enumerate(points):
        for candidate in tree.query_ball_point(point[:2], tolerance_xy):
            if abs(where[candidate, 2] - point[2]) <= tolerance_z:
                found[index] = protected[candidate]
                break
    return found


def mark_island_exemptions(report, *, paint=None, spacing_mm=None, keepouts=None,
                           base_z_mm=None, removed_contacts=None, unroutable_records=None,
                           removal_radius_mm=None):
    """Record, on each ``raster_island``, what exempts it under display_model.

    - ``in_blocked``: within half a support spacing of a blocked paint mark, or
      where a keep-out forbids contacts, the test island correction applies to
      an island birth (``supports._screen_island_births``).
    - ``removed_contact_mm``: the nearest removed contact within the removal
      radius (half a support spacing unless given), the radius within which
      island correction does not re-add a contact.
    - ``route_blocked_by``: island correction placed a contact on the island and
      the routing record of that contact (``supports.unroutable_records``) shows
      a route that fit and was refused only by a protected region. Matched on
      the island's first pixel, within one pixel diagonal and half a layer.

    ``removed_contacts`` and ``unroutable_records`` of None mean unknown, which
    the report says. ``base_z_mm`` is the lowest model point, which the
    near-base rule measures from. Only the display_model profile reads these.
    """
    import numpy as np
    from .keepout import contact_blocked
    from .paint import normalize_paint
    islands = [d for d in report.diagnostics if d.code == 'raster_island' and d.position_mm]
    paint = normalize_paint(paint)
    radius = (float(removal_radius_mm) if removal_radius_mm is not None
              else (float(spacing_mm) / 2 if spacing_mm else 0.0))
    removed = np.asarray(list(removed_contacts or ()), dtype=float).reshape(-1, 3)
    pitch = report.metrics.get('pixel_pitch_mm') or [0.0, 0.0]
    tolerance_xy = float(np.hypot(*pitch)) + 1e-6
    tolerance_z = float(report.metrics.get('layer_height_mm') or 0.0) / 2 + 1e-6
    if islands:
        points = np.asarray([d.position_mm for d in islands], dtype=float).reshape(-1, 3)
        flags = contact_blocked(points, paint=paint, spacing_mm=spacing_mm, keepouts=keepouts)
        blocked = flags['paint'] | flags['mesh']
        near_removed = [None] * len(points)
        if len(removed) and radius > 0:
            from scipy.spatial import cKDTree
            distance, nearest = cKDTree(removed).query(points, distance_upper_bound=radius)
            near_removed = [None if not np.isfinite(d) else [round(float(v), 4) for v in removed[i]]
                            for d, i in zip(distance, nearest)]
        routes = _match_records(points, unroutable_records, tolerance_xy, tolerance_z)
        for diagnostic, flag, gone, route in zip(islands, blocked.tolist(), near_removed, routes):
            details = {**(diagnostic.details or {}), 'in_blocked': bool(flag)}
            if gone is not None:
                details['removed_contact_mm'] = gone
            if route is not None:
                details['route_blocked_by'] = route['protection']['region']
                details['route_reason'] = route['reason']
            diagnostic.details = details
    report.metrics['island_exemptions'] = {
        'blocked_paint_marks': len(paint['blocked']),
        'keepouts': sum(1 for region in getattr(keepouts, 'regions', ()) or ()
                        if getattr(region, 'path', None) is not None) if keepouts else 0,
        'paint_radius_mm': None if spacing_mm is None else float(spacing_mm) / 2,
        'removed_contacts': None if removed_contacts is None else int(len(removed)),
        'removal_radius_mm': radius,
        'routing_evidence': 'not_recorded' if unroutable_records is None else 'recorded',
        'unroutable_refused_by_protection': sum(
            1 for record in unroutable_records or () if record.get('protection')),
        'islands_in_blocked': sum(1 for d in islands if d.details.get('in_blocked')),
        'islands_near_removed_contacts': sum(
            1 for d in islands if d.details.get('removed_contact_mm') is not None),
        'islands_route_blocked_by_protection': sum(
            1 for d in islands if d.details.get('route_blocked_by') is not None),
        'base_z_mm': None if base_z_mm is None else float(base_z_mm),
        'base_source': 'model' if base_z_mm is not None else None,
        'rule': 'in blocked paint (within half a support spacing of a blocked mark) or in a '
                'keep-out that forbids contacts, as island correction decides; near a removed '
                'contact; or unroutable only because a protected region refused a route that fit',
    }
    return report


def apply_validation_profile(report, settings):
    """Downgrade within-threshold failures to warnings under ``validation.profile``.

    Safe to call more than once, and wherever a report is finished: a check
    that is not currently ``fail`` is left alone, so late-arriving checks (the
    drainage analysis runs after the support checks) are still handled on the
    final call.
    """
    limits = settings.get('validation') or {}
    if limits.get('profile', 'strict') != 'display_model':
        return report
    support = settings.get('support') or {}
    record = report.metrics.setdefault('validation_profile', {
        'profile': 'display_model', 'checks': {},
        'thresholds': {**{key: limits.get(key) for key in THRESHOLD_KEYS},
                       **{f'support.{key}': support.get(key) for key in ISLAND_KEYS}},
        'note': 'listed checks are warnings while within their threshold, failures beyond it'})
    for name, evaluate in EVALUATORS.items():
        if report.checks.get(name) != 'fail':
            continue
        within, detail = evaluate(report, settings)
        record['checks'][name] = {**detail, 'result': 'warn' if within else 'fail'}
        if not within:
            continue
        report.checks[name] = 'warn'
        codes = CHECK_DIAGNOSTICS[name]
        for diagnostic in report.diagnostics:
            if diagnostic.code in codes and diagnostic.severity == 'error':
                diagnostic.severity = 'warning'
        summary = {key: value for key, value in detail.items()
                   if key not in ('islands_listed', 'pockets')}
        report.diagnostics.append(Diagnostic(
            'validation_profile_downgrade',
            f'{name} failed but is within the display_model threshold, so it is a warning',
            severity='warning', details={'check': name, **summary}))
    return report
