"""Command line entry point.

Every command resolves settings the same way the GUI will: built-in defaults,
then the printer profile, then the resin's matching process, then explicit
overrides from the flags below. Failures print a structured JSON error on stderr
and return a nonzero status; nothing is written when validation fails unless
``--allow-unresolved`` is given.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from copy import deepcopy
import inspect
import json
import math
import os
import re
from pathlib import Path
import sys
import tempfile
import time

import numpy as np

from .contracts import CancellationToken, VoxelMillError, ResourceBudget
from .config import (EXAMPLE_LAYOUTS as LAYOUTS, _merge,
                     apply_model_class_overlay, layer_exposure,
                     resin_usage, resolve_settings, upgrade_settings, validate_settings)

SECTIONS = ('printer', 'resin', 'process', 'support', 'peel', 'repair', 'assembly', 'resources', 'hollow',
            'validation', 'island_handling')


def _scale(value):
    """One factor for a uniform scale, or three for a per-axis one."""
    if value is None:
        return (1.0, 1.0, 1.0)
    try:
        factors = [float(v) for v in value]
    except (TypeError, ValueError) as exc:
        raise VoxelMillError('invalid_scale', '--scale expects one or three finite factors') from exc
    if len(factors) == 1:
        return tuple(factors * 3)
    if len(factors) != 3:
        raise VoxelMillError('invalid_scale', '--scale takes one uniform factor or three, one per axis')
    return tuple(factors)


def _mirror(value):
    axes = [str(a).lower() for a in (value or ())]
    unknown = sorted(set(axes) - {'x', 'y', 'z'})
    if unknown:
        raise VoxelMillError('invalid_mirror', f'--mirror takes x, y or z, got {unknown}')
    return tuple(axis in axes for axis in 'xyz')


def _rotation(value):
    if value is None:
        return None
    if len(value) == 1 and str(value[0]).lower() == 'auto':
        return 'auto'
    if len(value) != 3:
        raise VoxelMillError('invalid_option', '--rotate takes three angles in degrees or the word auto')
    try:
        return tuple(float(v) for v in value)
    except ValueError as exc:
        raise VoxelMillError('invalid_option', '--rotate expects finite numeric angles or auto') from exc


def _workers(value):
    """Resolve `--workers`, where `auto` means one worker per physical core.

    Resolved here rather than as an argparse `type=` callable: those run inside
    `parse_args`, which `main` does not wrap, so a bad value would surface as a
    traceback instead of the JSON error envelope every other option produces.
    The settings table keeps a plain int; `auto` never reaches it.

    One worker per physical core rather than per logical cpu, because the layer
    analysis this sizes is memory-bandwidth-bound and an SMT sibling contends
    for the same cache instead of adding throughput.
    """
    if value is None:
        return None
    if str(value).strip().lower() == 'auto':
        return 0  # the sentinel ResourceBudget resolves against the real machine
    try:
        return int(value)
    except (TypeError, ValueError):
        raise VoxelMillError('invalid_option',
                             f'--workers expects an integer from 1 to 32 or auto, got {value!r}') from None


#: Which contacts and supports a keep-out mesh applies to.
KEEPOUT_MODES = ('contacts', 'anchors', 'both', 'fine_tip')
KEEPOUT_MARGIN_MM = 0.5


def _tree_ids(value):
    """Parse ``--exclude-trees`` (a comma list of tree ids) into a tuple of ints."""
    if value is None:
        return ()
    try:
        ids = tuple(int(part) for part in str(value).split(',') if part.strip())
    except ValueError:
        raise VoxelMillError('invalid_option',
                             f'--exclude-trees expects a comma list of integers, got {value!r}') from None
    if any(item < 0 for item in ids):
        raise VoxelMillError('invalid_option', '--exclude-trees ids must not be negative')
    return ids


def _number_or_none(text):
    try:
        return float(text)
    except ValueError:
        return None


def _keepout(spec):
    """Parse one ``PATH[:margin_mm[:mode]]`` into a plain record.

    Read from the right so a drive letter or a colon in the path survives: a
    trailing mode needs the margin before it, and a trailing number is a margin.
    """
    parts = str(spec).split(':')
    margin, mode, path = KEEPOUT_MARGIN_MM, 'both', str(spec)
    if len(parts) >= 3 and parts[-1] in KEEPOUT_MODES and _number_or_none(parts[-2]) is not None:
        path, margin, mode = ':'.join(parts[:-2]), _number_or_none(parts[-2]), parts[-1]
    elif len(parts) >= 3 and _number_or_none(parts[-2]) is not None and _number_or_none(parts[-1]) is None:
        raise VoxelMillError('invalid_option',
                             f'--keepout-mesh mode must be one of {KEEPOUT_MODES}, got {parts[-1]!r}')
    elif len(parts) >= 2 and _number_or_none(parts[-1]) is not None:
        path, margin = ':'.join(parts[:-1]), _number_or_none(parts[-1])
    if not path:
        raise VoxelMillError('invalid_option', '--keepout-mesh needs a path')
    if not math.isfinite(margin) or margin < 0:
        raise VoxelMillError('invalid_option', '--keepout-mesh margin must be a finite number of mm, 0 or more')
    return {'path': path, 'margin_mm': margin, 'mode': mode}


def _keepouts(values):
    return tuple(_keepout(item) for item in values or ())


def _overrides(args):
    changes = {}
    if getattr(args, 'process_preset', None):
        from .presets import load_process_preset
        changes['process'] = load_process_preset(args.process_preset)['process']

    def put(section, key, value):
        if value is not None:
            changes.setdefault(section, {})[key] = value

    # Every dedicated setting flag is declared on its field; argparse derives
    # the destination from the flag, and a None value means "not given".
    from .settings_schema import FIELDS
    for path, field in FIELDS.items():
        if field.flag is None:
            continue
        value = getattr(args, field.flag[2:].replace('-', '_'), None)
        if path == 'resources.workers':
            value = _workers(value)
        section, key = path.split('.', 1)
        put(section, key, value)
    for item in args.set or ():
        if '=' not in item:
            raise VoxelMillError('invalid_option', f'--set expects section.key=value, got {item!r}')
        name, raw = item.split('=', 1)
        if name.count('.') != 1 or name.split('.')[0] not in SECTIONS:
            raise VoxelMillError('invalid_option', f'--set name must be one of {SECTIONS} followed by a key: {name!r}')
        section, key = name.split('.')
        try:
            value = json.loads(raw)
        except ValueError:
            value = raw
        changes.setdefault(section, {})[key] = value
    return changes or None


def _profile_paths(args):
    """Turn ``--printer``/``--resin`` into paths, accepting library identifiers."""
    from .profiles import resolve_profile_path
    return (resolve_profile_path(args.printer_profile, 'printer'),
            resolve_profile_path(args.resin_profile, 'resin'))


def _settings(args, stored=None):
    """Resolve profiles and CLI overrides, optionally starting from a project."""
    support_preset = getattr(args, 'support_preset', None)
    island_preset = getattr(args, 'island_preset', None)
    if (stored is None or args.printer_profile is not None or args.resin_profile is not None):
        printer, resin = _profile_paths(args)
        return resolve_settings(printer, resin, _overrides(args),
                                support_preset=support_preset, island_preset=island_preset)
    settings = upgrade_settings(stored, code='invalid_project')
    if support_preset is not None:
        from .config import _support_overlay_from_preset
        _merge(settings['support'],
               _support_overlay_from_preset(support_preset, {}),
               'support')
    changes = _overrides(args)
    # A project already carries its class's values, including any the user
    # edited since, so the overlay goes in only when the class changes or a
    # preset has just replaced the support table.
    chosen = ((changes or {}).get('assembly') or {}).get('model_class')
    if chosen is not None and (chosen != settings['assembly'].get('model_class')
                               or support_preset is not None):
        settings['assembly']['model_class'] = chosen
        apply_model_class_overlay(settings)
    elif support_preset is not None:
        apply_model_class_overlay(settings)
    if island_preset is not None:
        from .config import _apply_island_preset
        _apply_island_preset(settings, island_preset)
    if changes:
        _merge(settings, changes, 'settings')
    return validate_settings(settings)


def _budget(settings):
    return ResourceBudget(**settings['resources'])


def _atomic_write_json(path, payload):
    """Write JSON so a reader (or a crash) sees the old file or the new one, never half."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    with open(tmp, 'w') as handle:
        handle.write(json.dumps(payload, indent=2, allow_nan=False, default=str) + '\n')
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


class _Checkpoint:
    """Partial report written before each risky stage of a long command.

    A native crash or the OOM killer ends the process without any Python
    handler running, so the evidence of how far the run got has to be on disk
    before the stage starts. It goes to ``<report>.partial.json``, not to the
    report path: a consumer that reads the report path must never mistake a
    half-run for a result, and a previous good report is not clobbered by a
    run that dies. ``finish()`` removes it once the real report is written; a
    failed run keeps it, marked ``failed``. Without ``--report`` there is no
    path to name, so nothing is written.
    """

    def __init__(self, command, report_path, **context):
        self.path = (Path(str(report_path) + '.partial.json') if report_path else None)
        self.stages = []
        self.context = {'schema_version': 1, 'command': command, 'status': 'partial',
                        'pid': os.getpid(), **context}

    def __call__(self, stage, **info):
        if self.path is None:
            return
        from .memory import sample
        self.stages.append({'stage': stage, 'time': time.time(), **info})
        _atomic_write_json(self.path, {**self.context, 'stage': stage, 'stages': self.stages,
                                       'memory': sample()})

    def fail(self, error):
        """Mark the partial report as failed, with the error when it is structured."""
        if self.path is None or not self.stages:
            return
        detail = error.to_dict() if isinstance(error, VoxelMillError) else {
            'code': type(error).__name__, 'message': str(error)}
        try:
            _atomic_write_json(self.path, {**self.context, 'status': 'failed', 'error': detail,
                                           'stage': self.stages[-1]['stage'], 'stages': self.stages})
        except OSError:
            pass

    def finish(self):
        if self.path is not None:
            try:
                self.path.unlink()
            except OSError:
                pass


@contextmanager
def _checkpointed(command, report_path, **context):
    """Yield a ``_Checkpoint``; an exception leaves it behind marked failed."""
    checkpoint = _Checkpoint(command, report_path, **context)
    try:
        yield checkpoint
    except Exception as error:
        checkpoint.fail(error)
        raise


def _checkpoint_kwargs(function, checkpoint):
    """``{'checkpoint': cb}`` when ``function`` accepts it, else nothing.

    pipeline.prepare gains ``checkpoint=`` in a later change; until then (and
    for any entry point that does not take one) the command-level stages are
    all that is recorded.
    """
    try:
        names = inspect.signature(function).parameters
    except (TypeError, ValueError):
        return {}
    return {'checkpoint': checkpoint} if 'checkpoint' in names else {}


def _announce_previous_crash():
    """Name the newest crash log from an earlier CLI run, once.

    "Earlier" is judged against a marker file touched on every start, so the
    same log is announced a single time. One glob and one stat: cheap enough
    for every command.
    """
    from . import crashlog
    try:
        marker = crashlog.faults_dir() / '.last-cli-run'
        last = marker.stat().st_mtime if marker.exists() else 0.0
        newest = next((p for p in crashlog.previous_crashes()
                       if p.name.startswith('cli-') and p.stat().st_mtime > last), None)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
    except OSError:
        return
    if newest is not None:
        print(f'NOTE: an earlier voxelmill run crashed; crash log: {newest}', file=sys.stderr)


def _print_crash_log(error):
    """After a native crash or memory failure of an isolated child, say where the log is."""
    if error.code not in ('native_crash', 'memory_budget'):
        return
    from . import crashlog
    details = error.details if isinstance(error.details, dict) else {}
    path = details.get('crash_log') or details.get('log_path')
    if not path:
        newest = crashlog.previous_crashes()[:1]
        path = newest[0] if newest else None
    if path:
        print(f'crash log: {path}', file=sys.stderr)


