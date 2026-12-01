"""``voxelmill goo-fix``: repair the motion and grayscale header bytes of a GOO file.

VoxelMill 0.6.4 and older wrote ``per_layer_settings = 1`` with CHITUBOX's
0.05 mm placeholder lift for the Mars 5 Ultra.  The printer obeyed those
numbers and the plate never cleared the film.  The fix changes four kinds of
bytes in a copy of the file and nothing else: the header ``per_layer_settings``
and ``grayscale_level`` bytes and every layer record's ``pause_position_z``.
Image data, per-layer checksums and exposures are never touched.
"""
import os
import shutil
import tempfile
from pathlib import Path

from .contracts import VoxelMillError
from .goo import (GooReader, HEADER_FIELDS, LAYER_FIELDS, _pack, goo_motion_check)

CHUNK_BYTES = 8 * 1024 * 1024
_HEADER_OFFSET = {name: offset for name, _, offset in HEADER_FIELDS}
_LAYER_OFFSET = {name: offset for name, _, offset in LAYER_FIELDS}
#: Header fields the fix sets, with the value it writes.
HEADER_PATCH = {'per_layer_settings': 0, 'grayscale_level': 1}


def _refuse_same_file(source, output, force):
    if output.exists() or output.is_symlink():
        if output.exists() and os.path.samefile(source, output):
            raise VoxelMillError(
                'goo_fix_output',
                f'{output} is the input file or a hard link to it; goo-fix never writes into the '
                'input. Choose a new output path.')
        if not force:
            raise VoxelMillError('goo_fix_output',
                                 f'{output} already exists; pass --force to replace it')
    if output.exists() and output.is_dir():
        raise VoxelMillError('goo_fix_output', f'{output} is a directory; give a file path')


def _copy(source, destination):
    with open(source, 'rb') as reader:
        while True:
            chunk = reader.read(CHUNK_BYTES)
            if not chunk:
                break
            destination.write(chunk)
    destination.flush()


def fix_goo(source, output, *, force=False):
    """Write a repaired copy of ``source`` to ``output``; return a report dict.

    Raises :class:`VoxelMillError` on a refused path, a malformed input or a
    copy that does not pass the checks after patching.  The output appears
    only when every check passed, by an atomic rename.
    """
    source, output = Path(source), Path(output)
    if not source.is_file():
        raise VoxelMillError('goo_fix_input', f'{source} is not a file')
    _refuse_same_file(source, output, force)
    output.parent.mkdir(parents=True, exist_ok=True)
    with GooReader(source) as original:
        before_header = dict(original.header)
        before_layers = [dict(layer.values) for layer in original.layers]
        layout = [(layer.offset, layer.data_length) for layer in original.layers]
    handle = tempfile.NamedTemporaryFile(prefix=f'.{output.name}.', dir=output.parent, delete=False)
    temporary = Path(handle.name)
    try:
        with handle:
            _copy(source, handle)
            os.fsync(handle.fileno())
        patched = _patch(temporary, before_layers, layout)
        with GooReader(temporary) as fixed:
            after_header = dict(fixed.header)
            after_layers = [dict(layer.values) for layer in fixed.layers]
            if [(layer.offset, layer.data_length) for layer in fixed.layers] != layout:
                raise VoxelMillError('goo_fix_verify', 'The layer chain changed during the patch')
            status, diagnostics = goo_motion_check(fixed.header, fixed.layers)
        if status != 'pass':
            raise VoxelMillError('goo_fix_verify', 'The repaired copy still fails the goo_motion check',
                                 {'status': status, 'diagnostics': [d.message for d in diagnostics]})
        for index, (old, new) in enumerate(zip(before_layers, after_layers)):
            others = {name for name in old if old[name] != new[name]}
            if others - {'pause_position_z'}:
                raise VoxelMillError('goo_fix_verify', f'Layer {index} changed outside pause_position_z')
        changed_header = {name for name in before_header if before_header[name] != after_header[name]}
        if changed_header - set(HEADER_PATCH):
            raise VoxelMillError('goo_fix_verify', 'The header changed outside the patched fields',
                                 {'fields': sorted(changed_header - set(HEADER_PATCH))})
        shutil.copymode(source, temporary)
        os.replace(temporary, output)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return {
        'input': str(source), 'output': str(output), 'layers': len(before_layers),
        'patched_layer_records': patched,
        'header': {name: {'before': before_header[name], 'after': after_header[name]}
                   for name in HEADER_PATCH},
        'layer_pause_position_z': {
            'before_first': before_layers[0]['pause_position_z'],
            'after_first': after_layers[0]['pause_position_z'],
            'before_last': before_layers[-1]['pause_position_z'],
            'after_last': after_layers[-1]['pause_position_z']},
        'motion_before': {name: before_header[name] for name in
                          ('lift_height', 'lift_speed', 'retract_speed')},
    }


def _patch(path, layers, layout):
    """Patch the copy in place; return how many layer records changed."""
    patched = 0
    with open(path, 'r+b') as handle:
        for name, value in HEADER_PATCH.items():
            buffer = bytearray(1)
            _pack(buffer, 0, 'B', value)
            handle.seek(_HEADER_OFFSET[name])
            handle.write(bytes(buffer))
        for values, (offset, _) in zip(layers, layout):
            if values['pause_position_z'] == values['position_z']:
                continue
            handle.seek(offset + _LAYER_OFFSET['position_z'])
            raw = handle.read(4)
            handle.seek(offset + _LAYER_OFFSET['pause_position_z'])
            handle.write(raw)
            patched += 1
        handle.flush()
        os.fsync(handle.fileno())
    return patched


def format_table(report):
    """Plain before/after table for the terminal."""
    rows = [('field', 'before', 'after')]
    for name, change in report['header'].items():
        rows.append((name, str(change['before']), str(change['after'])))
    layer = report['layer_pause_position_z']
    rows.append(('pause_position_z (layer 1)', f"{layer['before_first']:g}", f"{layer['after_first']:g}"))
    rows.append(('pause_position_z (last layer)', f"{layer['before_last']:g}", f"{layer['after_last']:g}"))
    widths = [max(len(row[i]) for row in rows) for i in range(3)]
    lines = ['  '.join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip() for row in rows]
    lines.insert(1, '  '.join('-' * width for width in widths))
    lines.append(f"patched layer records: {report['patched_layer_records']} of {report['layers']}")
    return '\n'.join(lines)

