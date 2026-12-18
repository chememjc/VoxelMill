"""Verification > Show Island Truncations...: enablement, job, window, export and save."""
import numpy as np
import pytest

pytest.importorskip('PySide6')
pytest.importorskip('vtkmodules')
m = pytest.importorskip('manifold3d')

from PySide6 import QtCore  # noqa: E402

from voxelmill import project, preset_store  # noqa: E402,F401
from voxelmill.config import resolve_settings  # noqa: E402
from voxelmill.geometry import manifold_triangles  # noqa: E402
from voxelmill.gui import services  # noqa: E402
from voxelmill.gui.window import MainWindow  # noqa: E402
from voxelmill.island_truncation import TruncationPlan  # noqa: E402
from voxelmill.mesh import write_stl  # noqa: E402

pytestmark = pytest.mark.gui


def small_settings():
    settings = resolve_settings(overrides={
        'process': {'layer_height_mm': 0.2},
        'printer': {'pixels': [1000, 800], 'pixel_pitch_mm': [0.1, 0.1],
                    'build_mm': [100., 80., 165.]},
        'resources': {'workers': 2}})
    settings['island_handling']['mode'] = 'keepout'
    return settings


def record(ident, reason, action='truncate'):
    return {'id': ident, 'action': action, 'reason': reason, 'volume_mm3': 1.5, 'pixels': 40,
            'seed': [0, 0, 0], 'first_layer': 3, 'last_layer': 8, 'depth_mm': 0.4,
            'max_area_mm2': 1.0, 'width_mm': 1.0, 'bbox_mm': [[0, 0, 1], [1, 1, 2]],
            'birth_positions_mm': [[0.5, 0.5, 1.0]], 'flags': []}


def tri():
    return np.array([[[0, 0, 0], [1, 0, 0], [0, 1, 0]]], dtype=np.float32)


def settle(window, application, predicate, limit=60000):
    clock = QtCore.QElapsedTimer()
    clock.start()
    while clock.elapsed() < limit:
        application.processEvents()
        if window.last_error:
            raise AssertionError(f'job failed: {window.last_error}')
        if predicate():
            return
        window.jobs.wait(100)
    raise AssertionError('condition was not reached')


@pytest.fixture
def source(tmp_path):
    path = tmp_path / 'sphere.stl'
    write_stl(path, manifold_triangles(m.Manifold.sphere(6, 48)))
    return path


@pytest.fixture
def plan_box():
    """What the patched validation reports: a threshold and a keepout island."""
    return {'plan': TruncationPlan([record(0, 'threshold'), record(1, 'keepout'),
                                    record(2, 'remaining', 'keep')])}


@pytest.fixture
def window(application, source, tmp_path, monkeypatch, plan_box):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'cfg'))
    real = services.export_and_validate

    def with_plan(*args, **kwargs):
        report = real(*args, **kwargs)
        report.truncation_plan = plan_box['plan']
        report.truncation_grid = object() if plan_box['plan'] is not None else None
        return report

    monkeypatch.setattr(services, 'export_and_validate', with_plan)
    monkeypatch.setattr(
        services, 'truncation_view_data',
        lambda plan, grid, settings, token=None, progress=None, **kw: {
            'meshes': {'threshold': tri(), 'keepout': tri()},
            'records': [r for r in plan.records if r['action'] == 'truncate'],
            'stats': [], 'totals': plan.totals()})
    win = MainWindow(small_settings(), source, headless=True)
    settle(win, application, lambda: win.document.derived.union is not None)
    yield win
    if win._truncation_window is not None:
        win._truncation_window.close()
    win.close()


def validated(window, application):
    window.validate()
    settle(window, application, lambda: window.document.derived.validation is not None)


def test_disabled_until_validated_then_enabled(window, application):
    action = window.actions_map['show_truncations']
    assert not action.isEnabled()
    assert action.statusTip() == 'Validate or export first'
    validated(window, application)
    assert action.isEnabled()
    assert window.document.derived.truncation['plan'].totals().keys() == {'threshold', 'keepout'}
    assert window.truncation_summary.isVisibleTo(window)
    assert 'Islands truncated: 2' in window.truncation_summary.text()
    assert 'Show Island Truncations' in window.truncation_summary.text()


def test_invalidation_disables_it(window, application):
    validated(window, application)
    window.document.set_orientation([0, 0, 15], [0, 0], 6.0)
    window._refresh_undo()
    action = window.actions_map['show_truncations']
    assert window.document.derived.truncation is None
    assert not action.isEnabled()
    assert not window.truncation_summary.isVisibleTo(window)