def _emit(payload, path=None):
    text = json.dumps(payload, indent=2, allow_nan=False, sort_keys=False, default=str)
    if path:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(text + '\n')
    else:
        print(text)


def _emit_text(text, path=None):
    """Plain output for the generated shell and man page files."""
    if path:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(text)
    else:
        sys.stdout.write(text)


def cmd_completion(args):
    """Print a shell completion script generated from this exact parser."""
    from .shellhelp import completion
    _emit_text(completion(args.shell, build_parser()), args.output)
    return 0


def cmd_manpage(args):
    """Print a roff man page generated from this exact parser."""
    from . import __version__
    from .shellhelp import manpage
    _emit_text(manpage(build_parser(), version=f'VoxelMill {__version__}',
                       section=args.section), args.output)
    return 0


def _progress(enabled):
    if not enabled:
        from .contracts import no_progress
        return no_progress
    state = {'last': 0.0}

    def report(stage, done, total):
        now = time.monotonic()
        if now - state['last'] < 0.5 and done != total:
            return
        state['last'] = now
        share = f'{done}/{total}' if total else str(done)
        print(f'\r{stage}: {share}          ', end='', file=sys.stderr, flush=True)
    return report


def cmd_inspect(args):
    from .pipeline import inspect_stl
    settings = _settings(args)
    budget = _budget(settings)
    cancel = CancellationToken()
    results = [inspect_stl(path, settings, budget=budget, cancel=cancel,
                           progress=_progress(args.progress),
                           self_intersections=not args.no_self_intersections)
               for path in args.inputs]
    _emit({'schema_version': 1, 'command': 'inspect', 'meshes': results}, args.report)
    return 0


def cmd_prepare(args):
    from .pipeline import prepare
    from .resources import execution_limits
    input_path = Path(args.input)
    project_input = input_path.suffix.lower() == '.voxmil'
    if project_input:
        input_resolved = input_path.resolve()
        for destination in (args.output, args.project):
            if destination is not None and Path(destination).resolve() == input_resolved:
                raise VoxelMillError('source_overwrite', 'A .voxmil input cannot be replaced by an output')

    def run(source, settings, state=None):
        budget = _budget(settings)
        if args.rotate is None:
            rotate = state.get('rotation_deg') if state is not None else None
        else:
            rotate = _rotation(args.rotate)
        if args.center_offset is None:
            center_offset = tuple((state or {}).get('center_offset_mm') or (0.0, 0.0))
        else:
            center_offset = tuple(args.center_offset)
        if args.model_lift_mm is None:
            lift_mm = (state or {}).get('model_lift_mm', 5.0)
        else:
            lift_mm = args.model_lift_mm
        edits = (state or {}).get('edits') or {}
        manual_contacts = _contacts(args.contacts) if args.contacts is not None else edits.get('manual_contacts', [])
        if args.removed_contacts is not None:
            removed_contacts = _contacts(args.removed_contacts, 'removed')
        elif args.contacts is not None and Path(args.contacts).suffix.lower() == '.npz':
            # A contacts .npz may carry the removals beside the points.
            bundled = _contacts(args.contacts, 'removed') if 'removed' in _load_npz(args.contacts) else None
            removed_contacts = bundled if bundled is not None else edits.get('removed_contacts', [])
        else:
            removed_contacts = edits.get('removed_contacts', [])
        contact_parameters = (_contact_parameters(args.contact_parameters, settings)
                              if args.contact_parameters is not None else edits.get('contact_parameters', []))
        # A project stores one local-frame record per object; --paint supplies a
        # single plate-coordinate table. prepare() accepts both and resolves the
        # per-object form once the placements exist.
        paint = (_paint_file(args.paint, settings, source) if args.paint is not None
                 else edits.get('paint'))
        if args.clear_paint:
            from .paint import without_paint
            paint = without_paint(paint, args.clear_paint)
        # Every other edit falls back to the project; added parts used to be
        # the exception, so preparing a multi-part project from the command
        # line silently produced a single-part plate. load_project has already
        # rewritten each embedded mesh to its extracted path.
        extra_models = (_extra_models(args.add_model, args.add_model_spec)
                        if (args.add_model or args.add_model_spec)
                        else list(edits.get('extra_models') or ()))
        scale = _scale(args.scale) if args.scale is not None else tuple(
            (state or {}).get('scale_factors') or (1.0, 1.0, 1.0))
        mirror = _mirror(args.mirror) if args.mirror is not None else tuple(
            (state or {}).get('mirror_axes') or (False, False, False))
        with _checkpointed('prepare', args.report, input=str(source)) as checkpoint, \
                execution_limits(budget, hard_memory=not args.no_memory_limit):
            checkpoint('prepare')
            result = prepare(source, settings, scale=scale, mirror=mirror,
                           rotate=rotate, center_offset=center_offset, lift_mm=lift_mm,
                           output=args.output, components=args.components, budget=budget,
                           cancel=CancellationToken(), progress=_progress(args.progress),
                           allow_unresolved=args.allow_unresolved, max_passes=args.max_passes,
                           drainage=not args.no_drainage, track_voids=not args.no_void_analysis,
                           overhang_check=not args.no_overhang_check,
                           project=args.project, manual_contacts=manual_contacts,
                           removed_contacts=removed_contacts,
                           candidates=args.candidates, candidate_rank=args.candidate_rank,
                           contact_parameters=contact_parameters,
                           paint=paint, extra_models=extra_models,
                           graph_out=args.graph_out, exclude_trees=_tree_ids(args.exclude_trees),
                           keepouts=(_keepouts(args.keepout_mesh) if args.keepout_mesh
                                     else tuple(edits.get('keepouts') or ())),
                           **_truncation_outputs(args),
                           **_checkpoint_kwargs(prepare, checkpoint))
        prepare_checkpoints.append(checkpoint)
        return result

    prepare_checkpoints = []
    if project_input:
        from .project import load_project
        with tempfile.TemporaryDirectory(prefix='voxelmill-project-input-') as extract_dir:
            state = load_project(input_path, extract_dir)
            source_info = state.get('source', {})
            if not isinstance(source_info, dict):
                raise VoxelMillError('invalid_project', '.voxmil input has invalid source metadata')
            source = source_info.get('extracted_path')
            if not source:
                raise VoxelMillError('invalid_project', '.voxmil input has no embedded source STL')
            stored_settings = state.get('settings')
            if isinstance(stored_settings, dict):
                stored_settings = upgrade_settings(stored_settings, code='invalid_project')
            report = run(source, _settings(args, stored_settings), state)
            report['project_input'] = {'path': str(input_path),
                                       'embedded_source_sha256': source_info.get('sha256'),
                                       'extraction': 'temporary; removed after preparation'}
    else:
        settings = _settings(args)
        report = run(input_path, settings)
    if report.get('stages', {}).get('assembly', {}).get('union') == 'raster':
        print('WARNING: exact union unavailable; raster union used. Read assembly and parity evidence.', file=sys.stderr)
    transform = report.get('stages', {}).get('transform', {})
    if transform.get('note'):
        print(f"WARNING: the model was {transform['note']}.", file=sys.stderr)
    if args.candidates is not None or args.candidate_rank is not None:
        _print_orientation_candidates(report.get('placement', {}).get('search', {}))
    if args.timing:
        from .stage_timing import print_timing_table
        print_timing_table(report.get('timing') or {}, report.get('seconds'))
    _emit(report, args.report)
    for checkpoint in prepare_checkpoints:
        checkpoint.finish()
    if report.get('project_error'):
        print(f"ERROR: the project was not saved: {report['project_error']['message']}",
              file=sys.stderr)
        return 3
    return 0 if report.get('validation', {}).get('passed') else 2


def _print_orientation_candidates(search):
    """Human ranking on stderr; stdout/report files remain exact JSON."""
    rows = search.get('ranked_candidates', [])
    print('Orientation candidates (lower scores first; weights uncalibrated):', file=sys.stderr)
    print('rank  score       RX          RY          RZ          assessment', file=sys.stderr)
    for row in rows:
        value = row['total'] if row['total'] is not None else row['cheap_composite']
        angles = ' '.join(f'{angle:11.6f}' for angle in row['rotation_deg'])
        mark = '*' if row['rank'] == search.get('selected_rank') else ' '
        print(f"{mark}{row['rank']:3d}  {value:10.6g} {angles}  {row['ranking_basis']}", file=sys.stderr)
        terms = ', '.join(f"{name}={term['contribution']:.6g}" if term['counted'] else f'{name}=not_counted'
                          for name, term in row['score_terms'].items())
        print('      weighted terms: ' + terms, file=sys.stderr)
    if not rows:
        print('No feasible candidates; the report records the fallback pose.', file=sys.stderr)


def _require_no_tree_exclusion(args, command):
    """An STL carries no support graph, so ``--exclude-trees`` cannot apply to it."""
    if _tree_ids(getattr(args, 'exclude_trees', None)):
        raise VoxelMillError(
            'invalid_option',
            f'--exclude-trees cannot be used with {command}: the STL has no support graph. '
            'Use it with prepare, or with reslice on a project that stores its supports')


def cmd_validate(args):
    from .pipeline import validate_stl
    from .resources import execution_limits
    _require_no_tree_exclusion(args, 'validate')
    settings = _settings(args)
    budget = _budget(settings)
    with _checkpointed('validate', args.report, input=str(args.input)) as checkpoint:
        checkpoint('start')
        with execution_limits(budget, hard_memory=not args.no_memory_limit):
            checkpoint('validate_stl')
            report = validate_stl(args.input, settings, budget=budget,
                                  cancel=CancellationToken(), progress=_progress(args.progress),
                                  drainage=not args.no_drainage,
                                  track_voids=not args.no_void_analysis,
                                  **_checkpoint_kwargs(validate_stl, checkpoint))
    payload = {'schema_version': 1, 'command': 'validate', 'input': str(args.input),
               'report': report.to_dict()}
    timing = (report.metrics or {}).get('timing')
    if timing is not None:
        payload['timing'] = timing
    if args.timing:
        from .stage_timing import print_timing_table
        print_timing_table(timing or {})
    _emit(payload, args.report)
    checkpoint.finish()
    return 0 if report.passed else 2


#: Largest paint, contact or contact-parameter file read. A skull-sized part
#: has hundreds of thousands of painted faces, which JSON spends 1 MiB on at
#: about 30 000; a compressed ``.npz`` carries far more in the same bytes.
MAX_EDIT_FILE_BYTES = 64 * 1024 * 1024


def _edit_file_size(path, what):
    if Path(path).stat().st_size > MAX_EDIT_FILE_BYTES:
        raise ValueError(f'{what} exceeds {MAX_EDIT_FILE_BYTES // 1024 // 1024} MiB')


def _load_npz(path):
    """Arrays of a ``.npz``, read without pickle so a crafted file cannot run code."""
    with np.load(path, allow_pickle=False) as archive:
        return {name: np.asarray(archive[name]) for name in archive.files}


