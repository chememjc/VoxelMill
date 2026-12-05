"""Opening, importing, adding and dropping several files onto one plate (VM-098).

STEP import used to open its tessellated STL as a new document, discarding
the plate it was imported into; Open STL took one file; Add model with
nothing open stored parts in a document with no source, which never drew.
Every route now goes through ``MainWindow._open_or_add``.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest


pytestmark = pytest.mark.gui

sys.path.insert(0, os.path.dirname(__file__))

import manifold3d as m  # noqa: E402
from PySide6 import QtCore, QtWidgets  # noqa: E402

from voxelmill.geometry import manifold_triangles  # noqa: E402
from voxelmill.gui.window import MainWindow  # noqa: E402
from test_gui import drain, settle, small_settings, write_stl  # noqa: E402

SHAPES = Path(__file__).resolve().parents[1] / 'fixtures' / 'shapes'


@pytest.fixture
def cube(tmp_path):
    path = tmp_path / 'cube.stl'
    write_stl(path, manifold_triangles(m.Manifold.cube((10, 10, 10), True).translate((0, 0, 6))))
    return path


@pytest.fixture
def empty(application):
    editor = MainWindow(small_settings(), None, headless=True)
    yield editor
    editor.jobs.cancel_all()
    editor.jobs.wait(5000)
    editor.close()


@pytest.fixture
def loaded(application, cube):
    editor = MainWindow(small_settings(), cube, headless=True)
    drain(editor, application)
    yield editor
    editor.jobs.cancel_all()
    editor.jobs.wait(5000)
    editor.close()


@pytest.fixture
def fake_step(tmp_path, monkeypatch):
    """A .step file whose 'tessellation' copies a known STL, so FreeCAD is not needed."""
    step = tmp_path / 'part.step'
    step.write_text('ISO-10303-21; not really\n')
    calls = []
    threads = []

    def tessellate(self, path, settings=None, params=None, cancel=None, preferred=None):
        calls.append(str(path))
        threads.append(QtCore.QThread.currentThread())
        out = tmp_path / f'tessellated-{len(calls)}.stl'
        shutil.copyfile(SHAPES / 'cylinder.stl', out)
        return out

    monkeypatch.setattr(MainWindow, '_tessellate_step_to_temp', tessellate)
    return step, calls, threads


def _choose(monkeypatch, paths):
    monkeypatch.setattr(QtWidgets.QFileDialog, 'getOpenFileNames',
                        staticmethod(lambda *a, **k: ([str(p) for p in paths], '')))


def _part_actors(window):
    return sorted(key for key in window.scene.actors if key == 'model' or key.startswith('model:'))


def _offsets(window):
    return [tuple(window.document.center_offset_mm)] + [
        tuple(spec['center_offset']) for spec in window.document.extra_models]


def test_importing_step_onto_a_loaded_plate_adds_a_part(loaded, application, cube, fake_step):
    step, calls, threads = fake_step
    assert loaded.import_step(step) is not None
    settle(loaded, application, lambda: len(loaded.document.extra_models) == 1)
    assert calls == [str(step)]
    # Tessellation ran on a pool thread, not the UI thread.
    assert threads and threads[0] is not QtCore.QThread.currentThread()
    # The plate it was imported into is still there, with its primary.
    assert loaded.document.source == cube
    assert len(loaded.document.extra_models) == 1
    drain(loaded, application)
    assert _part_actors(loaded) == ['model', 'model:1']
    assert len(set(_offsets(loaded))) == 2


def test_the_import_step_dialog_takes_several_files(loaded, application, cube, fake_step,
                                                    monkeypatch):
    step, calls, _threads = fake_step
    second = step.with_name('other.stp')
    second.write_text('ISO-10303-21; not really\n')
    _choose(monkeypatch, [step, second])
    assert loaded.import_step_dialog()
    settle(loaded, application, lambda: len(loaded.document.extra_models) == 2)
    assert len(calls) == 2
    assert loaded.document.source == cube
    assert len(loaded.document.extra_models) == 2


def test_importing_step_into_an_empty_editor_opens_it(empty, application, fake_step):
    step, _calls, _threads = fake_step
    assert empty.import_step(step) is not None
    settle(empty, application, lambda: empty.document.source is not None)
    drain(empty, application)
    assert empty.document.source is not None
    assert _part_actors(empty) == ['model']


def test_opening_several_stls_lays_them_all_out_on_one_plate(empty, application, monkeypatch):
    files = [SHAPES / 'cube.stl', SHAPES / 'cylinder.stl', SHAPES / 'cone.stl']
    _choose(monkeypatch, files)
    assert empty.open_stl_dialog()
    # drain raises on any job error, which is how models_intersect would show.
    drain(empty, application)
    assert empty.last_error is None
    assert str(empty.document.source) == str(files[0])
    assert [spec['path'] for spec in empty.document.extra_models] == [str(p) for p in files[1:]]
    assert _part_actors(empty) == ['model', 'model:1', 'model:2']
    assert len(set(_offsets(empty))) == 3


def test_open_stl_still_replaces_a_loaded_plate(loaded, application, monkeypatch):
    _choose(monkeypatch, [SHAPES / 'cone.stl'])
    assert loaded.open_stl_dialog()
    assert str(loaded.document.source) == str(SHAPES / 'cone.stl')
    assert loaded.document.extra_models == []


def test_adding_models_with_nothing_open_draws_them(empty, application, monkeypatch):
    files = [SHAPES / 'cylinder.stl', SHAPES / 'cube.stl']
    _choose(monkeypatch, files)
    assert empty.add_extra_model_dialog()
    drain(empty, application)
    assert str(empty.document.source) == str(files[0])
    assert len(empty.document.extra_models) == 1
    assert _part_actors(empty) == ['model', 'model:1']
    assert empty.document.derived.model_triangles is not None


def test_a_second_drop_while_the_first_is_placing_joins_the_plate(empty, application):
    first = QtCore.QMimeData()
    first.setUrls([QtCore.QUrl.fromLocalFile(str(SHAPES / 'cube.stl'))])
    empty.dropEvent(_drop(first))
    second = QtCore.QMimeData()
    second.setUrls([QtCore.QUrl.fromLocalFile(str(SHAPES / 'cone.stl'))])
    empty.dropEvent(_drop(second))
    drain(empty, application)
    assert [spec['path'] for spec in empty.document.extra_models] == [str(SHAPES / 'cone.stl')]
    assert _part_actors(empty) == ['model', 'model:1']


def test_step_is_dropped_only_when_freecad_can_tessellate_it(loaded, application, fake_step,
                                                            monkeypatch):
    step, calls, _threads = fake_step
    mime = QtCore.QMimeData()
    mime.setUrls([QtCore.QUrl.fromLocalFile(str(step))])
    monkeypatch.setattr('voxelmill.importers.find_freecad', lambda preferred=None: None)
    loaded._refresh_drop_suffixes()
    assert loaded._dropped_models(mime) == []
    monkeypatch.setattr('voxelmill.importers.find_freecad',
                        lambda preferred=None: Path('/opt/freecad'))
    loaded._refresh_drop_suffixes()
    assert loaded.object_panel._dropped_models(mime, loaded.object_panel.drop_suffixes) == [str(step)]
    loaded.reload = lambda: None
    loaded.dropEvent(_drop(mime))
    settle(loaded, application, lambda: len(loaded.document.extra_models) == 1)
    assert calls == [str(step)]


def _drop(mime):
    from PySide6 import QtGui
    return QtGui.QDropEvent(QtCore.QPointF(10, 10), QtCore.Qt.CopyAction, mime,
                            QtCore.Qt.LeftButton, QtCore.Qt.NoModifier)


def test_gui_argument_that_is_a_project_opens_as_a_project(application, monkeypatch):
    # `voxelmill gui part.voxmil` used to read the archive as an STL.
    from types import SimpleNamespace
    from voxelmill.gui import window as window_module
    calls = []

    class FakeWindow:
        viewport = None

        def __init__(self, settings, source):
            calls.append(('source', source))

        def show(self):
            pass

        def open_project(self, path):
            calls.append(('project', path))

        def complete_startup(self):
            calls.append(('startup', None))

    monkeypatch.setattr(window_module, 'MainWindow', FakeWindow)
    monkeypatch.setattr(type(application), 'exec', lambda self: 0)
    window_module.run({}, SimpleNamespace(input='/plates/part.VOXMIL'))
    assert calls == [('source', None), ('project', '/plates/part.VOXMIL'), ('startup', None)]
    calls.clear()
    window_module.run({}, SimpleNamespace(input='/plates/part.stl'))
    assert calls == [('source', '/plates/part.stl'), ('startup', None)]


def test_obj_and_ply_are_accepted_by_drops_and_open(loaded, tmp_path):
    for name in ('part.obj', 'part.ply', 'part.OBJ'):
        mime = QtCore.QMimeData()
        mime.setUrls([QtCore.QUrl.fromLocalFile(str(tmp_path / name))])
        assert loaded._dropped_models(mime) == [str(tmp_path / name)]
    assert '*.obj' in window_module_filter() and '*.ply' in window_module_filter()


def window_module_filter():
    from voxelmill.gui.window import MESH_FILE_FILTER
    return MESH_FILE_FILTER


def test_an_obj_file_opens_like_an_stl(empty, application, tmp_path, monkeypatch):
    from voxelmill.mesh import open_stl
    with open_stl(SHAPES / 'cube.stl') as mesh:
        triangles = [t.tolist() for t in mesh.triangles]
    vertices, faces = [], []
    for triangle in triangles:
        faces.append([])
        for point in triangle:
            vertices.append(point)
            faces[-1].append(len(vertices))
    path = tmp_path / 'cube.obj'
    path.write_text(''.join(f'v {x!r} {y!r} {z!r}\n' for x, y, z in vertices)
                    + ''.join(f'f {a} {b} {c}\n' for a, b, c in faces))
    _choose(monkeypatch, [path])
    assert empty.open_stl_dialog()
    drain(empty, application)
    assert str(empty.document.source) == str(path)
    assert _part_actors(empty) == ['model']


def test_step_import_runs_on_the_job_pool_and_cancel_discards_it(loaded, application, tmp_path,
                                                                 monkeypatch):
    import threading
    step = tmp_path / 'slow.step'
    step.write_text('ISO-10303-21; not really\n')
    started = threading.Event()
    seen = {}

    def slow(self, path, settings=None, params=None, cancel=None, preferred=None):
        seen['cancel'] = cancel
        started.set()
        for _ in range(200):
            cancel.check()
            threading.Event().wait(0.02)
        raise AssertionError('never canceled')

    monkeypatch.setattr(MainWindow, '_tessellate_step_to_temp', slow)
    assert loaded.import_step(step) is True
    assert 'step_import' in loaded.jobs.tokens
    assert started.wait(5)
    loaded.jobs.cancel_all()
    settle(loaded, application, lambda: not loaded.jobs.busy)
    assert loaded.document.extra_models == []
    assert 'canceled' in loaded.statusBar().currentMessage()


def test_the_prompt_is_skipped_headless_and_the_dialog_runs_otherwise(loaded, application,
                                                                      fake_step, monkeypatch):
    step, calls, _threads = fake_step
    params = loaded._step_import_parameters([str(step)])
    assert params == {'linear_deflection_mm': None, 'angular_deflection_deg': None,
                      'apply_to_project': False}
    loaded.headless = False
    from voxelmill.gui import step_import_dialog
    shown = []

    def fake_exec(self):
        shown.append(self.values())
        self.dont_ask.setChecked(True)
        self.apply_project.setChecked(True)
        self.linear.setValue(0.05)
        self.use_auto.setChecked(False)
        return QtWidgets.QDialog.Accepted

    monkeypatch.setattr(step_import_dialog.StepImportDialog, 'exec', fake_exec)
    chosen = loaded._step_import_parameters([str(step)])
    assert shown[0]['linear_deflection_mm'] == 'auto'
    assert chosen['linear_deflection_mm'] == 0.05 and chosen['apply_to_project']
    # "Don't ask again" persists in editor.json and the next import skips the dialog.
    from voxelmill.gui.appprefs import load_preferences
    assert load_preferences()['step_import_prompt'] is False
    assert loaded._step_import_parameters([str(step)])['linear_deflection_mm'] is None
    assert len(shown) == 1
    loaded.headless = True


def test_apply_to_project_settings_stores_the_choice(loaded, application, fake_step, monkeypatch):
    step, _calls, _threads = fake_step
    monkeypatch.setattr(MainWindow, '_step_import_parameters', lambda self, paths: {
        'linear_deflection_mm': 0.02, 'angular_deflection_deg': 10.0, 'apply_to_project': True})
    assert loaded.import_step(step)
    settle(loaded, application, lambda: len(loaded.document.extra_models) == 1)
    repair = loaded.document.settings['repair']
    assert repair['step_linear_deflection_mm'] == 0.02
    assert repair['step_angular_deflection_deg'] == 10.0


def test_step_import_warnings_are_shown(loaded, application, fake_step, monkeypatch):
    step, _calls, _threads = fake_step
    original = MainWindow._tessellate_step_to_temp

    def with_report(self, path, *args, **kwargs):
        out = original(self, path, *args, **kwargs)
        self.step_reports[str(path)] = {
            'triangle_count': 10, 'linear_deflection_mm': 0.009, 'linear_deflection_source': 'auto',
            'angular_deflection_deg': 15.0,
            'warnings': [{'code': 'step_invalid_faces', 'message': 'face 16 (Cylinder) is invalid'}]}
        return out
    monkeypatch.setattr(MainWindow, '_tessellate_step_to_temp', with_report)
    seen = []
    monkeypatch.setattr(MainWindow, 'notify',
                        lambda self, message, **kwargs: seen.append((message, kwargs)))
    assert loaded.import_step(step) is not None
    settle(loaded, application, lambda: len(loaded.document.extra_models) == 1)
    drain(loaded, application)
    assert ('STEP import: face 16 (Cylinder) is invalid',
            {'category': 'step_invalid_faces', 'level': 'warning'}) in seen
