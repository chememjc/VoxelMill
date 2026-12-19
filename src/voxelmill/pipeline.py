"""End-to-end preparation: place, repair, support, union, export, re-verify.

The export is checked by reopening the written STL and reslicing it with the
same rasterizer the printer path will use, so the evidence describes the file
that was actually written rather than the in-memory solid. Finding a contact
set that leaves no island is ``island_guard.route_without_islands``'s job: it
searches the in-memory assembly and writes nothing. Only the contact set it
settles on ever gets written and reread, which is the treatment the exported
evidence and any export are built from.
"""
from __future__ import annotations

import dataclasses
from dataclasses import asdict, dataclass, field
import os
from pathlib import Path
import sys
import tempfile
import time

try:
    import resource as _resource
except ImportError:  # Windows
    _resource = None  # type: ignore[assignment]

import numpy as np

from .config import model_class_overlay, resin_usage_from_metrics
from . import geometry
from .contracts import (CancellationToken, Canceled, VoxelMillError, Diagnostic, ResourceBudget,
                        graph_dict, no_progress)
from .mesh import open_stl, write_stl
from .support_export import (assign_trees, exclude_trees, tree_shells,
                             write_graph_json)
from .union_cleanup import clean_union
from .raster import MeshLayerStream, layers_for_top
from .assembly import assemble, RasterParity, volume_tap
from .validation_profile import apply_validation_profile
from .supports import plan_supports, build_column_field, apply_support_validation
from .validation import (analyze_layers, analyze_drainage, drainage_check,
                         attribute_drainage_by_model, attribute_enclosed_voids_by_model,
                         apply_support_void_policy, soften_unattributed_voids)
from .peel import apply_peel_check
from .resources import scratch_parent
from .overhangs import apply_overhang_check
from .island_guard import route_without_islands
from .contact_parameters import contact_key, normalize_contact_parameters
from .stage_timing import StageTimer

CHUNK = 65536


def normalize_extra_model(spec):
    """Canonical, finite pose record shared by CLI, editor and projects."""
    if not isinstance(spec, dict) or not spec.get('path'):
        raise VoxelMillError('invalid_model', 'Added model needs a path')
    result = dict(spec)
    result['path'] = str(result['path'])
    for key, length, default in (('rotate', 3, (0., 0., 0.)),
                                 ('center_offset', 2, (0., 0.)),
                                 ('scale', 3, (1., 1., 1.))):
        values = [float(value) for value in result.get(key, default)]
        if len(values) != length or not np.isfinite(values).all():
            raise VoxelMillError('invalid_model', f'Added model {key} needs {length} finite values')
        result[key] = values
    mirror = result.get('mirror', (False, False, False))
    if len(mirror) != 3 or any(type(value) is not bool for value in mirror):
        raise VoxelMillError('invalid_model', 'Added model mirror needs three booleans')
    result['mirror'] = list(mirror)
    geometry.scale_matrix(result['scale'], result['mirror'])
    result['lift_mm'] = float(result.get('lift_mm', 5.0))
    if not np.isfinite(result['lift_mm']) or result['lift_mm'] < 0:
        raise VoxelMillError('invalid_model', 'Added model lift must be finite and non-negative')
    result['overrides'] = _normalize_extra_overrides(result.get('overrides'))
    # The human name, not the path, is what the object list shows. A project
    # extracts this file to a hash-named temp path on reopen, so the name has
    # to travel separately or the list ends up showing the hash.
    name = spec.get('name')
    result['name'] = name if isinstance(name, str) and name else Path(result['path']).name
    return result


def _normalize_extra_overrides(overrides):
    """Per-object support overlay. Empty means inherit the plate settings."""
    if overrides in (None, {}):
        return {}
    if not isinstance(overrides, dict):
        raise VoxelMillError('invalid_model', 'Added model overrides must be a table')
    unknown = set(overrides) - {'support'}
    if unknown:
        raise VoxelMillError('invalid_model',
                        'Added model overrides may only include a support table, '
                        f'not {sorted(unknown)}')
    support = overrides.get('support') or {}
    if not isinstance(support, dict):
        raise VoxelMillError('invalid_model', 'Added model support overrides must be a table')
    if not support:
        return {}
    from copy import deepcopy
    from .config import DEFAULTS, _merge, validate_settings
    probe = deepcopy(DEFAULTS)
    _merge(probe['support'], support, 'added model overrides.support')
    validate_settings(probe)
    return {'support': dict(support)}


def support_object_groups(settings, extra_models, part_meshes):
    """Per-part sampling groups when an added model carries support overrides.

    The collision field and validation still run on the whole plate. ``None``
    means the caller should sample the repaired union once, as before.
    """
    extras = list(extra_models or ())
    meshes = list(part_meshes or ())
    if not extras or not meshes or len(meshes) != len(extras) + 1:
        return None
    if not any((spec.get('overrides') or {}).get('support') for spec in extras):
        return None
    from copy import deepcopy
    from .config import _merge, validate_settings
    groups = [{'triangles': meshes[0], 'settings': settings, 'override_keys': ()}]
    for spec, mesh in zip(extras, meshes[1:]):
        overlay = (spec.get('overrides') or {}).get('support') or {}
        if overlay:
            merged = deepcopy(settings)
            _merge(merged['support'], overlay, 'added model overrides.support')
            validate_settings(merged)
            groups.append({'triangles': mesh, 'settings': merged,
                           'override_keys': tuple(overlay)})
        else:
            groups.append({'triangles': mesh, 'settings': settings, 'override_keys': ()})
    return groups


def _signed_volume(triangles, cancel):
    """Divergence-theorem volume in chunks; negative means inverted winding."""
    total = 0.0
    for start in range(0, len(triangles), CHUNK):
        cancel.check()
        chunk = np.asarray(triangles[start:start + CHUNK], dtype=np.float64)
        total += float(np.einsum('ij,ij->i', chunk[:, 0],
                                 np.cross(chunk[:, 1], chunk[:, 2])).sum()) / 6.0
    return total


def _materialize(triangles, matrix, directory, cancel, progress):
    """Write placed triangles to a scratch memmap; sources stay untouched."""
    path = Path(directory) / 'placed.f32'
    placed = np.memmap(path, dtype=np.float32, mode='w+', shape=(len(triangles), 3, 3))
    written = 0
    for chunk in geometry.iter_transformed_triangles(triangles, matrix, CHUNK, cancel):
        placed[written:written + len(chunk)] = chunk
        written += len(chunk)
        progress('place', written, len(triangles))
    placed.flush()
    return path, placed


def _append_extra_models(placed, extra_models, settings, directory, budget, cancel, progress):
    """Place more STLs on the same plate. Refuse only model-solid intersections."""
    import manifold3d as m
    solids = []
    try:
        solids.append(geometry.mesh_to_manifold(np.asarray(placed))[0])
    except VoxelMillError as error:
        if error.code not in {'degenerate_triangles', 'weld_rejected', 'invalid_solid',
                              'self_intersections'}:
            raise
        solids.append(None)
    chunks = [np.asarray(placed, dtype=np.float32)]
    parts = []
    for index, spec in enumerate(extra_models):
        spec = normalize_extra_model(spec)
        cancel.check()
        with open_stl(spec['path'], budget, cancel, progress) as mesh:
            placement = geometry.placement_for_triangles(
                mesh.triangles, settings, spec.get('rotate') or (0.0, 0.0, 0.0),
                spec.get('center_offset') or (0.0, 0.0), spec.get('lift_mm', 5.0),
                cancel, spec.get('scale') or (1.0, 1.0, 1.0),
                spec.get('mirror') or (False, False, False))
            triangles = np.concatenate(list(geometry.iter_transformed_triangles(
                mesh.triangles, np.asarray(placement.matrix), CHUNK, cancel)))
        incoming = None
        try:
            incoming = geometry.mesh_to_manifold(triangles)[0]
        except VoxelMillError as error:
            if error.code not in {'degenerate_triangles', 'weld_rejected', 'invalid_solid',
                                  'self_intersections'}:
                raise
            incoming = None
        for existing in solids:
            if existing is None or incoming is None:
                continue
            if not _boxes_overlap(existing.bounding_box(), incoming.bounding_box()):
                continue  # disjoint boxes cannot share volume; skip the exact boolean
            overlap = m.Manifold.batch_boolean([existing, incoming], m.OpType.Intersect)
            if (overlap.status() == m.Error.NoError and not overlap.is_empty()
                    and overlap.volume() > 1e-9):
                raise VoxelMillError(
                    'models_intersect',
                    'Added model collides with another model solid; overlapping support '
                    'envelopes are allowed and the planner treats every part as one field',
                    {'part': index, 'volume_mm3': float(overlap.volume())})
        solids.append(incoming)
        chunks.append(np.asarray(triangles, dtype=np.float32))
        overlay = spec.get('overrides') or {}
        parts.append({'path': str(spec['path']), 'placement': asdict(placement),
                      'triangles': int(len(triangles)),
                      'overrides': overlay})
    combined = np.concatenate(chunks, axis=0)
    path = Path(directory) / 'placed-combined.f32'
    mapped = np.memmap(path, dtype=np.float32, mode='w+', shape=combined.shape)
    mapped[:] = combined
    mapped.flush()
    return mapped, {'parts': parts, 'collision': 'model_solids_only',
                    'supports': 'shared column field and part-to-part routes',
                    'placed_parts': chunks}


def _boxes_overlap(first, second):
    """Whether two ``(min_x, min_y, min_z, max_x, max_y, max_z)`` boxes share volume."""
    return all(first[axis] < second[axis + 3] and second[axis] < first[axis + 3]
               for axis in range(3))


def _reslice(path, settings, budget, cancel, progress, *, track_voids=True, assembly=None,
             islands=None, audit_graph=None):
    """Reopen the written STL and validate it independently at printer pitch.

    ``islands`` turns island truncation on: an active
    ``island_truncation.IslandPolicy`` (decided here on this raster with
    ``plan_truncation(final=True)``) or a ``TruncationPlan`` (used as is on
    the same grid, replayed by seed otherwise). The validation then reads the
    raster with the truncated islands removed, after the union parity check
    and before the resin tap, so connectivity, voids and volume describe the
    pixels that will be printed. The report carries the plan and its grid as
    the attributes ``truncation_plan`` and ``truncation_grid``. None, or a
    policy that is not active, validates exactly as before.

    ``audit_graph`` (the routed support graph of ``assembly``) turns on the
    per-layer intrusion audit (:class:`intrusion.IntrusionTap`): it takes the
    model masks the resin tap already rasterizes and rasterizes only the
    supports, so the audit costs no second model raster. Its
    :class:`intrusion.IntrusionAudit` is the report attribute
    ``intrusion_audit`` (None when no audit ran).
    """
    intrusion = None
    if audit_graph is not None and assembly is not None:
        from .intrusion import IntrusionTap
        intrusion = IntrusionTap(assembly, audit_graph, settings, budget=budget, cancel=cancel)
    try:
        report = _reslice_layers(path, settings, budget, cancel, progress, track_voids,
                                 assembly, islands, intrusion)
    finally:
        if intrusion is not None:
            intrusion.close()
    return report


def _reslice_layers(path, settings, budget, cancel, progress, track_voids, assembly, islands,
                    intrusion):
    """The body of :func:`_reslice`; ``intrusion`` is an unbound IntrusionTap or None."""
    plan = None
    with open_stl(path, budget, cancel) as reopened:
        bounds = np.asarray(reopened.asset.bounds, dtype=float)
        if _islands_requested(islands):
            plan = _final_plan(islands, reopened.triangles, bounds, settings, budget=budget,
                               cancel=cancel, progress=progress)
        stream = MeshLayerStream(reopened.triangles, bounds, settings, budget=budget,
                                 cancel=cancel, progress=progress)
        parity = (RasterParity(stream, assembly, budget=budget, cancel=cancel)
                  if assembly is not None and assembly.solid is None
                  and settings['assembly']['require_raster_parity'] else None)
        source = parity if parity is not None else stream
        if plan is not None and plan.truncated:
            # After parity (which compares the file with the assembly) and
            # before the resin tap (which should count printed pixels).
            from .island_truncation import TruncatingLayerStream
            source = TruncatingLayerStream(source, plan)
        # Resin breakdown: model pixels inside the union, on this same grid.
        # The intrusion audit rides on it: the tap hands over each layer's
        # model mask, so only the supports are rasterized again.
        sink = intrusion.sink if intrusion is not None and intrusion.active else None
        tap = volume_tap(source, assembly, stream.grid, settings, budget=budget, cancel=cancel,
                         model_mask_sink=sink)
        if sink is not None and tap is not None and tap.native is not None:
            # A support group comes with a model raster on the model's window.
            intrusion.bind(tap.window_grid, tap.z_span)
        report = analyze_layers(tap or source, stream.grid, settings, cancel=cancel, budget=budget,
                                progress=progress, track_voids=track_voids)
        if tap is not None:
            report.metrics['raster_volume_by_group'] = tap.volumes()
        report.intrusion_audit = intrusion.finish() if intrusion is not None else None
        report.diagnostics.extend(stream.diagnostics())
        if stream.open_rows:
            report.checks['closed_surface'] = 'fail'
        else:
            report.checks['closed_surface'] = 'pass'
        if parity is not None:
            parity.apply(report)
        if assembly is not None:
            report.diagnostics.extend(assembly.diagnostics())
            if assembly.solid is None and parity is None:
                report.checks['union_raster_parity'] = 'not_run'
        report.checks['plate_fit'] = 'pass' if geometry.envelope_fits(bounds, settings) else 'fail'
        apply_peel_check(report, reopened.triangles, bounds, settings,
                         budget=budget, cancel=cancel, progress=progress)
        report.metrics['reopened'] = {
            'path': str(path), 'sha256': reopened.asset.sha256,
            'triangles': reopened.asset.triangle_count, 'bounds': reopened.asset.bounds,
            'open_rows': stream.open_rows, 'open_layers': stream.open_layers,
            'negative_winding_crossings': stream.negative_winding_crossings,
            'grid': [stream.grid.width, stream.grid.height],
            'crop_origin_px': [stream.grid.column_offset, stream.grid.row_offset],
        }
        grid = stream.grid
    if plan is not None:
        apply_truncation_evidence(report, plan)
        report.truncation_plan = plan
        report.truncation_grid = grid
    return report