def _paint_file(path, settings, source=None):
    """Paint from JSON (``blocked``/``enforced`` plate positions) or ``.npz``.

    An ``.npz`` holds ``blocked`` and ``enforced`` as either n x 3 plate
    positions, as in JSON, or one-dimensional face ids of the input STL. Face
    ids are turned into that part's own-frame face centroids, which prepare
    moves onto the plate with the model, so they stay on the faces they name
    whatever rotation the part is given. They need ``source``, the input STL.
    """
    from .paint import normalize_paint
    try:
        _edit_file_size(path, 'paint file')
        if Path(path).suffix.lower() != '.npz':
            return normalize_paint(json.loads(Path(path).read_text()))
        arrays = _load_npz(path)
        unknown = set(arrays) - {'blocked', 'enforced'}
        if unknown:
            raise ValueError(f'unknown paint arrays: {sorted(unknown)}')
        faces = {name: array for name, array in arrays.items() if array.ndim == 1 and array.size}
        records = {name: array for name, array in arrays.items() if name not in faces}
        for name, array in records.items():
            records[name] = array.reshape(-1, 3).tolist() if array.size else []
        if not faces:
            return normalize_paint(records)
        if source is None:
            raise ValueError('paint given as face ids needs the input STL it indexes')
        from .mesh import open_stl
        with open_stl(source) as mesh:
            triangles = mesh.triangles
            local = {}
            for name, ids in faces.items():
                if ids.dtype.kind not in 'iu' or ids.min() < 0 or ids.max() >= len(triangles):
                    raise ValueError(f'paint {name} face ids must be integers inside the input mesh')
                local[name] = np.asarray(triangles[np.unique(ids)], dtype=float).mean(axis=1).tolist()
        for _name, points in records.items():
            if points:
                raise ValueError('paint may give face ids or plate positions, not both')
        return [normalize_paint(local)]
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise VoxelMillError('invalid_paint', str(exc)) from exc


def _extra_models(values, spec_files=()):
    """Resolve simple added paths plus portable JSON pose records."""
    extras = []
    for path in values or ():
        extras.append({'path': str(path), 'rotate': (0.0, 0.0, 0.0),
                       'center_offset': (0.0, 0.0), 'lift_mm': 5.0,
                       'scale': (1.0, 1.0, 1.0), 'mirror': (False, False, False)})
    for filename in spec_files or ():
        try:
            path = Path(filename)
            if path.stat().st_size > 1024 * 1024:
                raise ValueError('added-model spec exceeds 1 MiB')
            records = json.loads(path.read_text())
            if not isinstance(records, list):
                records = [records]
            from .pipeline import normalize_extra_model
            extras.extend(normalize_extra_model(record) for record in records)
        except (OSError, ValueError, TypeError) as exc:
            raise VoxelMillError('invalid_model', f'Cannot read added-model spec: {exc}') from exc
    return extras


def _contact_parameters(path, settings):
    from .contact_parameters import normalize_contact_parameters
    try:
        _edit_file_size(path, 'contact parameter file')
        return normalize_contact_parameters(json.loads(Path(path).read_text()), settings)
    except (OSError, ValueError, TypeError) as exc:
        raise VoxelMillError('invalid_contact_parameters', str(exc)) from exc


def _contacts(path, role='points'):
    """Contact positions from JSON, or an ``.npz`` with ``points`` and optional ``removed``.

    ``role='removed'`` reads the ``removed`` array of an ``.npz`` and falls back
    to ``points``, so one file can serve ``--removed-contacts`` as a plain list.
    """
    if path is None:
        return []
    try:
        _edit_file_size(path, 'contact file')
        if Path(path).suffix.lower() == '.npz':
            arrays = _load_npz(path)
            unknown = set(arrays) - {'points', 'removed'}
            if unknown:
                raise ValueError(f'unknown contact arrays: {sorted(unknown)}')
            points = arrays.get(role, arrays.get('points') if role == 'removed' else None)
            if points is None and not arrays:
                raise ValueError('the .npz has no arrays')
            points = [] if points is None or not points.size else points.reshape(-1, 3).tolist()
        else:
            points = json.loads(Path(path).read_text())
        array = np.asarray(points, dtype=float)
        if isinstance(points, list) and not points:
            return []
        if array.ndim != 2 or array.shape[1] != 3 or not np.isfinite(array).all():
            raise ValueError('expected an array of finite [x,y,z] positions')
        return array.tolist()
    except (OSError, ValueError, TypeError) as exc:
        raise VoxelMillError('invalid_contacts', str(exc)) from exc


def _truncation_outputs(args):
    """The island-truncation output options of prepare, slice and reslice."""
    return {'truncation_stl': getattr(args, 'truncation_stl', None),
            'truncation_stl_style': getattr(args, 'truncation_stl_style', None) or 'blocks',
            'truncation_stl_per_reason': bool(getattr(args, 'truncation_stl_per_reason', False)),
            'truncated_mesh': getattr(args, 'truncated_mesh', None)}


#: Largest JSON report read for ``--truncation-plan``.
MAX_PLAN_REPORT_BYTES = 256 * 1024 * 1024


def _truncation_plan(path):
    """A saved truncation plan from a report JSON or a ``.voxmil`` project.

    A report holds it under ``island_truncation.plan`` (slice and reslice) or
    ``islands.truncation.plan`` (prepare); a project under the manifest key
    ``island_truncation``; a file may also be a bare plan.
    """
    from .island_truncation import TruncationPlan
    path = Path(path)
    if path.suffix.lower() == '.voxmil':
        from .project import load_project
        plan = load_project(path).get('island_truncation')
        if plan is None:
            raise VoxelMillError('truncation_plan',
                                 f'{path.name} stores no truncation plan; it was saved with '
                                 'island_handling.mode off or by a version before 0.6.6')
    else:
        try:
            if path.stat().st_size > MAX_PLAN_REPORT_BYTES:
                raise ValueError(f'the report exceeds {MAX_PLAN_REPORT_BYTES // 1024 // 1024} MiB')
            data = json.loads(path.read_text())
        except (OSError, ValueError) as exc:
            raise VoxelMillError('truncation_plan', f'Cannot read {path}: {exc}') from exc
        plan = None
        if isinstance(data, dict):
            candidates = [(data.get('island_truncation') or {}).get('plan'),
                          ((data.get('islands') or {}).get('truncation') or {}).get('plan')]
            if 'records' in data and 'version' in data:
                candidates.append(data)
            plan = next((item for item in candidates if isinstance(item, dict)), None)
        if plan is None:
            raise VoxelMillError('truncation_plan',
                                 f'{path.name} holds no truncation plan (looked for '
                                 'island_truncation.plan and islands.truncation.plan)')
    TruncationPlan.from_dict(plan)
    return plan


def _island_context(path, settings):
    """An ``IslandPolicy`` from the ``islands.context`` of a prepare report (VM-148)."""
    from .island_truncation import IslandPolicy
    path = Path(path)
    try:
        if path.stat().st_size > MAX_PLAN_REPORT_BYTES:
            raise ValueError(f'the report exceeds {MAX_PLAN_REPORT_BYTES // 1024 // 1024} MiB')
        data = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise VoxelMillError('island_context', f'Cannot read {path}: {exc}') from exc
    context = ((data.get('islands') or {}).get('context') if isinstance(data, dict) else None)
    if context is None and isinstance(data, dict) and 'frame' in data and 'version' in data:
        context = data
    if not isinstance(context, dict):
        raise VoxelMillError('island_context',
                             f'{path.name} holds no island context (islands.context); it is written '
                             'by prepare with island_handling.mode physical or keepout')
    return IslandPolicy.from_context(settings, context, budget=_budget(settings),
                                     cancel=CancellationToken())


def cmd_slice(args):
    from .goo import slice_stl
    _require_no_tree_exclusion(args, 'slice')
    from .hooks import run_post_slice_hook
    from .resources import execution_limits
    settings = _settings(args)
    if args.truncation_plan and args.island_context:
        raise VoxelMillError('invalid_option',
                             '--truncation-plan replays decisions and --island-context makes new ones; '
                             'give only one')
    plan = _truncation_plan(args.truncation_plan) if args.truncation_plan else None
    if args.island_context:
        plan = _island_context(args.island_context, settings)
    outputs = _truncation_outputs(args)
    with execution_limits(_budget(settings), hard_memory=not args.no_memory_limit):
        report = slice_stl(args.input, args.output, settings,
                           allow_unresolved=args.allow_unresolved,
                           cancel=CancellationToken(), progress=_progress(args.progress),
                           print_time_s=args.print_time_s, report_path=args.report,
                           islands=plan, truncation_stl=outputs['truncation_stl'],
                           truncation_stl_style=outputs['truncation_stl_style'],
                           truncation_stl_per_reason=outputs['truncation_stl_per_reason'])
        from .pipeline import record_unused_truncation_outputs, truncated_mesh_after_slice
        if outputs['truncated_mesh']:
            # The input STL is all a slice knows of the part: it is what is cut.
            truncated_mesh_after_slice(report, None, args.input, settings,
                                       outputs['truncated_mesh'], budget=_budget(settings),
                                       cancel=CancellationToken(),
                                       progress=_progress(args.progress))
        record_unused_truncation_outputs(report, outputs)
        if args.truncation_plan and 'island_truncation' in report:
            report['island_truncation']['plan_source'] = str(args.truncation_plan)
        if args.island_context and 'island_truncation' in report:
            report['island_truncation']['context_source'] = str(args.island_context)
        missing = [d for d in (report.get('validation') or {}).get('diagnostics') or ()
                   if d.get('code') == 'island_context_missing']
        if missing:
            print(f"WARNING: {missing[0]['message']}", file=sys.stderr)
    # slice_stl already runs the hook after a successful publish.  When that
    # path did not (older callers / non-written results), still record one here
    # so the CLI exit code and report stay honest about a configured hook.
    if report.get('written') and (report.get('hooks') or {}).get('post_slice') is None:
        hook = run_post_slice_hook(settings, args.output, args.report)
        if hook is not None:
            report.setdefault('hooks', {})['post_slice'] = hook
    if not settings['printer']['image_mirror_verified']:
        print('WARNING: the LCD image orientation for this printer is unverified and the two '
              'reference files disagree. A mirrored threaded or keyed part is scrap. See the '
              'goo_orientation_unverified diagnostic.', file=sys.stderr)
    if args.timing:
        from .stage_timing import print_timing_table
        print_timing_table(report.get('timing') or {}, report.get('seconds'))
    _emit(report, args.report)
    hook = (report.get('hooks') or {}).get('post_slice')
    if hook is not None and not hook.get('ok', True):
        # The GOO stays; the nonzero status is the hook failure signal.
        return 2
    return 0 if report.get('written') and not report.get('warned') else 2


def cmd_reslice(args):
    """Slice a project's stored supports again at another layer height."""
    from .reslice import reslice
    from .resources import execution_limits
    from .project import load_project
    input_path = Path(args.input)
    if input_path.suffix.lower() != '.voxmil':
        raise VoxelMillError('invalid_option', 'reslice takes a .voxmil project; use slice for an STL')
    if not args.output.lower().endswith('.goo'):
        raise VoxelMillError('slice_format', 'reslice writes a .goo file')
    stored = load_project(input_path).get('settings')
    if isinstance(stored, dict):
        stored = upgrade_settings(stored, code='invalid_project')
    settings = _settings(args, stored)
    with execution_limits(_budget(settings), hard_memory=not args.no_memory_limit):
        report = reslice(input_path, settings, output=args.output,
                         exclude_trees=_tree_ids(args.exclude_trees),
                         save_project=args.save_project, allow_unresolved=args.allow_unresolved,
                         print_time_s=args.print_time_s, report_path=args.report,
                         cancel=CancellationToken(), progress=_progress(args.progress),
                         overhang_check=not args.no_overhang_check, drainage=not args.no_drainage,
                         track_voids=not args.no_void_analysis, **_truncation_outputs(args))
    if not settings['printer']['image_mirror_verified']:
        print('WARNING: the LCD image orientation for this printer is unverified and the two '
              'reference files disagree. A mirrored threaded or keyed part is scrap. See the '
              'goo_orientation_unverified diagnostic.', file=sys.stderr)
    if args.timing:
        from .stage_timing import print_timing_table
        print_timing_table((report.get('reslice') or {}).get('timing') or report.get('timing') or {},
                           (report.get('reslice') or {}).get('seconds'))
    _emit(report, args.report)
    hook = (report.get('hooks') or {}).get('post_slice')
    if hook is not None and not hook.get('ok', True):
        return 2
    return 0 if report.get('written') and not report.get('warned') else 2


def cmd_report_html(args):
    """Render a saved JSON report as a static HTML page."""
    from .report_html import render_report
    report = json.loads(Path(args.report_json).read_text())
    html = render_report(report)
    _emit_text(html, args.output)
    return 0


