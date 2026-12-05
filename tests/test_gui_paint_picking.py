"""Paint and Add point must reach the part through supports, the raft and contacts.

The real vtkCellPicker pair runs against an offscreen VTK window; the real
``Viewport`` event handlers are bound onto a stand-in (a real ``Viewport`` opens
a native X window, see ``test_gui_gizmo_smoke``).
"""
from __future__ import annotations

import os
import sys

import numpy as np
import pytest

pytest.importorskip('PySide6')
vtk = pytest.importorskip('vtkmodules.all')
import manifold3d as m  # noqa: E402

from voxelmill.config import resolve_settings  # noqa: E402
from voxelmill.geometry import manifold_triangles  # noqa: E402
from voxelmill.gui.document import Document  # noqa: E402
from voxelmill.gui.viewport import Scene, Viewport  # noqa: E402

sys.path.insert(0, os.path.dirname(__file__))

WIDTH, HEIGHT = 320, 240


def _box(size, center):
    return manifold_triangles(m.Manifold.cube(size, True).translate(center))


class _Signal:
    def __init__(self):
        self.calls = []

    def emit(self, *args):
        self.calls.append(args)


class _Rig:
    """A real Scene and trackball style under an offscreen window, seen from below."""

    def __init__(self):
        self.window = vtk.vtkRenderWindow()
        self.window.SetOffScreenRendering(1)
        self.window.SetSize(WIDTH, HEIGHT)
        self.interactor = vtk.vtkRenderWindowInteractor()
        self.interactor.SetRenderWindow(self.window)
        self.scene = Scene()
        self.window.AddRenderer(self.scene.renderer)
        self.interactor.SetInteractorStyle(vtk.vtkInteractorStyleTrackballCamera())
        self.scene.set_mesh('model', _box((10, 10, 10), (0, 0, 6)))
        # A raft slab and a pillar below the part, both in front of it from below.
        self.scene.set_mesh('raft', _box((60, 60, 1), (0, 0, -3)))
        self.scene.set_mesh('supports', _box((3, 3, 4), (0, 0, -0.5)))
        self.scene.set_contacts(np.array([[0.0, 0.0, 0.8]]), radius=0.45)
        camera = self.scene.renderer.GetActiveCamera()
        camera.SetPosition(0, -1, -70)
        camera.SetFocalPoint(0, 0, 6)
        camera.SetViewUp(0, 1, 0)
        self.scene.renderer.ResetCameraClippingRange()
        self.window.Render()
        self.viewport = _Viewport(self.interactor, self.scene)
        view = self.viewport
        view._click_observer_id = self.interactor.AddObserver('LeftButtonPressEvent', view._on_click, 1.0)
        view._move_observer_id = self.interactor.AddObserver('MouseMoveEvent', view._on_move, 1.0)
        view._release_observer_id = self.interactor.AddObserver(
            'LeftButtonReleaseEvent', view._on_release, 1.0)

    def camera_state(self):
        camera = self.scene.renderer.GetActiveCamera()
        return np.array(camera.GetPosition() + camera.GetFocalPoint())

    def press(self, x, y):
        self.interactor.SetEventPosition(x, y)
        self.interactor.InvokeEvent('LeftButtonPressEvent')

    def move(self, x, y, left_down=True):
        self.interactor.SetEventPosition(x, y)
        self.interactor.InvokeEvent('MouseMoveEvent')
        # What _VTKInteractor.mouseMoveEvent does after VTK's own handling.
        self.viewport._after_move(left_down)

    def release(self, x, y):
        self.interactor.SetEventPosition(x, y)
        self.interactor.InvokeEvent('LeftButtonReleaseEvent')

    def screen_of(self, point):
        renderer = self.scene.renderer
        renderer.SetWorldPoint(*point, 1.0)
        renderer.WorldToDisplay()
        x, y, _z = renderer.GetDisplayPoint()
        return int(round(x)), int(round(y))


class _Viewport:
    """The real Viewport event handlers over a bare attribute surface."""

    def __init__(self, interactor, scene):
        self.interactor = interactor
        self.scene = scene
        self.gizmo = type('G', (), {'attached_index': None})()
        self.cube_widget = None
        self._gizmo_dragging = False
        self._paint_active = False
        self._paint_armed = False
        self.paint_enabled = False
        self.add_enabled = False
        self._hover_clock = 0.0
        self._hover_record = None
        self.hover_interval = Viewport.hover_interval
        self._click_observer_id = None
        self._move_observer_id = None
        self._release_observer_id = None
        self.painted = _Signal()
        self.picked = _Signal()
        self.object_selected = _Signal()
        self.paint_finished = _Signal()

    def cube_face_under(self, x, y):
        return None

    def render(self):
        pass