#: Truncation records listed in a report; the stored plan always carries them all.
TRUNCATION_RECORD_CAP = 4000


def _islands_requested(islands):
    """Whether ``islands`` asks ``_reslice`` for any truncation at all."""
    from .island_truncation import IslandPolicy
    if islands is None:
        return False
    if isinstance(islands, IslandPolicy):
        return islands.active
    return True


def _final_plan(islands, triangles, bounds, settings, *, budget, cancel, progress):
    """The truncation plan of this raster: decided afresh, reused, or replayed by seed."""
    from .goo import _island_plan, _resolve_islands
    policy, supplied = _resolve_islands(islands, settings)
    if supplied is not None and not supplied.needs_replay:
        pitch = supplied.metrics.get('pixel_pitch_mm')
        wanted = settings['printer']['pixel_pitch_mm']
        if pitch is not None and np.allclose(pitch, wanted, rtol=1e-9, atol=1e-12):
            # A live plan of this very file: no raster pass is needed.
            return supplied
    stream = MeshLayerStream(triangles, bounds, settings, budget=budget, cancel=cancel,
                             progress=progress)
    return _island_plan(policy, supplied, stream, settings, cancel=cancel, budget=budget,
                        progress=progress)


def island_policy(settings, *, paint=None, keepouts=None, removed_contacts=None):
    """``IslandPolicy`` for ``settings`` with the keepout context routing uses."""
    from .island_truncation import IslandPolicy
    return IslandPolicy.from_settings(settings, paint=paint, keepouts=keepouts,
                                      removed_contacts=removed_contacts)


def handling_summary(policy):
    """The policy values a reader needs to judge a truncation report."""
    handling = policy.handling
    return {'mode': policy.mode, 'truncate_small': bool(handling['truncate_small']),
            'small_max_depth_mm': float(handling['small_max_depth_mm']),
            'small_max_area_mm2': float(handling['small_max_area_mm2']),
            'small_max_width_mm': float(handling['small_max_width_mm']),
            'in_keepout': handling['in_keepout'], 'in_keepout_resolved': policy.in_keepout,
            'keepout_max_depth_mm': float(handling['keepout_max_depth_mm']),
            'keepout_override_tip': handling['keepout_override_tip'],
            'keepout_override_anchors': bool(handling['keepout_override_anchors']),
            'removed_contacts_as_keepouts': bool(handling['removed_contacts_as_keepouts']),
            'remaining': handling['remaining'],
            'remaining_max_volume_mm3': float(handling['remaining_max_volume_mm3'])}


def _first_position(records):
    for record in records:
        positions = record.get('birth_positions_mm') or []
        if positions:
            return list(positions[0])
    return None


def apply_truncation_evidence(report, plan):
    """Diagnostics and ``metrics['island_truncation']`` for a final truncation plan.

    ``islands_truncated`` (warning) when anything was removed;
    ``islands_remaining`` (error) for every island ``remaining = fail``
    refused to remove, which fails the report the way any error does, so the
    export follows the usual ``allow_unresolved`` rule;
    ``island_over_volume_cap`` (warning) for islands kept because removing
    them would exceed ``remaining_max_volume_mm3``.
    """
    totals, counts = plan.totals(), plan.counts()
    truncated = plan.truncated
    volume = float(sum(entry['volume_mm3'] for entry in totals.values()))
    failed = [record for record in plan.records if record['action'] == 'fail']
    capped = [record for record in plan.records
              if record['action'] == 'keep' and 'over_volume_cap' in (record.get('flags') or ())]
    report.metrics['island_truncation'] = {
        'mode': plan.metrics.get('mode'), 'truncated': len(truncated), 'volume_mm3': volume,
        'totals': totals, 'counts': counts, 'failed': len(failed), 'over_volume_cap': len(capped),
        'replayed': bool(plan.metrics.get('replayed', False))}
    if truncated:
        report.diagnostics.append(Diagnostic(
            'islands_truncated',
            f'{len(truncated)} island(s) were truncated ({volume:.4g} mm3); the printed part '
            'differs from the STL there', severity='warning',
            position_mm=_first_position(truncated), details={'totals': totals}))
    if failed:
        report.diagnostics.append(Diagnostic(
            'islands_remaining',
            f'{len(failed)} island(s) remain unsupported and island_handling.remaining is fail',
            severity='error', position_mm=_first_position(failed),
            details={'count': len(failed), 'islands': [dict(record) for record in failed[:20]]}))
    fallback = [record for record in truncated
                if 'keepout_fallback' in (record.get('flags') or ())]
    if fallback:
        report.diagnostics.append(Diagnostic(
            'island_keepout_fallback',
            f'{len(fallback)} keepout island(s) found no route after the retries and were truncated '
            'within island_handling.keepout_fallback_max_volume_mm3 '
            f'({sum(r["volume_mm3"] for r in fallback):.4g} mm3)',
            severity='warning', position_mm=_first_position(fallback),
            details={'count': len(fallback),
                     'islands': [{'id': r['id'], 'volume_mm3': r['volume_mm3'],
                                  'birth_positions_mm': (r.get('birth_positions_mm') or [])[:1]}
                                 for r in fallback[:20]]}))
    unroutable = [record for record in capped if 'keepout_unroutable' in (record.get('flags') or ())]
    if unroutable:
        report.diagnostics.append(Diagnostic(
            'island_keepout_unroutable',
            f'{len(unroutable)} keepout island(s) found no route, even after retrying at their other '
            'birth pixels, and are too large to truncate: raise '
            'island_handling.keepout_fallback_max_volume_mm3 (largest '
            f'{max(r["volume_mm3"] for r in unroutable):.4g} mm3) to remove them, or support them '
            'by hand with an added contact', severity='warning',
            position_mm=_first_position(unroutable),
            details={'count': len(unroutable),
                     'islands': [{'id': r['id'], 'volume_mm3': r['volume_mm3'],
                                  'birth_positions_mm': (r.get('birth_positions_mm') or [])[:1]}
                                 for r in unroutable[:20]]}))
    if capped:
        report.diagnostics.append(Diagnostic(
            'island_over_volume_cap',
            f'{len(capped)} remaining island(s) were kept because removing them would exceed '
            'island_handling.remaining_max_volume_mm3; they will not print unless supported',
            severity='warning', position_mm=_first_position(capped),
            details={'count': len(capped),
                     'islands': [{'id': r['id'], 'volume_mm3': r['volume_mm3'],
                                  'birth_positions_mm': (r.get('birth_positions_mm') or [])[:1]}
                                 for r in capped[:20]]}))


def truncation_summary(plan, policy, guard=None):
    """``report['islands']['truncation']``: the final plan and how it was reached."""
    records = plan.records
    totals = plan.totals()
    summary = {
        'mode': policy.mode,
        'policy': handling_summary(policy),
        'basis': 'decided on the reslice of the written file (plan_truncation, final=True); '
                 'validation reads that raster with the truncated islands removed',
        'totals': totals, 'counts': plan.counts(),
        'truncated': len(plan.truncated),
        'volume_mm3': float(sum(entry['volume_mm3'] for entry in totals.values())),
        'records': [dict(record) for record in records[:TRUNCATION_RECORD_CAP]],
        'records_truncated': len(records) > TRUNCATION_RECORD_CAP,
        'unmatched_seeds': plan.metrics.get('unmatched_seeds', []),
        'raster_phase_note': plan.metrics.get('raster_phase_note'),
        'plan': plan.to_dict(),
    }
    handling = (guard or {}).get('island_handling')
    if handling is not None:
        scan = handling.get('model_scan')
        withheld = handling.get('contacts_withheld') or []
        summary['model_scan'] = (None if scan is None else
                                 {key: value for key, value in scan.items()
                                  if key != 'islands_truncated'})
        summary['contacts_withheld'] = {'count': len(withheld), 'examples': withheld[:64]}
        summary['guard'] = {'islands_truncated': len(guard.get('islands_truncated') or ()),
                            'truncation_reasons': dict(guard.get('truncation_reasons') or {}),
                            'remaining_candidates': len(guard.get('remaining_candidates') or ())}
    return summary


def validate_stl(source, settings, *, budget=None, cancel=None, progress=no_progress,
                 drainage=True, track_voids=True):
    """Reslice an existing STL and check it, with no placement and no export.

    The CLI's ``validate`` and the editor's *Validate STL* both call this, so
    the two cannot answer the same question differently. Nothing is written and
    the source is never modified.
    """
    budget = budget or ResourceBudget(**settings['resources'])
    cancel = cancel or CancellationToken()
    timer = StageTimer()
    with timer.stage('load'):
        opened = open_stl(source, budget, cancel, progress)
    with opened as mesh:
        load_diagnostics = list(mesh.diagnostics)
        bounds = np.asarray(mesh.asset.bounds, dtype=float)
        with timer.stage('reslice'):
            stream = MeshLayerStream(mesh.triangles, bounds, settings, budget=budget, cancel=cancel,
                                     progress=progress)
            report = analyze_layers(stream, stream.grid, settings, cancel=cancel, budget=budget,
                                    progress=progress, track_voids=track_voids)
            report.diagnostics.extend(load_diagnostics)
            report.diagnostics.extend(stream.diagnostics())
            report.checks['closed_surface'] = 'fail' if stream.open_rows else 'pass'
            report.checks['plate_fit'] = 'pass' if geometry.envelope_fits(bounds, settings) else 'fail'
            apply_peel_check(report, mesh.triangles, bounds, settings,
                             budget=budget, cancel=cancel, progress=progress)
            report.metrics['open_rows'] = stream.open_rows
            report.metrics['source'] = {'path': str(mesh.asset.path), 'sha256': mesh.asset.sha256,
                                        'triangles': mesh.asset.triangle_count,
                                        'bounds': mesh.asset.bounds}
        if drainage:
            with timer.stage('drainage'):
                drain = analyze_drainage(mesh.triangles, bounds, settings, budget=budget,
                                         cancel=cancel, progress=progress)
                report.metrics['drainage'] = drain
                report.checks['drainage_bottlenecks'] = drainage_check(drain)
        else:
            report.checks['drainage_bottlenecks'] = 'not_run'
    soften_unattributed_voids(report, settings)
    apply_validation_profile(report, settings)
    report.metrics['timing'] = timer.as_dict()
    return report


def inspect_stl(source, settings, *, budget=None, cancel=None, progress=no_progress,
                self_intersections=True):
    """Full-resolution mesh inventory, shared by the CLI and the editor."""
    from .mesh import inspect_mesh
    budget = budget or ResourceBudget(**settings['resources'])
    cancel = cancel or CancellationToken()
    with open_stl(source, budget, cancel, progress) as mesh:
        return inspect_mesh(mesh, budget, cancel, progress, self_intersections=self_intersections)