def cmd_info(args):
    """Header and layer count of a GOO or classic CTB v3 file (``goo-info``/``ctb-info``)."""
    from .formats import for_path
    payload = for_path(args.input).info(args.input, decode_all=args.verify)
    payload = {'schema_version': 1, 'command': 'info', **payload}
    _emit(payload, args.report)
    return 0


def cmd_convert(args):
    from .ctb import convert_slices
    settings = _settings(args)
    payload = convert_slices(args.input, args.output, settings,
                             cancel=CancellationToken(), progress=_progress(args.progress))
    _emit(payload, args.report)
    verification = payload.get('verification')
    return 0 if verification is None or verification['report']['passed'] else 2

def cmd_verify(args):
    """Deep-check a finished GOO or classic CTB v3 with no source mesh."""
    from .formats import for_path
    from .resources import execution_limits
    settings = _settings(args)
    budget = _budget(settings)
    handler = for_path(args.input)
    with _checkpointed('verify', args.report, input=str(args.input)) as checkpoint:
        checkpoint('start')
        with execution_limits(budget, hard_memory=not args.no_memory_limit):
            checkpoint('verify')
            payload = handler.verify(args.input, settings, budget=budget,
                                     cancel=CancellationToken(),
                                     progress=_progress(args.progress),
                                     track_voids=not args.no_void_analysis,
                                     full_panel=args.full_panel,
                                     **_checkpoint_kwargs(handler.verify, checkpoint))
    _emit(payload, args.report)
    checkpoint.finish()
    if payload.get('settings_mismatches'):
        print('WARNING: the file describes a different machine or process than the selected '
              'profile; the file was used. See settings_mismatches.', file=sys.stderr)
    return 0 if payload['report']['passed'] else 2


def cmd_goo_fix(args):
    """Write a copy of a GOO file with the motion and grayscale header bytes repaired."""
    from .goo_fix import fix_goo, format_table
    report = fix_goo(args.input, args.output, force=args.force)
    print(format_table(report))
    print(f"wrote {report['output']}")
    return 0


def _exposure_schedule(settings):
    process = settings['process']
    return [layer_exposure(settings, i)
            for i in range(process['bottom_layers'] + process['transition_layers'] + 2)]


#: Per-item outputs a batch names for each operation. ``None`` means the
#: operation writes nothing but its report.
BATCH_OUTPUTS = {
    'prepare': '{stem}-supported.stl',
    'slice': '{stem}.goo',
    'validate': None, 'islands': None, 'measure': None, 'inspect': None, 'verify': None,
}


LIMITED_BATCH_OPERATIONS = ('prepare', 'slice', 'validate', 'verify')


def cmd_batch(args):
    """Run one operation over many inputs, keeping every item's own report.

    Each item is parsed by the real subcommand parser, so an option cannot
    exist for a single run and not for a batched one. Items run in this
    process, one after another: a structured failure is recorded and the batch
    continues when asked, but a process-level failure ends the batch, and the
    manifest written so far is the evidence of how far it got.
    """
    from .resources import execution_limits
    parser = build_parser()
    directory = Path(args.output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    tail = list(args.extra or ())
    for reserved in ('--report', '--output'):
        if reserved in tail:
            raise VoxelMillError('invalid_option',
                            f'batch names every item\'s {reserved}; remove it from the '
                            'pass-through arguments')
    shared = _shared_batch_arguments(args)
    if args.no_memory_limit and args.operation in LIMITED_BATCH_OPERATIONS:
        shared.append('--no-memory-limit')
    manifest_path = str(args.report or directory / 'batch-manifest.json')
    settings = _settings(args)
    with _checkpointed('batch', manifest_path, operation=args.operation,
                       requested=len(args.inputs)) as checkpoint:
        checkpoint('start')
        with execution_limits(_budget(settings), hard_memory=not args.no_memory_limit):
            items, failures = _run_batch_items(args, parser, directory, shared, tail, checkpoint)
    manifest = {'schema_version': 1, 'command': 'batch', 'operation': args.operation,
                'output_dir': str(directory), 'requested': len(args.inputs),
                'ran': len(items), 'failed': failures,
                'stopped_early': len(items) < len(args.inputs),
                'continue_on_error': bool(args.continue_on_error),
                'isolation': 'items share one process; a process-level failure ends the batch',
                'items': items}
    manifest['manifest_path'] = manifest_path
    _emit(manifest, manifest['manifest_path'])
    checkpoint.finish()
    _emit(manifest)
    return 0 if failures == 0 and not manifest['stopped_early'] else 2


def _run_batch_items(args, parser, directory, shared, tail, checkpoint):
    """Run each item in order; ``checkpoint`` records the finished ones and the current one."""
    items, failures = [], 0
    for source in args.inputs:
        stem = Path(source).stem
        report_path = directory / f'{stem}.{args.operation}.json'
        argv = [args.operation, str(source), *shared, *tail, '--report', str(report_path)]
        template = BATCH_OUTPUTS[args.operation]
        if template is not None:
            argv += ['--output', str(directory / template.format(stem=stem))]
        started = time.monotonic()
        checkpoint('item', input=str(source), index=len(items), done=[
            {k: r[k] for k in ('input', 'exit_code')} for r in items])
        record = {'input': str(source), 'report': str(report_path), 'argv': argv}
        try:
            item = parser.parse_args(argv)
            record['exit_code'] = int(item.func(item))
        except VoxelMillError as error:
            record['exit_code'] = 3
            record['error'] = error.to_dict()
            _print_crash_log(error)
        except SystemExit as exit_error:
            record['exit_code'] = int(exit_error.code or 0)
            record['error'] = {'code': 'invalid_option',
                               'message': 'the operation rejected these arguments',
                               'details': {}}
        record['seconds'] = time.monotonic() - started
        if record['exit_code'] != 0:
            failures += 1
        items.append(record)
        print(f"{args.operation} {source}: exit {record['exit_code']} "
              f"in {record['seconds']:.1f}s", file=sys.stderr)
        if record['exit_code'] != 0 and not args.continue_on_error:
            break
    return items, failures


def _shared_batch_arguments(args):
    """Re-emit the batch's own settings for each item, derived not enumerated.

    A hand-listed set of flags silently drops the ones nobody remembered to
    add -- the boolean toggles and half the numeric ones were dropped exactly
    that way. ``_overrides`` already folds **every** settings flag into one
    nested dictionary, so re-emitting that dictionary as ``--set`` pairs cannot
    miss a flag, and a new flag joins the batch the moment it joins the CLI.
    Profiles and progress are not settings and are forwarded as themselves.
    """
    shared = []
    for flag, value in (('--printer', args.printer_profile), ('--resin', args.resin_profile)):
        if value is not None:
            shared += [flag, str(value)]
    if args.progress:
        shared += ['--progress']
    for section, values in (_overrides(args) or {}).items():
        for key, value in values.items():
            shared += ['--set', f'{section}.{key}={json.dumps(value)}']
    return shared


def cmd_measure(args):
    """Sizes before and after a proposed pose, with nothing written.

    This is the question a scale flag actually raises -- what will the part
    measure -- answered without running a preparation. It is also how a scale
    factor is chosen: measure, compute the ratio, then prepare.
    """
    from .pipeline import measure_stl
    settings = _settings(args)
    payload = measure_stl(args.input, settings, rotate=_rotation(args.rotate),
                          center_offset=tuple(args.center_offset or (0.0, 0.0)),
                          lift_mm=args.model_lift_mm if args.model_lift_mm is not None else 5.0,
                          scale=_scale(args.scale), mirror=_mirror(args.mirror),
                          target_mm=args.target_mm, budget=_budget(settings),
                          cancel=CancellationToken())
    _emit({'schema_version': 1, 'command': 'measure', **payload}, args.report)
    if payload['transform_note']:
        print(f"WARNING: this pose would leave the model {payload['transform_note']}.",
              file=sys.stderr)
    return 0


def cmd_islands(args):
    """Fast island-only connectivity scan; the editor's badge runs the same code."""
    from .pipeline import scan_islands
    settings = _settings(args)
    payload = scan_islands(args.input, settings, budget=_budget(settings),
                           cancel=CancellationToken(), progress=_progress(args.progress),
                           limit=args.max_examples)
    payload = {'schema_version': 1, 'command': 'islands', **payload}
    _emit(payload, args.report)
    if payload['island_count']:
        print(f"WARNING: {payload['island_count']} island(s); this scan does not examine "
              f"{', '.join(payload['not_examined'])}. Run voxelmill validate for those.",
              file=sys.stderr)
    handling = payload.get('island_handling')
    if handling is not None:
        counts = ', '.join(f'{count} {action}' for action, count in sorted(handling['counts'].items()))
        print(f"island_handling.mode={handling['mode']}: {handling['regions']} island region(s)"
              + (f' ({counts})' if counts else '')
              + f"; {handling['truncated_volume_mm3']:.4g} mm3 would be truncated and "
              f"{handling['islands_left']} island(s) would be left.", file=sys.stderr)
    return 0 if payload['check'] == 'pass' and payload['closed_surface'] == 'pass' else 2


def cmd_profile(args):
    from . import profiles as library
    action = getattr(args, 'action', 'show') or 'show'
    if action == 'list':
        payload = library.library_report(args.kind)
        payload['command'] = 'profile list'
    elif action == 'diff':
        if not args.against:
            raise VoxelMillError('invalid_option',
                            'profile diff needs --against PROFILE (or --against defaults)')
        left = _settings(args)
        if args.against == 'defaults':
            right = resolve_settings(None, None, None)
        else:
            right = library.profile_settings(args.against, args.kind or 'printer')
        payload = {'schema_version': 1, 'command': 'profile diff',
                   'left': _profile_sources(args), 'right': args.against,
                   'differences': library.diff_settings(left, right)}
    elif action == 'save':
        if not args.output:
            raise VoxelMillError('invalid_option', 'profile save requires --output')
        payload = library.save_printer_profile(args.output, _settings(args), name=args.name,
                                               hardware_only=args.hardware_only)
    else:
        settings = _settings(args)
        payload = {'schema_version': 1, 'command': 'profile', 'settings': settings,
                   'exposure_schedule_s': _exposure_schedule(settings),
                   'resin_usage_per_ml': resin_usage(settings, 1000.0)}
        if args.provenance:
            printer, resin = _profile_paths(args)
            payload['provenance'] = library.provenance(printer, resin, _overrides(args))
    _emit(payload, args.report)
    return 0


def _profile_sources(args):
    printer, resin = _profile_paths(args)
    return {'printer': str(printer) if printer else None,
            'resin': str(resin) if resin else None}


def cmd_resin(args):
    """Inspect, save, or bind resin profiles."""
    from . import profiles as library
    if args.action == 'list':
        payload = library.library_report('resin')
        payload['command'] = 'resin list'
    elif args.action == 'show':
        payload = library.resin_document(args.resin or args.resin_profile)
        payload['command'] = 'resin show'
    elif args.action == 'save':
        if not args.output:
            raise VoxelMillError('invalid_option', 'resin save requires --output')
        payload = library.save_resin_profile(args.output, _settings(args), name=args.name)
    else:
        if not args.output:
            raise VoxelMillError('invalid_option', 'resin bind requires --output')
        payload = library.bind_resin_process(
            args.resin or args.resin_profile, args.output,
            source_printer=getattr(args, 'from_printer', None), target_printer=args.to)
    _emit(payload, args.report)
    return 0


def _windows_vm_software_gl():
    """True when a Windows guest needs software OpenGL to show the editor.

    VirtualBox 3D (SVGA3D) often hangs ``QVTKRenderWindowInteractor`` during
    widget construction, before ``window.show()``, so Explorer launch looks
    like a black console and no editor. Hardware GL stays the default on a
    real GPU; ``QT_OPENGL`` already set is left alone.
    """
    if sys.platform != 'win32' or os.environ.get('QT_OPENGL'):
        return False
    try:
        import winreg
        winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                       r'SYSTEM\CurrentControlSet\Services\VBoxGuest')
        return True
    except OSError:
        return False


