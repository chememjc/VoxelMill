"""The Island Truncations window: where islands were cut off, in 3D.

A non-modal window with its own :class:`~.viewport.Scene` (and, unless
``headless``, its own :class:`~.viewport.Viewport` render window). Each
truncation reason is one opaque, fixed-colour actor group with a legend
checkbox; the original part can be shown translucent behind them.
"""
from __future__ import annotations

import numpy as np
from PySide6 import QtCore, QtWidgets

from .viewport import LAYER_COLORS, Scene, Viewport

REASON_COLORS = {
    'threshold': '#f0a020',
    'keepout': '#d040c0',
    'remaining': '#e03030',
}
FALLBACK_COLOR = '#a0a0a0'
REASON_ORDER = ('threshold', 'keepout', 'remaining')
DEFAULT_TRANSPARENCY = 75


def reason_color(reason):
    return REASON_COLORS.get(reason, FALLBACK_COLOR)


def _rgb(hex_color):
    return tuple(int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5))


class TruncationWindow(QtWidgets.QWidget):
    """Non-modal view of truncated islands, coloured by reason."""

    def __init__(self, meshes, records, settings, *, original=None, parent=None,
                 headless=False):
        super().__init__(parent)
        self.setWindowFlag(QtCore.Qt.Window, True)
        self.setWindowTitle('Island Truncations')
        self.headless = headless
        self.settings = settings
        self.records = list(records or ())
        self.meshes = {r: m for r, m in (meshes or {}).items()}
        self.original = original
        self.viewport = None
        self.resize(1100, 700)

        self.reasons = sorted(
            set(self.meshes) | {rec.get('reason') for rec in self.records if rec.get('reason')},
            key=lambda r: (REASON_ORDER.index(r) if r in REASON_ORDER else len(REASON_ORDER), r))
        self._stats = {r: self._reason_stats(r) for r in self.reasons}

        outer = QtWidgets.QHBoxLayout(self)
        left = QtWidgets.QVBoxLayout()
        outer.addLayout(left, 1)
        side = QtWidgets.QVBoxLayout()
        outer.addLayout(side, 0)

        self.summary_label = QtWidgets.QLabel(self.summary_text())
        left.addWidget(self.summary_label)
        if headless:
            self.scene = Scene()
            left.addWidget(QtWidgets.QLabel('(3D view disabled)'))
        else:
            self.viewport = self._make_viewport()
            self.scene = self.viewport.scene
            left.addWidget(self.viewport, 1)
        self._build_scene()

        self.reason_boxes = {}
        legend = QtWidgets.QGroupBox('Truncations')
        legend_layout = QtWidgets.QVBoxLayout(legend)
        for reason in self.reasons:
            box = QtWidgets.QCheckBox(self.legend_text(reason))
            box.setStyleSheet(
                f'QCheckBox::indicator:checked {{ background-color: {reason_color(reason)}; }}'
                f'QCheckBox {{ color: {reason_color(reason)}; }}')
            has_mesh = self._has_geometry(reason)
            box.setEnabled(has_mesh)
            box.setChecked(has_mesh)
            box.toggled.connect(lambda checked, r=reason: self.set_reason_visible(r, checked))
            legend_layout.addWidget(box)
            self.reason_boxes[reason] = box
        side.addWidget(legend)

        part = QtWidgets.QGroupBox('Original part')
        part_layout = QtWidgets.QVBoxLayout(part)
        has_original = self._has_original()
        self.original_box = QtWidgets.QCheckBox('Show original part')
        self.original_box.setEnabled(has_original)
        self.original_box.setChecked(has_original)
        self.original_box.toggled.connect(self.set_original_visible)
        part_layout.addWidget(self.original_box)
        self.transparency_label = QtWidgets.QLabel('Original part transparency')
        part_layout.addWidget(self.transparency_label)
        self.transparency_slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.transparency_slider.setRange(0, 100)
        self.transparency_slider.setValue(DEFAULT_TRANSPARENCY)
        self.transparency_slider.setEnabled(has_original)
        self.transparency_slider.valueChanged.connect(self.set_original_transparency)
        part_layout.addWidget(self.transparency_slider)
        side.addWidget(part)

        self.table = QtWidgets.QTableWidget(len(self.records), 6)
        self.table.setHorizontalHeaderLabels(
            ['Reason', 'Layers', 'Depth (mm)', 'Volume (mm³)', 'Width (mm)', 'Position (mm)'])
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        for row, rec in enumerate(self.records):
            for col, text in enumerate(self._row_cells(rec)):
                self.table.setItem(row, col, QtWidgets.QTableWidgetItem(text))
        self.table.itemSelectionChanged.connect(self._on_selection)
        self.table.setMinimumWidth(520)
        side.addWidget(self.table, 1)

        self.fit_button = QtWidgets.QPushButton('Fit to truncations')
        self.fit_button.clicked.connect(self.fit_to_truncations)
        side.insertWidget(2, self.fit_button)

        self.set_original_transparency(DEFAULT_TRANSPARENCY)
        self._fit_camera()
        if self.viewport is not None:
            # start() homes the camera, so the fit is re-applied after it,
            # and once more when the event loop is idle.
            self.viewport.start()
            self._fit_camera()
            QtCore.QTimer.singleShot(0, self.fit_to_truncations)

    def _make_viewport(self):
        return Viewport(self)

    def fit_to_truncations(self):
        """Frame the truncations (the whole plate when there are none)."""
        self._fit_camera()
        self._render()

    # ---- text -----------------------------------------------------------
    def _reason_stats(self, reason):
        recs = [r for r in self.records if r.get('reason') == reason]
        return len(recs), float(sum(float(r.get('volume_mm3') or 0.0) for r in recs))

    def legend_text(self, reason):
        count, volume = self._stats.get(reason, (0, 0.0))
        return f'{reason}: {count} island{"" if count == 1 else "s"}, {volume:.2f} mm\u00b3'

    def summary_text(self):
        total = len(self.records)
        volume = sum(float(r.get('volume_mm3') or 0.0) for r in self.records)
        parts = ', '.join(f'{self._stats[r][0]} {r}' for r in self.reasons
                          if r in self._stats and self._stats[r][0])
        text = f'{total} island{"" if total == 1 else "s"} truncated, {volume:.2f} mm\u00b3 removed'
        return f'{text} ({parts})' if parts else text

    @staticmethod
    def _position(rec):
        bbox = rec.get('bbox_mm')
        if bbox is not None:
            box = np.asarray(bbox, dtype=float).reshape(2, 3)
            centre = box.mean(axis=0)
        else:
            births = rec.get('birth_positions_mm')
            if births is None or not len(births):
                return None
            centre = np.asarray(births, dtype=float).reshape(-1, 3).mean(axis=0)
        return centre

    def _row_cells(self, rec):
        depth = rec.get('depth_mm')
        position = self._position(rec)
        return [
            str(rec.get('reason', '')),
            f"{rec.get('first_layer', '')}\u2013{rec.get('last_layer', '')}",
            'never joins' if depth is None else f'{float(depth):.2f}',
            f"{float(rec.get('volume_mm3') or 0.0):.3f}",
            '' if rec.get('width_mm') is None else f"{float(rec['width_mm']):.2f}",
            '' if position is None else '({:.1f}, {:.1f}, {:.1f})'.format(*position),
        ]

    # ---- scene ----------------------------------------------------------
    def _key(self, reason):
        return f'truncation:{reason}'

    def _has_geometry(self, reason):
        mesh = self.meshes.get(reason)
        return mesh is not None and len(mesh) > 0

    def _has_original(self):
        return self.original is not None and len(self.original) > 0

    def _build_scene(self):
        scene = self.scene
        if self.settings and 'printer' in self.settings:
            scene.show_build_volume(self.settings)
        for reason in self.reasons:
            if not self._has_geometry(reason):
                continue
            scene.set_mesh('truncation', self.meshes[reason], opacity=1.0, key=self._key(reason))
            actor = scene.actors[self._key(reason)]
            actor.GetProperty().SetColor(*_rgb(reason_color(reason)))
            actor.PickableOff()
        if self._has_original():
            scene.set_mesh('original', self.original, opacity=0.25, key='original')
            actor = scene.actors['original']
            actor.GetProperty().SetColor(*LAYER_COLORS['model'])
            actor.PickableOff()

    def _fit_camera(self):
        scene = self.scene
        bounds = None
        lows, highs = [], []
        for reason in self.reasons:
            actor = scene.actors.get(self._key(reason))
            if actor is not None:
                b = actor.GetBounds()
                lows.append(b[0::2])
                highs.append(b[1::2])
        if lows:
            lo, hi = np.min(lows, axis=0), np.max(highs, axis=0)
            pad = max(float(np.max(hi - lo)) * 0.5, 2.0)
            bounds = [lo[0] - pad, hi[0] + pad, lo[1] - pad, hi[1] + pad,
                      lo[2] - pad, hi[2] + pad]
        camera = self.scene.renderer.GetActiveCamera()
        camera.SetFocalPoint(0, 0, 0)
        camera.SetPosition(1, -1.2, 0.9)
        camera.SetViewUp(0, 0, 1)
        if bounds is not None:
            scene.renderer.ResetCamera(bounds)
        else:
            scene.renderer.ResetCamera()
        scene.renderer.ResetCameraClippingRange()

    def _render(self):
        if self.viewport is not None:
            self.viewport.render()

    # ---- accessors / actions -------------------------------------------
    def set_reason_visible(self, reason, visible):
        self.scene.set_visible(self._key(reason), visible)
        box = self.reason_boxes.get(reason)
        if box is not None and box.isChecked() != bool(visible):
            box.setChecked(bool(visible))
        self._render()

    def reason_visible(self, reason):
        actor = self.scene.actors.get(self._key(reason))
        return bool(actor is not None and actor.GetVisibility())

    def set_original_visible(self, visible):
        self.scene.set_visible('original', visible)
        if self.original_box.isChecked() != bool(visible):
            self.original_box.setChecked(bool(visible))
        self._render()

    def original_visible(self):
        return self.scene.is_visible('original')

    def original_opacity(self):
        actor = self.scene.actors.get('original')
        return None if actor is None else float(actor.GetProperty().GetOpacity())

    def set_original_transparency(self, percent):
        percent = int(max(0, min(100, percent)))
        if self.transparency_slider.value() != percent:
            self.transparency_slider.setValue(percent)
            return
        self.transparency_label.setText(f'Original part transparency: {percent} %')
        actor = self.scene.actors.get('original')
        if actor is not None:
            actor.GetProperty().SetOpacity(1.0 - percent / 100.0)
        self._render()

    def focal_point(self):
        return np.asarray(self.scene.renderer.GetActiveCamera().GetFocalPoint(), dtype=float)

    def select_record(self, index):
        self.table.selectRow(int(index))
        self._centre_on(int(index))

    def _on_selection(self):
        rows = self.table.selectionModel().selectedRows()
        if rows:
            self._centre_on(rows[0].row())

    def _centre_on(self, index):
        if not 0 <= index < len(self.records):
            return
        centre = self._position(self.records[index])
        if centre is None:
            return
        camera = self.scene.renderer.GetActiveCamera()
        offset = np.asarray(camera.GetPosition()) - np.asarray(camera.GetFocalPoint())
        camera.SetFocalPoint(*centre)
        camera.SetPosition(*(centre + offset))
        self.scene.renderer.ResetCameraClippingRange()
        self._render()