@dataclass
class PrepareRun:
    """State shared by the stages of one :func:`prepare` run.

    Stages read what earlier stages produced and add their own results;
    ``report`` is filled as they go, in the order the evidence is gathered.
    """
    source: Path
    settings: dict
    budget: ResourceBudget
    cancel: CancellationToken
    progress: object
    timer: StageTimer
    report: dict
    scratch: object
    started: float
    # Options resolved by _resolve_options
    max_passes: int = 5
    candidate_count: int = 5
    selected_rank: int = 1
    contact_parameters: object = ()
    extra_models: object = ()
    paint: object = None
    object_paint: object = None
    # Export options carried through unchanged; the stages that honour them read these.
    graph_out: object = None
    exclude_trees: object = ()
    components: bool = False
    full_plan: object = None
    keepouts: object = ()
    keepout_set: object = None
    removed_contacts: object = ()
    # Produced by the stages
    asset: dict | None = None
    placement: object = None
    placed: object = None
    load_diagnostics: list = field(default_factory=list)
    transform_note: str | None = None
    part_meshes: object = None
    extra_parts: list = field(default_factory=list)
    model: object = None
    model_triangles: object = None
    plan: object = None
    raft: object = None
    union: object = None
    guard: dict | None = None
    search_passes: list = field(default_factory=list)
    target: Path | None = None
    validation: object = None
    union_bounds: object = None
    fits: bool = True
    # Island truncation (island_handling): the policy that decided, the final
    # plan on the written file's raster, its grid, and requested outputs.
    island_policy: object = None
    truncation_plan: object = None
    truncation_grid: object = None
    truncation_outputs: dict = field(default_factory=dict)
    truncated_mesh_staged: Path | None = None
    # ``prepare(checkpoint=)``: called as cb(stage, **info) before each risky stage.
    checkpoint: object = None
    # The contacts the accepted plan routed (the user's, plus island
    # correction), and the user's own, so the repair can route them again.
    user_contacts: list = field(default_factory=list)
    routed_contacts: list = field(default_factory=list)
    # The island planner kept for the intrusion repair (None when not kept).
    planner: object = None
    planner_note: dict | None = None
    # The per-layer intrusion audit of the last reslice, the plan it audited,
    # and what the repair loop did.
    intrusion: object = None
    intrusion_plan: object = None
    intrusion_repair: dict | None = None


def prepare(source, settings, *, rotate=None, center_offset=(0.0, 0.0), lift_mm=5.0,
            output=None, components=False, budget=None, cancel=None, progress=no_progress,
            allow_unresolved=False, max_passes=None, drainage=True, track_voids=True,
            overhang_check=True, project=None, manual_contacts=(), removed_contacts=(),
            scale=(1.0, 1.0, 1.0), mirror=(False, False, False),
            candidates=None, candidate_rank=None, contact_parameters=(),
            paint=None, extra_models=(), graph_out=None, exclude_trees=(), keepouts=(), on_run=None,
            truncation_stl=None, truncation_stl_style='blocks', truncation_stl_per_reason=False,
            truncated_mesh=None, checkpoint=None):
    """Prepare one part and return a JSON-serializable evidence report.

    The stages run in order: place the primary part, build the model (added
    parts, repair, hollowing), route supports (with the island search when
    automatic), write and reslice the accepted assembly, record the passes,
    run the advisory checks, publish, and optionally save a project. Only the
    reslice of the written file is evidence; everything before it is search.

    ``on_run`` is called with the :class:`PrepareRun` before the stages start,
    so a caller (``reslice``) can reach the plan and assembly afterwards.

    With ``island_handling.mode`` other than ``off`` the guard classifies
    islands with the run's paint, keep-outs and removed contacts, and the
    final truncation plan is decided on the reslice of the written file; the
    validation describes that raster with the truncated islands removed and
    ``report['islands']['truncation']`` lists the plan. ``truncation_stl``
    writes the removed volume (``truncation_stl_style`` ``blocks`` or
    ``smoothed``; ``truncation_stl_per_reason`` adds one file per reason) and
    ``truncated_mesh`` writes the supported mesh minus the removed pixel
    boxes, under the same rule as ``output``.

    The reslice also audits, layer by layer, where a support enters the model
    outside its contact zone (:mod:`intrusion`). With
    ``support.intrusion_repair`` the offending supports are routed again
    around what they hit, or their trees dropped, and the plate is written and
    resliced once more; ``validation.metrics.support_collisions`` reports the
    audit and the repair.

    ``checkpoint``, when given, is called as ``checkpoint(stage, **info)``
    before each stage that may crash or run out of memory (``routing``,
    ``island_guard`` or ``assembly``, ``reslice``, ``repair``, ``audit``,
    ``export``), so a caller can leave a partial report on disk first.
    """
    source = Path(source)
    if output and source.resolve() == Path(output).resolve():
        raise VoxelMillError('source_overwrite', 'Output must differ from the original source')
    if truncation_stl_style not in ('blocks', 'smoothed'):
        raise VoxelMillError('invalid_option', 'truncation_stl_style must be blocks or smoothed')
    for extra in (truncation_stl, truncated_mesh):
        if extra and source.resolve() == Path(extra).resolve():
            raise VoxelMillError('source_overwrite', 'Output must differ from the original source')
    run = PrepareRun(
        source=source, settings=settings,
        budget=budget or ResourceBudget(**settings['resources']),
        cancel=cancel or CancellationToken(), progress=progress, timer=StageTimer(),
        report={}, scratch=None, started=time.monotonic(), checkpoint=checkpoint)
    if on_run is not None:
        on_run(run)
    _resolve_options(run, max_passes, rotate, candidates, candidate_rank, contact_parameters,
                     extra_models, paint)
    run.graph_out = graph_out
    run.components = bool(components)
    run.exclude_trees = tuple(exclude_trees or ())
    run.keepouts = tuple(keepouts or ())
    run.truncation_outputs = {'truncation_stl': truncation_stl, 'style': truncation_stl_style,
                              'per_reason': bool(truncation_stl_per_reason),
                              'truncated_mesh': truncated_mesh}
    run.report.update({'schema_version': 1, 'source': str(source), 'settings': settings,
                       'stages': {}, 'diagnostics': [], 'passes': [],
                       'model_class': settings['assembly'].get('model_class', 'mechanical'),
                       'model_class_overlay': model_class_overlay(settings)})
    run.scratch = tempfile.TemporaryDirectory(prefix='voxelmill-prepare-',
                                              dir=scratch_parent(settings['resources']['scratch_dir']))
    try:
        _place_primary(run, rotate, center_offset, lift_mm, scale, mirror, candidates, candidate_rank)
        _build_model(run)
        _checkpoint(run, 'routing', triangles=int(len(run.model_triangles)))
        _route_supports(run, manual_contacts, removed_contacts)
        _write_and_reslice(run, track_voids)
        _repair_intrusions(run, track_voids)
        _write_truncation_outputs(run)
        _record_passes(run)
        _advisory_checks(run, overhang_check, drainage, track_voids)
        if output:
            _checkpoint(run, 'export', components=bool(components))
        _publish(run, output, allow_unresolved, components)
        if project:
            try:
                _save_project(run, project, rotate, center_offset, lift_mm, candidates,
                              candidate_rank, manual_contacts, removed_contacts,
                              contact_parameters)
            except VoxelMillError as error:
                # The outputs are already written; losing hours of evidence
                # because the archive could not be written helps no one. The
                # report says so and the CLI exits 3.
                run.report['project'] = str(project)
                run.report['project_error'] = {'code': error.code, 'message': str(error),
                                               'details': error.details}
        return _finish_report(run)
    finally:
        _cleanup_scratch(run.scratch)


def _checkpoint(run, stage, **info):
    """Tell the caller a risky stage is about to start; see ``prepare(checkpoint=)``."""
    if run.checkpoint is not None:
        run.checkpoint(stage, **info)
    _injected_stage_failure(stage)


def _injected_stage_failure(stage):
    """Test hook: fail just before ``stage``; inert unless VOXELMILL_TEST_HOOKS=1."""
    if os.environ.get('VOXELMILL_TEST_HOOKS') != '1':
        return
    if os.environ.get('VOXELMILL_TEST_FAIL_STAGE') == stage:
        raise VoxelMillError('test_hook', f'injected failure before the {stage} stage',
                             {'stage': stage})


def _resolve_options(run, max_passes, rotate, candidates, candidate_rank, contact_parameters,
                     extra_models, paint):
    """Check the options that do not need the mesh, before any work starts."""
    settings = run.settings
    if max_passes is None:
        # No caller-supplied cap: the CLI and the editor must agree on how many
        # correction passes are allowed, so both fall back to the same
        # configured limit rather than each guessing their own default.
        max_passes = settings['support'].get('max_island_passes', 5)
    if type(max_passes) is not int or not 1 <= max_passes <= 10:
        raise VoxelMillError('invalid_option', 'max_passes must be an integer from 1 to 10')
    if (candidates is not None or candidate_rank is not None) and rotate != 'auto':
        raise VoxelMillError('invalid_candidate', 'Candidate count and rank require automatic rotation')
    candidate_count = 5 if candidates is None else candidates
    selected_rank = 1 if candidate_rank is None else candidate_rank
    if (type(candidate_count) is not int or not 1 <= candidate_count <= 32 or
            type(selected_rank) is not int or not 1 <= selected_rank <= candidate_count):
        raise VoxelMillError('invalid_candidate', 'Candidate count must be 1 to 32 and rank must lie within that count')
    run.max_passes, run.candidate_count, run.selected_rank = max_passes, candidate_count, selected_rank
    run.contact_parameters = normalize_contact_parameters(contact_parameters, settings)
    run.extra_models = [normalize_extra_model(spec) for spec in extra_models] if extra_models else ()
    # Two shapes reach here. ``--paint`` supplies one plate-coordinate table,
    # which is what routing consumes. A project supplies one local-frame record
    # per object, which cannot be resolved until the placements exist, so it is
    # held back and converted in _build_model.
    from .paint import empty_paint, normalize_object_paint, normalize_paint
    if isinstance(paint, (list, tuple)):
        run.object_paint = normalize_object_paint(paint, len(run.extra_models) + 1)
        run.paint = empty_paint()
    else:
        run.paint = normalize_paint(paint)


def _place_primary(run, rotate, center_offset, lift_mm, scale, mirror, candidates, candidate_rank):
    """Load the source, choose its pose, and write the placed triangles to scratch."""
    settings, report, timer, cancel = run.settings, run.report, run.timer, run.cancel
    lift_mm, lift_record = geometry.effective_lift_mm(settings, lift_mm)
    # open_stl loads in its constructor, so the load stage wraps construction
    # and place runs while the mesh handle is still held open.
    with timer.stage('load'):
        opened = open_stl(run.source, run.budget, cancel, run.progress)
    with opened as mesh:
        asset = asdict(mesh.asset)
        asset['path'] = str(asset['path'])
        report['asset'] = run.asset = asset
        run.load_diagnostics = list(mesh.diagnostics)
        report['diagnostics'].extend(asdict(item) for item in run.load_diagnostics)
        cancel.check()
        clipping = bool(settings['assembly'].get('clip_to_build_volume', False))
        with timer.stage('place'):
            if rotate == 'auto':
                if not np.allclose(scale, 1.0) or any(mirror):
                    raise VoxelMillError(
                        'invalid_placement',
                        'Automatic orientation search does not yet consider scale or mirror; '
                        'give explicit rotation angles when resizing or mirroring a part')
                try:
                    placement = geometry.auto_placement(mesh.triangles, settings, center_offset,
                                                        lift_mm, cancel, finalists=run.candidate_count,
                                                        candidate_rank=run.selected_rank)
                except VoxelMillError as error:
                    # A search that found nothing feasible has not proved that
                    # nothing fits, so with clipping requested the part is still
                    # placed unrotated and the shortfall is measured.
                    if error.code != 'no_feasible_placement' or not clipping:
                        raise
                    placement, _fits, _overflow = geometry.placement_or_overflow(
                        mesh.triangles, settings, (0.0, 0.0, 0.0), center_offset, lift_mm, cancel,
                        scale, mirror)
                    placement.search = {**(placement.search or {}), 'mode': 'auto_search_exhausted',
                                        'reason': 'no orientation fitted; unrotated pose kept for clipping'}
            elif clipping:
                placement, _fits, _overflow = geometry.placement_or_overflow(
                    mesh.triangles, settings, rotate or (0.0, 0.0, 0.0), center_offset, lift_mm,
                    cancel, scale, mirror)
            else:
                placement = geometry.placement_for_triangles(
                    mesh.triangles, settings, rotate or (0.0, 0.0, 0.0), center_offset, lift_mm,
                    cancel, scale, mirror)
            report['placement'] = asdict(placement)
            if lift_record is not None:
                measured = float(placement.bounds[0][2]) - lift_record['raft_top_mm']
                report['stages']['lift_above_raft'] = {
                    **lift_record, 'measured_gap_mm': measured,
                    'measured_gap_on_layer_grid_mm': float(placement.bounds[0][2])
                                                     - lift_record['raft_top_on_grid_mm']}
            if rotate == 'auto':
                report['stages']['orientation_selection'] = {
                    'requested_candidates': run.candidate_count,
                    'available_candidates': len(placement.search.get('ranked_candidates', [])),
                    'selected_rank': placement.search.get('selected_rank'),
                    'persist_as_explicit_pose': candidates is not None or candidate_rank is not None,
                }
            # A resized or mirrored part is a different part.  Say so in the
            # report and as a warning diagnostic that survives into the archive,
            # rather than leaving it to be inferred from a matrix.
            note = geometry.scale_note(placement.scale, placement.mirror)
            report['stages']['transform'] = {
                'scale': list(placement.scale), 'mirror': list(placement.mirror),
                'note': note,
                'source_size_mm': (np.asarray(mesh.asset.bounds, dtype=float)[1]
                                   - np.asarray(mesh.asset.bounds, dtype=float)[0]).tolist(),
                'placed_size_mm': (np.asarray(placement.bounds, dtype=float)[1]
                                   - np.asarray(placement.bounds, dtype=float)[0]).tolist(),
            }
            if note is not None:
                run.transform_note = note
            report['stages']['build_volume'] = {
                'clip_to_build_volume': clipping,
                'fits': bool(geometry.envelope_fits(np.asarray(placement.bounds, dtype=float), settings)),
                'overflow_mm': geometry.envelope_overflow_mm(
                    np.asarray(placement.bounds, dtype=float), settings),
                'build_mm': list(settings['printer']['build_mm']),
                'edge_clearance_mm': settings['printer']['edge_clearance_mm'],
            }
            _placed_path, run.placed = _materialize(mesh.triangles, np.asarray(placement.matrix),
                                                    run.scratch.name, cancel, run.progress)
    run.placement = placement