def cmd_gui(args):
    if _windows_vm_software_gl():
        os.environ['QT_OPENGL'] = 'software'
        os.environ.setdefault('LIBGL_ALWAYS_SOFTWARE', '1')
    from .gui import run
    return run(_settings(args), args)


def cmd_monitor(args):
    from .gui.printer_monitor import run_monitor
    return run_monitor(host=args.host or "", mainboard_id=args.mainboard_id or "", demo=args.demo,
                       screenshot=args.screenshot, screenshot_delay_ms=args.screenshot_delay_ms)


def cmd_selftest(args):
    from . import selftest
    return selftest.main(as_json=args.json, allow_missing_ffmpeg=args.allow_missing_ffmpeg)


def cmd_support_example(args):
    from .support_example import support_example, save_example
    if args.output and args.report and Path(args.output).resolve() == Path(args.report).resolve():
        raise VoxelMillError('invalid_option', 'Example STL and report must use different paths')
    example = support_example(_settings(args), args.height_mm, layout=args.layout)
    if args.output:
        save_example(args.output, example)
    payload = {key: value for key, value in example.items() if key not in ('triangles', 'contacts')}
    payload.update(schema_version=1, command='support-example', output=args.output,
                   triangle_counts={key: len(value) for key, value in example['triangles'].items()})
    _emit(payload, args.report)
    return 0


def cmd_import_step(args):
    """Tessellate a STEP/.stp file to STL through headless FreeCAD."""
    from .importers import tessellate_step
    if Path(args.input).resolve() == Path(args.output).resolve():
        raise VoxelMillError('step_import', 'STEP input and STL output must be different paths')
    settings = _settings(args)
    import warnings
    from .importers import FreeCADVersionWarning
    with warnings.catch_warnings():
        # The report carries the same warnings; print each once, plainly.
        warnings.simplefilter('ignore', FreeCADVersionWarning)
        report = tessellate_step(
            args.input, settings, args.output, cancel=CancellationToken(),
            linear_deflection_mm=args.linear_deflection_mm,
            angular_deflection_deg=args.angular_deflection_deg)
    for item in report.get('warnings') or ():
        print(f"WARNING: {item['message']}", file=sys.stderr)
    _emit({'schema_version': 1, 'command': 'import-step', **report}, args.report)
    return 0


_PRESET_SECTION = {'support': 'support', 'process': 'process', 'island': 'island_handling',
                   'model_class': 'model_class'}
_PRESET_DEFAULT = {'support': 'medium', 'process': 'default', 'island': 'keepout',
                   'model_class': 'anatomical'}


def _preset_kind(text):
    """Accept ``model-class`` as well as ``model_class``."""
    return str(text).replace('-', '_')


def _preset_values(args, kind):
    """Parse the repeated ``--set`` of ``preset create/edit`` for ``kind``.

    Section kinds take ``KEY=VALUE`` (the section prefix is optional);
    ``model_class`` takes ``SECTION.KEY=VALUE`` overlay entries.
    """
    section = _PRESET_SECTION[kind]
    values = {}
    for item in args.set or ():
        if '=' not in item:
            raise VoxelMillError('invalid_option', f'--set expects KEY=VALUE, got {item!r}')
        name, raw = item.split('=', 1)
        if kind != 'model_class' and name.startswith(('island_handling.', section + '.')):
            name = name.split('.', 1)[1]
        if kind == 'model_class' and '.' not in name:
            raise VoxelMillError('invalid_option',
                                 f'--set for a model class needs SECTION.KEY=VALUE, got {item!r}')
        try:
            values[name] = json.loads(raw)
        except ValueError:
            values[name] = raw
    return values


def _preset_entry(entry):
    return {'id': entry.id, 'name': entry.name, 'layer': entry.layer,
            'read_only': entry.read_only, 'shadows': entry.shadows,
            'shadowed': entry.shadowed, 'path': str(entry.path) if entry.path else None,
            'notes': list(entry.notes), 'error': entry.error}


def _preset_list_text(entries):
    rows = [('ID', 'NAME', 'LAYER', 'READ-ONLY', 'SHADOWS')]
    rows += [(e['id'], e['name'] or '(unreadable)', e['layer'],
              'yes' if e['read_only'] else 'no', 'yes' if e['shadows'] else 'no')
             for e in entries]
    widths = [max(len(row[i]) for row in rows) for i in range(5)]
    return '\n'.join('  '.join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip()
                     for row in rows) + '\n'


def cmd_preset(args):
    from . import preset_store
    from .presets import (_atomic_write, _document_for_save, _load, save_preset,
                          save_process_preset)
    kind = getattr(args, 'kind', 'support') or 'support'
    section = _PRESET_SECTION[kind]
    action = args.action
    identifier = args.preset

    def need(what='a preset id'):
        if identifier is None:
            raise VoxelMillError('invalid_option', f'preset {action} requires {what}')
        return identifier

    def user_path(name):
        return str(preset_store.user_dir(kind) / f'{name}.json')

    def result(**extra):
        return {'schema_version': 1, 'command': 'preset', 'action': action, 'kind': kind,
                **extra}

    if action == 'list':
        entries = [_preset_entry(e)
                   for e in preset_store.list_presets(kind, all_layers=args.all_layers)]
        if args.text:
            _emit_text(_preset_list_text(entries), args.report)
            return 0
        payload = {'schema_version': 1,
                   'presets': [e['id'] for e in entries if not e['shadowed']]}
        if kind != 'support':
            payload['kind'] = kind
        if args.json or args.all_layers:
            payload['kind'] = kind
            payload['entries'] = entries
    elif action == 'show':
        payload = _load(identifier or _PRESET_DEFAULT[kind], section)
    elif action == 'save':
        if not args.output:
            raise VoxelMillError('invalid_option', 'preset save requires --output')
        name = args.name or Path(args.output).stem
        if kind == 'model_class':
            raise VoxelMillError('invalid_option',
                                 'preset save does not apply to model classes; use create or export')
        resolved = _settings(args)[section]
        if kind == 'process':
            payload = save_process_preset(args.output, name, resolved)
        elif kind == 'support':
            payload = save_preset(args.output, name, resolved)
        else:
            payload = _atomic_write(Path(args.output), _document_for_save(
                name, resolved, name, section=section))
    elif action in ('create', 'edit'):
        need()
        if args.from_settings and kind == 'model_class':
            raise VoxelMillError('invalid_option', '--from-settings does not apply to model classes')
        if args.from_settings:
            values = deepcopy(_settings(args)[section])
        else:
            values = _preset_values(args, kind)
        if action == 'create':
            document = preset_store.create(kind, identifier, values, name=args.name,
                                           notes=args.notes, base=args.base,
                                           overwrite=args.overwrite,
                                           description=args.description)
            payload = result(id=identifier, layer='user', path=user_path(identifier),
                             preset=document)
        else:
            if args.name or args.notes or args.base or args.description:
                raise VoxelMillError('invalid_option',
                                     'preset edit changes values only; use --set or --from-settings')
            before = preset_store.list_presets(kind)
            current = next((e for e in before if e.id == identifier), None)
            document = preset_store.update(kind, identifier, values)
            payload = result(id=identifier, layer='user', path=user_path(identifier),
                             preset=document)
            if current is not None and current.layer != 'user':
                payload['copied_from'] = current.layer
                payload['note'] = (f'{current.layer} preset {identifier!r} is read-only; wrote a '
                                   'user copy that shadows it. `preset reset` removes the copy.')
    elif action == 'duplicate':
        need()
        if args.new is None:
            raise VoxelMillError('invalid_option', 'preset duplicate requires a new id')
        document = preset_store.duplicate(kind, identifier, args.new)
        payload = result(id=args.new, source=identifier, layer='user',
                         path=user_path(args.new), preset=document)
    elif action == 'rename':
        need()
        if args.new is None:
            raise VoxelMillError('invalid_option', 'preset rename requires a new id')
        document = preset_store.rename(kind, identifier, args.new)
        payload = result(id=args.new, previous=identifier, path=user_path(args.new),
                         preset=document)
    elif action == 'delete':
        need()
        preset_store.delete(kind, identifier)
        payload = result(id=identifier, deleted=True)
    elif action == 'reset':
        need()
        removed = preset_store.reset(kind, identifier)
        payload = result(id=identifier, reset=removed)
    elif action == 'import':
        need('a preset JSON path')
        document = preset_store.import_file(kind, identifier, id=args.new,
                                            overwrite=args.overwrite)
        new_id = args.new or re.sub(r'[^a-z0-9._-]+', '-', Path(identifier).stem.lower()).strip('-._')
        payload = result(id=new_id, layer='user', preset=document)
    else:  # export
        need()
        if not args.output:
            raise VoxelMillError('invalid_option', 'preset export requires --output')
        document = preset_store.export(kind, identifier, args.output)
        payload = result(id=identifier, output=str(args.output), preset=document)
    _emit(payload, args.report)
    return 0


def cmd_boolean(args):
    """Union, intersect or subtract two STLs after the shared prepare repair path."""
    from .mesh import open_stl, write_stl
    from .ops import boolean_mesh
    settings = _settings(args)
    budget = _budget(settings)
    cancel = CancellationToken()
    progress = _progress(args.progress)
    with open_stl(args.a, budget, cancel, progress) as left:
        a_triangles = left.triangles
    with open_stl(args.b, budget, cancel, progress) as right:
        b_triangles = right.triangles
    triangles, report = boolean_mesh(a_triangles, b_triangles, args.op, settings,
                                     budget=budget, cancel=cancel, progress=progress)
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    write_stl(args.output, triangles, cancel, progress)
    _emit({'schema_version': 1, 'command': 'boolean', 'a': str(args.a), 'b': str(args.b),
           'output': str(args.output), **report}, args.report)
    return 0


def cmd_trim(args):
    """Keep one side of a plane and write a closed, capped solid."""
    from .mesh import open_stl, write_stl
    from .ops import trim_mesh
    settings = _settings(args)
    budget = _budget(settings)
    cancel = CancellationToken()
    progress = _progress(args.progress)
    with open_stl(args.input, budget, cancel, progress) as mesh:
        triangles = mesh.triangles
    result, report = trim_mesh(triangles, args.point, args.normal, settings,
                               keep=args.keep, budget=budget, cancel=cancel,
                               progress=progress)
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    write_stl(args.output, result, cancel, progress)
    _emit({'schema_version': 1, 'command': 'trim', 'input': str(args.input),
           'output': str(args.output), **report}, args.report)
    return 0


def cmd_cap(args):
    """Fill near-planar open cut loops; refuse non-planar holes."""
    from .mesh import open_stl, write_stl
    from .ops import cap_open_cuts
    settings = _settings(args)
    budget = _budget(settings)
    cancel = CancellationToken()
    progress = _progress(args.progress)
    with open_stl(args.input, budget, cancel, progress) as mesh:
        triangles = mesh.triangles.copy()
    result, report = cap_open_cuts(triangles, settings, budget=budget, cancel=cancel,
                                   progress=progress)
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    write_stl(args.output, result, cancel, progress)
    _emit({'schema_version': 1, 'command': 'cap', 'input': str(args.input),
           'output': str(args.output), **report}, args.report)
    return 0


def cmd_hollow(args):
    """Voxel-hollow a solid, optionally with drain/vent pairs and lattice infill."""
    from .mesh import open_stl, write_stl
    from .hollow import hollow_stl_triangles
    settings = _settings(args)
    settings['hollow']['enabled'] = True
    budget = _budget(settings)
    cancel = CancellationToken()
    progress = _progress(args.progress)
    with open_stl(args.input, budget, cancel, progress) as mesh:
        triangles = np.asarray(mesh.triangles, dtype=np.float32).copy()
    result, report = hollow_stl_triangles(
        triangles, settings, budget=budget, cancel=cancel, progress=progress,
        add_holes=not args.no_holes)
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    write_stl(args.output, result, cancel, progress)
    _emit({'schema_version': 1, 'command': 'hollow', 'input': str(args.input),
           'output': str(args.output), **report}, args.report)
    return 0


