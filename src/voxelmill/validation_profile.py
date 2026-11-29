"""Validation profiles: which failing checks are only warnings for a given model class.

``strict`` (the default) changes nothing. ``display_model`` is for anatomical
and sculpted parts, where single-pixel voids, tiny air cells and a few
unroutable contacts are part of the shape rather than a defect. Each affected
check is downgraded from ``fail`` to ``warn`` only while it stays within its
stated threshold; beyond it the check still fails. Nothing here hides a
measurement: the report records the value measured and the threshold applied
for every check it looked at.
"""
from __future__ import annotations

from .contracts import Diagnostic

#: Diagnostic codes each check raises as errors; they must drop to warnings with the check.
CHECK_DIAGNOSTICS = {
    'enclosed_voids': ('enclosed_voids',),
    'drainage_bottlenecks': ('drainage_bottleneck',),
    'support_routes': ('incomplete_support_routes',),
    'support_coverage': ('support_coverage',),
}


def _enclosed_voids(report, limits):
    voids = report.metrics.get('enclosed_voids') or {}
    total = float(voids.get('volume_mm3') or 0.0)
    limit = float(limits['void_max_total_mm3'])
    return total <= limit, {'measured_total_mm3': total, 'threshold': 'void_max_total_mm3',
                            'limit_mm3': limit}


def _drainage(report, limits):
    drain = report.metrics.get('drainage') or {}
    floor = float(limits['drainage_min_opening_mm2'])
    void_limit = float(limits['void_max_total_mm3'])
    sealed = float(drain.get('enclosed_volume_mm3') or 0.0)
    listed = list(drain.get('drainage_chambers') or ())
    total = int(drain.get('drainage_chambers_total', len(listed)) or 0)
    smallest = min((float(c['opening_mm2']) for c in listed if 'opening_mm2' in c), default=None)
    detail = {'threshold': 'drainage_min_opening_mm2', 'limit_mm2': floor,
              'smallest_opening_mm2': smallest, 'chambers': total,
              'sealed_volume_mm3': sealed, 'sealed_limit_mm3': void_limit}
    if sealed > void_limit:
        return False, detail
    if floor <= 0:
        return True, detail
    # A listing cut at its cap cannot prove every opening clears the floor.
    complete = len(listed) >= total
    return bool(complete and (smallest is None or smallest >= floor)), detail


def _routes(report, limits):
    supports = report.metrics.get('supports') or {}
    unroutable = int(supports.get('contacts_failed', 0) or 0) + int(
        supports.get('contacts_in_sealed_cavities', 0) or 0)
    limit = int(limits['max_unroutable'])
    return unroutable <= limit, {'measured_unroutable': unroutable, 'threshold': 'max_unroutable',
                                 'limit': limit}


def _coverage(report, limits):
    supports = report.metrics.get('supports') or {}
    uncovered = float(supports.get('uncovered_fraction', 0.0) or 0.0)
    covered = 1.0 - uncovered
    floor = float(limits['min_support_coverage'])
    return covered >= floor, {'measured_covered_fraction': covered, 'threshold': 'min_support_coverage',
                              'limit': floor}


EVALUATORS = {'enclosed_voids': _enclosed_voids, 'drainage_bottlenecks': _drainage,
              'support_routes': _routes, 'support_coverage': _coverage}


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
    record = report.metrics.setdefault('validation_profile', {
        'profile': 'display_model', 'checks': {},
        'thresholds': {key: limits.get(key) for key in (
            'void_max_total_mm3', 'drainage_min_opening_mm2', 'max_unroutable',
            'min_support_coverage')},
        'note': 'listed checks are warnings while within their threshold, failures beyond it'})
    for name, evaluate in EVALUATORS.items():
        if report.checks.get(name) != 'fail':
            continue
        within, detail = evaluate(report, limits)
        record['checks'][name] = {**detail, 'result': 'warn' if within else 'fail'}
        if not within:
            continue
        report.checks[name] = 'warn'
        codes = CHECK_DIAGNOSTICS[name]
        for diagnostic in report.diagnostics:
            if diagnostic.code in codes and diagnostic.severity == 'error':
                diagnostic.severity = 'warning'
        report.diagnostics.append(Diagnostic(
            'validation_profile_downgrade',
            f'{name} failed but is within the display_model threshold, so it is a warning',
            severity='warning', details={'check': name, **detail}))
    return report