def _build_model(run):
    """Add the other parts, resolve paint to the plate, repair, and hollow."""
    settings, report, cancel = run.settings, run.report, run.cancel
    if run.extra_models:
        run.placed, extra_report = _append_extra_models(
            run.placed, run.extra_models, settings, run.scratch.name, run.budget, cancel, run.progress)
        run.part_meshes = extra_report.pop('placed_parts', None)
        run.extra_parts = extra_report.get('parts') or []
        report['stages']['extra_models'] = extra_report
    if run.object_paint is not None:
        from .paint import to_plate
        run.paint = to_plate(run.object_paint, [np.asarray(run.placement.matrix, dtype=float)] + [
            np.asarray(part['placement']['matrix'], dtype=float) for part in run.extra_parts])
    signed_volume = _signed_volume(run.placed, cancel)
    with run.timer.stage('repair'):
        drain_keepouts = None
        if settings['repair']['auto_drain_holes'] and run.keepouts:
            from .keepout import KeepOuts
            drain_keepouts = KeepOuts.load(run.keepouts, np.asarray(run.placement.matrix, dtype=float),
                                           budget=run.budget, cancel=cancel)
        from .repair import prepare_repaired_model
        model = prepare_repaired_model(run.placed, settings, budget=run.budget, cancel=cancel,
                                       progress=run.progress, source_volume=signed_volume,
                                       keepouts=drain_keepouts, paint=run.paint)
        report['stages']['repair'] = model.repair
    if settings['hollow']['enabled']:
        from .hollow import apply_hollow
        with run.timer.stage('hollow'):
            model, hollow_report = apply_hollow(model, settings, budget=run.budget, cancel=cancel,
                                                progress=run.progress)
            report['stages']['hollow'] = hollow_report
    if model.cavity_fill is not None:
        report['stages']['cavity_fill'] = model.cavity_fill
    run.model, run.model_triangles = model, model.triangles
    report['stages']['model'] = {'triangles': int(len(model.triangles)),
                                 'volume_mm3': float(model.solid.volume()) if model.solid is not None else None,
                                 'genus': int(model.solid.genus()) if model.solid is not None else None}


def _route_supports(run, manual_contacts, removed_contacts):
    """Plan supports once (manual) or search for a contact set with no island (automatic)."""
    run.removed_contacts = list(removed_contacts or ())
    settings, cancel, budget, progress = run.settings, run.cancel, run.budget, run.progress
    model, model_triangles = run.model, run.model_triangles
    model_bounds = geometry.triangle_bounds(model_triangles, cancel=cancel)
    with run.timer.stage('supports'):
        column_field = build_column_field(model_triangles, model_bounds, settings, budget=budget,
                                          cancel=cancel, progress=progress)
        if run.keepouts:
            from .keepout import KeepOuts
            # The same matrix that placed the model, so a keep-out authored in
            # the input STL's frame lands on the same anatomy.
            run.keepout_set = KeepOuts.load(run.keepouts, np.asarray(run.placement.matrix, dtype=float),
                                            budget=budget, cancel=cancel)
            run.report['stages']['keepouts'] = run.keepout_set.describe()
        user_keys = {contact_key(point) for point in manual_contacts}
        # VM-140: island passes after the first add their contacts to the
        # routed plate instead of routing every contact again.
        incremental = bool(settings['support']['automatic']
                           and settings['support'].get('island_incremental', True))
        planners = []
        run.user_contacts = list(manual_contacts)

        def replan(extra_contacts):
            options = _routing_options(run, column_field, extra_contacts, user_keys)
            if incremental:
                # Only the latest planner is ever extended.
                planners.clear()
                options['planner_out'] = planners
            return plan_supports(model_triangles, model_bounds, settings, **options)

        def extend(new_contacts):
            return planners[-1].extend(new_contacts) if planners else None
        if not settings['support']['automatic']:
            # Manual routing: plan once here. Automatic mode plans inside
            # island_guard via the same replan callable.
            run.plan, run.raft = replan(list(manual_contacts))
            run.routed_contacts = list(manual_contacts)
    if settings['support']['automatic']:
        # The search for a contact set that leaves no island runs on the
        # in-memory assembly and never writes anything; only the accepted
        # result gets written, reread and rechecked.
        _checkpoint(run, 'island_guard', contacts=len(manual_contacts))
        with run.timer.stage('island_guard'):
            guard = route_without_islands(model, settings, replan=replan, budget=budget,
                                          cancel=cancel, progress=progress, max_passes=run.max_passes,
                                          extra_contacts=manual_contacts,
                                          extend=extend if incremental else None,
                                          **_guard_island_context(run))
            # The routing state is large. Only the intrusion repair can use
            # it again, and only when memory allows keeping it.
            run.planner = _keep_planner(run, planners, column_field)
            planners.clear()
            run.plan, run.raft, run.union = guard['plan'], guard['raft'], guard['union']
            run.routed_contacts = list(guard.get('contacts') or ())
        run.guard = guard
        run.report['islands'] = _island_report(settings, guard)
        # A guard that settled on its first, whole-build scan finding
        # nothing to fix ran no real correction. The full reslice reports
        # that identical clean state with actual validation attached, so
        # keeping this scan too would be noise, not evidence.
        if not (len(guard['passes']) == 1 and not guard['passes'][0]['islands']):
            run.search_passes = guard['passes']
    else:
        # automatic=False means the plate is routed by hand; the loop must
        # not go add contacts of its own even if the one pass it is given
        # leaves islands behind.
        _checkpoint(run, 'assembly', support_solids=len(run.plan.solids))
        with run.timer.stage('assemble'):
            run.union = assemble(model, run.plan.solids, run.raft, budget=budget, cancel=cancel)
    run.report['stages']['assembly'] = run.union.report
    _export_trees(run, model)


def _routing_options(run, column_field, extra_contacts, user_keys):
    """The ``plan_supports`` keyword arguments of this run for ``extra_contacts``."""
    settings = run.settings
    # Whatever the guard added on top of the user's own contacts is island
    # correction, which a removal or a blocked region may veto.
    correction = [point for point in extra_contacts if contact_key(point) not in user_keys]
    return dict(field=column_field, budget=run.budget, cancel=run.cancel, progress=run.progress,
                extra_contacts=extra_contacts, removed_contacts=run.removed_contacts,
                contact_parameters=run.contact_parameters, paint=run.paint,
                object_groups=support_object_groups(settings, run.extra_models, run.part_meshes),
                keepouts=run.keepout_set, correction_contacts=correction)


#: The router's state is priced at this many times its column field's arrays
#: (capsule indexes, the route lattice and its distance transform come on top).
PLANNER_RETAIN_FACTOR = 8
#: ... and never below this, for a small field with a large lattice.
PLANNER_RETAIN_FLOOR_BYTES = 64 * 1024**2


def _field_bytes(column_field):
    """Bytes held by the NumPy arrays of a column field.

    ``triangles`` is the model's own array, referenced for the exact
    clearance tests and held by the run anyway, so it is not counted; the
    triangle index built from it is.
    """
    total = sum(int(value.nbytes) for name, value in vars(column_field).items()
                if isinstance(value, np.ndarray) and name != 'triangles')
    index = getattr(column_field, 'triangle_index', None)
    if index is not None:
        total += int(index.ids.nbytes) + int(index.ptr.nbytes)
    return total


def _keep_planner(run, planners, column_field):
    """The last island planner, when the intrusion repair may need it and memory allows.

    Keeping it lets the repair loop re-route a few contacts on the routed
    state instead of routing the whole plate again; dropping it costs only
    that rebuild, so a plate that is short of memory drops it before the
    reslice (the most memory-hungry stage) starts.
    """
    if not planners or not run.settings['support'].get('intrusion_repair', True):
        return None
    grid = column_field.grid
    estimate = max(PLANNER_RETAIN_FLOOR_BYTES,
                   PLANNER_RETAIN_FACTOR * _field_bytes(column_field)
                   + 16 * int(grid.width) * int(grid.height))
    try:
        run.budget.require(estimate, 'keeping the support router for the intrusion repair')
    except VoxelMillError as error:
        if error.code != 'memory_budget':
            raise
        run.planner_note = {'kept': False, 'estimated_bytes': int(estimate),
                            'reason': 'not enough free memory to keep the routed state; the '
                                      'repair routes the plate again if it needs to'}
        return None
    run.planner_note = {'kept': True, 'estimated_bytes': int(estimate)}
    return planners[-1]


def _rebuild_planner(run):
    """Route the accepted contact set again with a planner attached; the planner or None.

    For the intrusion repair when no planner was kept (manual routing, a full
    island search, or too little memory to keep one). The plan is the same
    routing of the same contacts; island births are screened without the
    guard's island screen, which only matters with ``island_handling`` on.
    """
    settings = run.settings
    model_triangles = run.model_triangles
    model_bounds = geometry.triangle_bounds(model_triangles, cancel=run.cancel)
    column_field = build_column_field(model_triangles, model_bounds, settings, budget=run.budget,
                                      cancel=run.cancel, progress=run.progress)
    user_keys = {contact_key(point) for point in run.user_contacts}
    planners = []
    options = _routing_options(run, column_field, list(run.routed_contacts), user_keys)
    options['planner_out'] = planners
    plan_supports(model_triangles, model_bounds, settings, **options)
    return planners[-1] if planners else None


def _guard_island_context(run):
    """The keepout context the guard classifies islands with; nothing when the mode is off.

    Mode off never reads it, so the guard is called exactly as before 0.6.6.
    """
    from .island_truncation import island_settings
    if island_settings(run.settings)['mode'] == 'off':
        return {}
    return {'paint': run.paint, 'keepouts': run.keepout_set,
            'removed_contacts': run.removed_contacts}


def _island_report(settings, guard):
    """What island correction left, and which of it the user's decisions caused."""
    support = settings['support']
    return {
        'residual': guard.get('residual'),
        'thresholds': {'island_min_area_mm2': support.get('island_min_area_mm2', 0.0),
                       'island_near_base_area_mm2': support.get('island_near_base_area_mm2', 0.0),
                       'island_near_base_mm': support.get('island_near_base_mm', 0.0)},
        'until_converged': bool(support.get('island_until_converged', False)),
        'passes': len(guard['passes']),
        'stopped': guard['passes'][-1].get('stopped') if guard['passes'] else None,
        'policy_in_blocked': support.get('island_policy_in_blocked', 'support'),
        'left_by_removal': guard.get('islands_left_by_removal', []),
        'in_blocked': guard.get('islands_in_blocked', []),
        'skipped_in_blocked': guard.get('islands_skipped_in_blocked', []),
        'routing': guard.get('routing'),
        # Only an active island_handling adds this, so mode off reports as before.
        **({'handling': {**handling_summary(guard['island_policy']),
                         'override_anchors_on_keepout': _override_anchor_count(guard.get('plan'))}}
           if guard.get('island_policy') is not None else {}),
    }


def _override_anchor_count(plan):
    """Supports of keepout-overriding islands anchored on blocked paint or a keep-out."""
    metrics = getattr(plan, 'metrics', None) or {}
    return int((metrics.get('override_anchors_on_keepout') or {}).get('count', 0))


def _export_trees(run, model):
    """Number the trees, write the graph file and drop excluded trees from the union.

    Ids are assigned on the full graph first, so ``--exclude-trees`` and the
    graph file always agree on what a number means.
    """
    wanted = run.graph_out or run.exclude_trees or run.components
    if not wanted:
        return
    summary = {'trees': {str(key): value for key, value in assign_trees(run.plan.graph).items()}}
    if run.graph_out:
        summary['graph_out'] = write_graph_json(run.plan.graph, run.graph_out, run.exclude_trees)
    if run.exclude_trees:
        run.full_plan = run.plan
        run.plan, removed = exclude_trees(run.plan, run.exclude_trees)
        summary.update(removed)
        _checkpoint(run, 'assembly', support_solids=len(run.plan.solids))
        with run.timer.stage('exclude_trees'):
            run.union = assemble(model, run.plan.solids, run.raft, budget=run.budget,
                                 cancel=run.cancel)
        run.report['stages']['assembly'] = run.union.report
    run.report['stages']['support_trees'] = summary