def cmd_thickness(args):
    """Wall-thickness analysis from an occupancy distance transform."""
    from .mesh import open_stl
    from .hollow import analyze_wall_thickness
    settings = _settings(args)
    budget = _budget(settings)
    cancel = CancellationToken()
    progress = _progress(args.progress)
    with open_stl(args.input, budget, cancel, progress) as mesh:
        triangles = np.asarray(mesh.triangles, dtype=np.float32).copy()
    report = analyze_wall_thickness(
        triangles, settings, threshold_mm=args.threshold_mm, budget=budget, cancel=cancel,
        progress=progress)
    payload = {'schema_version': 1, 'command': 'thickness', 'input': str(args.input),
               'checks': {'wall_thickness': report['status']}, **report}
    _emit(payload, args.report)
    return 0 if report['status'] in ('pass', 'warn', 'not_run') else 2


def cmd_calibrate(args):
    """Write an offline exposure or tolerance calibration GOO plus JSON report."""
    from .calibrate import parse_range, write_calibration
    settings = _settings(args)
    payload = write_calibration(
        args.calibrate_command, settings, args.output,
        range_mm=parse_range(args.range),
        steps=args.steps,
        layers=args.layers,
        progress=_progress(args.progress),
    )
    _emit(payload, args.report)
    return 0


def cmd_calibrate_pattern(args):
    """Write the orientation glyph or the anti-aliasing wedge, plus a how-to-read text."""
    from .calibrate import antialias_wedge, mirror_glyph
    settings = _settings(args)
    if args.calibrate_command == 'mirror-glyph':
        payload = mirror_glyph(settings, args.output, progress=_progress(args.progress))
    else:
        try:
            levels = tuple(int(v) for v in args.levels.split(',') if v.strip())
        except ValueError as exc:
            raise VoxelMillError('invalid_option', '--levels expects a comma list of integers') from exc
        payload = antialias_wedge(settings, args.output, levels=levels,
                                  progress=_progress(args.progress))
    print(payload['how_to_read'], file=sys.stderr)
    _emit(payload, args.report)
    return 0


#: Exit status for a command line that could not be parsed (BSD sysexits
#: EX_USAGE). argparse's own 2 would read as "validation failed".
EXIT_USAGE = 64


class _Parser(argparse.ArgumentParser):
    """argparse with a usage error exiting :data:`EXIT_USAGE`, not 2.

    Subcommand parsers inherit this class, so every command behaves the same.
    """

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(EXIT_USAGE, f'{self.prog}: error: {message}\n')


def _add_setting_flags(parser):
    """Add every dedicated setting option, generated from ``settings_schema.FIELDS``.

    A field that declares a ``flag`` gets its type, choices, help and (for a
    boolean) the ``--x``/``--no-x`` pair from its declaration, so the editor,
    validation and the command line cannot drift apart. The value defaults to
    None, meaning "not given", and ``_overrides`` maps it back to its setting.
    """
    from .settings_schema import FIELDS
    for field in FIELDS.values():
        if field.flag is None:
            continue
        help_text = (field.help or '').replace('\u2013', '-').replace('%', '%%')
        if field.flag_note:
            help_text = f'{help_text} {field.flag_note}'
        options = {'help': help_text, 'default': None}
        if field.kind == 'bool':
            options['action'] = argparse.BooleanOptionalAction
        elif field.flag_kind == 'text' or field.kind in ('text', 'optional_text'):
            pass
        elif field.kind == 'choice':
            if field.flag_kind != 'open':
                options['choices'] = field.choices
        elif field.kind == 'int' or field.integer:
            options['type'] = int
        else:
            options['type'] = float
        parser.add_argument(field.flag, **options)


