"""ProcessJobRunner: jobs in a spawned child that cannot take the editor down."""
import os
import time

import pytest

pytest.importorskip('PySide6')

from voxelmill.gui.jobs import ProcessJobRunner  # noqa: E402


@pytest.fixture(autouse=True)
def hooks(monkeypatch, tmp_path):
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    monkeypatch.setenv('VOXELMILL_TEST_HOOKS', '1')


def run_one(application, runner, mode, timeout=60, **payload):
    results = []
    runner.completed.connect(results.append)
    runner.stale.connect(results.append)
    runner.submit('job', 'test', {'mode': mode, **payload})
    deadline = time.monotonic() + timeout
    while not results and time.monotonic() < deadline:
        application.processEvents()
        time.sleep(0.01)
    assert results, 'job did not report'
    return results[0]


def test_success_and_progress(application):
    runner = ProcessJobRunner()
    progress = []
    runner.progress.connect(lambda label, done, total: progress.append(label))
    result = run_one(application, runner, 'echo', value={'a': [1, 2]})
    assert result.ok and result.value == {'a': [1, 2]}
    assert not runner.busy and not runner._timer.isActive()  # no idle timer
    assert progress == [] or progress[0].startswith('job:')


def test_error_keeps_voxelmill_error_shape(application):
    result = run_one(application, ProcessJobRunner(), 'error')
    assert result.error['code'] == 'test_error' and result.error['details'] == {'k': 1}
    assert 'Traceback' in result.traceback


def test_crash_becomes_native_crash_and_editor_lives(application):
    pid = os.getpid()
    result = run_one(application, ProcessJobRunner(), 'segv')
    assert os.getpid() == pid
    assert result.error['code'] == 'native_crash'
    assert result.error['details']['signal'] == 'SIGSEGV'
    assert 'gui-job-' in result.error['details']['crash_log']


def test_watchdog_memory_limit_becomes_memory_budget(application, monkeypatch):
    from voxelmill import memory
    monkeypatch.setattr(memory, 'child_limit_bytes', lambda gib: 400 * 1024**2)
    result = run_one(application, ProcessJobRunner(), 'oom')
    assert result.error['code'] == 'memory_budget'
    assert result.error['details']['memory_limit_bytes'] == 400 * 1024**2


def test_cancel_kills_child(application):
    runner = ProcessJobRunner()
    results = []
    runner.completed.connect(results.append)
    runner.submit('job', 'test', {'mode': 'sleep', 'seconds': 60})
    job = runner._jobs['job']
    pid = job.process.pid
    runner.cancel('job')
    assert runner.wait(10000)
    application.processEvents()
    assert results and results[0].canceled
    with pytest.raises(ProcessLookupError):
        for _ in range(100):
            os.kill(pid, 0)  # a reaped child is gone
            time.sleep(0.05)
    assert not runner._timer.isActive()


def test_invalidate_reports_stale(application):
    runner = ProcessJobRunner()
    stale = []
    runner.stale.connect(stale.append)
    runner.submit('job', 'test', {'mode': 'sleep', 'seconds': 60})
    runner.invalidate()
    assert runner.wait(10000)
    assert stale and stale[0].canceled


def test_same_name_replacement_reports_only_latest(application):
    runner = ProcessJobRunner()
    results = []
    runner.completed.connect(results.append)
    runner.submit('job', 'test', {'mode': 'sleep', 'seconds': 60})
    runner.submit('job', 'test', {'mode': 'echo', 'value': 2})
    assert runner.wait(60000)
    assert [r.value for r in results] == [2]


def test_verify_target_runs_in_child(application, tmp_path):
    from voxelmill.config import resolve_settings
    runner = ProcessJobRunner()
    results = []
    runner.completed.connect(results.append)
    runner.submit('inspect', 'inspect', {'path': str(tmp_path / 'missing.stl'),
                                         'settings': resolve_settings()})
    assert runner.wait(60000)
    application.processEvents()
    assert results[0].error is not None  # a missing file is a normal error, not a crash
    assert results[0].error['code'] != 'native_crash'


# ---- window: drawing supports, crash notice, goo through a child -----------

def _small_settings():
    from voxelmill.config import resolve_settings
    return resolve_settings(overrides={
        'process': {'layer_height_mm': 0.2},
        'printer': {'pixels': [1000, 800], 'pixel_pitch_mm': [0.1, 0.1],
                    'build_mm': [100., 80., 165.]},
        'resources': {'workers': 2}})