def _warn_union_folds(validation, info):
    """Warn when the union cleanup left folds in the exported mesh (VM-096).

    The raster is unaffected, so the GOO is still exact; the warning is about
    the STL, which a strict importer may call non-manifold.
    """
    if not isinstance(info, dict) or info.get('status') not in ('partial', 'unresolved', 'rejected'):
        return
    after = info.get('after') or {}
    left = info.get('folds_left', after)
    validation.diagnostics.append(Diagnostic(
        'union_folds_left',
        f"the union cleanup could not repair every fold (status {info['status']}); the exported "
        'STL may read as non-manifold in a strict importer, while the layer images are unaffected',
        severity='warning', details={'status': info['status'], 'folds_left': left,
                                     'failed': info.get('failed')}))


def _write_and_reslice(run, track_voids):
    """Write the accepted assembly to scratch and validate the written file."""
    settings, union = run.settings, run.union
    if union.solid is not None:
        limit = int(settings['assembly'].get('union_cleanup_max_faces', 0))
        faces = int(union.solid.num_tri())
        if limit and faces <= limit:
            with run.timer.stage('union_cleanup'):
                cleaned, info = clean_union(
                    union.solid, max_collapse_mm=float(settings['assembly']['union_cleanup_max_collapse_mm']),
                    max_seconds=float(settings['assembly']['union_cleanup_max_seconds']))
        else:
            cleaned, info = union.solid, {'status': 'skipped', 'triangles': faces,
                                          'reason': 'disabled' if not limit else 'too_large',
                                          'max_faces': limit}
        run.report['stages']['union_cleanup'] = info
        if cleaned is not union.solid:
            union = run.union = dataclasses.replace(union, solid=cleaned)
    run.union_bounds = np.asarray(union.bounding_box()).reshape(2, 3)
    run.fits = geometry.envelope_fits(run.union_bounds, settings)
    triangles = union.triangle_arrays
    target = Path(run.scratch.name) / 'prepared.stl'
    target.parent.mkdir(parents=True, exist_ok=True)
    with run.timer.stage('write'):
        write_stl(target, triangles, run.cancel, run.progress, canonical=True)
    # The reslice below reads the STL and the groups, never this array; a
    # float64 copy of every face (72 bytes each) need not sit through it.
    del triangles
    run.target = target
    # The accepted contact set always gets the full treatment: written,
    # reread and rechecked by the same rasterizer the printer path uses.
    # Nothing before this is evidence that a check actually ran.
    guard = run.guard
    policy = (guard or {}).get('island_policy')
    if policy is None:
        policy = island_policy(settings, paint=run.paint, keepouts=run.keepout_set,
                               removed_contacts=run.removed_contacts)
    run.island_policy = policy
    if policy.active:
        # What `slice --island-context` needs to decide these islands again.
        from .island_truncation import context_dict
        run.report.setdefault('islands', {})['context'] = context_dict(
            policy, run.keepouts, np.asarray(run.placement.matrix, dtype=float))
    _checkpoint(run, 'reslice', triangles=int(union.num_tri()),
                support_solids=len(run.plan.solids))
    with run.timer.stage('reslice'):
        # An inactive policy is not passed at all, so mode off validates
        # exactly as it always has. The intrusion audit rides along.
        validation = _reslice(target, settings, run.budget, run.cancel, run.progress,
                              track_voids=track_voids, assembly=union,
                              islands=policy if policy.active else None,
                              audit_graph=run.plan.graph)
    run.intrusion = getattr(validation, 'intrusion_audit', None)
    run.intrusion_plan = run.plan if run.intrusion is not None else None
    run.truncation_plan = getattr(validation, 'truncation_plan', None)
    run.truncation_grid = getattr(validation, 'truncation_grid', None)
    if run.truncation_plan is not None:
        run.report.setdefault('islands', {})['truncation'] = truncation_summary(
            run.truncation_plan, policy, guard)
    apply_support_validation(validation, run.plan, settings)
    validation.checks['plate_fit'] = 'pass' if run.fits else 'fail'
    autofit = (run.plan.metrics.get('base') or {}).get('raft_autofit')
    if autofit is not None:
        autofit = {**autofit, 'union_fits': bool(run.fits)}
        run.report['stages']['raft_autofit'] = autofit
    if not run.fits and settings['assembly'].get('clip_to_build_volume', False):
        _measure_prepare_clip(run, validation)
    if not run.fits:
        validation.diagnostics.append(Diagnostic(
            'no_feasible_placement', 'no feasible placement found for the supported assembly',
            details={'bounds': run.union_bounds.tolist(),
                     **({'raft_autofit': autofit} if autofit is not None else {})}))
    _warn_union_folds(validation, run.report['stages'].get('union_cleanup'))
    if guard is not None and guard.get('islands_left_by_removal'):
        left = guard['islands_left_by_removal']
        validation.diagnostics.append(Diagnostic(
            'islands_left_by_removal',
            f'{len(left)} island(s) were left unsupported because their contacts were removed; '
            'they will not print unless supported',
            severity='warning', position_mm=left[0]['position_mm'],
            details={'islands': left[:64], 'count': len(left)}))
    if guard is not None and guard.get('islands_skipped_in_blocked'):
        skipped = guard['islands_skipped_in_blocked']
        validation.diagnostics.append(Diagnostic(
            'islands_skipped_in_blocked',
            f'{len(skipped)} island(s) in blocked regions were left unsupported '
            '(support.island_policy_in_blocked=skip)',
            severity='warning', position_mm=skipped[0]['position_mm'],
            details={'islands': skipped[:64], 'count': len(skipped)}))
    if guard is not None and not guard['resolved']:
        # The guard gave up with islands still on the plate; the full reslice
        # will already fail its own connectivity check on the same evidence,
        # but this says why the search stopped rather than leaving that to be
        # inferred from a pass count.
        validation.diagnostics.append(Diagnostic(
            'correction_incomplete',
            f"Island correction stopped with {guard['islands_remaining']} island(s) still "
            f"unsupported after {len(guard['passes'])} pass(es)",
            severity='warning', details={'islands_remaining': guard['islands_remaining'],
                                         'stopped': (guard['passes'][-1].get('stopped')
                                                    if guard['passes'] else None)}))
    run.validation = validation


def _write_truncation_outputs(run):
    """The truncation STL and the truncated mesh, when asked for.

    The truncation STL is evidence and is always written. The truncated mesh
    is geometry for printing elsewhere, so it is staged here and published by
    :func:`_publish` under the rule that governs ``output``.
    """
    outputs = run.truncation_outputs or {}
    wanted_stl, wanted_mesh = outputs.get('truncation_stl'), outputs.get('truncated_mesh')
    if not (wanted_stl or wanted_mesh):
        return
    section = run.report.setdefault('islands', {}).setdefault('truncation', {})
    plan = run.truncation_plan
    if plan is None:
        reason = 'island_handling.mode is off, so nothing was truncated and nothing was written'
        if wanted_stl:
            section['stl'] = {'status': 'not_run', 'reason': reason, 'path': str(wanted_stl)}
        if wanted_mesh:
            section['truncated_mesh'] = {'status': 'not_run', 'reason': reason,
                                         'path': str(wanted_mesh), 'written': False}
        return
    settings, budget, cancel, progress = run.settings, run.budget, run.cancel, run.progress
    with run.timer.stage('truncation_outputs'):
        if wanted_stl:
            section['stl'] = write_plan_stl(plan, run.truncation_grid, settings, wanted_stl,
                                            style=outputs.get('style', 'blocks'),
                                            per_reason=outputs.get('per_reason', False),
                                            budget=budget, cancel=cancel, progress=progress)
        if wanted_mesh:
            staged = Path(run.scratch.name) / 'truncated.stl'
            union = run.union
            solid = union.solid
            if solid is None:
                arrays = union.triangle_arrays
                solid = arrays[0] if len(arrays) == 1 else np.concatenate(arrays)
            record = truncated_mesh_output(solid, plan, run.truncation_grid, settings, staged,
                                           reference=run.target, budget=budget, cancel=cancel,
                                           progress=progress, validation=run.validation)
            record['path'] = str(wanted_mesh)
            record['written'] = False
            section['truncated_mesh'] = record
            if record.get('status') != 'failed':
                run.truncated_mesh_staged = staged


def write_plan_stl(plan, grid, settings, path, *, style='blocks', per_reason=False, budget=None,
                   cancel=None, progress=no_progress):
    """``truncation_mesh.write_truncation_stl`` for a plan's truncated islands."""
    from .goo import truncation_islands
    from .truncation_mesh import write_truncation_stl
    report = write_truncation_stl(truncation_islands(plan), grid,
                                  float(settings['process']['layer_height_mm']), path,
                                  style=style, per_reason=per_reason, budget=budget, cancel=cancel,
                                  progress=progress)
    if report.get('status') == 'empty':
        report = {**report, 'path': str(path),
                  'reason': 'no island was truncated, so there was no volume to write'}
    return report


def truncated_mesh_output(solid_or_triangles, plan, grid, settings, path, *, reference,
                          budget=None, cancel=None, progress=no_progress, validation=None):
    """Write the mesh minus the plan's removed pixel boxes and check it against the plan.

    ``reference`` is the STL the plan was decided on. Its raster with the
    plan applied is what the printer exposes; the parity check rasterizes the
    written mesh on the same grid and counts the pixels that differ, per
    layer. Pixel boxes leave no pixel centre on a cut face, so the count is
    expected to be zero, or a few pixels where the subtraction rounds. A
    nonzero count adds a ``truncated_mesh_parity`` warning to ``validation``.
    A subtraction that fails is reported with ``status`` ``failed`` and
    nothing is written.
    """
    from .goo import truncation_islands
    from .truncation_mesh import subtract_truncations
    budget = budget or ResourceBudget(**settings['resources'])
    cancel = cancel or CancellationToken()
    layer_height = float(settings['process']['layer_height_mm'])
    try:
        triangles, record = subtract_truncations(solid_or_triangles, truncation_islands(plan), grid,
                                                 layer_height, budget=budget, cancel=cancel)
    except VoxelMillError as error:
        if error.code == 'canceled':
            raise
        if validation is not None:
            validation.diagnostics.append(Diagnostic(
                'truncated_mesh_failed', f'The truncated mesh could not be built: {error}',
                severity='warning', details={'code': error.code}))
        return {'status': 'failed', 'code': error.code, 'message': str(error)}
    write_stl(path, triangles, cancel, progress, canonical=True)
    record = dict(record)
    record['parity'] = truncated_mesh_parity(triangles, reference, plan, settings, budget=budget,
                                             cancel=cancel, progress=progress)
    if record['parity']['differing_pixels'] and validation is not None:
        parity = record['parity']
        validation.diagnostics.append(Diagnostic(
            'truncated_mesh_parity',
            f"The truncated mesh rasterizes {parity['differing_pixels']} pixel(s) differently from "
            'the truncated raster', severity='warning', layer=parity['worst_layer'],
            details=parity))
    return record


def truncated_mesh_parity(triangles, reference, plan, settings, *, budget=None, cancel=None,
                          progress=no_progress):
    """Pixels where the truncated mesh's raster and ``plan.apply`` of ``reference`` differ."""
    budget = budget or ResourceBudget(**settings['resources'])
    cancel = cancel or CancellationToken()
    triangles = np.ascontiguousarray(np.asarray(triangles, dtype=np.float32).reshape(-1, 3, 3))
    total = worst = layers = differing_layers = 0
    worst_layer = None
    with open_stl(reference, budget, cancel) as opened:
        # The reference's bounds give both streams the plan's grid and layer count.
        bounds = np.asarray(opened.asset.bounds, dtype=float)
        expected = MeshLayerStream(opened.triangles, bounds, settings, budget=budget,
                                   cancel=cancel, progress=progress)
        actual = (iter(MeshLayerStream(triangles, bounds, settings, budget=budget, cancel=cancel))
                  if len(triangles) else None)
        for layer in expected:
            want = plan.apply(layer.index, layer.mask)
            got = next(actual).mask if actual is not None else np.zeros_like(want)
            count = int(np.count_nonzero(want != got))
            layers += 1
            if count:
                differing_layers += 1
                total += count
                if count > worst:
                    worst, worst_layer = count, int(layer.index)
    return {'layers': layers, 'differing_pixels': total, 'differing_layers': differing_layers,
            'max_layer_pixels': worst, 'worst_layer': worst_layer,
            'basis': 'the written truncated mesh rasterized on the grid of the file the plan was '
                     "decided on, against that file's raster with the plan applied"}


def _measure_prepare_clip(run, validation):
    """Pixels the build volume removes from the written assembly, split by class."""
    from .goo import _check_export_bounds, _measure_clip
    union = run.union
    _layers, clip = _check_export_bounds(run.union_bounds, run.settings)
    if clip is None:
        return
    group = next((g for g in union.groups if g.name == 'model'), None)
    groups = {}
    if group is not None:
        groups['model'] = group.triangles
    if run.plan.solids:
        groups['support'] = np.concatenate(
            [geometry.manifold_triangles(s, np.float32) for s in run.plan.solids])
    if run.raft is not None:
        groups['raft'] = geometry.manifold_triangles(run.raft, np.float32)
    merged = union.triangle_arrays
    merged = merged[0] if len(merged) == 1 else np.concatenate(merged)
    clip.update(_measure_clip(merged, run.union_bounds, run.settings, clip['retained_layers'],
                              budget=run.budget, cancel=run.cancel, progress=run.progress,
                              groups=groups))
    validation.metrics['clipped'] = clip
    run.report['stages']['build_volume']['clipped_pixels_by_class'] = clip['clipped_pixels_by_class']


