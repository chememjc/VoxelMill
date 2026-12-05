"""The question asked before a STEP file is tessellated.

A STEP file is exact geometry; the mesh VoxelMill slices is an approximation
whose fineness is a choice. The dialog shows the printer's pixel pitch, the
linear and angular deflection that will be used (prefilled from the project
settings, ``auto`` being half the smaller pixel pitch) and lets the person
change them for this import, optionally saving them to the project settings.
It does not guess a triangle count: that depends on the part's curvature and
is shown after the import instead.
"""
from __future__ import annotations

from PySide6 import QtWidgets

from ..importers import effective_step_deflection

DEGREE = '\u00b0'
MIN_LINEAR_MM = 0.0005
MAX_LINEAR_MM = 5.0


class StepImportDialog(QtWidgets.QDialog):
    """Linear and angular deflection for the STEP files about to be imported."""

    def __init__(self, settings, paths=(), parent=None):
        super().__init__(parent)
        self.setWindowTitle('Import STEP')
        self.setObjectName('step_import_dialog')
        limits = effective_step_deflection(settings)
        self.pixel_pitch_mm = limits['pixel_pitch_mm']
        pitch = (settings.get('printer') or {}).get('pixel_pitch_mm') or []
        self.auto_linear_mm = (
            effective_step_deflection({**settings, 'repair': {
                **(settings.get('repair') or {}), 'step_linear_deflection_mm': 'auto'}}
            )['linear_deflection_mm'] if self.pixel_pitch_mm else limits['linear_deflection_mm'])
        form = QtWidgets.QFormLayout(self)
        names = [str(path).replace('\\', '/').rsplit('/', 1)[-1] for path in paths]
        if names:
            shown = ', '.join(names[:3]) + (f' and {len(names) - 3} more' if len(names) > 3 else '')
            intro = QtWidgets.QLabel(f'Tessellating {shown} with FreeCAD.')
            intro.setWordWrap(True)
            form.addRow(intro)
        self.pitch_label = QtWidgets.QLabel(
            'not available' if not self.pixel_pitch_mm else
            ' x '.join(f'{float(v):g}' for v in pitch) + ' mm')
        self.pitch_label.setObjectName('step_pixel_pitch')
        form.addRow('Printer pixel pitch', self.pitch_label)

        self.use_auto = QtWidgets.QCheckBox('use auto (half a pixel)')
        self.use_auto.setObjectName('step_use_auto')
        self.use_auto.setEnabled(bool(self.pixel_pitch_mm))
        self.use_auto.setToolTip(
            'Linear deflection = half the smaller pixel pitch, so a curved face deviates '
            'from the true surface by less than half a pixel.')
        self.linear = QtWidgets.QDoubleSpinBox()
        self.linear.setObjectName('step_linear_mm')
        self.linear.setDecimals(4)
        self.linear.setRange(MIN_LINEAR_MM, MAX_LINEAR_MM)
        self.linear.setSingleStep(0.001)
        self.linear.setSuffix(' mm')
        self.linear.setToolTip(
            'Largest distance between a flat triangle and the true curved surface. Smaller '
            'is rounder and gives many more triangles.')
        self.angular = QtWidgets.QDoubleSpinBox()
        self.angular.setObjectName('step_angular_deg')
        self.angular.setDecimals(1)
        self.angular.setRange(0.5, 90.0)
        self.angular.setSuffix(f' {DEGREE}')
        self.angular.setValue(limits['angular_deflection_deg'])
        self.angular.setToolTip(
            'Largest angle between the normals of neighbouring triangles. Smaller is finer.')
        auto_requested = limits['linear_source'] == 'auto'
        self.linear.setValue(max(MIN_LINEAR_MM, min(MAX_LINEAR_MM, limits['linear_deflection_mm'])))
        self.use_auto.setChecked(auto_requested)
        self.linear.setEnabled(not auto_requested)
        self.use_auto.toggled.connect(self._auto_toggled)
        form.addRow('Linear deflection', self.linear)
        form.addRow('', self.use_auto)
        form.addRow('Angular deflection', self.angular)
        count = QtWidgets.QLabel(
            'The triangle count is reported when the import finishes; a smaller '
            'deflection gives more triangles.')
        count.setWordWrap(True)
        count.setObjectName('step_count_note')
        form.addRow(count)

        self.apply_project = QtWidgets.QCheckBox('Apply to project settings')
        self.apply_project.setObjectName('step_apply_to_project')
        self.apply_project.setToolTip(
            'Also store these values in repair.step_linear_deflection_mm and '
            'repair.step_angular_deflection_deg of this project.')
        self.dont_ask = QtWidgets.QCheckBox("Don't ask again")
        self.dont_ask.setObjectName('step_dont_ask')
        self.dont_ask.setToolTip(
            'Import STEP files with the project settings without this dialog. '
            'Preferences brings the question back.')
        form.addRow(self.apply_project)
        form.addRow(self.dont_ask)
        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self._auto_toggled(auto_requested)

    def _auto_toggled(self, checked):
        self.linear.setEnabled(not checked)
        if checked and self.pixel_pitch_mm:
            self.linear.setValue(max(MIN_LINEAR_MM, min(MAX_LINEAR_MM, self.auto_linear_mm)))

    def values(self):
        """What was chosen: ``linear_deflection_mm`` is ``'auto'`` or a number of mm."""
        auto = self.use_auto.isChecked() and self.use_auto.isEnabled()
        return {
            'linear_deflection_mm': 'auto' if auto else float(self.linear.value()),
            'angular_deflection_deg': float(self.angular.value()),
            'apply_to_project': self.apply_project.isChecked(),
            'dont_ask_again': self.dont_ask.isChecked(),
        }


__all__ = ['StepImportDialog']