for _name in ('_on_click', '_on_move', '_on_release', '_abort_event', '_model_pick_wanted',
              '_begin_stroke_at', '_after_move',
              'hover_anchor', '_hide_anchor_tip'):
    setattr(_Viewport, _name, getattr(Viewport, _name))
del _name


@pytest.fixture
def rig():
    return _Rig()


# ---- the two pickers ----------------------------------------------------

def test_the_general_picker_sees_the_base_in_front_of_the_model(rig):
    centre = rig.screen_of((0, 0, 6))
    hit = rig.scene.pick_at(*centre)
    assert hit is not None and hit[1] in ('raft', 'supports', 'contacts')


def test_the_model_picker_looks_through_base_supports_and_contacts(rig):
    centre = rig.screen_of((0, 0, 6))
    hit = rig.scene.pick_at(*centre, model_only=True)
    assert hit is not None and hit[1] == 'model'
    assert hit[0][2] == pytest.approx(1.0, abs=0.05)
    assert rig.scene.picked_object == 0


def test_a_hidden_model_is_not_picked(rig):
    rig.scene.set_visible('model', False)
    assert rig.scene.pick_at(*rig.screen_of((0, 0, 6)), model_only=True) is None


def test_the_model_pick_list_follows_replaced_and_removed_models(rig):
    first = rig.scene.actors['model']
    rig.scene.set_mesh('model', _box((10, 10, 10), (0, 0, 6)))
    assert rig.scene.actors['model'] is not first
    assert rig.scene.model_picker.GetPickList().GetNumberOfItems() == 1
    rig.scene.set_mesh('model', _box((10, 10, 10), (30, 0, 6)), key='model:1', object_index=1)
    assert rig.scene.model_picker.GetPickList().GetNumberOfItems() == 2
    rig.scene.clear('model')
    assert rig.scene.model_picker.GetPickList().GetNumberOfItems() == 0
    assert rig.scene.pick_at(*rig.screen_of((0, 0, 6)), model_only=True) is None


def test_the_second_model_reports_its_own_object_index(rig):
    rig.scene.set_mesh('model', _box((10, 10, 10), (40, 0, 6)), key='model:1', object_index=1)
    rig.window.Render()
    hit = rig.scene.pick_at(*rig.screen_of((40, 0, 1)), model_only=True)
    assert hit is not None and rig.scene.picked_object == 1


# ---- strokes ------------------------------------------------------------

def test_a_press_over_the_model_paints_through_the_base_and_keeps_the_camera(rig):
    rig.viewport.paint_enabled = True
    before = rig.camera_state()
    x, y = rig.screen_of((0, 0, 6))
    rig.press(x, y)
    rig.move(x + 2, y + 1)
    rig.move(x + 3, y - 2)
    assert rig.viewport._paint_active
    assert len(rig.viewport.painted.calls) >= 2
    for position, index in rig.viewport.painted.calls:
        assert index == 0
        assert position[2] == pytest.approx(1.0, abs=0.05)
        assert abs(position[0]) <= 5.01 and abs(position[1]) <= 5.01
    assert np.allclose(rig.camera_state(), before)
    rig.release(x + 3, y - 2)
    assert rig.viewport.paint_finished.calls == [()]
    assert not rig.viewport._paint_active
    assert rig.viewport.picked.calls == []


def test_a_press_off_the_model_still_orbits(rig):
    rig.viewport.paint_enabled = True
    before = rig.camera_state()
    rig.press(5, 5)
    rig.move(60, 40)
    rig.release(60, 40)
    assert not rig.viewport._paint_active
    assert rig.viewport.painted.calls == []
    assert not np.allclose(rig.camera_state(), before)


def test_a_drag_that_starts_off_the_model_paints_once_it_crosses(rig):
    rig.viewport.paint_enabled = True
    cx, cy = rig.screen_of((0, 0, 1))
    rig.press(5, cy)
    assert rig.viewport._paint_armed and not rig.viewport._paint_active
    rig.move(10, cy)
    assert rig.viewport.painted.calls == []
    # The orbit before the crossing moved the view; aim at the part where it is now.
    cx, cy = rig.screen_of((0, 0, 1))
    rig.move(cx, cy)
    assert rig.viewport._paint_active and not rig.viewport._paint_armed
    assert len(rig.viewport.painted.calls) == 1
    mid = rig.camera_state()
    rig.move(cx + 4, cy + 2)
    assert np.allclose(rig.camera_state(), mid)
    rig.release(cx + 4, cy + 2)
    assert rig.viewport.paint_finished.calls == [()]