def _record_passes(run):
    """Search passes, then the one full reslice pass that carries validation."""
    union, validation = run.union, run.validation
    for search in run.search_passes:
        # A search pass only ever answers "does an island remain"; say so
        # explicitly rather than leaving the shape of a full pass record with
        # keys that were never actually measured for it.
        run.report['passes'].append({
            **search, 'kind': 'search',
            'validation': 'not_run: this pass rasterized the assembly directly and did not '
                          'write or reslice an STL, so peel, raster parity, drainage and '
                          'support-routing checks were never evaluated for it'})
    run.report['passes'].append({
        'pass': len(run.search_passes) + 1, 'kind': 'full_reslice',
        'supports': run.plan.metrics, 'raft': run.raft is not None,
        'union_triangles': int(union.num_tri()), 'union_volume_mm3': union.volume(),
        'union_bounds': run.union_bounds.tolist(), 'plate_fit': bool(run.fits),
        'exported_triangles': union.num_tri(),
        'raster_volume_mm3': validation.metrics.get('raster_volume_mm3'),
        'volume_note': None if union.solid is not None else 'soup signed volume is not physical resin volume',
        'validation': validation.to_dict()})
    if union.report.get('support_cavity_fill') is not None:
        run.report['stages']['support_cavity_fill'] = union.report['support_cavity_fill']


def _advisory_checks(run, overhang_check, drainage, track_voids):
    """Overhang coverage, drainage, support-void attribution and the diagnostics
    that travel with the report."""
    settings, union, validation = run.settings, run.union, run.validation
    cancel, budget, progress = run.cancel, run.budget, run.progress
    policy = settings['repair'].get('support_void_policy', 'fail')
    model_group = next((g for g in union.groups if g.name == 'model'), None)
    support_group = next((g for g in union.groups if g.name == 'supports_and_raft'), None)
    if overhang_check:
        # Advice about orientation and support density, not a gate: a gap here
        # means the router itself left a downward sample uncovered, never that
        # the print is proven to fail.
        contacts = np.asarray([node.position_mm for node in run.plan.graph.nodes
                               if node.kind == 'contact'], dtype=float).reshape(-1, 3)
        apply_overhang_check(validation, run.model_triangles, settings, contacts,
                             budget=budget, cancel=cancel, progress=progress)
    else:
        validation.checks['unsupported_overhangs'] = 'not_run'
    if drainage:
        try:
            with run.timer.stage('drainage'):
                drain = analyze_drainage(union.soup_triangles(budget),
                                         np.asarray(union.bounding_box()).reshape(2, 3),
                                         settings, budget=budget, cancel=cancel, progress=progress)
                if policy != 'fail' and support_group is not None and model_group is not None:
                    model_bounds = geometry.triangle_bounds(model_group.triangles, cancel=cancel)
                    model_drain = analyze_drainage(model_group.triangles, model_bounds, settings,
                                                   budget=budget, cancel=cancel, progress=progress)
                    drain = attribute_drainage_by_model(drain, model_drain)
                validation.checks['drainage_bottlenecks'] = drainage_check(drain)
                validation.metrics['drainage'] = drain
                if drain.get('bottlenecked_components'):
                    validation.diagnostics.append(Diagnostic(
                        'drainage_bottleneck',
                        'Void connects to the exterior only through an orifice below the configured area',
                        details=drain))
        except VoxelMillError as error:
            if error.code == 'canceled':
                raise
            validation.checks['drainage_bottlenecks'] = 'not_run'
            validation.diagnostics.append(Diagnostic(
                'drainage_not_run', str(error), severity='warning', details=error.details))
    else:
        validation.checks['drainage_bottlenecks'] = 'not_run'
    if (policy != 'fail' and support_group is not None and model_group is not None
            and track_voids and validation.metrics.get('enclosed_voids') is not None):
        model_bounds = geometry.triangle_bounds(model_group.triangles, cancel=cancel)
        model_stream = MeshLayerStream(model_group.triangles, model_bounds, settings,
                                       budget=budget, cancel=cancel, progress=progress)
        model_layers = analyze_layers(model_stream, model_stream.grid, settings, cancel=cancel,
                                      budget=budget, progress=progress, track_voids=True)
        attribute_enclosed_voids_by_model(validation.metrics['enclosed_voids'],
                                          model_layers.metrics.get('enclosed_voids'))
    if policy == 'fill' and union.solid is None:
        fill = union.report.get('support_cavity_fill') or {
            'status': 'not_run',
            'operation': 'fill_enclosed_shells',
            'reason': 'support_void_policy=fill needs an exact union solid to decompose',
            'consequence': 'enclosed voids remain; drainage necks are never filled by this policy',
        }
        run.report['stages']['support_cavity_fill'] = fill
        validation.metrics['support_cavity_fill'] = fill
    apply_support_void_policy(validation, settings)
    if (settings.get('validation') or {}).get('profile') == 'display_model':
        _mark_island_exemptions(run, validation)
    apply_validation_profile(validation, settings)
    with run.timer.stage('collision_audit'):
        _collision_audit(run)
    if run.load_diagnostics:
        validation.diagnostics.extend(run.load_diagnostics)
    if run.transform_note is not None:
        # A warning, not an error: the user asked for this and it must not
        # block their export.  It does have to be impossible to miss.
        validation.diagnostics.append(Diagnostic(
            'model_transformed', f'The model was {run.transform_note}', severity='warning',
            details=run.report['stages']['transform']))
    run.report['validation'] = validation.to_dict()
    run.report['support_graph'] = graph_dict(run.plan.graph)


def _mark_island_exemptions(run, validation):
    """Give the display_model island check the regions island correction exempts.

    Blocked paint and contact keep-outs, tested as ``plan_supports`` tests an
    island birth; the removed contacts and the removal radius it uses; the
    routing record of every unroutable contact; and the lowest model point
    for the near-base rule.
    """
    from .island_guard import _lowest_model_z
    from .validation_profile import mark_island_exemptions
    spacing = float(run.settings['support']['spacing_mm'])
    groups = support_object_groups(run.settings, run.extra_models, run.part_meshes)
    if groups:
        spacing = min(float(group['settings']['support']['spacing_mm']) for group in groups)
    mark_island_exemptions(validation, paint=run.paint, spacing_mm=spacing,
                           keepouts=run.keepout_set, base_z_mm=_lowest_model_z(run.union),
                           removed_contacts=run.removed_contacts,
                           unroutable_records=run.plan.metrics.get('unroutable_records'))


def _collision_audit(run):
    """Support-into-part and support-into-support evidence for the plate.

    Support into part comes from the per-layer intrusion audit of the
    reslice (:mod:`intrusion`); a plate sliced some other way (``reslice`` of
    stored supports) is audited here from its assembly groups. Support into
    support comes from the graph capsules. Either always runs: neither needs
    an exact solid, so the audit is never ``not_run``.

    A warning, not a gate: the router keeps every support element clear of the
    model outside its contact zone by construction, and this is the
    independent check of that claim on the printer lattice.
    """
    validation, plan = run.validation, run.plan
    audit = run.intrusion if run.intrusion is not None and run.intrusion_plan is plan else None
    _checkpoint(run, 'audit', support_solids=len(plan.solids), from_reslice=audit is not None)
    if audit is None:
        from .intrusion import audit_assembly
        audit = audit_assembly(run.union, plan.graph, run.settings, budget=run.budget,
                               cancel=run.cancel, progress=run.progress)
        run.intrusion, run.intrusion_plan = audit, plan
    report_support_collisions(validation, audit, plan.graph, repair=run.intrusion_repair)


def report_support_collisions(validation, audit, graph, *, repair=None):
    """Put the intrusion audit and the support-overlap check into ``validation``.

    ``audit`` is an :class:`intrusion.IntrusionAudit` of the plate built from
    ``graph``; ``repair`` the record of an intrusion repair, if one ran. Sets
    ``metrics['support_collisions']``, ``checks['support_collisions']`` and
    the ``support_model_intrusion`` / ``support_overlap`` warnings. Shared by
    ``prepare`` and the editor's export validation.
    """
    from .collisions import support_overlaps
    # Always reported, whatever the intrusion audit found (0.7.1 returned
    # before this on a plate with no exact part solid).
    overlaps = support_overlaps(graph)
    intrusion = audit.report
    metrics = {**intrusion, 'support_overlaps': overlaps['overlaps'],
               'support_overlap_examples': overlaps['examples'],
               'basis': 'per-layer raster of the model AND the supports on the printer lattice, '
                        "outside every contact and model-anchor zone; graph capsules for "
                        'support pairs'}
    if repair is not None:
        metrics['repair'] = repair
    validation.metrics['support_collisions'] = metrics
    found = intrusion['intrusions'] or overlaps['overlaps']
    validation.checks['support_collisions'] = 'warn' if found else 'pass'
    if repair is not None and repair.get('attempted'):
        validation.diagnostics.append(_repair_diagnostic(repair))
    if intrusion['intrusions']:
        worst = intrusion['worst'] or {}
        message = (f"{intrusion['intrusions']} support intrusion(s) into the model outside the "
                   f"contact zones ({intrusion['intrusion_volume_mm3']:.4f} mm3)")
        if worst.get('description'):
            message = f"{message}; the largest: {worst['description']}"
        if repair is not None and repair.get('attempted'):
            message = f'{message}; they remain after the repair'
        elif repair is not None and repair.get('reason'):
            message = f"{message}; not repaired: {repair['reason']}"
        validation.diagnostics.append(Diagnostic(
            'support_model_intrusion', message, severity='warning',
            position_mm=worst.get('center_mm'),
            details={key: intrusion[key] for key in ('intrusions', 'intrusion_volume_mm3',
                                                     'max_thickness_mm', 'worst', 'offenders')}
            | {'examples': intrusion['examples'][:8],
               'suggest': ['support.intrusion_repair', 'support.support_clearance_mm',
                           '--exclude-trees']}))
    if overlaps['overlaps']:
        first = overlaps['examples'][0] if overlaps['examples'] else None
        message = 'Two supports overlap where the support graph does not join them'
        if first is not None:
            message = (f"{message}: {first['description']}"
                       + (f" ({overlaps['overlaps'] - 1} more)" if overlaps['overlaps'] > 1 else ''))
        validation.diagnostics.append(Diagnostic(
            'support_overlap', message, severity='warning',
            position_mm=first['position_mm'] if first is not None else None,
            details={'overlaps': overlaps['overlaps'], 'examples': overlaps['examples'][:8],
                     'suggest': ['support_clearance_mm', 'spacing_mm']}))


#: Contacts and trees named in the repair warning's message; the details list them all.
REPAIR_MESSAGE_ITEMS = 8


def _repair_diagnostic(repair):
    """The warning that lists what the intrusion repair moved or removed."""
    def listed(items):
        shown = ', '.join(str(item) for item in items[:REPAIR_MESSAGE_ITEMS])
        return shown + (f' and {len(items) - REPAIR_MESSAGE_ITEMS} more'
                        if len(items) > REPAIR_MESSAGE_ITEMS else '')

    parts = []
    if repair['rerouted']:
        parts.append(f"re-routed {len(repair['rerouted'])} support(s)")
    if repair['dropped']:
        parts.append(f"left {len(repair['dropped'])} contact(s) without a support")
    if repair['dropped_trees']:
        parts.append(f"dropped tree(s) {listed(repair['dropped_trees'])}")
    done = '; '.join(parts) or 'changed nothing'
    contacts = repair['offending_contacts']
    message = (f"{repair['intrusions_before']} support intrusion(s) into the model were found"
               + (f" at contact(s) {listed(contacts)}" if contacts else '')
               + f'; the repair {done}, and {repair["remaining"]} remain after a fresh reslice')
    return Diagnostic('support_intrusion_repaired', message, severity='warning',
                      details={key: repair[key] for key in (
                          'method', 'intrusions_before', 'remaining', 'offending_contacts',
                          'offending_trees', 'rerouted', 'dropped', 'dropped_trees')})


