#!/usr/bin/env python3
"""Categorised, streaming diff of two GOO files.

Usage: goo_diff.py A.goo B.goo [--images] [--layers N] [--max-runs N]

Compares, in this order:

1. every parsed header field;
2. header bytes outside the parsed fields and outside the two previews;
3. the previews (byte count that differs);
4. layer count and layer z;
5. every layer-record field of every layer, with runs of layers that share
   the same difference merged into one line;
6. layer blobs (byte equality, via a SHA-256 of each blob);
7. with ``--images``: decoded masks per layer (IoU of the lit pixels, the
   pixel-value histogram: only 0 and 255, or grey values, and the sub-pixel
   position of B against A), and whether each blob's RLE stream and checksum
   decode cleanly. The position is the centroid of the lit pixels of B minus
   that of A, in image columns (x) and rows (y), and the shift of the first
   and last lit column and row; for the same shape sliced on the same lattice
   all are 0. A constant half-pixel edge offset between two slicers shows as
   0.5 in both centroid terms (VM-144).

Files are 250 to 650 MB, so layers are read one at a time and nothing but
small per-layer summaries is kept.  ``--layers N`` compares the first N
layers only.  Exit status: 0 when the files are identical in everything
compared, 1 when they differ, 2 on an unreadable file.
"""
import argparse
import hashlib
import math
import struct
import sys

import numpy as np

from voxelmill.contracts import VoxelMillError
from voxelmill.goo import (BIG_PREVIEW, HEADER_BYTES, HEADER_FIELDS, LAYER_FIELDS,
                           SMALL_PREVIEW, GooReader)

SMALL_REGION = (194, 194 + SMALL_PREVIEW * SMALL_PREVIEW * 2)
BIG_REGION = (27108, 27108 + BIG_PREVIEW * BIG_PREVIEW * 2)
FIELD_SIZES = {'B': 1, 'H': 2, 'I': 4, 'f': 4}


def field_size(code):
    return int(code[:-1]) if code.endswith('s') else FIELD_SIZES[code]


def parsed_header_bytes():
    covered = set()
    for _, code, offset in HEADER_FIELDS:
        covered.update(range(offset, offset + field_size(code)))
    covered.update(range(*SMALL_REGION))
    covered.update(range(*BIG_REGION))
    return covered


def number_text(value):
    if isinstance(value, float):
        return f'{value:.9g}'
    return str(value)


def runs(items):
    """Group sorted ``(layer, key)`` pairs into ``(first, last, key)`` runs of consecutive layers."""
    out = []
    for layer, key in items:
        if out and out[-1][2] == key and out[-1][1] == layer - 1:
            out[-1][1] = layer
        else:
            out.append([layer, layer, key])
    return out


def delta_key(a, b):
    if isinstance(a, float) and isinstance(b, float):
        return ('delta', round(b - a, 6))
    return ('change', a, b)


def describe(key, first_a, first_b):
    if key[0] == 'delta':
        return f'B - A = {key[1]:+.6g}  (A {number_text(first_a)} -> B {number_text(first_b)} at the first)'
    return f'A {number_text(key[1])} -> B {number_text(key[2])}'


def section(title):
    print()
    print(f'== {title}')


def compare_headers(a, b):
    section('Header fields')
    differences = 0
    for name, _, _ in HEADER_FIELDS:
        x, y = a.header[name], b.header[name]
        if x != y and not (isinstance(x, float) and math.isclose(x, y, rel_tol=0, abs_tol=0)):
            differences += 1
            print(f"  {name}: A {number_text(x)}  B {number_text(y)}")
    if not differences:
        print('  all parsed header fields are equal')
    return differences


def compare_raw_header(path_a, path_b):
    section('Unparsed header bytes (outside the previews)')
    covered = parsed_header_bytes()
    with open(path_a, 'rb') as fa, open(path_b, 'rb') as fb:
        da, db = fa.read(HEADER_BYTES), fb.read(HEADER_BYTES)
    offsets = [i for i in range(HEADER_BYTES) if i not in covered and da[i] != db[i]]
    if offsets:
        print(f'  {len(offsets)} byte(s) differ at offsets: ' + ', '.join(map(str, offsets[:40]))
              + (' ...' if len(offsets) > 40 else ''))
    else:
        print('  equal')
    small = sum(x != y for x, y in zip(da[slice(*SMALL_REGION)], db[slice(*SMALL_REGION)]))
    big = sum(x != y for x, y in zip(da[slice(*BIG_REGION)], db[slice(*BIG_REGION)]))
    section('Previews')
    print(f'  small preview: {small} byte(s) differ;  big preview: {big} byte(s) differ')
    return len(offsets), small + big