def build_parser():
    parser = _Parser(prog='voxelmill', description=__doc__.splitlines()[0])
    parser.add_argument('--version', action='version', version=_version())
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument('--printer', dest='printer_profile', help='printer .ptr profile')
    common.add_argument('--resin', dest='resin_profile', help='resin .res profile')
    common.add_argument('--support-preset',
                        help='support preset name or portable JSON path; names come from '
                             '`voxelmill preset list --kind support`')
    common.add_argument('--island-preset',
                        help='island handling preset name or portable JSON path, applied after '
                             'the model class and before --set; names come from '
                             '`voxelmill preset list --kind island`')
    common.add_argument('--process-preset',
                        help='process preset name or portable JSON path; names come from '
                             '`voxelmill preset list --kind process`')
    common.add_argument('--set', action='append', metavar='SECTION.KEY=VALUE',
                        help='override any resolved setting; VALUE is parsed as JSON when possible')
    _add_setting_flags(common)
    common.add_argument('--report', help='write the JSON report here instead of stdout')
    common.add_argument('--progress', action='store_true', help='print progress to stderr')
    common.add_argument('--timing', action='store_true',
                        help='print a per-stage wall-time table to stderr')
    common.add_argument('--freecad', metavar='PATH',
                        help='FreeCAD binary, AppImage, or macOS .app for STEP import; '
                             'sets VOXELMILL_FREECAD')
    sub = parser.add_subparsers(dest='command', required=True)

    def truncation_outputs(command, cut):
        command.add_argument(
            '--truncation-stl', metavar='PATH',
            help='write the volume island truncation removed as a binary STL in plate '
                 'coordinates, one closed shell per removed island, to compare with the part; '
                 'nothing is written when nothing was removed')
        command.add_argument(
            '--truncation-stl-style', choices=('blocks', 'smoothed'), default='blocks',
            help='blocks (default) is the exact boundary of the removed pixels, one box per '
                 'pixel and layer; smoothed applies Taubin smoothing for viewing and no longer '
                 'matches the pixels exactly')
        command.add_argument(
            '--truncation-stl-per-reason', action='store_true',
            help='also write one STL per truncation reason beside --truncation-stl, named '
                 'STEM.threshold.stl, STEM.keepout.stl and STEM.remaining.stl')
        command.add_argument('--truncated-mesh', metavar='PATH', help=cut)

    import_step = sub.add_parser('import-step', parents=[common],
                                 help='tessellate a STEP file to STL via FreeCAD')
    import_step.add_argument('input', help='STEP (.step/.stp) source')
    import_step.add_argument('--output', required=True, help='STL destination')
    import_step.add_argument(
        '--linear-deflection-mm', type=float, metavar='MM', default=None,
        help='tessellation chord error in mm (default: repair.step_linear_deflection_mm, '
             'auto = half the smaller printer pixel pitch)')
    import_step.add_argument(
        '--angular-deflection-deg', type=float, metavar='DEG', default=None,
        help='tessellation normal-angle limit in degrees (default: '
             'repair.step_angular_deflection_deg, 15)')
    import_step.set_defaults(func=cmd_import_step)

    inspect = sub.add_parser('inspect', parents=[common], help='full-resolution mesh inventory')
    inspect.add_argument('inputs', nargs='+')
    inspect.add_argument('--no-self-intersections', action='store_true',
                         help='skip the self-intersection scan, which dominates the run on '
                              'a large mesh')
    inspect.set_defaults(func=cmd_inspect)

    prep = sub.add_parser('prepare', parents=[common], help='place, support, export and re-verify')
    prep.add_argument('input', help='mesh to prepare: .stl, .obj or .ply')
    prep.add_argument('--output', required=False,
                      help='supported STL destination; omit to produce evidence only')
    prep.add_argument('--rotate', nargs='+', metavar='DEG',
                      help='RX RY RZ extrinsic degrees, or the word auto; omit to preserve orientation')
    prep.add_argument('--candidates', type=int,
                      help='request 1 to 32 distinct feasible orientation finalists with --rotate auto '
                           '(default 5); prints their ranked scores')
    prep.add_argument('--candidate-rank', type=int,
                      help='choose a 1-based orientation rank with --rotate auto; '
                           'the selected exact pose is preserved in saved projects')
    prep.add_argument('--scale', nargs='+', metavar='FACTOR',
                      help='one uniform factor or three per-axis factors. Nothing is ever scaled '
                           'automatically; a scaled part is recorded as a warning diagnostic')
    prep.add_argument('--mirror', nargs='+', choices=('x', 'y', 'z'), metavar='AXIS',
                      help='mirror the model on these axes. Winding is reversed so the part stays '
                           'solid; a mirrored threaded or keyed part will not assemble')
    prep.add_argument('--center-offset', nargs=2, type=float, default=None, metavar=('X', 'Y'),
                      help='plate-center offset in mm')
    prep.add_argument('--model-lift-mm', type=float, default=None,
                      help='height of the lowest model point above the plate; supports fill the gap')
    prep.add_argument('--contacts', help='JSON array of manual [x,y,z] contacts in final plate coordinates')
    prep.add_argument('--contact-parameters', help='JSON file of per-contact position_mm and parameters records')
    prep.add_argument('--paint', help='JSON object with blocked and enforced arrays of plate-coordinate centroids')
    prep.add_argument('--clear-paint', default=None, choices=('all', 'blocked', 'enforced'),
                      help='drop painted marks before preparing: all, blocked or enforced. Applies '
                           'to the paint stored in an input project or given by --paint; '
                           '--project then saves the result')
    prep.add_argument('--add-model', action='append', metavar='PATH',
                      help='additional STL on the same plate; refuse only if the model solids intersect, '
                           'not if support envelopes overlap. Repeatable.')
    prep.add_argument('--add-model-spec', action='append', metavar='JSON_FILE',
                      help='JSON file holding an object or array for added models, with path, '
                           'rotate [RX,RY,RZ], center_offset [X,Y], lift_mm, scale [X,Y,Z], and '
                           'mirror [X,Y,Z]. Repeatable.')
    prep.add_argument('--removed-contacts', help='JSON array of suppressed automatic contact positions, as in the editor')
    prep.add_argument('--components', action='store_true', help='also write model/support/raft STLs')
    prep.add_argument('--project', help='write a .voxmil project archive')
    prep.add_argument('--allow-unresolved', action='store_true',
                      help='keep the export even when validation fails; diagnostics are preserved')
    prep.add_argument('--max-passes', type=int, default=None,
                      help='correction passes, 1 to 10; defaults to support.max_island_passes. Each '
                           'pass adds contacts where the search found unsupported material and '
                           'stops on success or no progress')
    prep.add_argument('--graph-out', metavar='PATH',
                      help='write the support graph (nodes, edges, tree ids) as JSON here')
    prep.add_argument('--exclude-trees', metavar='IDS',
                      help='comma list of support tree ids (see --graph-out) to drop from the union and the component STLs; island correction is not rerun, so use reslice to re-check islands')
    prep.add_argument('--keepout-mesh', action='append', metavar='PATH[:MARGIN_MM[:MODE]]',
                      help='STL the supports must stay clear of, with a margin in mm (default '
                           '0.5) and a mode of contacts, anchors, both (default) or fine_tip. '
                           'Repeatable.')
    prep.add_argument('--no-drainage', action='store_true',
                      help='skip the trapped-resin analysis; the check then reports not_run')
    prep.add_argument('--no-void-analysis', action='store_true',
                      help='skip enclosed-void and transient-trap tracking; both report not_run')
    prep.add_argument('--no-overhang-check', action='store_true',
                      help='skip the unsupported-overhang coverage check; it then reports not_run. '
                           'This is advisory (a warning), never an export blocker')
    prep.add_argument('--no-memory-limit', action='store_true',
                      help='do not set an address-space ceiling for this run')
    truncation_outputs(prep, 'write the supported mesh (model, supports and base) minus the '
                             'removed pixel boxes as an STL, checked against the truncated raster '
                             'pixel by pixel; written under the same rule as --output')
    prep.set_defaults(func=cmd_prepare)

    validate = sub.add_parser('validate', parents=[common], help='reslice and check an existing STL')
    validate.add_argument('input')
    validate.add_argument('--exclude-trees', metavar='IDS',
                          help='comma list of support tree ids to leave out of the check')
    validate.add_argument('--no-drainage', action='store_true',
                          help='skip the trapped-resin analysis; the check reports not_run')
    validate.add_argument('--no-void-analysis', action='store_true',
                          help='skip enclosed-void and transient-trap tracking; both report not_run')
    validate.add_argument('--no-memory-limit', action='store_true',
                          help='do not set an address-space ceiling for this run')
    validate.set_defaults(func=cmd_validate)

    sliced = sub.add_parser('slice', parents=[common],
                            help='validate prepared STL and export verified GOO or unencrypted CTB v3')
    sliced.add_argument('input')
    sliced.add_argument('--exclude-trees', metavar='IDS',
                        help='comma list of support tree ids to leave out of the export')
    sliced.add_argument('--output', required=True,
                        help='GOO (.goo) or unencrypted CTB v3 (.ctb) destination')
    sliced.add_argument('--allow-unresolved', action='store_true',
                        help='keep the export even when validation fails; every diagnostic is '
                             'preserved and the file is marked warned')
    sliced.add_argument('--print-time-s', type=int, default=0,
                        help='override PrintTime in seconds; 0 uses the uncalibrated '
                             'schedule estimate (exposure + waits + motion travel)')
    sliced.add_argument('--no-memory-limit', action='store_true',
                        help='do not set an address-space ceiling for this run')
    sliced.add_argument('--truncation-plan', metavar='REPORT.json|PROJECT.voxmil',
                        help='remove the islands a saved truncation plan names instead of deciding '
                             'them here: a prepare, slice or reslice JSON report, or a project saved '
                             'by prepare --project. The plan is replayed by seed pixel, so it must '
                             'come from this same file at the same layer height and pixel grid; '
                             'islands it does not name are kept and listed. Applies even with '
                             'island_handling.mode off')
    sliced.add_argument('--island-context', metavar='REPORT.json',
                        help='decide islands here with the keep-out context of a prepare report '
                             '(its islands.context: paint, keep-out meshes, removed contacts), '
                             'under the island_handling settings of this run, instead of '
                             'replaying prepare\'s decisions. The input must be that report\'s '
                             'prepared STL; keep-out meshes are read again from their recorded '
                             'paths. Without it or --truncation-plan, slice decides without a '
                             'keep-out context and warns when that matters (island_context_missing)')
    truncation_outputs(sliced, 'write the input STL minus the removed pixel boxes as an STL, '
                               'checked against the truncated raster pixel by pixel; written only '
                               'when the GOO is written. The input must weld into a closed solid')
    sliced.set_defaults(func=cmd_slice)

    resliced = sub.add_parser(
        'reslice', parents=[common],
        help='slice a project\'s stored supports again at another layer height')
    resliced.add_argument('input', help='a .voxmil project saved by prepare --project')
    resliced.add_argument('-o', '--output', required=True, help='GOO (.goo) destination')
    resliced.add_argument('--exclude-trees', metavar='IDS',
                          help='comma list of support tree ids to leave out; island correction '
                               'then runs on what is left')
    resliced.add_argument('--save-project', metavar='PATH',
                          help='also save the resliced plate as a new .voxmil project')
    resliced.add_argument('--allow-unresolved', action='store_true',
                          help='keep the export even when validation fails; every diagnostic is '
                               'preserved and the file is marked warned')
    resliced.add_argument('--print-time-s', type=int, default=0,
                          help='override PrintTime in seconds; 0 uses the uncalibrated estimate')
    resliced.add_argument('--no-drainage', action='store_true',
                          help='skip the trapped-resin analysis; the check then reports not_run')
    resliced.add_argument('--no-void-analysis', action='store_true',
                          help='skip enclosed-void and transient-trap tracking; both report not_run')
    resliced.add_argument('--no-overhang-check', action='store_true',
                          help='skip the unsupported-overhang coverage check; it then reports not_run')
    resliced.add_argument('--no-memory-limit', action='store_true',
                          help='do not set an address-space ceiling for this run')
    truncation_outputs(resliced, 'write the resliced plate (model, supports and base) minus the '
                                 'removed pixel boxes as an STL, checked against the truncated '
                                 'raster pixel by pixel; written only when the GOO is written')
    resliced.set_defaults(func=cmd_reslice)

    info = sub.add_parser('info', aliases=['goo-info', 'ctb-info'],
                          help='read GOO or classic CTB v3 metadata, optionally decode every layer')
    info.add_argument('input')
    info.add_argument('--verify', action='store_true',
                      help='decode every layer to confirm framing and checksums; for topology '
                           'use the verify command instead')
    info.add_argument('--report', help='write the JSON report here instead of stdout')
    info.set_defaults(func=cmd_info)

    convert = sub.add_parser('convert', parents=[common],
                             help='convert GOO v3 and unencrypted CTB v3 without resampling')
    convert.add_argument('input')
    convert.add_argument('output')
    convert.set_defaults(func=cmd_convert)

    verify = sub.add_parser('verify', parents=[common],
                            help='deep-check an existing GOO or unencrypted CTB v3')
    verify.add_argument('input')
    verify.add_argument('--no-void-analysis', action='store_true',
                        help='skip enclosed-void and transient-trap tracking; both then report not_run')
    verify.add_argument('--full-panel', action='store_true',
                        help='analyze the whole LCD instead of cropping to the exposed pixels; '
                             'the result is identical and it is much slower')
    verify.add_argument('--no-memory-limit', action='store_true',
                        help='do not set an address-space ceiling for this run')
    verify.set_defaults(func=cmd_verify)

    goo_fix = sub.add_parser(
        'goo-fix', help='write a copy of a GOO file with per_layer_settings 0 so the plate lifts',
        description='Copy IN to OUT and patch four kinds of bytes in the copy: header '
                    'per_layer_settings -> 0, header grayscale_level -> 1, and every layer '
                    "record's pause_position_z -> its position_z. Image data, checksums and "
                    'exposures are not touched. IN is never modified. Fixes the plate that '
                    'does not lift in files written by VoxelMill 0.6.4 and older.')
    goo_fix.add_argument('input', metavar='IN', help='GOO file to repair (read only)')
    goo_fix.add_argument('-o', '--output', required=True, metavar='OUT',
                         help='repaired copy; must be a new path, never IN or a hard link to it')
    goo_fix.add_argument('--force', action='store_true',
                         help='replace OUT if it exists (still refused when OUT is IN)')
    goo_fix.set_defaults(func=cmd_goo_fix)

    batch = sub.add_parser('batch', parents=[common],
                           help='run one operation over many inputs, keeping each item report')
    batch.add_argument('operation', choices=tuple(BATCH_OUTPUTS))
    batch.add_argument('inputs', nargs='+')
    batch.add_argument('--output-dir', required=True,
                       help='per-item reports and outputs are written here under the input stem')
    batch.add_argument('--continue-on-error', action='store_true',
                       help='keep going after a failed item; without it the batch stops there')
    batch.add_argument('--extra', nargs=argparse.REMAINDER, metavar='ARG',
                       help='everything after this is passed to each item and parsed by that '
                            "operation's own parser; --report and --output are named by the batch")
    batch.add_argument('--no-memory-limit', action='store_true',
                       help='do not set an address-space ceiling for the batch or for items that '
                            'accept the option')
    batch.set_defaults(func=cmd_batch)

    measure = sub.add_parser('measure', parents=[common],
                             help='sizes before and after a proposed pose, scale and mirror; '
                                  'writes nothing')
    measure.add_argument('input', help='mesh: .stl, .obj or .ply')
    measure.add_argument('--rotate', nargs='+', metavar='DEG',
                         help='RX RY RZ extrinsic degrees; auto is not accepted here because a '
                              'search result is not a measurement of a chosen pose')
    measure.add_argument('--scale', nargs='+', metavar='FACTOR',
                         help='one uniform factor or three per-axis factors to measure under')
    measure.add_argument('--mirror', nargs='+', choices=('x', 'y', 'z'), metavar='AXIS',
                         help='axes to mirror before measuring')
    measure.add_argument('--center-offset', nargs=2, type=float, default=None, metavar=('X', 'Y'),
                         help='plate-center offset in mm')
    measure.add_argument('--model-lift-mm', type=float, default=None,
                         help='height of the lowest model point above the plate')
    measure.add_argument('--target-mm', nargs=3, type=float, default=None,
                         metavar=('X', 'Y', 'Z'),
                         help='wanted size on each axis; the uniform and per-axis factors that '
                              'would reach it are reported. Use 0 on an axis to ignore it')
    measure.set_defaults(func=cmd_measure)

    islands = sub.add_parser('islands', parents=[common],
                             help='island-only connectivity scan of an STL; much faster than '
                                  'validate because it skips voids, traps and drainage. With '
                                  'island_handling.mode physical or keepout, each island is also '
                                  'classified (truncate, keep or fail, with reason and depth) as '
                                  'prepare would decide it after correction, without paint or '
                                  'keep-outs')
    islands.add_argument('input', help='mesh: .stl, .obj or .ply')
    islands.add_argument('--max-examples', type=int, default=64,
                         help='cap on reported island positions; the count is never capped')
    islands.set_defaults(func=cmd_islands)

    profile = sub.add_parser('profile', parents=[common],
                             help='resolved settings and exposures, or the discoverable profile library')
    profile.add_argument('action', nargs='?', default='show', choices=('show', 'list', 'diff', 'save'),
                         help='show the resolved settings (default), list the library, '
                              'diff against another profile, or save the resolution as a .ptr')
    profile.add_argument('--kind', choices=('printer', 'resin'),
                         help='restrict list, or name the kind that --against refers to')
    profile.add_argument('--against', metavar='PROFILE',
                         help='profile identifier, path, or the word defaults, for diff')
    profile.add_argument('--provenance', action='store_true',
                         help='also report which resolution layer last set each value')
    profile.add_argument('--output', help='destination .ptr for save')
    profile.add_argument('--name', help='printer display name for save')
    profile.add_argument('--hardware-only', action='store_true',
                         help='save only printer hardware settings; other sections inherit')
    profile.set_defaults(func=cmd_profile)

    resin = sub.add_parser('resin', parents=[common],
                           help='list, show, save, or bind resin profiles')
    resin.add_argument('action', nargs='?', default='list', choices=('list', 'show', 'save', 'bind'))
    resin.add_argument('resin', nargs='?', help='resin identifier or path; defaults to --resin')
    resin.add_argument('--from', dest='from_printer', metavar='PRINTER_ID',
                       help='printer id whose process block is copied; defaults to the only one')
    resin.add_argument('--to', metavar='PRINTER_ID',
                       help='printer id to bind the copied process to; defaults to the resolved printer')
    resin.add_argument('--output', help='destination .res for bind')
    resin.add_argument('--name', help='resin display name for save')
    resin.set_defaults(func=cmd_resin)

    example = sub.add_parser('support-example', parents=[common],
                            help='build the support editor attachment example and optionally save its illustrative STL')
    example.add_argument('--layout', choices=LAYOUTS, default='array',
                         help='attachment array, a broad lower-model platform demonstrating model '
                              'anchors, or the showcase that forces the settings every route kind needs')
    example.add_argument('--height-mm', type=float, default=20.0,
                         help='height of the fixed example contacts, from 3 to 160 mm')
    example.add_argument('--output', help='optional illustrative STL destination; no print validation is performed')
    example.set_defaults(func=cmd_support_example)

    preset = sub.add_parser('preset', parents=[common],
                            help='list, inspect or save portable support or process presets')
    preset.add_argument('action', choices=('list', 'show', 'save', 'create', 'edit', 'duplicate',
                                           'rename', 'delete', 'reset', 'import', 'export'))
    preset.add_argument('preset', nargs='?', default=None,
                        help='preset id or JSON path for show (default: medium for support, '
                             'default for process, keepout for island, anatomical for model-class); '
                             'the id for create, edit, duplicate, rename, delete, reset and '
                             'export; the JSON file for import')
    preset.add_argument('new', nargs='?', default=None,
                        help='the new id for duplicate and rename, or the id to import as')
    preset.add_argument('--kind', choices=('support', 'process', 'island', 'model_class'),
                        type=_preset_kind, default='support',
                        help='preset kind (support, process, island or model-class; '
                             'default: support)')
    preset.add_argument('--output', help='preset JSON destination for save and export')
    preset.add_argument('--name', help='display name for save and create '
                                       '(default: destination stem or id)')
    preset.add_argument('--notes', action='append', metavar='TEXT',
                        help='note line for create; repeat for more')
    preset.add_argument('--description', help='description of a model class, for create')
    preset.add_argument('--from', dest='base', metavar='ID',
                        help='create: start from this preset and apply --set on top')
    preset.add_argument('--from-settings', action='store_true',
                        help='create or edit: take the kind\'s section from the resolved '
                             'printer/resin/preset/--set settings (--set then uses full '
                             'SECTION.KEY paths); with --set alone, --set gives preset keys')
    preset.add_argument('--overwrite', action='store_true',
                        help='create or import: replace an existing user preset')
    preset.add_argument('--all-layers', action='store_true',
                        help='list: also show entries hidden by a higher layer')
    preset.add_argument('--json', action='store_true',
                        help='list: add the full entries (id, name, layer, read_only, shadows, '
                             'notes, error) to the JSON; without it the output is the legacy '
                             'list of ids')
    preset.add_argument('--text', action='store_true',
                        help='list: a plain table instead of JSON')
    preset.set_defaults(func=cmd_preset)

    boolean = sub.add_parser('boolean', parents=[common],
                             help='union, intersect or subtract two STLs as closed solids')
    boolean.add_argument('a', help='first STL (minuend for --subtract)')
    boolean.add_argument('b', help='second STL (subtrahend for --subtract)')
    op = boolean.add_mutually_exclusive_group(required=True)
    op.add_argument('--union', action='store_const', const='union', dest='op',
                    help='boolean union of A and B')
    op.add_argument('--intersect', action='store_const', const='intersect', dest='op',
                    help='boolean intersection of A and B')
    op.add_argument('--subtract', action='store_const', const='subtract', dest='op',
                    help='boolean difference A minus B')
    boolean.add_argument('--output', required=True, help='result STL destination')
    boolean.set_defaults(func=cmd_boolean)

    trim = sub.add_parser('trim', parents=[common],
                          help='cut a mesh by a plane and cap the open face for printing')
    trim.add_argument('input')
    trim.add_argument('--point', nargs=3, type=float, required=True, metavar=('X', 'Y', 'Z'),
                      help='a point on the cut plane, in millimeters')
    trim.add_argument('--normal', nargs=3, type=float, required=True, metavar=('NX', 'NY', 'NZ'),
                      help='plane normal; --keep positive retains the half-space along this vector')
    trim.add_argument('--keep', choices=('positive', 'negative'), default='positive',
                      help='which side of the plane to keep (default positive)')
    trim.add_argument('--output', required=True, help='capped solid STL destination')
    trim.set_defaults(func=cmd_trim)

    cap = sub.add_parser(
        'cap', parents=[common],
        help='fill near-planar open boundary loops; refuse non-planar holes')
    cap.add_argument('input', help='open or closed mesh (.stl, .obj, .ply)')
    cap.add_argument('--output', required=True,
                     help='destination STL; written only when every boundary loop caps')
    cap.set_defaults(func=cmd_cap)

    hollow_cmd = sub.add_parser(
        'hollow', parents=[common],
        help='voxel-hollow a solid with optional drain/vent holes and lattice infill')
    hollow_cmd.add_argument('input', help='source mesh (.stl, .obj, .ply)')
    hollow_cmd.add_argument('--output', required=True, help='hollowed STL destination')
    hollow_cmd.add_argument('--no-holes', action='store_true',
                            help='keep an enclosed cavity; skip automatic drain/vent pairs')
    hollow_cmd.set_defaults(func=cmd_hollow)

    thickness_cmd = sub.add_parser(
        'thickness', parents=[common],
        help='report wall thickness from a voxel distance transform')
    thickness_cmd.add_argument('input', help='source mesh (.stl, .obj, .ply)')
    thickness_cmd.add_argument('--threshold-mm', type=float,
                               help='thin-region threshold; defaults to hollow.min_wall_thickness_mm')
    thickness_cmd.set_defaults(func=cmd_thickness)

    calibrate = sub.add_parser(
        'calibrate', help='offline exposure or tolerance calibration GOO generator')
    cal_sub = calibrate.add_subparsers(dest='calibrate_command', required=True)
    for kind, help_text in (
            ('exposure', 'spatial exposure matrix (RERF-style gray levels)'),
            ('tolerance', 'spatial tolerance matrix (patch size encodes offset)')):
        action = cal_sub.add_parser(kind, parents=[common], help=help_text)
        action.add_argument('--range', required=True, help='lo:hi parameter range')
        action.add_argument('--steps', type=int, required=True,
                            help='number of matrix cells / parameter samples')
        action.add_argument('--layers', type=int, default=2,
                            help='identical stacked layers for print thickness (default 2)')
        action.add_argument('--output', required=True, help='destination .goo path')
        action.set_defaults(func=cmd_calibrate)
    for kind, help_text in (
            ('mirror-glyph', 'asymmetric F/R/arrow glyph at five plate positions, to read the '
                             'header mirror flags off a print'),
            ('antialias', 'step wedge of fine bars at anti-aliasing levels 1/2/4/8 side by side')):
        action = cal_sub.add_parser(kind, parents=[common], help=help_text)
        action.add_argument('-o', '--output', required=True, help='destination .goo path; a .txt '
                            'with how to read the print is written beside it')
        if kind == 'antialias':
            action.add_argument('--levels', default='1,2,4,8',
                                help='comma list of anti-aliasing levels, one zone each (default 1,2,4,8)')
        action.set_defaults(func=cmd_calibrate_pattern)

    completion = sub.add_parser('completion',
                                help='print a shell completion script generated from this parser')
    completion.add_argument('shell', choices=('bash', 'zsh', 'fish'))
    completion.add_argument('--output', help='write the script here instead of stdout')
    completion.set_defaults(func=cmd_completion)

    manpage = sub.add_parser('manpage', help='print a roff man page generated from this parser')
    manpage.add_argument('--section', type=int, default=1,
                         help='manual section number for the .TH line')
    manpage.add_argument('--output', help='write the page here instead of stdout')
    manpage.set_defaults(func=cmd_manpage)

    report_html = sub.add_parser(
        'report-html', help='render a JSON report as a readable static HTML page')
    report_html.add_argument('report_json', help='path to a voxelmill JSON report')
    report_html.add_argument('--output', required=True, help='HTML destination')
    report_html.set_defaults(func=cmd_report_html)

    def _screenshot_options(parser):
        parser.add_argument('--screenshot', metavar='PNG',
                            help='write a PNG of the printer window after it settles, then close it; '
                                 'captures the window itself, so it works over SSH')
        parser.add_argument('--screenshot-delay-ms', type=int, default=4000,
                            help='how long to let the window connect and fill in before --screenshot')

    gui = sub.add_parser('gui', parents=[common], help='open the placement and support editor')
    gui.add_argument('input', nargs='?')
    gui.add_argument('--view', choices=('front', 'back', 'left', 'right', 'top', 'bottom', 'iso'),
                     help='initial camera view; front is the -Y face the green plate edge marks')
    gui.add_argument('--goo', help='open this GOO file for layer inspection on startup')
    gui.add_argument('--screenshot', metavar='PNG',
                     help='write a PNG of the editor window, 3D view included, then exit; '
                          'captures the window itself, so no screen-recording permission '
                          'is needed and it works over SSH')
    gui.add_argument('--screenshot-delay-ms', type=int, default=1500,
                     help='how long to let the window settle before --screenshot captures it')
    gui.set_defaults(func=cmd_gui)

    monitor = sub.add_parser('monitor', help='open the read-only printer status, camera and history monitor')
    monitor.add_argument('--host', help='known printer IP address (discovery is also available in the window)')
    monitor.add_argument('--mainboard-id', help='SDCP mainboard ID paired with --host')
    monitor.add_argument('--demo', action='store_true', help='use the offline loopback printer')
    _screenshot_options(monitor)
    monitor.set_defaults(func=cmd_monitor)

    from . import printer_cli
    printer_cli.add_parser(sub)

    # Hidden: a build check for CI and bug reports, not a user feature.
    selftest = sub.add_parser('selftest')
    selftest.hidden = True    # no man page entry or shell completion either (shellhelp)
    selftest.add_argument('--json', action='store_true', help='print the report as JSON')
    selftest.add_argument('--allow-missing-ffmpeg', action='store_true',
                          help='report the FFmpeg decode check as skipped instead of failed '
                               '(headless Linux CI without libGL)')
    selftest.set_defaults(func=cmd_selftest)
    # argparse has no public way to hide a subcommand: with no help= it is not
    # listed, and an explicit metavar keeps it out of the {a,b,c} summary.
    sub.metavar = '{' + ','.join(name for name in sub.choices if name != 'selftest') + '}'
    return parser


