"""Island Truncations window: headless state tests plus one real render."""
import json
import os
import shutil
import subprocess
import sys

import numpy as np
import pytest

pytest.importorskip('PySide6')
pytest.importorskip('vtkmodules')

from voxelmill.config import resolve_settings  # noqa: E402
from voxelmill.gui.truncation_view import TruncationWindow  # noqa: E402

pytestmark = pytest.mark.gui

PRINTER = {'printer': {'pixels': [1000, 800], 'pixel_pitch_mm': [0.1, 0.1],
                       'build_mm': [100., 80., 165.]}}


def cube(origin, size=2.0):
    """Twelve triangles of an axis-aligned cube."""
    o = np.asarray(origin, dtype=float)
    v = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0],
                  [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]], dtype=float) * size + o
    faces = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
             (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    return v[np.array(faces)]


def make_inputs():
    meshes = {'threshold': cube((-20, -5, 10)), 'keepout': cube((0, 0, 20)),
              'remaining': cube((15, 10, 30))}
    records = []
    for i, (reason, origin, vol) in enumerate(
            [('threshold', (-20, -5, 10), 8.0), ('threshold', (-20, -5, 14), 2.5),
             ('keepout', (0, 0, 20), 8.0), ('remaining', (15, 10, 30), 8.0)]):
        records.append({
            'id': i, 'reason': reason, 'first_layer': 10 * i, 'last_layer': 10 * i + 5,
            'depth_mm': None if reason == 'remaining' else 1.5, 'volume_mm3': vol,
            'max_area_mm2': 4.0, 'width_mm': 2.0,
            'bbox_mm': [list(origin), [origin[0] + 2, origin[1] + 2, origin[2] + 2]],
            'birth_positions_mm': [list(origin)]})
    return meshes, records


def settings():
    return resolve_settings(overrides=PRINTER)


@pytest.fixture
def window(application):
    meshes, records = make_inputs()
    win = TruncationWindow(meshes, records, settings(), original=cube((-30, -30, 0), 60.0),
                           headless=True)
    yield win
    win.close()


def test_construction_and_defaults(window):
    assert window.windowTitle() == 'Island Truncations'
    assert window.viewport is None
    assert set(window.scene.actors) == {
        'truncation:threshold', 'truncation:keepout', 'truncation:remaining', 'original'}
    assert window.transparency_slider.value() == 75
    assert window.original_opacity() == pytest.approx(0.25)
    assert window.original_box.isChecked()
    assert '4 islands truncated, 26.50 mm' in window.summary_text()
    for reason in ('threshold', 'keepout', 'remaining'):
        actor = window.scene.actors[f'truncation:{reason}']
        assert actor.GetProperty().GetOpacity() == 1.0
        assert window.reason_visible(reason)
    amber = window.scene.actors['truncation:threshold'].GetProperty().GetColor()
    assert amber == pytest.approx((0xf0 / 255, 0xa0 / 255, 0x20 / 255))


def test_slider_updates_opacity_only_for_original(window):
    window.transparency_slider.setValue(40)
    assert window.original_opacity() == pytest.approx(0.6)
    window.set_original_transparency(100)
    assert window.original_opacity() == pytest.approx(0.0)
    assert window.scene.actors['truncation:keepout'].GetProperty().GetOpacity() == 1.0


def test_checkboxes_toggle_visibility(window):
    window.reason_boxes['keepout'].setChecked(False)
    assert not window.reason_visible('keepout')
    assert window.reason_visible('threshold')
    window.reason_boxes['keepout'].setChecked(True)
    assert window.reason_visible('keepout')
    window.original_box.setChecked(False)
    assert not window.original_visible()
    window.original_box.setChecked(True)
    assert window.original_visible()


def test_empty_reason_and_missing_original_disable_controls(application):
    meshes, records = make_inputs()
    meshes['keepout'] = np.empty((0, 3, 3))
    win = TruncationWindow(meshes, records, settings(), original=None, headless=True)
    assert not win.reason_boxes['keepout'].isEnabled()
    assert not win.reason_boxes['threshold'] is None
    assert win.reason_boxes['threshold'].isEnabled()
    assert not win.original_box.isEnabled()
    assert not win.transparency_slider.isEnabled()
    assert win.original_opacity() is None
    win.close()


def test_unknown_reason_gets_fallback_colour(application):
    win = TruncationWindow({'weird': cube((0, 0, 5))},
                           [{'id': 0, 'reason': 'weird', 'volume_mm3': 1.0}],
                           settings(), headless=True)
    assert win.reason_visible('weird')
    assert win.scene.actors['truncation:weird'].GetProperty().GetColor()[0] > 0
    win.close()


def test_select_record_moves_focal_point(window):
    before = window.focal_point().copy()
    window.select_record(3)
    assert window.focal_point() == pytest.approx([16.0, 11.0, 31.0])
    assert not np.allclose(before, window.focal_point())
    window.table.selectRow(0)
    assert window.focal_point() == pytest.approx([-19.0, -4.0, 11.0])


def test_legend_counts_and_volumes(window):
    assert window.legend_text('threshold') == 'threshold: 2 islands, 10.50 mm³'
    assert window.legend_text('keepout') == 'keepout: 1 islands, 8.00 mm³'
    assert window.reason_boxes['remaining'].text() == window.legend_text('remaining')
    assert window.table.item(3, 2).text() == 'never joins'
    assert window.table.rowCount() == 4


def test_fit_is_reapplied_after_viewport_start(application):
    from PySide6 import QtWidgets
    from voxelmill.gui.viewport import Scene

    class FakeViewport(QtWidgets.QWidget):
        def __init__(self):
            super().__init__()
            self.scene = Scene()
            self.started = False

        def start(self):
            # Like Viewport.start(): home the camera on the whole scene.
            self.started = True
            camera = self.scene.renderer.GetActiveCamera()
            camera.SetFocalPoint(0, 0, 0)
            camera.SetPosition(0, -1000, 0)
            self.scene.renderer.ResetCamera()

        def render(self):
            pass

    class Win(TruncationWindow):
        def _make_viewport(self):
            return FakeViewport()

    meshes, records = make_inputs()
    win = Win(meshes, records, settings())
    assert win.viewport.started
    camera = win.scene.renderer.GetActiveCamera()
    # The whole plate frames at ~400 mm; the truncations alone at ~210 mm.
    assert camera.GetDistance() < 300
    camera.SetPosition(0, -5000, 0)
    win.fit_button.click()
    assert camera.GetDistance() < 300
    win.close()


RENDER_CHILD = """
import json, sys
import numpy as np
from PySide6 import QtWidgets
import vtkmodules.all as vtk
from vtkmodules.util import numpy_support
from voxelmill.config import resolve_settings
from voxelmill.gui.truncation_view import TruncationWindow
sys.path.insert(0, sys.argv[1])
from test_gui_truncation_view import make_inputs, cube, PRINTER

app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
settings = resolve_settings(overrides=PRINTER)
meshes, records = make_inputs()
meshes = {k: (v - v.reshape(-1, 3).min(axis=0)) * 4 + v.reshape(-1, 3).min(axis=0) for k, v in meshes.items()}
window = TruncationWindow(meshes, records, settings, original=cube((-30, -30, 0), 60.0))
window.show()
for _ in range(8):
    app.processEvents()
window.set_original_transparency(100)
window.viewport.render()
shot = vtk.vtkWindowToImageFilter()
shot.SetInput(window.viewport.interactor.GetRenderWindow())
shot.Update()
buf = shot.GetOutput()
w, h, _ = buf.GetDimensions()
px = numpy_support.vtk_to_numpy(buf.GetPointData().GetScalars()).reshape(h, w, -1)[:, :, :3].astype(int)
r, g, b = px[:, :, 0], px[:, :, 1], px[:, :, 2]
amber = (r > 120) & (g > 70) & (g < r - 30) & (b < g - 25)
magenta = (r > 100) & (b > 90) & (g < r - 40) & (g < b - 40)
red = (r > 100) & (g > 12) & (g < 90) & (b < 90) & (abs(g - b) < 30) & (r > 2 * g)
count = lambda mask: int(mask.sum())
print(json.dumps({'amber': count(amber), 'magenta': count(magenta), 'red': count(red)}))
window.close()
"""


def test_window_renders_reason_colours(tmp_path):
    if shutil.which('xvfb-run') is None:
        pytest.skip('a real X server (xvfb-run) is needed to open a VTK window')
    script = tmp_path / 'render_child.py'
    script.write_text(RENDER_CHILD)
    finished = subprocess.run(
        ['xvfb-run', '-a', '--server-args=-screen 0 1280x1024x24',
         sys.executable, str(script), os.path.dirname(__file__)],
        capture_output=True, text=True, timeout=600,
        env={**os.environ, 'QT_QPA_PLATFORM': 'xcb', 'XDG_CACHE_HOME': str(tmp_path / 'cache')})
    assert finished.returncode == 0, (
        f'render child died: stdout={finished.stdout[-2000:]} stderr={finished.stderr[-2000:]}')
    report = json.loads(finished.stdout.strip().splitlines()[-1])
    for colour in ('amber', 'magenta', 'red'):
        assert report[colour] > 20, report