def test_window_draws_supports_without_any_boolean(application, monkeypatch):
    pytest.importorskip('vtkmodules')
    from types import SimpleNamespace
    import manifold3d as m
    from voxelmill.gui.window import MainWindow

    def refuse(*args, **kwargs):
        raise AssertionError('drawing supports must not run a boolean')

    monkeypatch.setattr(m.Manifold, 'batch_boolean', staticmethod(refuse))
    window = MainWindow(_small_settings(), None, headless=True)
    drawn = {}
    window.scene = SimpleNamespace(
        set_mesh=lambda role, tris, *a, **k: drawn.__setitem__(role, tris),
        set_contacts=lambda *a, **k: None)
    for name in ('_set_tips', '_refresh_anchor_overlay', '_set_contact_list',
                 '_apply_role_visibility', '_assemble'):
        monkeypatch.setattr(window, name, lambda *a, **k: None)
    solids = [m.Manifold.cube((2, 2, 2)), m.Manifold.cube((2, 2, 2)).translate((1, 0, 0))]
    plan = SimpleNamespace(solids=solids, metrics={'contacts_routed': 1, 'contacts_failed': 0})
    window._finish_supports({'field': None, 'plan': plan, 'raft': None, 'contacts': []})
    assert drawn['supports'].shape == (24, 3, 3)  # two overlapping cubes, unfused
    assert drawn['raft'] is None


def test_crash_notice_for_leftover_log_is_non_modal_and_once(application, tmp_path, monkeypatch):
    pytest.importorskip('vtkmodules')
    from voxelmill import crashlog
    from voxelmill.gui.window import MainWindow
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    folder = crashlog.faults_dir()
    folder.mkdir(parents=True)
    (folder / 'gui-1-20260101-000000.log').write_text('Fatal Python error: Segmentation fault\n')
    window = MainWindow(_small_settings(), None, headless=True)
    box = window.announce_previous_crashes()
    assert box is not None and not box.isModal() and box.isVisible()
    labels = {b.text() for b in box.buttons()}
    assert {'Open folder', 'Dismiss'} <= labels
    box.close()
    assert window.announce_previous_crashes() is None  # the marker was touched


def test_crash_notice_suppressed_when_no_wizard(application, tmp_path, monkeypatch):
    pytest.importorskip('vtkmodules')
    from voxelmill import crashlog
    from voxelmill.gui.window import MainWindow
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    monkeypatch.setenv('VOXELMILL_NO_WIZARD', '1')
    folder = crashlog.faults_dir()
    folder.mkdir(parents=True)
    (folder / 'cli-1-20260101-000000.log').write_text('x\n')
    window = MainWindow(_small_settings(), None, headless=False)
    window.complete_startup()
    assert window._crash_notice is None
    window.close()


def test_window_verify_runs_in_a_child_process(application, tmp_path):
    pytest.importorskip('vtkmodules')
    from voxelmill.gui.window import MainWindow
    window = MainWindow(_small_settings(), None, headless=True)
    window.verify_goo(tmp_path / 'missing.goo')
    assert window.proc_jobs.busy and not window.jobs.busy
    assert window.proc_jobs.wait(60000)
    application.processEvents()
    assert window.last_error is not None


def test_export_goo_runs_in_child_and_verifies(application, tmp_path, monkeypatch):
    pytest.importorskip('vtkmodules')
    import manifold3d as m
    from PySide6 import QtCore
    from voxelmill.geometry import manifold_triangles
    from voxelmill.gui.window import MainWindow
    from voxelmill.mesh import write_stl
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'cfg'))
    source = tmp_path / 'sphere.stl'
    write_stl(source, manifold_triangles(m.Manifold.sphere(6, 48)))
    window = MainWindow(_small_settings(), source, headless=True)

    def settle(predicate, limit=60000):
        clock = QtCore.QElapsedTimer()
        clock.start()
        while clock.elapsed() < limit:
            application.processEvents()
            assert not window.last_error, window.last_error
            if predicate():
                return
            window.jobs.wait(50)
        raise AssertionError('condition was not reached')

    settle(lambda: window.document.derived.union is not None)
    target = tmp_path / 'out.goo'
    window.allow_unresolved = True
    window.export(target, format_name='goo')
    settle(lambda: target.exists() and not window.proc_jobs.busy and not window.jobs.busy)
    assert target.stat().st_size > 0
    window.verify_goo(target)
    settle(lambda: not window.proc_jobs.busy)
    window.close()