def _version():
    from . import __version__
    return f'VoxelMill {__version__}'


def _gui_is_importable() -> bool:
    try:
        import PySide6  # noqa: F401
    except ImportError:
        return False
    return True


def _is_frozen() -> bool:
    return bool(getattr(sys, 'frozen', False))


def _desktop_argv(argv):
    """Match AppRun: no args, or a single existing file, opens the editor.

    Finder / Explorer / a double-clicked ``.app`` otherwise hit argparse's
    required subcommand and exit before any window appears. ``-psn_*`` is the
    classic macOS Finder process-serial-number flag. Subcommands, ``--help``
    and ``--version`` are left alone. Source installs rewrite only when
    PySide6 imports; frozen builds always rewrite (GUI is bundled).
    """
    if argv is None:
        argv = sys.argv[1:]
    argv = [item for item in argv if not str(item).startswith('-psn_')]
    rewrite = (not argv) or (
        len(argv) == 1 and not str(argv[0]).startswith('-') and os.path.exists(argv[0]))
    if not rewrite:
        return argv
    # Frozen OR PySide6: CLI-only source installs must not rewrite.
    # On win32, Explorer launches have no parent console so argparse errors
    # are invisible -- rewrite must not depend on a probe that can fail after
    # freeze (sys._MEIPASS / delayed PySide6 import).
    if not (_is_frozen() or _gui_is_importable()):
        return argv
    if not argv:
        return ['gui']
    return ['gui', argv[0]]


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(_desktop_argv(argv))
    freecad = getattr(args, 'freecad', None)
    if freecad:
        os.environ['VOXELMILL_FREECAD'] = freecad
    # After parse_args, so --help and --version (which exit inside it) pay nothing.
    # The GUI installs its own log under its own kind.
    watching_printer = (getattr(args, 'command', None) == 'printer'
                        and getattr(args, 'printer_command', None) == 'monitor')
    if args.func not in (cmd_gui, cmd_monitor) and not watching_printer:
        from . import crashlog
        _announce_previous_crash()
        crashlog.install('cli')
    try:
        return args.func(args)
    except VoxelMillError as error:
        json.dump({'error': error.to_dict()}, sys.stderr, indent=2, default=str)
        sys.stderr.write('\n')
        _print_crash_log(error)
        return 3
    except KeyboardInterrupt:
        sys.stderr.write('canceled\n')
        return 130


if __name__ == '__main__':
    raise SystemExit(main())