def test_a_move_without_a_press_does_not_paint(rig):
    rig.viewport.paint_enabled = True
    x, y = rig.screen_of((0, 0, 6))
    rig.move(x, y)
    assert rig.viewport.painted.calls == []


def test_a_release_disarms_a_drag_that_never_crossed(rig):
    rig.viewport.paint_enabled = True
    rig.press(5, 5)
    # The camera style holds the focus, so the release never reaches the
    # viewport; the next move reports the button as up and disarms.
    rig.release(5, 5)
    x, y = rig.screen_of((0, 0, 6))
    rig.move(x, y, left_down=False)
    assert rig.viewport.painted.calls == []
    assert not rig.viewport._paint_armed
    rig.move(x, y)
    assert rig.viewport.painted.calls == []


def test_paint_off_picks_the_base_as_before(rig):
    x, y = rig.screen_of((0, 0, 6))
    rig.press(x, y)
    assert rig.viewport.painted.calls == []
    assert rig.viewport.picked.calls[0][1] in ('raft', 'supports', 'contacts')


def test_other_tools_still_pick_supports_and_contacts(rig):
    # A big ball under the raft and to the side, nearest the camera.
    rig.scene.set_contacts(np.array([[20.0, 0.0, -6.0]]), radius=3.0)
    rig.window.Render()
    x, y = rig.screen_of((20.0, 0.0, -6.0))
    rig.press(x, y)
    position, role = rig.viewport.picked.calls[0]
    assert role == 'contacts'
    assert rig.scene.nearest_contact(position, 3.0) is not None


def test_add_point_reaches_the_model_through_the_base(rig):
    rig.viewport.add_enabled = True
    x, y = rig.screen_of((0, 0, 6))
    rig.press(x, y)
    position, role = rig.viewport.picked.calls[0]
    assert role == 'model'
    assert position[2] == pytest.approx(1.0, abs=0.05)


def test_shift_click_adds_through_the_base(rig):
    rig.interactor.SetShiftKey(1)
    x, y = rig.screen_of((0, 0, 6))
    rig.press(x, y)
    assert rig.viewport.picked.calls[0][1] == 'model'


def test_ctrl_click_keeps_the_general_picker_for_removing_contacts(rig):
    rig.interactor.SetControlKey(1)
    rig.viewport.paint_enabled = True
    x, y = rig.screen_of((0, 0, 0.8))
    assert not rig.viewport._model_pick_wanted(rig.interactor)
    rig.press(x, y)
    assert rig.viewport.picked.calls and rig.viewport.picked.calls[0][1] != 'model'


# ---- window level: Add point and staleness -------------------------------

@pytest.mark.gui
def test_add_point_adds_a_contact_at_the_picked_model_point(rig, application, tmp_path):
    from test_gui import drain, small_settings, write_stl
    from voxelmill.gui.window import MainWindow
    path = tmp_path / 'cube.stl'
    write_stl(path, _box((10, 10, 10), (0, 0, 6)))
    window = MainWindow(small_settings(), path, headless=True)
    try:
        drain(window, application)
        window.tools = type('T', (), {'tool': 'add'})()
        rig.viewport.add_enabled = True
        x, y = rig.screen_of((1.0, 2.0, 6))
        rig.press(x, y)
        position, role = rig.viewport.picked.calls[0]
        window.rebuild = lambda: None
        assert window.handle_pick(position, role) is True
        assert len(window.document.manual_contacts) == 1
        assert np.allclose(window.document.manual_contacts[0], position)
        assert position[2] == pytest.approx(1.0, abs=0.05)
    finally:
        window.close()


@pytest.mark.gui
def test_paint_after_routing_marks_attachments_stale(application, tmp_path):
    from test_gui import drain, small_settings, write_stl
    from voxelmill.gui.window import MainWindow
    from voxelmill.paint import to_plate
    path = tmp_path / 'cube.stl'
    write_stl(path, _box((10, 10, 10), (0, 0, 6)))
    window = MainWindow(small_settings(), path, headless=True)
    try:
        drain(window, application)
        window.compute_attachments()
        drain(window, application, stages=('attachments',))
        assert window.attachment_state == 'routed'
        window.reload = lambda: None
        window.paint_mode.setCurrentText('enforce')
        window._on_painted(np.array([0.0, 0.0, 1.0]), 0)
        window._on_paint_finished()
        assert window.attachment_state == 'stale'
        mark = window.document.paint[0]['enforced']
        assert mark
        placed = window._object_placed_triangles(0).mean(axis=1)
        plate = to_plate(window.document.paint, window.object_matrices())['enforced']
        for point in plate:
            assert np.linalg.norm(placed - point, axis=1).min() < 1e-4
        # Undo and redo keep the marker honest.
        window.set_attachment_state('routed')
        window.undo()
        assert window.attachment_state == 'stale'
        window.set_attachment_state('routed')
        window.redo()
        assert window.attachment_state == 'stale'
        window.set_attachment_state('routed')
        window._clear_all_paint()
        assert window.attachment_state == 'stale'
    finally:
        window.close()