def _repair_intrusions(run, track_voids):
    """Re-route or drop the supports the intrusion audit caught, then reslice once more.

    With ``support.intrusion_repair`` the offending contacts are routed again
    on the routed state (``IncrementalPlanner.reroute``) with each intrusion's
    box as an obstacle every new route keeps its clearance from. When there is
    no planner, the re-route fails, or the user excluded trees (whose numbers
    a new routing would change), the offending trees are dropped instead
    (``support_export.exclude_trees``). The plate is then assembled, written,
    resliced and audited exactly once more; what remains is reported, not
    repaired again.
    """
    audit = run.intrusion
    if audit is None or not audit.count:
        # Nothing to repair: the routed state kept for it can go now.
        run.planner = None
        return
    contacts = audit.contact_positions()
    trees = audit.tree_ids()
    record = {'attempted': False, 'method': None, 'intrusions_before': audit.count,
              'intrusion_volume_mm3_before': audit.report['intrusion_volume_mm3'],
              'offending_contacts': [name for name, _position in contacts],
              'offending_trees': trees, 'rerouted': [], 'dropped': [], 'dropped_trees': [],
              'remaining': audit.count}
    run.intrusion_repair = record
    run.report['stages']['intrusion_repair'] = record
    if not run.settings['support'].get('intrusion_repair', True):
        record['reason'] = 'support.intrusion_repair is off'
        return
    if not contacts and not trees:
        record['reason'] = 'no support could be attributed to the intrusions'
        return
    _checkpoint(run, 'repair', intrusions=audit.count, contacts=len(contacts), trees=len(trees))
    started = time.monotonic()
    with run.timer.stage('intrusion_repair'):
        repaired = _reroute_intrusions(run, audit, contacts, record) if contacts else None
        if repaired is None and trees:
            repaired = _drop_intrusion_trees(run, trees, record)
        # The routed state is no longer needed whatever happened.
        run.planner = None
        if repaired is None:
            record.setdefault('reason', 'neither a re-route nor a tree drop was possible')
            return
        run.plan, run.raft = repaired
        record['attempted'] = True
        _checkpoint(run, 'assembly', support_solids=len(run.plan.solids))
        run.union = assemble(run.model, run.plan.solids, run.raft, budget=run.budget,
                             cancel=run.cancel)
        run.report['stages']['assembly'] = run.union.report
        _refresh_tree_exports(run)
    record['seconds'] = round(time.monotonic() - started, 4)
    _write_and_reslice(run, track_voids)
    after = run.intrusion
    record['remaining'] = after.count if after is not None else None
    record['intrusion_volume_mm3_after'] = (after.report['intrusion_volume_mm3']
                                            if after is not None else None)


def _reroute_intrusions(run, audit, contacts, record):
    """``(plan, raft)`` with the offending contacts routed around their intrusions, or None."""
    if run.exclude_trees:
        record['reroute_skipped'] = ('--exclude-trees is in use, and a new routing would '
                                     'renumber the trees it names')
        return None
    planner, source = run.planner, 'kept'
    if planner is None:
        source = 'rebuilt'
        try:
            planner = _rebuild_planner(run)
        except VoxelMillError as error:
            if isinstance(error, Canceled):
                raise
            record['reroute_error'] = error.to_dict()
            return None
    if planner is None:
        record['reroute_skipped'] = 'no incremental router is available for this plate'
        return None
    record['planner'] = {'source': source, **(run.planner_note or {})}
    try:
        plan, raft, report = planner.reroute([position for _name, position in contacts],
                                             audit.obstacles())
    except Canceled:
        raise
    except Exception as error:  # noqa: BLE001 - any failure falls back to dropping the trees
        record['reroute_error'] = {'code': type(error).__name__, 'message': str(error)}
        return None
    record['reroute'] = {key: report.get(key) for key in (
        'requested', 'obstacles', 'not_found', 'moved_with', 'seconds', 'consistent')}
    if not report.get('consistent', True):
        record['reroute_error'] = {'code': 'inconsistent',
                                   'message': '; '.join(report.get('problems') or ())}
        return None
    record['method'] = 'reroute'
    record['rerouted'] = list(report.get('rerouted') or ())
    record['dropped'] = list(report.get('dropped') or ())
    # The finished graph may reuse node objects the audit numbered on the old
    # plan; number this one afresh so tree ids describe it.
    assign_trees(plan.graph, force=True)
    return plan, raft


def _drop_intrusion_trees(run, trees, record):
    """``(plan, raft)`` without the offending trees, or None."""
    try:
        plan, summary = exclude_trees(run.plan, trees)
    except VoxelMillError as error:
        if isinstance(error, Canceled):
            raise
        record['drop_error'] = error.to_dict()
        return None
    record['method'] = 'drop_trees' if record['method'] is None else record['method']
    record['dropped_trees'] = list(summary.get('excluded_trees') or ())
    record['solids_removed'] = int(summary.get('solids_removed') or 0)
    return plan, run.raft


def _refresh_tree_exports(run):
    """Number the repaired plan's trees and rewrite the graph file, when they were asked for."""
    stages = run.report['stages']
    if not (run.graph_out or 'support_trees' in stages):
        return
    summary = dict(stages.get('support_trees') or {})
    summary['trees'] = {str(key): value for key, value in assign_trees(run.plan.graph).items()}
    if run.graph_out:
        summary['graph_out'] = write_graph_json(run.plan.graph, run.graph_out, run.exclude_trees)
    summary['renumbered_by_intrusion_repair'] = True
    stages['support_trees'] = summary


def _publish(run, output, allow_unresolved, components):
    """Copy the staged file to ``output`` only when validation allows it."""
    validation, report = run.validation, run.report
    if output and not validation.passed and not allow_unresolved:
        # The evidence is the product; only the geometry file is withheld.
        report['export'] = {
            'written': False, 'path': str(output),
            'reason': 'validation did not pass; rerun with --allow-unresolved to keep a warned export',
            'failed_checks': [name for name, state in validation.checks.items()
                              if state not in ('pass', 'warn')]}
    elif output:
        atomic_copy(run.target, output, run.cancel)
        validation.metrics['reopened']['path'] = str(output)
        report['validation'] = validation.to_dict()
        written = {'written': True, 'path': str(output), 'warned': not validation.passed,
                   'triangles': int(run.union.num_tri())}
        if components:
            warnings = []
            written['components'] = _write_components(
                Path(output), run.model, run.plan, run.raft, run.cancel, run.progress,
                settings=run.settings, budget=run.budget, warnings=warnings)
            if warnings:
                written['components']['warnings'] = warnings
                validation.diagnostics.append(Diagnostic(
                    'components_union_unavailable',
                    'An exact union of the component supports was unavailable; the component '
                    'files hold the same triangles unfused',
                    severity='warning', details={'warnings': warnings}))
                report['validation'] = validation.to_dict()
        report['export'] = written
    staged = run.truncated_mesh_staged
    if staged is not None:
        record = run.report['islands']['truncation']['truncated_mesh']
        if not validation.passed and not allow_unresolved:
            record['reason'] = ('validation did not pass; rerun with --allow-unresolved to keep a '
                                'warned export')
        else:
            atomic_copy(staged, run.truncation_outputs['truncated_mesh'], run.cancel)
            record['written'] = True
            record['warned'] = not validation.passed


def _save_project(run, project, rotate, center_offset, lift_mm, candidates, candidate_rank,
                  manual_contacts, removed_contacts, contact_parameters):
    """Archive the source and every authored decision so the plate reopens as it was."""
    from copy import deepcopy
    from .paint import empty_paint
    from .project import SCHEMA_VERSION as PROJECT_SCHEMA_VERSION, save_project
    report, placement = run.report, run.placement
    report['project'] = str(project)
    # Projects store paint per object, in that object's own frame. A project
    # supplied it that way already. A --paint table is plate coordinates with
    # no part attribution, so it is recorded against the primary: that is exact
    # for a single part, and with added parts present the assumption is stated
    # in the report rather than made silently.
    if run.object_paint is not None:
        saved_paint = run.object_paint
    else:
        from .paint import to_local
        primary = empty_paint()
        for kind in ('blocked', 'enforced'):
            marks = run.paint.get(kind) or []
            if marks:
                primary[kind] = [[float(v) for v in point]
                                 for point in to_local(marks, np.asarray(placement.matrix, dtype=float))]
        saved_paint = [primary] + [empty_paint() for _ in run.extra_parts]
        if run.extra_parts and (primary['blocked'] or primary['enforced']):
            report['stages'].setdefault('paint', {})['attribution'] = (
                'plate-coordinate --paint marks were recorded against the primary part')
    # The support solids without their raft, so `reslice` can slice this plate
    # again at another layer height. Built first: it numbers the trees, which
    # the stored graph below then carries.
    from .reslice import build_support_store
    support_arrays, support_meta = build_support_store(
        run.plan, run.settings, raft_top_mm=geometry.raft_top_mm(run.settings),
        model_bottom_mm=float(placement.bounds[0][2]))
    # The final truncation plan (records and seeds, no pixels): `slice
    # --truncation-plan` replays it on the same file.
    truncation = ({'island_truncation': run.truncation_plan.to_dict()}
                  if run.truncation_plan is not None else {})
    save_project(project, {**truncation, 'schema_version': PROJECT_SCHEMA_VERSION, 'settings': run.settings,
                           'placement': asdict(placement), 'source': {'sha256': run.asset['sha256']},
                           # A chosen finalist is an authored pose. Reopening
                           # must not rerun a default search and pick rank 1.
                           'rotation_deg': (list(placement.rotation_deg)
                                            if candidates is not None or candidate_rank is not None
                                            else rotate or [0.0, 0.0, 0.0]),
                           'center_offset_mm': list(center_offset), 'model_lift_mm': lift_mm,
                           # The same top-level keys Document.manifest writes.
                           # placement.scale is history of the matrix; these are
                           # the authored decision the reload restores, and
                           # omitting them silently reset a scaled project to
                           # 1.0 on reopen.
                           'scale_factors': list(placement.scale),
                           'mirror_axes': [bool(v) for v in placement.mirror],
                           'edits': {'manual_contacts': list(manual_contacts),
                                     'removed_contacts': list(removed_contacts),
                                     'contact_parameters': list(contact_parameters),
                                     'paint': saved_paint,
                                     # save_project embeds each mesh as
                                     # source/keepouts/N.stl.
                                     'keepouts': [dict(spec) for spec in run.keepouts],
                                     # save_project embeds each of these as
                                     # source/models/N.stl, so the archive stays
                                     # portable after the originals move.
                                     'extra_models': [deepcopy(spec) for spec in run.extra_models]},
                           'support_graph': graph_dict(run.plan.graph),
                           'validation': run.validation.to_dict(),
                           'support_store': support_meta,
                           'stages': report['stages']}, run.source, supports=support_arrays)


def _finish_report(run):
    """Resin usage, timings and resource figures; returns the finished report."""
    report = run.report
    # Cured resin from the raster measurement, which already counts the
    # supports and any base.  A soup's signed volume is not physical volume,
    # so the raster figure is the only honest source here.
    # The model/support split comes from the same reslice pixels.
    report['stages']['resin_usage'] = resin_usage_from_metrics(
        run.settings, run.validation.metrics)
    report['seconds'] = time.monotonic() - run.started
    report['timing'] = run.timer.as_dict()
    if _resource is not None:
        rss = _resource.getrusage(_resource.RUSAGE_SELF).ru_maxrss
        # Linux reports kilobytes; macOS reports bytes.
        report['peak_rss_bytes'] = int(rss) if sys.platform == 'darwin' else int(rss) * 1024
    else:
        report['peak_rss_bytes'] = None
    report['scratch_bytes'] = sum(p.stat().st_size for p in Path(run.scratch.name).rglob('*')
                                  if p.is_file())
    return report


def _cleanup_scratch(scratch):
    """Remove the prepare scratch dir; ignore Windows sharing violations.

    ``placed.f32`` can still be mapped when TemporaryDirectory.cleanup runs
    on Windows, which used to turn a successful ``prepare`` into exit 1.
    """
    try:
        scratch.cleanup()
    except OSError:
        pass


def _write_components(output, model, plan, raft, cancel, progress, *, settings=None, budget=None,
                      warnings=None):
    """Model, supports, one shell per tree, braces, graph and raft next to ``output``.

    The supports are unioned through ``geomsafe.safe_union`` (chunked and, on
    a large plate, isolated in a child process), so a manifold3d crash or an
    out-of-memory union cannot take the run down: the supports file is then
    the same triangles as an unfused soup, and the reason is appended to
    ``warnings``. Every tree gets a shell either way (``tree_shells``).
    """
    from .support_export import batch_boolean_solids
    written = {}
    stem = output.with_suffix('')
    written['model'] = str(stem) + '-model.stl'
    write_stl(written['model'], model.triangles, cancel, progress)
    if plan.solids:
        supports = batch_boolean_solids(plan.solids, settings=settings, budget=budget,
                                        cancel=cancel, warnings=warnings)
        written['supports'] = str(stem) + '-supports.stl'
        if supports is None:
            # No exact union. The component is the same triangles, unfused,
            # which is what a shell splitter wants.
            arrays = [geometry.manifold_triangles(solid, np.float32)
                      for solid in plan.solids if solid is not None]
            triangles = np.concatenate(arrays) if arrays else np.zeros((0, 3, 3), np.float32)
            write_stl(written['supports'], triangles, cancel, progress, canonical=True)
            written['supports_union'] = 'soup'
        else:
            write_stl(written['supports'], geometry.manifold_triangles(supports), cancel, progress,
                      canonical=True)
            written['supports_union'] = 'boolean'
        del supports
        # One STL per tree, named by the id in the graph file, so a route can be
        # dropped by deleting a file. Braces span trees and get their own file.
        shells, braces = tree_shells(plan.graph, plan.solids, cancel, settings=settings,
                                     budget=budget, warnings=warnings)
        folder = Path(str(stem) + '-trees')
        folder.mkdir(parents=True, exist_ok=True)
        written['trees'] = {}
        for key, shell in shells.items():
            name = 'loose.stl' if key < 0 else f'tree-{key}.stl'
            write_stl(folder / name, geometry.manifold_triangles(shell), cancel, progress,
                      canonical=True)
            written['trees'][str(key)] = str(folder / name)
        if braces is not None:
            write_stl(folder / 'braces.stl', geometry.manifold_triangles(braces), cancel, progress,
                      canonical=True)
            written['braces'] = str(folder / 'braces.stl')
    if plan.graph.nodes:
        written['graph'] = write_graph_json(plan.graph, str(stem) + '-graph.json')
    if raft is not None:
        written['raft'] = str(stem) + '-raft.stl'
        write_stl(written['raft'], geometry.manifold_triangles(raft), cancel, progress)
    return written


