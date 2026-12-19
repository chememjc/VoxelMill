"""Slice a prepared project again at another layer height, keeping its supports.

``prepare`` stores the support solids without their raft inside the project.
This module loads them back, rebuilds the raft with its top on the new layer
grid, moves the model and supports up by the amount the raft grew so the gap
between raft and model is exactly what it was, redoes island correction on the
new grid (adding pillars only; the stored supports are fixed obstacles) and
slices the union to GOO.

A project without stored supports (written by an older version or by the
editor) cannot be resliced this way. It is prepared again at the new layer
height instead, and the report says so.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, replace
import math
from pathlib import Path
import sys
import tempfile
import time

import numpy as np

from .contracts import (CancellationToken, Placement, SupportEdge, SupportGraph, SupportNode,
                        VoxelMillError, graph_dict, no_progress)
from .resources import scratch_parent
from .stage_timing import StageTimer

STORE_VERSION = 1
OWNER_LOOSE, OWNER_BRACE = -1, -2
# Same tolerance geometry.effective_lift_mm uses when counting raft layers.
GRID_EPS = 1e-9


def snap_to_grid(top_mm, layer_height_mm):
    """``(top_on_grid_mm, layers)``: the raft top rounded up to whole layers.

    Up, never down, so the raft is never thinner than configured.
    """
    if top_mm <= 0:
        return 0.0, 0
    layers = int(math.ceil(top_mm / layer_height_mm - GRID_EPS))
    return layers * layer_height_mm, layers


def build_support_store(plan, settings, *, raft_top_mm, model_bottom_mm):
    """``(arrays, meta)``: the plan's solids as one compressed record per project.

    Vertices are float32 and faces int32, solid by solid (counts say where each
    one ends) so tree exclusion can map them back to the graph. The raft is not
    stored: it is rebuilt from ``feet``.
    """
    from .support_export import assign_trees, solid_owners
    trees = assign_trees(plan.graph)
    owners = solid_owners(plan.graph, plan.solids)
    vertices, faces, vertex_counts, face_counts = [], [], [], []
    for solid in plan.solids:
        mesh = solid.to_mesh64()
        vertices.append(np.asarray(mesh.vert_properties)[:, :3].astype(np.float32))
        faces.append(np.asarray(mesh.tri_verts).astype(np.int32))
        vertex_counts.append(len(vertices[-1]))
        face_counts.append(len(faces[-1]))
    owner = [value if kind == 'tree' else OWNER_BRACE if kind == 'brace' else OWNER_LOOSE
             for kind, value in owners]
    arrays = {
        'vertices': np.concatenate(vertices) if vertices else np.empty((0, 3), np.float32),
        'faces': np.concatenate(faces) if faces else np.empty((0, 3), np.int32),
        'solid_vertices': np.asarray(vertex_counts, dtype=np.int32),
        'solid_faces': np.asarray(face_counts, dtype=np.int32),
        'solid_owner': np.asarray(owner, dtype=np.int32),
        'feet': np.asarray(plan.feet, dtype=np.float64).reshape(-1, 2),
    }
    meta = {'version': STORE_VERSION, 'solids': len(plan.solids), 'trees': sorted(trees),
            'layer_height_mm': float(settings['process']['layer_height_mm']),
            'model_bottom_mm': float(model_bottom_mm),
            'raft': {'base_type': settings['support'].get('base_type', 'plate'),
                     'top_mm': float(raft_top_mm),
                     'pillar_radius_mm': float(settings['support']['pillar_diameter_mm']) / 2}}
    return arrays, meta


def graph_from_dict(data):
    """Inverse of :func:`~voxelmill.contracts.graph_dict`."""
    nodes = [SupportNode(item['id'], list(item['position_mm']), item['kind'],
                         int(item.get('tree_id', -1)), item.get('details'))
             for item in data.get('nodes', ())]
    edges = [SupportEdge(item['start'], item['end'], float(item['radius_mm']),
                         item.get('kind', 'pillar'), int(item.get('tree_id', -1)), item.get('details'))
             for item in data.get('edges', ())]
    return SupportGraph(nodes, edges, list(data.get('overrides') or ()),
                        list(data.get('diagnostics') or ()))


def _shift_graph(graph, delta):
    for node in graph.nodes:
        node.position_mm = [node.position_mm[0], node.position_mm[1], node.position_mm[2] + delta]
    return graph


def stored_solids(arrays, delta):
    """Manifolds of the stored solids, moved up by ``delta``."""
    import manifold3d as m
    vertices = np.asarray(arrays['vertices'], dtype=np.float64)
    faces = np.asarray(arrays['faces'], dtype=np.uint32)
    solids, v0, f0 = [], 0, 0
    for nv, nf in zip(arrays['solid_vertices'], arrays['solid_faces']):
        nv, nf = int(nv), int(nf)
        solid = m.Manifold(m.Mesh64(vertices[v0:v0 + nv].copy(), faces[f0:f0 + nf].copy()))
        if solid.status() != m.Error.NoError or solid.is_empty():
            raise VoxelMillError(
                'stored_supports_invalid',
                'A stored support solid is not a valid closed solid; prepare the project again '
                'to store fresh supports', {'solid': len(solids), 'status': str(solid.status())})
        solids.append(solid.translate((0.0, 0.0, delta)) if delta else solid)
        v0, f0 = v0 + nv, f0 + nf
    return solids


def _offset_trees(graph, offset):
    """Renumber a freshly assigned graph so its trees follow the stored ones."""
    for node in graph.nodes:
        if node.tree_id >= 0:
            node.tree_id += offset
    for edge in graph.edges:
        if edge.tree_id >= 0:
            edge.tree_id += offset
        if edge.details and 'trees' in edge.details:
            edge.details = {**edge.details, 'trees': [t + offset for t in edge.details['trees']]}


def _merge_plan(stored, added, first_free_tree):
    """The stored plan plus the correction plan, as one plan with unique ids.

    New trees are numbered from ``first_free_tree``, past every id the stored
    plan ever had, so an excluded tree's number is never reused.
    """
    from .support_export import assign_trees
    from .supports import SupportPlan
    assign_trees(added.graph, force=True)
    _offset_trees(added.graph, first_free_tree)
    taken = {node.id for node in stored.graph.nodes}
    rename = {node.id: (node.id if node.id not in taken else f'c{node.id}') for node in added.graph.nodes}
    for node in added.graph.nodes:
        node.id = rename[node.id]
    for edge in added.graph.edges:
        edge.start, edge.end = rename.get(edge.start, edge.start), rename.get(edge.end, edge.end)
    graph = SupportGraph([*stored.graph.nodes, *added.graph.nodes],
                         [*stored.graph.edges, *added.graph.edges],
                         [*stored.graph.overrides, *added.graph.overrides],
                         [*stored.graph.diagnostics, *added.graph.diagnostics])
    feet = np.concatenate([np.asarray(stored.feet, dtype=float).reshape(-1, 2),
                           np.asarray(added.feet, dtype=float).reshape(-1, 2)])
    # The correction plan routes only its own contacts, so its metrics (coverage,
    # anchor load, unroutable contacts) describe those and nothing else. The
    # stored plan's are what describe the plate; keep them when the project has them.
    return SupportPlan(graph, feet, [*stored.solids, *added.solids],
                       [*stored.diagnostics, *added.diagnostics], stored.metrics or added.metrics)


def _stored_plan_evidence(state, graph, delta):
    """``(diagnostics, metrics)`` the project recorded for its stored supports.

    The diagnostics ride on the stored graph and the routing metrics on the
    ``prepare`` validation. Heights move with the model, so positions are shifted.
    """
    from .contracts import Diagnostic
    diagnostics = []
    for item in graph.diagnostics or ():
        try:
            record = Diagnostic(**item)
        except TypeError:
            continue
        if record.position_mm:
            x, y, z = record.position_mm
            record.position_mm = [x, y, z + delta]
        diagnostics.append(record)
    metrics = deepcopy(((state.get('validation') or {}).get('metrics') or {}).get('supports') or {})
    if metrics.get('unroutable_positions'):
        metrics['unroutable_positions'] = _shift_rows(metrics['unroutable_positions'], delta)
    for record in metrics.get('unroutable_records') or ():
        x, y, z = record['position_mm']
        record['position_mm'] = [x, y, z + delta]
    return diagnostics, metrics


def _raft_settings(settings, top_mm):
    """Settings whose base thickness is the snapped top, for ``build_base`` only."""
    support = settings['support']
    adjusted = deepcopy(settings)
    if support.get('base_type', 'plate') == 'plate' or not float(support.get('base_thickness_mm') or 0.0):
        adjusted['support']['raft_thickness_mm'] = top_mm
    else:
        adjusted['support']['base_thickness_mm'] = top_mm
    return adjusted


def _shift_rows(rows, delta):
    shifted = []
    for row in rows or ():
        if isinstance(row, dict):
            row = dict(row)
            x, y, z = row['position_mm']
            row['position_mm'] = [x, y, z + delta]
        else:
            x, y, z = row
            row = [x, y, z + delta]
        shifted.append(row)
    return shifted


def reslice(project, settings, *, output, exclude_trees=(), save_project=None,
            allow_unresolved=False, print_time_s=0, report_path=None, budget=None,
            cancel=None, progress=no_progress, overhang_check=True, drainage=True,
            track_voids=True, truncation_stl=None, truncation_stl_style='blocks',
            truncation_stl_per_reason=False, truncated_mesh=None):
    """Slice a stored project at ``settings['process']['layer_height_mm']``.

    Returns the slice report with a ``reslice`` section added. Raises
    :class:`VoxelMillError` for an unreadable project; a project without
    stored supports is prepared again instead (``reslice.mode`` says which).

    The advisory checks ``prepare`` runs (overhang coverage, drainage with
    support attribution, support-void attribution, support routes, collisions
    and the load and transform diagnostics) run on the resliced plate and land
    in ``report['validation']``, so the export decision and the CLI exit code
    follow the same rules. ``overhang_check``, ``drainage`` and ``track_voids``
    mean what they mean for ``prepare``.

    Island truncation (``island_handling``) is decided again on the new
    raster: the policy carries the project's paint, keep-outs and removed
    contacts (moved with the model), the guard classifies with it, and
    ``slice_stl`` computes the final plan on the resliced file. A plan the
    project stored is never replayed here, even at the same layer height,
    because its seeds name pixels of the old file's raster. ``truncation_stl``
    (with ``truncation_stl_style`` and ``truncation_stl_per_reason``) and
    ``truncated_mesh`` write what ``prepare`` writes, under
    ``report['island_truncation']``; the truncated mesh only when the GOO was
    written.
    """
    from .contracts import ResourceBudget
    from .project import load_project, load_support_store
    project = Path(project)
    budget = budget or ResourceBudget(**settings['resources'])
    cancel = cancel or CancellationToken()
    output = Path(output)
    if output.resolve() == project.resolve() or (save_project and
                                                 Path(save_project).resolve() == project.resolve()):
        raise VoxelMillError('source_overwrite', 'A .voxmil input cannot be replaced by an output')
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix='voxelmill-reslice-input-') as extract_dir:
        state = load_project(project, extract_dir)
        source = (state.get('source') or {}).get('extracted_path')
        if not source:
            raise VoxelMillError('invalid_project', '.voxmil input has no embedded source STL')
        arrays = load_support_store(project, state)
        args = dict(output=output, exclude_trees=tuple(exclude_trees), save_project=save_project,
                    allow_unresolved=allow_unresolved, print_time_s=print_time_s,
                    report_path=report_path, budget=budget, cancel=cancel, progress=progress,
                    advisory_flags=(bool(overhang_check), bool(drainage), bool(track_voids)),
                    truncation={'truncation_stl': truncation_stl, 'style': truncation_stl_style,
                                'per_reason': bool(truncation_stl_per_reason),
                                'truncated_mesh': truncated_mesh})
        if arrays is None:
            report = _reroute(project, state, source, settings, **args)
        else:
            report = _from_stored(project, state, arrays, source, settings, **args)
    report['reslice']['seconds'] = time.monotonic() - started
    return report


def _advisory(run, flags):
    """The callback ``slice_stl`` runs on its validation report.

    ``run`` carries the plan, assembly and model of the plate being sliced, in
    the shape ``prepare`` leaves them, so the checks are the ones ``prepare``
    runs: the support evidence first, then ``pipeline._advisory_checks``.
    """
    from . import pipeline as P
    overhang_check, drainage, track_voids = flags

    def apply(validation):
        run.validation = validation
        P.apply_support_validation(validation, run.plan, run.settings)
        P._advisory_checks(run, overhang_check, drainage, track_voids)
    return apply


def _slice(stl, output, settings, *, allow_unresolved, print_time_s, report_path, cancel,
           progress, run, advisory_flags, clip_groups=None, islands=None, truncation=None):
    from .goo import slice_stl
    from .hooks import run_post_slice_hook
    truncation = truncation or {}
    report = slice_stl(stl, output, settings, allow_unresolved=allow_unresolved, cancel=cancel,
                       progress=progress, print_time_s=print_time_s, report_path=report_path,
                       clip_groups=clip_groups, advisory=_advisory(run, advisory_flags),
                       track_voids=advisory_flags[2], islands=islands,
                       truncation_stl=truncation.get('truncation_stl'),
                       truncation_stl_style=truncation.get('style', 'blocks'),
                       truncation_stl_per_reason=bool(truncation.get('per_reason')))
    if truncation.get('truncated_mesh'):
        from .pipeline import truncated_mesh_after_slice
        solid = run.union.solid if run.union is not None else None
        if solid is None and run.union is not None:
            arrays = run.union.triangle_arrays
            solid = arrays[0] if len(arrays) == 1 else np.concatenate(arrays)
        truncated_mesh_after_slice(report, solid, stl, settings, truncation['truncated_mesh'],
                                   cancel=cancel, progress=progress)
    from .pipeline import record_unused_truncation_outputs
    record_unused_truncation_outputs(report, truncation)
    # What prepare reports next to its validation: the graph and the stages the
    # checks wrote (support-cavity fill, the transform note).
    report['support_graph'] = run.report.get('support_graph')
    report['stages'] = run.report['stages']
    if report.get('written') and (report.get('hooks') or {}).get('post_slice') is None:
        hook = run_post_slice_hook(settings, output, report_path)
        if hook is not None:
            report.setdefault('hooks', {})['post_slice'] = hook
    return report


def _from_stored(project, state, arrays, source, settings, *, output, exclude_trees, save_project,
                 allow_unresolved, print_time_s, report_path, budget, cancel, progress,
                 advisory_flags, truncation=None):
    from . import geometry
    from . import pipeline as P
    from .assembly import assemble
    from .bases import build_base
    from .island_guard import route_without_islands
    from .mesh import open_stl, write_stl
    from .support_export import exclude_trees as drop_trees
    from .supports import SupportPlan, build_column_field, plan_supports
    from .union_cleanup import clean_union

    store = state['support_store']
    height = float(settings['process']['layer_height_mm'])
    old_top = float(store['raft']['top_mm'])
    bottom = float(store['model_bottom_mm'])
    gap = bottom - old_top
    wanted = settings['process'].get('lift_above_raft_mm')
    if wanted is not None and abs(float(wanted) - gap) > 1e-6:
        raise VoxelMillError(
            'invalid_option',
            f'process.lift_above_raft_mm is {float(wanted):g} but the stored supports span a gap of '
            f'{gap:.6f} mm; reslice keeps the gap, so prepare the project again to change it',
            {'stored_gap_mm': gap})
    nominal = geometry.raft_top_mm(settings)
    top, layers = snap_to_grid(nominal, height)
    delta = top - old_top
    lowest = float(np.min(arrays['vertices'][:, 2])) if len(arrays['vertices']) else 0.0
    # Moving up is always safe. Moving down (a thinner raft) is only safe while
    # the supports stay on the plate; feet that already embed below z=0 (skate
    # and pad bases) were measured against their own base, so they are not
    # judged against the plate.
    if delta < -1e-6 and lowest >= -1e-6 and lowest + delta < -1e-6:
        raise VoxelMillError(
            'invalid_option',
            f'the raft would become {-delta:.4f} mm thinner, which would put the stored supports '
            'below the plate; reslice only keeps or thickens the raft, so prepare the project '
            'again to thin it', {'snap_delta_mm': delta, 'lowest_support_z_mm': lowest})
    timer = StageTimer()
    scratch = tempfile.TemporaryDirectory(prefix='voxelmill-reslice-', dir=scratch_parent(settings['resources']['scratch_dir']))
    try:
        run = P.PrepareRun(source=Path(source), settings=settings, budget=budget, cancel=cancel,
                           progress=progress, timer=timer,
                           report={'stages': {}, 'diagnostics': []}, scratch=scratch,
                           started=time.monotonic())
        edits = state.get('edits') or {}
        P._resolve_options(run, None, None, None, None,
                           _shift_rows(edits.get('contact_parameters'), delta),
                           list(edits.get('extra_models') or ()), edits.get('paint'))
        run.extra_models = [{**spec, 'lift_mm': float(spec['lift_mm']) + delta}
                            for spec in run.extra_models]
        placement = Placement(**state['placement'])
        matrix = np.asarray(placement.matrix, dtype=float).copy()
        matrix[2, 3] += delta
        placement.matrix = matrix.tolist()
        placement.bounds = [[v for v in row] for row in placement.bounds]
        for row in placement.bounds:
            row[2] += delta
        placement.model_lift_mm = float(placement.model_lift_mm) + delta
        run.placement = placement
        with timer.stage('load'):
            with open_stl(source, budget, cancel, progress) as mesh:
                _path, run.placed = P._materialize(mesh.triangles, matrix, scratch.name, cancel, progress)
                run.load_diagnostics = list(mesh.diagnostics)
                source_bounds = np.asarray(mesh.asset.bounds, dtype=float)
        note = geometry.scale_note(placement.scale, placement.mirror)
        placed_bounds = np.asarray(placement.bounds, dtype=float)
        run.report['stages']['transform'] = {
            'scale': list(placement.scale), 'mirror': list(placement.mirror), 'note': note,
            'source_size_mm': (source_bounds[1] - source_bounds[0]).tolist(),
            'placed_size_mm': (placed_bounds[1] - placed_bounds[0]).tolist()}
        run.transform_note = note
        P._build_model(run)
        model, model_triangles = run.model, run.model_triangles

        with timer.stage('stored_supports'):
            stored_graph = _shift_graph(graph_from_dict(state.get('support_graph') or {}), delta)
            stored_diagnostics, stored_metrics = _stored_plan_evidence(state, stored_graph, delta)
            stored = SupportPlan(stored_graph, np.asarray(arrays['feet'], dtype=float).reshape(-1, 2),
                                 stored_solids(arrays, delta), stored_diagnostics, stored_metrics)
            feet_count = len(stored.feet)
            first_free_tree = max([node.tree_id for node in stored.graph.nodes], default=-1) + 1
            excluded = {'excluded_trees': [], 'solids_removed': 0}
            if exclude_trees:
                stored, excluded = drop_trees(stored, exclude_trees)
        stored_count = len(stored.solids)
        support_triangles = (np.concatenate([geometry.manifold_triangles(s, np.float32) for s in stored.solids])
                             if stored.solids else np.empty((0, 3, 3), np.float32))
        combined = (np.concatenate([np.asarray(model_triangles, dtype=np.float32), support_triangles])
                    if len(support_triangles) else np.asarray(model_triangles))
        model_bounds = geometry.triangle_bounds(model_triangles, cancel=cancel)
        pillar_radius = float(store['raft']['pillar_radius_mm'])
        raft_settings = _raft_settings(settings, top)
        # Correction contacts only: the routes ignore the stored supports'
        # own contacts (they are solids now) and treat them as material.
        planning = deepcopy(settings)
        planning['support']['automatic'] = False
        removed = _shift_rows(edits.get('removed_contacts'), delta)
        keepout_set = None
        if edits.get('keepouts'):
            from .keepout import KeepOuts
            keepout_set = KeepOuts.load(tuple(edits['keepouts']), matrix, budget=budget, cancel=cancel)
        # The display_model island check exempts the same blocked regions
        # and the islands these removals leave.
        run.keepout_set = keepout_set
        run.removed_contacts = removed
        # Island classification on the new grid, with the project's own
        # keepout context; decisions are never carried over from the old grid.
        policy = P.island_policy(settings, paint=run.paint, keepouts=keepout_set,
                                 removed_contacts=removed)
        run.island_policy = policy
        with timer.stage('supports'):
            field = build_column_field(combined, geometry.triangle_bounds(combined, cancel=cancel),
                                       settings, budget=budget, cancel=cancel, progress=progress)

            def replan(extra_contacts):
                added, _ = plan_supports(
                    model_triangles, model_bounds, planning, field=field, budget=budget,
                    cancel=cancel, progress=progress, extra_contacts=extra_contacts,
                    removed_contacts=removed, contact_parameters=run.contact_parameters,
                    paint=run.paint,
                    object_groups=P.support_object_groups(planning, run.extra_models, run.part_meshes),
                    keepouts=keepout_set, correction_contacts=list(extra_contacts))
                merged = _merge_plan(stored, added, first_free_tree)
                raft = build_base(merged.feet, raft_settings, pillar_radius, cancel=cancel)['solid']
                return merged, raft

            if settings['support']['automatic']:
                with timer.stage('island_guard'):
                    guard = route_without_islands(model, settings, replan=replan, budget=budget,
                                                  cancel=cancel, progress=progress,
                                                  max_passes=settings['support'].get('max_island_passes', 5),
                                                  paint=run.paint, keepouts=keepout_set,
                                                  removed_contacts=removed, policy=policy)
                plan, raft, union = guard['plan'], guard['raft'], guard['union']
                islands = P._island_report(settings, guard)
                islands['resolved'] = guard['resolved']
                islands['remaining'] = guard['islands_remaining']
                islands['correction_contacts'] = [list(p) for p in guard['contacts']]
            else:
                plan, raft = replan([])
                with timer.stage('assemble'):
                    union = assemble(model, plan.solids, raft, budget=budget, cancel=cancel)
                guard = None
                islands = {'skipped': 'support.automatic is off; no island correction was run',
                           'remaining': None, 'correction_contacts': []}
        if union.solid is not None:
            limit = int(settings['assembly'].get('union_cleanup_max_faces', 0))
            faces = int(union.solid.num_tri())
            if limit and faces <= limit:
                with timer.stage('union_cleanup'):
                    cleaned, _info = clean_union(
                        union.solid,
                        max_collapse_mm=float(settings['assembly']['union_cleanup_max_collapse_mm']),
                        max_seconds=float(settings['assembly']['union_cleanup_max_seconds']))
            else:
                cleaned, _info = union.solid, {'status': 'skipped', 'triangles': faces,
                                              'reason': 'disabled' if not limit else 'too_large',
                                              'max_faces': limit}
            if cleaned is not union.solid:
                union = replace(union, solid=cleaned)
        run.plan, run.raft, run.union = plan, raft, union
        stl = Path(scratch.name) / 'resliced.stl'
        with timer.stage('write'):
            write_stl(stl, union.triangle_arrays, cancel, progress, canonical=True)
        clip_groups = None
        if settings['assembly'].get('clip_to_build_volume', False):
            raft_tris = (geometry.manifold_triangles(raft, np.float32)
                         if raft is not None else np.empty((0, 3, 3), np.float32))
            clip_groups = {'model': np.asarray(model_triangles, dtype=np.float32),
                           'support': (np.concatenate([geometry.manifold_triangles(s, np.float32) for s in plan.solids])
                                       if plan.solids else np.empty((0, 3, 3), np.float32)),
                           'raft': raft_tris}
        with timer.stage('slice'):
            report = _slice(stl, output, settings, allow_unresolved=allow_unresolved,
                            print_time_s=print_time_s, report_path=report_path, cancel=cancel,
                            progress=progress, clip_groups=clip_groups, run=run,
                            advisory_flags=advisory_flags,
                            islands=policy if policy.active else None, truncation=truncation)
        new_bottom = bottom + delta
        added_contacts = len(guard['contacts']) if guard else 0
        report['reslice'] = {
            'mode': 'stored_supports',
            'project': str(project),
            'layer_height_mm': {'stored': float(store.get('layer_height_mm') or 0.0) or None,
                                'now': height},
            'raft': {'type': store['raft']['base_type'], 'top_mm_stored': old_top,
                     'top_mm_nominal': nominal, 'top_mm': top, 'top_layers': layers,
                     'snap_delta_mm': delta, 'on_layer_grid': True},
            'gap': {'stored_mm': gap, 'mm': new_bottom - top, 'layers': (new_bottom - top) / height,
                    'on_layer_grid_mm': new_bottom - top,
                    'basis': 'raft top (a whole number of layers) to the lowest model point'},
            'model_shift_mm': delta,
            'stored_support_solids': stored_count,
            'stored_feet': feet_count,
            'excluded_trees': excluded,
            'correction_contacts_added': added_contacts,
            'correction_solids_added': len(plan.solids) - stored_count,
            'islands': islands,
            'residual_islands': (None if guard is None else guard['islands_remaining']),
            'island_truncation': {
                'mode': policy.mode,
                'decided': ('again on the resliced raster; a plan stored in the project is not '
                            'replayed because its seeds name pixels of the old raster'),
                'truncated': (len(report.truncation_plan.truncated)
                              if getattr(report, 'truncation_plan', None) is not None else 0)},
            'union': union.report.get('union'),
            'timing': timer.as_dict(),
        }
        if union.solid is None:
            report['reslice']['warning'] = ('exact union unavailable; the raster union was used and '
                                            'the exported STL carrier was not parity-checked')
        report['exit_basis'] = 'written and not warned'
        if save_project:
            _save(save_project, state, source, settings, run, plan, raft, top, new_bottom, delta,
                  getattr(report, 'truncation_plan', None))
            report['reslice']['project_saved'] = str(save_project)
        return report
    finally:
        try:
            scratch.cleanup()
        except OSError:
            pass


def _save(path, state, source, settings, run, plan, raft, top, bottom, delta, truncation_plan=None):
    """Write the resliced plate as a project that reslices again from where it stands."""
    from .project import SCHEMA_VERSION, save_project
    manifest = deepcopy(state)
    manifest.pop('support_store', None)
    # The old plan names pixels of the old raster; only the new one is kept.
    manifest.pop('island_truncation', None)
    if truncation_plan is not None:
        manifest['island_truncation'] = truncation_plan.to_dict()
    manifest.update({'schema_version': SCHEMA_VERSION, 'settings': settings,
                     'placement': asdict(run.placement),
                     'model_lift_mm': float(state.get('model_lift_mm', 5.0)) + delta,
                     'support_graph': graph_dict(plan.graph)})
    edits = manifest.setdefault('edits', {})
    edits['extra_models'] = [deepcopy(spec) for spec in run.extra_models]
    for key in ('removed_contacts', 'manual_contacts'):
        edits[key] = _shift_rows(edits.get(key), delta)
    edits['contact_parameters'] = _shift_rows(edits.get('contact_parameters'), delta)
    arrays, meta = build_support_store(plan, settings, raft_top_mm=top, model_bottom_mm=bottom)
    manifest['support_store'] = meta
    manifest['source'] = {'sha256': (state.get('source') or {}).get('sha256')}
    save_project(path, manifest, source, supports=arrays)


def _reroute(project, state, source, settings, *, output, exclude_trees, save_project,
             allow_unresolved, print_time_s, report_path, budget, cancel, progress,
             advisory_flags, truncation=None):
    """No stored supports: prepare the project again at the new layer height, then slice it."""
    from . import pipeline as P
    message = (f'{project.name} stores no support solids (it was written by an older version or by '
               'the editor), so its supports are routed again at the new layer height instead of '
               'being kept. Save it with `voxelmill prepare ... --project` to make it resliceable.')
    print(f'WARNING: {message}', file=sys.stderr)
    edits = state.get('edits') or {}
    rotate = state.get('rotation_deg')
    scratch = tempfile.TemporaryDirectory(prefix='voxelmill-reslice-', dir=scratch_parent(settings['resources']['scratch_dir']))
    held = []
    try:
        staged = Path(scratch.name) / 'prepared.stl'
        prepared = P.prepare(
            source, settings, rotate=rotate,
            center_offset=tuple(state.get('center_offset_mm') or (0.0, 0.0)),
            lift_mm=state.get('model_lift_mm', 5.0), output=staged, budget=budget, cancel=cancel,
            progress=progress, allow_unresolved=True, project=save_project,
            manual_contacts=edits.get('manual_contacts', []),
            removed_contacts=edits.get('removed_contacts', []),
            scale=tuple(state.get('scale_factors') or (1.0, 1.0, 1.0)),
            mirror=tuple(state.get('mirror_axes') or (False, False, False)),
            contact_parameters=edits.get('contact_parameters', []),
            paint=edits.get('paint'), extra_models=list(edits.get('extra_models') or ()),
            exclude_trees=tuple(exclude_trees), keepouts=tuple(edits.get('keepouts') or ()),
            overhang_check=advisory_flags[0], drainage=advisory_flags[1],
            track_voids=advisory_flags[2], on_run=held.append)
        if not staged.exists():
            raise VoxelMillError('reslice_failed', 'Preparing the project again produced no STL',
                                 {'export': prepared.get('export')})
        # prepare decided the truncation plan on this very file; the GOO uses it as is.
        report = _slice(staged, output, settings, allow_unresolved=allow_unresolved,
                        print_time_s=print_time_s, report_path=report_path, cancel=cancel,
                        progress=progress, run=held[0], advisory_flags=advisory_flags,
                        islands=held[0].truncation_plan, truncation=truncation)
    finally:
        try:
            scratch.cleanup()
        except OSError:
            pass
    report['reslice'] = {
        'mode': 'rerouted', 'project': str(project), 'message': message,
        'layer_height_mm': {'now': float(settings['process']['layer_height_mm'])},
        'raft': (prepared.get('stages') or {}).get('lift_above_raft'),
        'excluded_trees': (prepared.get('stages') or {}).get('support_trees', {}).get('excluded_trees', []),
        'residual_islands': ((prepared.get('islands') or {}).get('residual') or {}).get('actionable'),
        'islands': prepared.get('islands'),
        'prepare_validation_passed': bool((prepared.get('validation') or {}).get('passed')),
        'project_saved': str(save_project) if save_project else None,
    }
    return report