def test_paint_undo_and_redo_recolour_the_parts(application, tmp_path):
    from test_gui import drain, small_settings, write_stl
    from voxelmill.gui.window import MainWindow
    path = tmp_path / 'cube.stl'
    write_stl(path, _box((10, 10, 10), (0, 0, 6)))
    window = MainWindow(small_settings(), path, headless=True)
    try:
        drain(window, application)
        window.reload = lambda: None
        window.paint_mode.setCurrentText('block')
        window._on_painted(np.array([0.0, 0.0, 1.0]), 0)
        window._on_paint_finished()
        shown = []
        original = window._redisplay_models

        def spy():
            shown.append([list(map(list, record['blocked'])) for record in window.document.paint])
            return original()
        window._redisplay_models = spy
        window.undo()
        assert shown == [[[]]]
        window.redo()
        assert len(shown) == 2 and shown[1][0]
        window._clear_paint('blocked')
        window.undo()
        assert len(shown) == 4 and shown[3][0] == shown[1][0]
        # A non-paint undo does not redraw the parts for paint.
        before = len(shown)
        window.document.set_settings(window.document.settings)
        window.undo()
        assert len(shown) == before
    finally:
        window.close()

# ---- diff-based undo records ----------------------------------------------

def _stroke_points(rng, count):
    return rng.uniform(-20, 20, size=(count, 3)).round(6).tolist()


def test_many_strokes_undo_all_redo_all_are_exact(tmp_path):
    rng = np.random.default_rng(7)
    document = Document(resolve_settings())
    states = [repr(document.paint)]
    for step in range(40):
        kind = 'blocked' if step % 3 else 'enforced'
        points = _stroke_points(rng, 25)
        points += points[:3]  # duplicates inside the stroke
        if step > 5:
            points += document.paint[0][kind][:4]  # and overlap with earlier strokes
        document.paint_marks(kind, points)
        states.append(repr(document.paint))
    for step in range(39, -1, -1):
        document.undo()
        assert repr(document.paint) == states[step]
    for step in range(1, 41):
        document.redo()
        assert repr(document.paint) == states[step]


def test_clear_paint_round_trips_and_save_load_matches(tmp_path):
    rng = np.random.default_rng(3)
    document = Document(resolve_settings())
    document.paint_marks('blocked', _stroke_points(rng, 30))
    document.paint_marks('enforced', _stroke_points(rng, 20))
    full = repr(document.paint)
    document.clear_paint('blocked')
    assert document.paint[0]['blocked'] == [] and document.paint[0]['enforced']
    after_blocked = repr(document.paint)
    document.clear_paint()
    assert document.paint == [{'blocked': [], 'enforced': []}]
    document.paint_marks('blocked', _stroke_points(rng, 5))
    document.undo()
    document.undo()
    assert repr(document.paint) == after_blocked
    document.undo()
    assert repr(document.paint) == full
    for _ in range(4):
        document.redo()
    assert len(document.paint[0]['blocked']) == 5
    path = tmp_path / 'p.voxmil'
    document.save(path)
    assert Document.load(path).paint == document.paint


def test_the_undo_record_does_not_hold_the_whole_paint_list(tmp_path):
    rng = np.random.default_rng(1)
    document = Document(resolve_settings())
    document.paint_marks('blocked', _stroke_points(rng, 2000))
    command = document.paint_marks('blocked', _stroke_points(rng, 3))
    held = sum(len(cell.cell_contents) for fn in (command.apply, command.revert)
               for cell in fn.__closure__ if isinstance(cell.cell_contents, list))
    assert held < 20


def test_paint_on_a_second_object_round_trips(tmp_path):
    source = tmp_path / 'other.stl'
    source.write_bytes(b'fixture')
    document = Document(resolve_settings())
    document.add_extra_model({'path': source})
    document.paint_marks('blocked', [[1.0, 2.0, 3.0]], 0)
    document.paint_marks('blocked', [[7.0, 8.0, 9.0], [1.0, 1.0, 1.0]], 1)
    full = repr(document.paint)
    document.clear_paint('blocked', object_index=1)
    document.undo()
    assert repr(document.paint) == full
    document.undo()
    assert document.paint[1] == {'blocked': [], 'enforced': []}
    document.redo()
    document.redo()
    assert document.paint[1]['blocked'] == []
    assert document.paint[0]['blocked'] == [[1.0, 2.0, 3.0]]