def test_plan_without_truncations_stays_disabled(window, application, plan_box):
    plan_box['plan'] = TruncationPlan([record(0, 'remaining', 'keep')])
    validated(window, application)
    action = window.actions_map['show_truncations']
    assert window.document.derived.truncation is not None
    assert not action.isEnabled()
    assert action.statusTip() == 'No islands were truncated'
    assert action.toolTip() == 'No islands were truncated'


def test_no_plan_means_disabled(window, application, plan_box):
    plan_box['plan'] = None
    validated(window, application)
    assert window.document.derived.truncation is None
    assert not window.actions_map['show_truncations'].isEnabled()
    assert window.actions_map['show_truncations'].statusTip() == 'No islands were truncated'


def test_triggering_opens_the_window(window, application):
    validated(window, application)
    window.actions_map['show_truncations'].trigger()
    settle(window, application, lambda: window._truncation_window is not None)
    view = window._truncation_window
    assert view.parent() is None
    assert {r['reason'] for r in view.records} == {'threshold', 'keepout'}
    assert set(view.scene.actors) >= {'truncation:threshold', 'truncation:keepout', 'original'}
    assert view.transparency_slider.value() == 75
    assert '2 island' in window.statusBar().currentMessage()
    # A second trigger replaces the first window.
    window.actions_map['show_truncations'].trigger()
    settle(window, application, lambda: window._truncation_window is not view)
    assert not view.isVisible()


def test_export_passes_the_validated_plan(window, application, tmp_path, monkeypatch):
    """The GOO export runs in a child; the plan crosses in the job payload."""
    seen = {}

    def fake_submit(name, target, payload=None, **kwargs):
        seen.update(name=name, target=target, **payload)

    monkeypatch.setattr(window.proc_jobs, 'submit', fake_submit)
    window.allow_unresolved = True
    window.export(tmp_path / 'out.goo', format_name='goo')
    settle(window, application, lambda: 'islands' in seen)
    assert (seen['name'], seen['target']) == ('goo', 'export_goo')
    assert seen['islands'] is window.document.derived.truncation['plan']
    assert seen['allow_unresolved'] is True and seen['path'] == str(tmp_path / 'out.goo')


def test_save_keeps_a_current_plan_and_drops_a_stale_one(window, application, tmp_path):
    validated(window, application)
    path = tmp_path / 'p.voxmil'
    window.document.save(path)
    saved = project.load_project(path, tmp_path / 'x1')
    assert {r['id'] for r in saved['island_truncation']['records']} == {0, 1, 2}
    window.document.set_orientation([0, 0, 15], [0, 0], 6.0)
    window.document.save(path)
    assert 'island_truncation' not in project.load_project(path, tmp_path / 'x2')


def test_a_real_validation_truncates_a_shallow_dip_and_opens_its_window(application, tmp_path,
                                                                        monkeypatch):
    """No patched services: the editor's own validation decides and the window shows it."""
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'cfg'))
    # A ceiling on a grounded wall with a 0.3 mm dip hanging under it.
    solid = (m.Manifold.cube((3, 6, 6)).translate((-10, -3, 0))
             + m.Manifold.cube((20, 6, 1)).translate((-10, -3, 5))
             + m.Manifold.cube((2, 2, 0.3)).translate((-1, -1, 4.7)))
    path = tmp_path / 'dip.stl'
    write_stl(path, manifold_triangles(solid))
    settings = small_settings()
    settings['process']['layer_height_mm'] = 0.05
    settings['island_handling'].update({'small_max_depth_mm': 0.5, 'remaining': 'truncate'})
    win = MainWindow(settings, path, headless=True)
    try:
        settle(win, application, lambda: win.document.derived.union is not None)
        # Seat it unrotated on the plate, so the wall stands and only the dip floats.
        win.document.set_orientation([0, 0, 0], [0, 0], 0.0)
        win._refresh_undo()
        win.rebuild()
        settle(win, application, lambda: win.document.derived.union is not None)
        validated(win, application)
        truncation = win.document.derived.truncation
        assert truncation is not None and truncation['plan'].truncated
        assert win.actions_map['show_truncations'].isEnabled()
        win.actions_map['show_truncations'].trigger()
        settle(win, application, lambda: win._truncation_window is not None)
        view = win._truncation_window
        assert [(r['reason'], round(r['volume_mm3'], 3)) for r in view.records] == [('threshold', 1.2)]
        assert 'truncation:threshold' in view.scene.actors
        assert win.document.derived.validation.checks['raster_connectivity'] == 'pass'
        assert view.original_opacity() == pytest.approx(0.25)
    finally:
        if win._truncation_window is not None:
            win._truncation_window.close()
        win.close()
