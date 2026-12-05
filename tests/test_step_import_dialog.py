"""The STEP import dialog: defaults come from the settings, values go back out."""
from __future__ import annotations

import os
import sys

import pytest

pytestmark = pytest.mark.gui

sys.path.insert(0, os.path.dirname(__file__))

from voxelmill.config import resolve_settings  # noqa: E402
from voxelmill.gui import appprefs  # noqa: E402
from voxelmill.gui.step_import_dialog import StepImportDialog  # noqa: E402
from voxelmill.gui.preferences import PreferencesDialog  # noqa: E402
from voxelmill.gui.document import Document  # noqa: E402


def _settings(**repair):
    settings = resolve_settings(None, None, {'repair': repair} if repair else None)
    return settings


def test_defaults_are_auto_half_a_pixel_and_fifteen_degrees(application):
    settings = _settings()
    pitch = min(settings['printer']['pixel_pitch_mm'])
    dialog = StepImportDialog(settings, ['/a/part.step'])
    assert dialog.use_auto.isChecked() and not dialog.linear.isEnabled()
    assert dialog.linear.value() == pytest.approx(0.5 * pitch, abs=1e-4)
    assert dialog.angular.value() == 15.0
    assert not dialog.dont_ask.isChecked() and not dialog.apply_project.isChecked()
    assert dialog.values()['linear_deflection_mm'] == 'auto'
    assert f'{pitch:g}' in dialog.pitch_label.text()


def test_an_explicit_setting_prefills_the_number_and_unticks_auto(application):
    dialog = StepImportDialog(_settings(step_linear_deflection_mm=0.1,
                                        step_angular_deflection_deg=5.0), [])
    assert not dialog.use_auto.isChecked() and dialog.linear.isEnabled()
    assert dialog.linear.value() == pytest.approx(0.1)
    assert dialog.angular.value() == 5.0
    assert dialog.values()['linear_deflection_mm'] == pytest.approx(0.1)
    dialog.use_auto.setChecked(True)
    assert dialog.values()['linear_deflection_mm'] == 'auto'
    assert not dialog.linear.isEnabled()


def test_ticked_boxes_are_reported(application):
    dialog = StepImportDialog(_settings(), [])
    dialog.dont_ask.setChecked(True)
    dialog.apply_project.setChecked(True)
    values = dialog.values()
    assert values['dont_ask_again'] and values['apply_to_project']


def test_preferences_can_bring_the_question_back(application):
    appprefs.save_preferences({**appprefs.load_preferences(), 'step_import_prompt': False})
    assert appprefs.load_preferences()['step_import_prompt'] is False
    document = Document(_settings(), None)
    dialog = PreferencesDialog(document, None, headless=True)
    assert not dialog.step_prompt.isChecked()
    dialog.step_prompt.setChecked(True)
    dialog.apply()
    assert appprefs.load_preferences()['step_import_prompt'] is True