def compare_layers(a, b, count, show_runs, with_images):
    section('Layer counts and z')
    na, nb = len(a.layers), len(b.layers)
    print(f'  layers: A {na}  B {nb}' + ('' if na == nb else '   (counts differ)'))
    if count < min(na, nb):
        print(f'  comparing the first {count} layers only')
    count = min(count, na, nb)
    if count:
        for label, index in (('first', 0), ('last compared', count - 1)):
            print(f"  z of {label} layer: A {a.layers[index].values['position_z']:.6g}  "
                  f"B {b.layers[index].values['position_z']:.6g}")

    per_field = {name: [] for name, _, _ in LAYER_FIELDS}
    first_values = {}
    blob_lengths, blob_differ = [], []
    image_rows = []
    histogram = {'A': {'binary': 0, 'grey': 0, 'grey_pixels': 0},
                 'B': {'binary': 0, 'grey': 0, 'grey_pixels': 0}}
    invalid = {'A': [], 'B': []}
    shape_a, shape_b = a.shape, b.shape
    comparable = shape_a == shape_b
    for index in range(count):
        la, lb = a.layers[index], b.layers[index]
        for name, _, _ in LAYER_FIELDS:
            x, y = la.values[name], lb.values[name]
            if x != y:
                per_field[name].append((index, delta_key(x, y)))
                first_values.setdefault((name, delta_key(x, y)), (x, y))
        if la.data_length != lb.data_length:
            blob_lengths.append(index)
        blob_a, blob_b = a.blob(index), b.blob(index)
        same_blob = hashlib.sha256(blob_a).digest() == hashlib.sha256(blob_b).digest()
        if not same_blob:
            blob_differ.append(index)
        if with_images:
            image_rows.append(image_row(a, b, index, blob_a, same_blob, comparable, histogram, invalid))
    section('Layer record fields')
    any_field = False
    for name, rows in per_field.items():
        if not rows:
            continue
        any_field = True
        merged = runs(rows)
        print(f'  {name}: {len(rows)} of {count} layers differ, {len(merged)} run(s)')
        for first, last, key in merged[:show_runs]:
            span = f'layer {first}' if first == last else f'layers {first}..{last}'
            x, y = first_values[(name, key)]
            print(f'    {span}: {describe(key, x, y)}')
        if len(merged) > show_runs:
            print(f'    ... {len(merged) - show_runs} more run(s)')
    if not any_field:
        print('  every compared layer record field is equal')
    section('Layer blobs')
    print(f'  blob length differs in {len(blob_lengths)} layer(s); '
          f'blob bytes differ in {len(blob_differ)} of {count} layer(s)')
    if blob_differ:
        print('    first differing layers: ' + ', '.join(map(str, blob_differ[:10])))
    if with_images:
        report_images(image_rows, histogram, invalid, count, comparable)
    layer_changes = sum(len(rows) for rows in per_field.values())
    return {'count_differs': na != nb, 'record_changes': layer_changes, 'blobs': len(blob_differ),
            'image_problems': len(invalid['A']) + len(invalid['B'])}


def decode_stats(reader, blob):
    """Decode one blob; return ``(lit_mask, grey_pixel_count)`` or ``None`` if invalid."""
    from voxelmill import _native
    height, width = reader.shape
    try:
        image = _native.goo_decode_layer(np.frombuffer(blob, dtype=np.uint8), width, height)
    except (ValueError, RuntimeError):
        return None
    grey = int(np.count_nonzero((image != 0) & (image != 255)))
    return image, grey


def mask_offset(lit_a, lit_b):
    """``(dx, dy, edges)`` of B against A, or ``None`` when either mask is empty.

    ``dx`` and ``dy`` are centroid differences in pixels (image columns, rows);
    ``edges`` is ``(first_col, last_col, first_row, last_row)`` of B minus A.
    """
    if not lit_a.any() or not lit_b.any():
        return None
    rows_a, cols_a = np.nonzero(lit_a)
    rows_b, cols_b = np.nonzero(lit_b)
    edges = (int(cols_b.min() - cols_a.min()), int(cols_b.max() - cols_a.max()),
             int(rows_b.min() - rows_a.min()), int(rows_b.max() - rows_a.max()))
    return (float(cols_b.mean() - cols_a.mean()), float(rows_b.mean() - rows_a.mean()), edges)