def atomic_copy(source, destination, cancel=None):
    """Publish a checked artifact without exposing partial or rejected output."""
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f'.{destination.name}.', dir=destination.parent)
    try:
        with os.fdopen(fd, 'wb') as dst, open(source, 'rb') as src:
            while block := src.read(1024 * 1024):
                if cancel:
                    cancel.check()
                dst.write(block)
            dst.flush()
            os.fsync(dst.fileno())
        if cancel:
            cancel.check()
        os.replace(temporary, destination)
    finally:
        Path(temporary).unlink(missing_ok=True)


def scan_islands(source, settings, *, budget=None, cancel=None, progress=no_progress,
                 limit=64):
    """Island-only connectivity scan of an existing STL.

    This is the same ``analyze_layers`` pass ``validate`` runs, with void
    tracking and drainage switched off, so it answers one question quickly
    rather than answering every question slowly. It is **not** a substitute for
    ``validate``: enclosed voids, transient traps, growth spans and drainage are
    not examined and are reported as ``not_run`` rather than as passes.

    With ``island_handling.mode`` other than ``off`` a second pass classifies
    the islands as ``prepare`` would decide them on this file after island
    correction (``plan_truncation(final=True)``), but without paint, keep-outs
    or removed contacts, which an STL does not carry: each listed island gets
    a ``classification`` and ``island_handling`` holds the totals. The verdict
    (``check``, ``island_count``) is still that of the raw file.
    """
    from .validation import island_summary
    budget = budget or ResourceBudget(**settings['resources'])
    cancel = cancel or CancellationToken()
    with open_stl(source, budget, cancel, progress) as mesh:
        bounds = np.asarray(mesh.asset.bounds, dtype=float)
        stream = MeshLayerStream(mesh.triangles, bounds, settings, budget=budget,
                                 cancel=cancel, progress=progress)
        report = analyze_layers(stream, stream.grid, settings, cancel=cancel, budget=budget,
                                progress=progress, track_voids=False)
        summary = island_summary(report, settings, limit=limit)
        policy = island_policy(settings)
        if policy.active:
            from .island_truncation import plan_truncation
            classify = MeshLayerStream(mesh.triangles, bounds, settings, budget=budget,
                                       cancel=cancel, progress=progress)
            plan = plan_truncation(classify, settings, policy, grid=classify.grid, budget=budget,
                                   cancel=cancel, progress=progress, final=True)
            summary['island_handling'] = classify_islands(summary['islands'], plan, policy,
                                                          classify.grid, limit=limit)
        summary['source'] = {'path': str(mesh.asset.path), 'sha256': mesh.asset.sha256,
                             'triangles': mesh.asset.triangle_count}
        summary['closed_surface'] = 'fail' if stream.open_rows else 'pass'
        summary['open_rows'] = stream.open_rows
        # Checks this pass never attempts at all.  The ones it attempts state
        # their own status in other_checks, including not_run.
        summary['not_examined'] = ['peel_risk', 'drainage_bottlenecks', 'support_routes', 'plate_fit',
                                   'union_raster_parity']
    return summary


def measure_stl(source, settings, *, rotate=None, center_offset=(0.0, 0.0), lift_mm=5.0,
                scale=(1.0, 1.0, 1.0), mirror=(False, False, False), target_mm=None,
                budget=None, cancel=None, progress=no_progress):
    """Sizes a part has, and would have under a proposed pose. Writes nothing.

    ``target_mm`` answers the question a scale flag raises in reverse: given a
    wanted size, what factor reaches it. A zero on an axis means "do not
    constrain this axis", so a part can be sized on its critical dimension
    alone. The uniform factor is the smallest of the per-axis ones, because
    scaling up to the largest would overshoot every other axis.
    """
    budget = budget or ResourceBudget(**settings['resources'])
    cancel = cancel or CancellationToken()
    if rotate == 'auto':
        raise VoxelMillError('invalid_option',
                        'measure takes explicit angles; an automatic search result is not a '
                        'measurement of a pose the caller chose')
    lift_mm, _lift_record = geometry.effective_lift_mm(settings, lift_mm)
    with open_stl(source, budget, cancel, progress) as mesh:
        source_bounds = np.asarray(mesh.asset.bounds, dtype=float)
        placement, fits, overflow = geometry.placement_or_overflow(
            mesh.triangles, settings, rotate or (0.0, 0.0, 0.0), center_offset, lift_mm,
            cancel, scale, mirror)
        asset = asdict(mesh.asset)
        asset['path'] = str(asset['path'])
    placed_bounds = np.asarray(placement.bounds, dtype=float)
    source_size = source_bounds[1] - source_bounds[0]
    placed_size = placed_bounds[1] - placed_bounds[0]
    payload = {
        'source': asset,
        'source_size_mm': source_size.tolist(),
        'source_center_mm': source_bounds.mean(axis=0).tolist(),
        'placed_size_mm': placed_size.tolist(),
        'placed_bounds_mm': placed_bounds.tolist(),
        'diagonal_mm': float(np.linalg.norm(placed_size)),
        'scale': list(placement.scale), 'mirror': list(placement.mirror),
        'transform_note': geometry.scale_note(placement.scale, placement.mirror),
        'fits': bool(fits), 'overflow_mm': list(overflow),
        'usable_build_mm': [float(settings['printer']['build_mm'][0]
                                  - 2 * settings['printer']['edge_clearance_mm']),
                            float(settings['printer']['build_mm'][1]
                                  - 2 * settings['printer']['edge_clearance_mm']),
                            float(settings['printer']['build_mm'][2])],
        'layers_at_current_height': layers_for_top(placed_bounds[1][2],
                                                       settings['process']['layer_height_mm']),
        'establishes': 'the size and plate fit of this pose',
        'does_not_establish': 'printability; run prepare and validate for that',
    }
    if target_mm is not None:
        wanted = np.asarray(target_mm, dtype=float)
        if wanted.shape != (3,) or not np.isfinite(wanted).all() or (wanted < 0).any():
            raise VoxelMillError('invalid_option', '--target-mm takes three finite nonnegative sizes')
        constrained = (wanted > 0) & (placed_size > 0)
        if not constrained.any():
            raise VoxelMillError('invalid_option',
                            'every requested target axis is zero or has no extent to scale')
        per_axis = np.ones(3)
        per_axis[constrained] = wanted[constrained] / placed_size[constrained]
        payload['target_mm'] = wanted.tolist()
        payload['per_axis_factor'] = per_axis.tolist()
        payload['uniform_factor'] = float(per_axis[constrained].min())
        payload['target_note'] = ('the uniform factor is the smallest per-axis factor, so no '
                                  'constrained axis overshoots its target')
    return payload


def truncated_mesh_after_slice(report, mesh, stl, settings, path, *, budget=None, cancel=None,
                               progress=no_progress):
    """The truncated mesh for a ``slice_stl`` report, under ``report['island_truncation']``.

    ``mesh`` is what to cut: a solid or triangles (the input STL's own when
    nothing better is known). ``stl`` is the file that was sliced, on whose
    grid the plan was decided. Nothing is written when the GOO was not
    written or nothing was truncated. Returns the record.
    """
    from .raster import RasterGrid
    plan = getattr(report, 'truncation_plan', None)
    if plan is None:
        record_unused_truncation_outputs(report, {'truncated_mesh': path})
        return report['island_truncation']['truncated_mesh']
    section = report.setdefault('island_truncation', {})
    if not report.get('written'):
        record = {'status': 'not_run', 'path': str(path), 'written': False,
                  'reason': 'the GOO was not written, so neither is the truncated mesh'}
        section['truncated_mesh'] = record
        return record
    budget = budget or ResourceBudget(**settings['resources'])
    cancel = cancel or CancellationToken()
    with open_stl(stl, budget, cancel) as opened:
        grid = RasterGrid.for_bounds(np.asarray(opened.asset.bounds, dtype=float), settings)
        if mesh is None:
            mesh = np.array(opened.triangles, dtype=np.float32)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    staged = target.with_name(f'.{target.name}.partial')
    try:
        validation = None
        if isinstance(report.get('validation'), dict):
            from .contracts import ValidationReport
            validation = ValidationReport()
        record = truncated_mesh_output(mesh, plan, grid, settings, staged, reference=stl,
                                       budget=budget, cancel=cancel, progress=progress,
                                       validation=validation)
        if record.get('status') != 'failed':
            os.replace(staged, target)
            record['written'] = True
        else:
            record['written'] = False
    finally:
        staged.unlink(missing_ok=True)
    record['path'] = str(target)
    if validation is not None and validation.diagnostics:
        report['validation'].setdefault('diagnostics', []).extend(
            asdict(diagnostic) for diagnostic in validation.diagnostics)
    section['truncated_mesh'] = record
    return record


def record_unused_truncation_outputs(report, outputs):
    """Say in a slice report why requested truncation outputs were not written.

    With no plan (``island_handling.mode`` off and no plan given) ``slice_stl``
    writes no ``island_truncation`` section; a requested output then gets a
    ``not_run`` record there instead of silently not existing.
    """
    if getattr(report, 'truncation_plan', None) is not None:
        return
    if not report.get('written'):
        reason = 'the slice wrote no file, so no truncation output was written either'
    else:
        reason = ('island_handling.mode is off and no truncation plan was given, so nothing was '
                  'truncated and nothing was written')
    for key, name in (('truncation_stl', 'stl'), ('truncated_mesh', 'truncated_mesh')):
        if (outputs or {}).get(key):
            section = report.setdefault('island_truncation', {'mode': 'off'})
            section[name] = {'status': 'not_run', 'path': str(outputs[key]), 'written': False,
                             'reason': reason}


def classify_islands(islands, plan, policy, grid, *, limit=64):
    """Give each ``island_summary`` entry its region's decision; return the totals.

    An island diagnostic sits at the first pixel of its component, which is
    exactly a birth position of the region (root) it starts; a birth past the
    ones a record lists is matched by the record's bounding box instead.
    """
    by_birth = {}
    for record in plan.records:
        for position in record.get('birth_positions_mm') or ():
            by_birth[tuple(round(float(v), 4) for v in position)] = record
    slack = max(float(grid.dx), float(grid.dy))

    def match(entry):
        position = entry.get('position_mm')
        if position is None:
            return None
        record = by_birth.get(tuple(round(float(v), 4) for v in position))
        if record is not None:
            return record
        x, y, z = (float(v) for v in position)
        for candidate in plan.records:
            low, high = candidate['bbox_mm']
            if (low[0] - slack <= x <= high[0] + slack and low[1] - slack <= y <= high[1] + slack
                    and low[2] - 1e-6 <= z <= high[2] + 1e-6):
                return candidate
        return None
    for entry in islands:
        record = match(entry)
        entry['classification'] = None if record is None else {
            'id': record['id'], 'action': record['action'], 'reason': record['reason'],
            'depth_mm': record['depth_mm'], 'volume_mm3': record['volume_mm3'],
            'flags': list(record.get('flags') or ())}
    left = [record for record in plan.records if record['action'] != 'truncate']
    totals = plan.totals()
    return {
        'mode': policy.mode, 'policy': handling_summary(policy),
        'basis': 'final decisions (as after island correction) on this file without paint, '
                 'keep-outs or removed contacts, which an STL does not carry',
        'regions': len(plan.records), 'counts': plan.counts(), 'totals': totals,
        'truncated_volume_mm3': float(sum(entry['volume_mm3'] for entry in totals.values())),
        'islands_left': int(sum(int(record.get('births') or 0) for record in left)),
        'regions_left': len(left),
        'records': [{key: record[key] for key in ('id', 'action', 'reason', 'depth_mm',
                                                   'volume_mm3', 'max_area_mm2', 'width_mm',
                                                   'first_layer', 'births', 'birth_positions_mm',
                                                   'seed', 'flags')}
                    for record in plan.records[:max(0, int(limit))]],
        'records_truncated': len(plan.records) > max(0, int(limit)),
    }
