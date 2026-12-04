"""Offline exposure and tolerance calibration GOO generators.

Emits a printer file whose layers carry a spatial matrix of patches, each
mapped to a different exposure time or morphological offset, plus a JSON
report so the printed result can be read back. Never contacts a printer.
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from .contracts import VoxelMillError, no_progress
from .formats import require_output_format
from .goo import GooWriter


def parse_range(text: str) -> tuple[float, float]:
    """Parse ``lo:hi`` into a finite ``(lo, hi)`` pair."""
    if not isinstance(text, str) or text.count(':') != 1:
        raise VoxelMillError('invalid_option', '--range expects lo:hi')
    left, right = text.split(':', 1)
    try:
        lo, hi = float(left), float(right)
    except ValueError as exc:
        raise VoxelMillError('invalid_option', '--range expects finite numbers') from exc
    if not math.isfinite(lo) or not math.isfinite(hi):
        raise VoxelMillError('invalid_option', '--range bounds must be finite')
    return lo, hi


def step_values(lo: float, hi: float, steps: int) -> list[float]:
    if type(steps) is not int or steps < 1:
        raise VoxelMillError('invalid_option', '--steps must be a positive integer')
    if steps == 1:
        return [float(lo)]
    span = hi - lo
    return [float(lo + span * index / (steps - 1)) for index in range(steps)]


def _grid_shape(steps: int) -> tuple[int, int]:
    cols = max(1, int(math.ceil(math.sqrt(steps))))
    rows = int(math.ceil(steps / cols))
    return rows, cols


def _cell_layout(settings, steps: int):
    """Return row/col counts and per-cell pixel boxes on the full LCD."""
    printer = settings['printer']
    width, height = int(printer['pixels'][0]), int(printer['pixels'][1])
    rows, cols = _grid_shape(steps)
    # Leave a one-pixel gutter between cells and at the panel edge.
    cell_w = max(1, (width - (cols + 1)) // cols)
    cell_h = max(1, (height - (rows + 1)) // rows)
    if cell_w < 1 or cell_h < 1:
        raise VoxelMillError('calibration_panel',
                        'Printer panel is too small for the requested calibration matrix',
                        {'pixels': [width, height], 'steps': steps, 'rows': rows, 'cols': cols})
    pitch_x, pitch_y = (float(printer['pixel_pitch_mm'][0]), float(printer['pixel_pitch_mm'][1]))
    x0 = -float(printer['build_mm'][0]) / 2.0
    y0 = -float(printer['build_mm'][1]) / 2.0
    cells = []
    for index in range(steps):
        row, col = divmod(index, cols)
        x0_px = 1 + col * (cell_w + 1)
        y0_px = 1 + row * (cell_h + 1)
        x1_px = min(width, x0_px + cell_w)
        y1_px = min(height, y0_px + cell_h)
        cx = (x0_px + x1_px - 1) / 2.0
        cy = (y0_px + y1_px - 1) / 2.0
        cells.append({
            'index': index, 'row': row, 'col': col,
            'pixel_box': [x0_px, y0_px, x1_px, y1_px],
            'center_mm': [x0 + (cx + 0.5) * pitch_x, y0 + (cy + 0.5) * pitch_y],
        })
    return rows, cols, cells


def _exposure_gray(value: float, lo: float, hi: float) -> int:
    """Map an exposure parameter onto 1..255 for an RERF-style relative dose."""
    if hi == lo:
        return 255
    t = (value - lo) / (hi - lo)
    return max(1, min(255, int(round(t * 255.0))))


def _draw_exposure_frame(settings, cells, values, lo, hi):
    height = int(settings['printer']['pixels'][1])
    width = int(settings['printer']['pixels'][0])
    frame = np.zeros((height, width), dtype=np.uint8)
    for cell, value in zip(cells, values):
        x0, y0, x1, y1 = cell['pixel_box']
        frame[y0:y1, x0:x1] = _exposure_gray(value, lo, hi)
    return frame


def _draw_tolerance_frame(settings, cells, values):
    """Encode each offset as patch occupancy size inside its cell box."""
    height = int(settings['printer']['pixels'][1])
    width = int(settings['printer']['pixels'][0])
    pitch = float(settings['printer']['pixel_pitch_mm'][0])
    frame = np.zeros((height, width), dtype=np.uint8)
    for cell, offset in zip(cells, values):
        x0, y0, x1, y1 = cell['pixel_box']
        box_w = x1 - x0
        box_h = y1 - y0
        # Nominal half-size is just under half the cell; offset grows/shrinks it.
        base = max(1, min(box_w, box_h) // 2 - 1)
        delta = int(round(float(offset) / pitch))
        half = max(1, base + delta)
        cx = (x0 + x1) // 2
        cy = (y0 + y1) // 2
        xa = max(x0, cx - half)
        xb = min(x1, cx + half + 1)
        ya = max(y0, cy - half)
        yb = min(y1, cy + half + 1)
        if xa < xb and ya < yb:
            frame[ya:yb, xa:xb] = 255
    return frame


def write_calibration(kind: str, settings, output, *, range_mm=None, steps: int,
                      layers: int = 2, report_path=None, progress=no_progress):
    """Write a calibration GOO and return the JSON report payload.

    ``kind`` is ``exposure`` (RERF-style gray matrix; each layer uses an
    explicit ``exposure_s``) or ``tolerance`` (patch size encodes offset).
    """
    if kind not in ('exposure', 'tolerance'):
        raise VoxelMillError('invalid_option', f'Unknown calibration kind {kind!r}')
    if type(layers) is not int or layers < 1:
        raise VoxelMillError('invalid_option', '--layers must be a positive integer')
    if range_mm is None:
        raise VoxelMillError('invalid_option', '--range is required')
    lo, hi = range_mm
    if kind == 'exposure' and (lo <= 0 or hi <= 0):
        raise VoxelMillError('invalid_option', 'Exposure range bounds must be positive')
    values = step_values(lo, hi, steps)
    rows, cols, cells = _cell_layout(settings, steps)
    height_mm = float(settings['process']['layer_height_mm'])
    machine_z = float(settings['printer']['build_mm'][2])
    if layers * height_mm > machine_z:
        raise VoxelMillError('calibration_panel',
                        'Requested layers exceed machine Z travel at this layer height')

    if kind == 'exposure':
        frame = _draw_exposure_frame(settings, cells, values, lo, hi)
        # Brightest cell approximates ``hi`` seconds under a constant layer exposure.
        layer_exposure_s = float(hi if hi > 0 else max(values))
    else:
        frame = _draw_tolerance_frame(settings, cells, values)
        layer_exposure_s = float(settings['process']['normal_exposure_s'])

    destination = Path(output)
    report_cells = []
    for cell, value in zip(cells, values):
        entry = {
            'row': cell['row'], 'col': cell['col'],
            'value': value,
            'layer_index': 0,
            'center_mm': cell['center_mm'],
        }
        if kind == 'exposure':
            entry['exposure_s'] = value
        else:
            entry['tolerance_offset_mm'] = value
        report_cells.append(entry)

    require_output_format(settings, 'goo')
    with GooWriter(destination, settings, layers,
                   previews={'small': np.zeros((116, 116, 3), np.uint8),
                             'big': np.zeros((290, 290, 3), np.uint8)},
                   progress=progress) as writer:
        for index in range(layers):
            z_mm = (index + 1) * height_mm
            writer.add_layer(frame, z_mm, exposure_s=layer_exposure_s)

    payload = {
        'schema_version': 1,
        'command': f'calibrate {kind}',
        'kind': kind,
        'output': str(destination),
        'range': [lo, hi],
        'steps': steps,
        'layers': layers,
        'rows': rows,
        'cols': cols,
        'layer_exposure_s': layer_exposure_s,
        'cells': report_cells,
        'notes': [
            'Offline calibration artifact; no printer was contacted.',
            'Values are uncalibrated starting points until a printed result is measured.',
        ],
    }
    if report_path is not None:
        path = Path(report_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        import json
        path.write_text(json.dumps(payload, indent=2, allow_nan=False) + '\n')
        payload['report'] = str(path)
    return payload


# --- orientation glyph and anti-aliasing wedge -------------------------------
#
# Both patterns are drawn straight into plate-oriented masks (row = +Y, column
# = +X) and handed to the GOO writer's own frame placement, so the profile's
# image_mirror flags and header mirror bytes are applied exactly as for a real
# slice. What the printed part then shows is what that profile does on the
# printer.

#: 5x3 cell bitmaps, drawn with the top row at +Y.
GLYPH_F = ('111', '100', '110', '100', '100')
GLYPH_R = ('110', '101', '110', '101', '101')
#: 5x7 arrow pointing along +X.
GLYPH_ARROW = ('0000100', '0000110', '1111111', '0000110', '0000100')
GLYPH_TAB_MM = 0.6
GLYPH_RAISED_MM = 1.0
#: Plate positions in print order; the dot count on a tab is its 1-based index.
GLYPH_POSITIONS = (('corner -X -Y', -1, -1), ('corner +X -Y', 1, -1), ('corner -X +Y', -1, 1),
                   ('corner +X +Y', 1, 1), ('centre', 0, 0))
WEDGE_BAR_WIDTHS_PX = (0.25, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 4.0)
WEDGE_BARS_PER_GROUP = 5
WEDGE_TAB_MM = 0.4
WEDGE_RAISED_MM = 0.4
WEDGE_LEVELS = (1, 2, 4, 8)


class _Plane:
    """A window of the panel at an integer supersampling factor, in plate mm."""

    def __init__(self, x0, y0, width_mm, height_mm, dx, dy, factor):
        self.factor = factor
        self.x0, self.y0 = x0, y0
        self.dx, self.dy = dx / factor, dy / factor
        self.columns = int(math.ceil(width_mm / dx)) * factor
        self.rows = int(math.ceil(height_mm / dy)) * factor
        self.mask = np.zeros((self.rows, self.columns), dtype=np.uint8)

    def _span(self, lo, hi, origin, step, size):
        # Sample centers inside [lo, hi): the same pixel-center rule the rasterizer uses.
        start = int(math.ceil((lo - origin) / step - 0.5))
        stop = int(math.ceil((hi - origin) / step - 0.5))
        return max(0, start), min(size, stop)

    def rect(self, xa, ya, xb, yb, value=1):
        c0, c1 = self._span(xa, xb, self.x0, self.dx, self.columns)
        r0, r1 = self._span(ya, yb, self.y0, self.dy, self.rows)
        if c0 < c1 and r0 < r1:
            self.mask[r0:r1, c0:c1] = value

    def triangle(self, points):
        """Fill a triangle by half-plane tests at sample centers."""
        (ax, ay), (bx, by), (cx, cy) = points
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        c0, c1 = self._span(min(xs), max(xs) + self.dx, self.x0, self.dx, self.columns)
        r0, r1 = self._span(min(ys), max(ys) + self.dy, self.y0, self.dy, self.rows)
        if c0 >= c1 or r0 >= r1:
            return
        px = self.x0 + (np.arange(c0, c1) + 0.5) * self.dx
        py = self.y0 + (np.arange(r0, r1) + 0.5) * self.dy
        gx, gy = np.meshgrid(px, py)

        def side(x1, y1, x2, y2):
            return (x2 - x1) * (gy - y1) - (y2 - y1) * (gx - x1)
        s1, s2, s3 = side(ax, ay, bx, by), side(bx, by, cx, cy), side(cx, cy, ax, ay)
        inside = ((s1 >= 0) & (s2 >= 0) & (s3 >= 0)) | ((s1 <= 0) & (s2 <= 0) & (s3 <= 0))
        self.mask[r0:r1, c0:c1][inside] = 1

    def coverage(self):
        """uint8 0-255 per printer pixel; binary occupancy at factor 1 scales to 0/255."""
        from .raster import box_average_coverage
        if self.factor <= 1:
            return self.mask * np.uint8(255)
        return box_average_coverage(self.mask, self.factor)


def _bitmap(plane, rows, x, y, cell):
    """Draw a bitmap with its lower-left at (x, y); row 0 of ``rows`` is the top."""
    for r, line in enumerate(rows):
        top = y + (len(rows) - r) * cell
        for c, bit in enumerate(line):
            if bit == '1':
                plane.rect(x + c * cell, top - cell, x + (c + 1) * cell, top)


def _stamp(frame, plane, row0, col0):
    rows, columns = plane.mask.shape[0] // plane.factor, plane.mask.shape[1] // plane.factor
    block = plane.coverage()
    target = frame[row0:row0 + rows, col0:col0 + columns]
    np.maximum(target, block[:target.shape[0], :target.shape[1]], out=target)


def _layer_plan(settings, tab_mm, raised_mm):
    height = float(settings['process']['layer_height_mm'])
    top = tab_mm + raised_mm
    count = max(1, int(math.ceil(top / height - 1e-9)))
    if count * height > float(settings['printer']['build_mm'][2]):
        raise VoxelMillError('calibration_panel', 'Pattern is taller than machine Z travel')
    return height, count


def _aligned_plane(left, bottom, width_mm, height_mm, dx, dy, factor, x0, y0):
    """A plane whose origin sits on a panel pixel corner, so coverage lands on the true grid.

    Returns ``(plane, row0, col0)``: the pixel offset to stamp it at.
    """
    col0 = int(math.floor((left - x0) / dx))
    row0 = int(math.floor((bottom - y0) / dy))
    right, top = left + width_mm, bottom + height_mm
    plane = _Plane(x0 + col0 * dx, y0 + row0 * dy, right - (x0 + col0 * dx),
                   top - (y0 + row0 * dy), dx, dy, factor)
    return plane, row0, col0


def _write_pattern(settings, output, builder, *, progress=no_progress):
    """Write a pattern as a tab-only stage followed by a full stage.

    ``builder(width, height, dx, dy)`` returns ``(base, full, tab_mm, layer_height, count)``:
    two plate-oriented masks: ``base`` (the tab) for layers whose sample height is below
    ``tab_mm`` and ``full`` (the raised features alone) above it. Frames are placed through the GOO writer's own mirror handling.
    """
    from .goo import _full_frame
    from .raster import RasterGrid
    printer = settings['printer']
    width, height = int(printer['pixels'][0]), int(printer['pixels'][1])
    dx, dy = float(printer['pixel_pitch_mm'][0]), float(printer['pixel_pitch_mm'][1])
    grid = RasterGrid(width, height, -float(printer['build_mm'][0]) / 2,
                      -float(printer['build_mm'][1]) / 2, dx, dy)
    base, full, tab_mm, layer_height, count = builder(width, height, dx, dy)
    frames = {}
    destination = Path(output)
    require_output_format(settings, 'goo')
    with GooWriter(destination, settings, count,
                   previews={'small': np.zeros((116, 116, 3), np.uint8),
                             'big': np.zeros((290, 290, 3), np.uint8)},
                   progress=progress) as writer:
        for index in range(count):
            kind = 'base' if (index + 0.5) * layer_height < tab_mm else 'full'
            if kind not in frames:
                frames[kind] = _full_frame(base if kind == 'base' else full, grid, printer)
            writer.add_layer(frames[kind], (index + 1) * layer_height)
    return count


def _write_text(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _plate_position(settings, tab_w, tab_h):
    """Centers (mm) for the five glyph tabs: four corners of the usable plate and the middle."""
    printer = settings['printer']
    half_x = float(printer['build_mm'][0]) / 2 - float(printer['edge_clearance_mm']) - tab_w / 2
    half_y = float(printer['build_mm'][1]) / 2 - float(printer['edge_clearance_mm']) - tab_h / 2
    return [(label, sx * half_x, sy * half_y) for label, sx, sy in GLYPH_POSITIONS]


def mirror_glyph(settings, output, *, progress=no_progress):
    """Write the orientation glyph GOO and a how-to-read text; return the report payload.

    Five tabs (four corners of the usable plate and the centre) each carry a raised F, R and
    an arrow along +X in plate coordinates, plus a row of dots counting 1 to 5 so a tab is
    identifiable however the firmware flips the image.
    """
    printer = settings['printer']
    dx, dy = float(printer['pixel_pitch_mm'][0]), float(printer['pixel_pitch_mm'][1])
    usable_x = float(printer['build_mm'][0]) - 2 * float(printer['edge_clearance_mm'])
    usable_y = float(printer['build_mm'][1]) - 2 * float(printer['edge_clearance_mm'])
    tab_w = min(24.0, usable_x / 3.2)
    tab_h = min(26.0, usable_y / 3.2)
    cell = min(tab_h / 13.0, tab_w / 8.0)
    if cell < 3 * max(dx, dy):
        raise VoxelMillError('calibration_panel',
                             'Printer plate is too small for the orientation glyph',
                             {'usable_mm': [usable_x, usable_y], 'cell_mm': cell})
    positions = _plate_position(settings, tab_w, tab_h)
    layer_height, count = _layer_plan(settings, GLYPH_TAB_MM, GLYPH_RAISED_MM)
    x0, y0 = -float(printer['build_mm'][0]) / 2, -float(printer['build_mm'][1]) / 2

    def draw(width, height, dx, dy):
        base = np.zeros((height, width), dtype=np.uint8)
        full = np.zeros((height, width), dtype=np.uint8)
        for index, (_label_text, cx, cy) in enumerate(positions, start=1):
            left, bottom = cx - tab_w / 2, cy - tab_h / 2
            for target, raised in ((base, False), (full, True)):
                plane, row0, col0 = _aligned_plane(left, bottom, tab_w, tab_h, dx, dy, 1, x0, y0)
                if not raised:
                    plane.rect(left, bottom, left + tab_w, bottom + tab_h)
                else:
                    ox, oy = left + (tab_w - 7 * cell) / 2, bottom + (tab_h - 13 * cell) / 2
                    _bitmap(plane, GLYPH_ARROW, ox, oy, cell)
                    _bitmap(plane, GLYPH_F, ox, oy + 6 * cell, cell)
                    _bitmap(plane, GLYPH_R, ox + 4 * cell, oy + 6 * cell, cell)
                    for dot in range(index):
                        plane.rect(ox + dot * 1.5 * cell, oy + 12 * cell,
                                   ox + dot * 1.5 * cell + cell, oy + 13 * cell)
                _stamp(target, plane, row0, col0)
        return base, full, GLYPH_TAB_MM, layer_height, count

    # Layers above the tab carry only the raised glyph, as the printed part does.
    _write_pattern(settings, output, draw, progress=progress)
    from .goo import header_mirror_flags, pixel_mirror_flags
    flags = header_mirror_flags(printer)
    payload = {
        'schema_version': 1, 'command': 'calibrate mirror-glyph', 'kind': 'mirror-glyph',
        'output': str(output), 'layers': count, 'layer_height_mm': layer_height,
        'tab_thickness_mm': GLYPH_TAB_MM, 'raised_mm': GLYPH_RAISED_MM, 'glyph_cell_mm': cell,
        'printer': printer['name'],
        'header_mirror': {'x': flags[0], 'y': flags[1]},
        'image_mirror': {'x': bool(printer['image_mirror_x']), 'y': bool(printer['image_mirror_y'])},
        'reader_flips_pixels_by_header': list(pixel_mirror_flags(
            {'machine_name': printer['name'], 'mirror_x': flags[0], 'mirror_y': flags[1]},
            printer.get('goo_reader_header_mirror', 'auto'))),
        'positions': [{'dots': index, 'label': label, 'center_mm': [round(cx, 3), round(cy, 3)],
                       'size_mm': [round(tab_w, 3), round(tab_h, 3)]}
                      for index, (label, cx, cy) in enumerate(positions, start=1)],
        'notes': ['Offline calibration artifact; no printer was contacted.'],
    }
    payload['how_to_read'] = glyph_instructions(payload)
    text = _write_text(Path(output).with_suffix('.txt'), payload['how_to_read'])
    payload['instructions'] = str(text)
    return payload


def glyph_instructions(payload):
    header = payload['header_mirror']
    lines = [
        'HOW TO READ THIS PRINT: orientation glyph',
        '',
        f"Printer profile: {payload['printer']}",
        f"GOO header mirror bytes written: mirror_x={header['x']}, mirror_y={header['y']}",
        f"Pixels flipped in the file: x={payload['image_mirror']['x']}, y={payload['image_mirror']['y']}",
        '',
        'Print the file as it is. Five tabs print at the four corners of the usable plate and',
        'the centre. On each tab, in plate coordinates (+X to the right, +Y away from you, the',
        'view a slicer shows from above), the raised F has its stem on the left and its arms',
        'pointing right, the R stands beside it, and the arrow under them points along +X.',
        'A row of 1 to 5 dots at the top of each tab says which tab it is:',
    ]
    for position in payload['positions']:
        lines.append(f"  {position['dots']} dot(s): {position['label']} at plate "
                     f"({position['center_mm'][0]:+.1f}, {position['center_mm'][1]:+.1f}) mm")
    lines += [
        '',
        'Look at the finished part from above with the printer\'s front toward you.',
        '  - F, R and the arrow read correctly, arrow to the right: this firmware prints the file',
        '    as written, so these header bytes do not need a pixel flip.',
        '  - Letters mirrored left to right, arrow to the left: the firmware applies mirror_x.',
        '  - Letters upside down but not left-right swapped, arrow still to the right: it applies',
        '    mirror_y.',
        '  - Both: it applies both flags (a half turn, arrow to the left).',
        '  - A tab is in the wrong corner for its dot count: the image is flipped across the plate,',
        '    not only mirrored in place; note which corner each dot count landed in.',
        '',
        'Reprint with the header bytes changed to separate the cases, for example',
        '  --set printer.goo_header_mirror_x=off --set printer.goo_header_mirror_y=on',
        '(the SatelLite reference writes mirror_x=0, mirror_y=1; CHITUBOX for this printer writes',
        'mirror_x=1, mirror_y=0). To test pixel flips instead, set printer.image_mirror_x or',
        'printer.image_mirror_y. Record which variant printed correctly in the printer profile',
        '(image_mirror_verified, goo_header_mirror_x/y).',
        '',
        'If a tab is missing or merged the print stuck to the film: that is an adhesion result,',
        'not an orientation result.',
        '',
    ]
    return '\n'.join(lines)


def antialias_wedge(settings, output, *, levels=WEDGE_LEVELS, progress=no_progress):
    """Write a step wedge of fine bars, one zone per anti-aliasing level, side by side.

    Each zone holds groups of bars whose widths step from a quarter pixel up, plus a diagonal
    sliver, rasterized at that zone's supersampling factor (1 is binary). The header records
    the highest level in the file.
    """
    printer = settings['printer']
    dx, dy = float(printer['pixel_pitch_mm'][0]), float(printer['pixel_pitch_mm'][1])
    levels = tuple(int(v) for v in levels)
    if not levels or any(v < 1 or v > 8 for v in levels):
        raise VoxelMillError('invalid_option', 'Anti-aliasing levels must be between 1 and 8')
    gap, group_gap = 3.0 * dx, 6.0 * dx
    group_widths = [WEDGE_BARS_PER_GROUP * (w * dx + gap) + group_gap for w in WEDGE_BAR_WIDTHS_PX]
    bars_w = sum(group_widths)
    zone_w = bars_w + 6 * dx * 4
    zone_h = min(12.0, (float(printer['build_mm'][1]) - 2 * float(printer['edge_clearance_mm'])) * 0.8)
    bar_len = zone_h * 0.55
    spacing = 2.0
    total_w = len(levels) * zone_w + (len(levels) - 1) * spacing
    usable_x = float(printer['build_mm'][0]) - 2 * float(printer['edge_clearance_mm'])
    if total_w > usable_x or zone_h < 4 * dy:
        raise VoxelMillError('calibration_panel',
                             'Printer plate is too small for the anti-aliasing wedge',
                             {'needed_mm': [total_w, zone_h], 'usable_x_mm': usable_x})
    layer_height, count = _layer_plan(settings, WEDGE_TAB_MM, WEDGE_RAISED_MM)
    x0, y0 = -float(printer['build_mm'][0]) / 2, -float(printer['build_mm'][1]) / 2
    zones = []
    left = -total_w / 2
    for index, level in enumerate(levels, start=1):
        zones.append({'level': level, 'dots': index, 'x_mm': [round(left, 4), round(left + zone_w, 4)],
                      'y_mm': [round(-zone_h / 2, 4), round(zone_h / 2, 4)]})
        left += zone_w + spacing

    def draw(width, height, dx, dy):
        base = np.zeros((height, width), dtype=np.uint8)
        full = np.zeros((height, width), dtype=np.uint8)
        for zone in zones:
            zx, bottom = zone['x_mm'][0], -zone_h / 2
            for target, raised in ((base, False), (full, True)):
                plane, row0, col0 = _aligned_plane(zx, bottom, zone_w, zone_h, dx, dy,
                                                   zone['level'], x0, y0)
                if not raised:
                    plane.rect(zx, bottom, zx + zone_w, bottom + zone_h)
                else:
                    # Layers above the tab hold only the raised features the printer must resolve.
                    cursor = zx + 6 * dx
                    for w_px in WEDGE_BAR_WIDTHS_PX:
                        for _bar in range(WEDGE_BARS_PER_GROUP):
                            plane.rect(cursor, bottom + zone_h * 0.3, cursor + w_px * dx,
                                       bottom + zone_h * 0.3 + bar_len)
                            cursor += w_px * dx + gap
                        cursor += group_gap
                    # A sliver tapering from three pixels to nothing: its edge is all partial pixels.
                    sx = zx + 6 * dx
                    plane.triangle([(sx, bottom + zone_h * 0.1), (sx + bars_w * 0.9, bottom + zone_h * 0.1),
                                    (sx + bars_w * 0.9, bottom + zone_h * 0.1 + 3 * dy)])
                    for dot in range(zone['dots']):
                        plane.rect(zx + 6 * dx + dot * 5 * dx, bottom + zone_h * 0.9,
                                   zx + 6 * dx + dot * 5 * dx + 3 * dx, bottom + zone_h * 0.95)
                _stamp(target, plane, row0, col0)
        return base, full, WEDGE_TAB_MM, layer_height, count

    wedge_settings = {**settings, 'process': {**settings['process'], 'antialias_levels': max(levels)}}
    _write_pattern(wedge_settings, output, draw, progress=progress)
    payload = {
        'schema_version': 1, 'command': 'calibrate antialias', 'kind': 'antialias',
        'output': str(output), 'layers': count, 'layer_height_mm': layer_height,
        'tab_thickness_mm': WEDGE_TAB_MM, 'raised_mm': WEDGE_RAISED_MM,
        'pixel_pitch_mm': [dx, dy], 'bar_widths_px': list(WEDGE_BAR_WIDTHS_PX),
        'bars_per_group': WEDGE_BARS_PER_GROUP, 'zones': zones,
        'header_antialias_level': max(levels) if max(levels) > 1 else 0,
        'notes': ['Offline calibration artifact; no printer was contacted.',
                  'The header carries the highest level; a zone below it is rasterized at its own factor.',
                  'The pipeline accepts antialias_levels 1, 2 or 4; 8 appears here only as a codec probe.'],
    }
    payload['how_to_read'] = antialias_instructions(payload)
    text = _write_text(Path(output).with_suffix('.txt'), payload['how_to_read'])
    payload['instructions'] = str(text)
    return payload


def antialias_instructions(payload):
    lines = ['HOW TO READ THIS PRINT: anti-aliasing step wedge', '',
             f"Header anti-aliasing level written: {payload['header_antialias_level']}", '',
             'Zones print side by side from -X to +X, each marked with 1 to N dots on its tab:']
    for zone in payload['zones']:
        lines.append(f"  {zone['dots']} dot(s): rasterized at level {zone['level']} "
                     f"({'binary' if zone['level'] == 1 else str(zone['level']) + 'x' + str(zone['level']) + ' coverage grayscale'}), "
                     f"x {zone['x_mm'][0]:+.2f} to {zone['x_mm'][1]:+.2f} mm")
    lines += [
        '',
        'Each zone has groups of five bars; from the dotted end the bar width steps through',
        f"{', '.join(f'{w:g}' for w in payload['bar_widths_px'])} pixels "
        f"(pitch {payload['pixel_pitch_mm'][0]:g} mm), and a diagonal sliver tapers across the bottom.",
        '',
        'Under a loupe or microscope compare the zones group by group:',
        '  - The finest group that prints as distinct bars in the level 1 zone is the binary limit.',
        '  - If a higher level shows thinner bars, smoother diagonal edges or bars of the right',
        '    relative width, the firmware honours gray values and that level is useful.',
        '  - If every zone looks the same as level 1, or the gray areas vanish or fatten, the',
        '    printer treats the image as binary and process.antialias_levels should stay 1.',
        '  - Bars fatter than their width means the dose in partial pixels is too high: the resin',
        '    exposure threshold, not the file, decides what grays do.',
        '',
        'Enable it for real prints with --set process.antialias_levels=2 (or 4) only after one',
        'level looks clearly better than level 1 here.', '']
    return '\n'.join(lines)