def image_row(a, b, index, blob_a, same_blob, comparable, histogram, invalid):
    result_a = decode_stats(a, blob_a)
    if result_a is None:
        invalid['A'].append(index)
    else:
        count_histogram(histogram['A'], result_a[1])
    if same_blob:
        result_b = result_a
        if result_a is not None:
            count_histogram(histogram['B'], result_a[1])
    else:
        result_b = decode_stats(b, b.blob(index))
        if result_b is None:
            invalid['B'].append(index)
        else:
            count_histogram(histogram['B'], result_b[1])
    if result_a is None or result_b is None or not comparable:
        return (index, None, None)
    if same_blob:
        return (index, 1.0, (0.0, 0.0, (0, 0, 0, 0)))
    lit_a, lit_b = result_a[0] > 0, result_b[0] > 0
    union = int(np.count_nonzero(lit_a | lit_b))
    inter = int(np.count_nonzero(lit_a & lit_b))
    return (index, 1.0 if union == 0 else inter / union, mask_offset(lit_a, lit_b))


def count_histogram(row, grey):
    if grey:
        row['grey'] += 1
        row['grey_pixels'] += grey
    else:
        row['binary'] += 1


def report_images(rows, histogram, invalid, count, comparable):
    section('Images (--images)')
    for label in ('A', 'B'):
        row = histogram[label]
        print(f"  {label}: {row['binary']} layer(s) hold only 0 and 255, {row['grey']} hold grey values "
              f"({row['grey_pixels']} grey pixels); undecodable layers (RLE or checksum): "
              f"{len(invalid[label])}"
              + (f" first {invalid[label][:5]}" if invalid[label] else ''))
    if not comparable:
        print('  panel sizes differ; no IoU computed')
        return
    values = [iou for _, iou, _ in rows if iou is not None]
    if not values:
        return
    below = [(index, iou) for index, iou, _ in rows if iou is not None and iou < 1.0]
    print(f'  IoU of lit pixels: min {min(values):.6f}, mean {sum(values) / len(values):.6f}, '
          f'{len(below)} of {count} layer(s) below 1.0')
    for index, iou in below[:10]:
        print(f'    layer {index}: IoU {iou:.6f}')
    offsets = [offset for _, _, offset in rows if offset is not None]
    if offsets:
        dxs, dys = [o[0] for o in offsets], [o[1] for o in offsets]
        edges = np.array([o[2] for o in offsets], dtype=float)
        print(f'  Position of B against A over {len(offsets)} lit layer(s), in pixels (image x right, '
              f'y down the rows):')
        print(f'    centroid dx: mean {np.mean(dxs):+.3f}, median {np.median(dxs):+.3f}; '
              f'dy: mean {np.mean(dys):+.3f}, median {np.median(dys):+.3f}')
        print(f'    first/last lit column shift: mean {edges[:, 0].mean():+.3f} / {edges[:, 1].mean():+.3f}; '
              f'first/last lit row shift: mean {edges[:, 2].mean():+.3f} / {edges[:, 3].mean():+.3f}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('a', metavar='A.goo')
    parser.add_argument('b', metavar='B.goo')
    parser.add_argument('--images', action='store_true',
                        help='decode every layer: IoU, pixel-value histogram, RLE and checksum validity')
    parser.add_argument('--layers', type=int, metavar='N', default=None,
                        help='compare only the first N layers')
    parser.add_argument('--max-runs', type=int, default=12, metavar='N',
                        help='print at most N runs per layer field (default 12)')
    args = parser.parse_args(argv)
    try:
        with GooReader(args.a) as a, GooReader(args.b) as b:
            print(f'A: {args.a}\nB: {args.b}')
            count = min(len(a.layers), len(b.layers)) if args.layers is None else max(args.layers, 0)
            header_diffs = compare_headers(a, b)
            raw_diffs, preview_diffs = compare_raw_header(args.a, args.b)
            layer = compare_layers(a, b, count, args.max_runs, args.images)
    except (VoxelMillError, OSError, struct.error) as error:
        print(f'error: {error}', file=sys.stderr)
        return 2
    differs = bool(header_diffs or raw_diffs or preview_diffs or layer['count_differs']
                   or layer['record_changes'] or layer['blobs'] or layer['image_problems'])
    section('Summary')
    print(f"  header fields differing: {header_diffs}; unparsed header bytes differing: {raw_diffs}; "
          f"preview bytes differing: {preview_diffs}")
    print(f"  layer record field changes: {layer['record_changes']}; layers with different blobs: "
          f"{layer['blobs']}")
    print('  verdict: ' + ('files differ' if differs else 'identical in everything compared'))
    return 1 if differs else 0


if __name__ == '__main__':
    raise SystemExit(main())
