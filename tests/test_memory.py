"""Memory probe, ledger, budget checks and the crash log."""
import os
import subprocess
import sys
import threading

import pytest

from voxelmill import crashlog, memory
from voxelmill.contracts import ResourceBudget, VoxelMillError

GIB = 1024**3


def _fake(monkeypatch, value):
    monkeypatch.setenv('VOXELMILL_TEST_HOOKS', '1')
    monkeypatch.setenv('VOXELMILL_FAKE_AVAILABLE_BYTES', str(value))


@pytest.mark.skipif(not os.path.exists('/proc/meminfo'), reason='needs /proc')
def test_native_agrees_with_proc():
    from voxelmill import _native
    if not hasattr(_native, 'available_memory'):
        pytest.skip('extension lacks sysmem')
    proc = memory._proc_meminfo()['available']
    native = _native.available_memory()
    assert native > 0
    assert native <= proc + 512 * 1024**2
    info = _native.memory_info()
    assert abs(info['available'] - proc) < 1 * GIB
    assert info['total'] > 0


def test_rss_and_sample():
    assert memory.process_rss() > 0
    s = memory.sample()
    assert s['rss_bytes'] > 0 and s['total_bytes'] > 0 and s['available_bytes'] > 0


def test_ledger_accounting_and_threads():
    led = memory.MemoryLedger()
    with led.reserve(100, 'a'):
        assert led.reserved == 100
        with led.reserve(50, 'b'):
            assert led.reserved == 150
        assert led.reserved == 100
    assert led.reserved == 0
    with pytest.raises(RuntimeError):
        with led.reserve(7, 'c'):
            raise RuntimeError
    assert led.reserved == 0

    def work():
        for _ in range(500):
            with led.reserve(3, 'x'):
                pass
    threads = [threading.Thread(target=work) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert led.reserved == 0


def test_check_budget_branch(monkeypatch):
    _fake(monkeypatch, 1000 * GIB)
    memory.check(int(0.79 * GIB), 'op', 1.0)
    with pytest.raises(VoxelMillError) as err:
        memory.check(int(0.81 * GIB), 'op', 1.0)
    assert err.value.code == 'memory_budget'
    assert 'exceeds working memory budget' in str(err.value)
    d = err.value.details
    assert d['budget_bytes'] == GIB and d['reserved_bytes'] == 0
    assert set(d) >= {'estimated_bytes', 'available_bytes'}


def test_check_reserved_counts(monkeypatch):
    _fake(monkeypatch, 1000 * GIB)
    budget = ResourceBudget(memory_gib=1.0, workers=1)
    with budget.reserve(int(0.5 * GIB), 'first'):
        with pytest.raises(VoxelMillError) as err:
            budget.require(int(0.4 * GIB), 'second')
        assert err.value.details['reserved_bytes'] == int(0.5 * GIB)
    budget.require(int(0.4 * GIB), 'second')


def test_check_free_branch(monkeypatch):
    _fake(monkeypatch, GIB)
    memory.check(int(0.85 * GIB), 'op', 32.0)
    with pytest.raises(VoxelMillError) as err:
        memory.check(int(0.95 * GIB), 'op', 32.0)
    assert err.value.code == 'memory_budget'
    assert err.value.details['available_bytes'] == GIB


def test_child_limit_floor(monkeypatch):
    _fake(monkeypatch, 1024**2)
    assert memory.child_limit_bytes(32.0) == memory.CHILD_FLOOR_BYTES
    _fake(monkeypatch, 100 * GIB)
    assert memory.child_limit_bytes(1.0) == int(0.8 * GIB)
    _fake(monkeypatch, 2 * GIB)
    assert memory.child_limit_bytes(32.0) == int(1.8 * GIB)


def test_crashlog_install_and_clean_exit(tmp_path):
    code = ('from voxelmill import crashlog; p = crashlog.install("t"); print(p); '
            'assert crashlog.log_path() == p')
    env = dict(os.environ, XDG_CACHE_HOME=str(tmp_path))
    out = subprocess.run([sys.executable, '-c', code], env=env, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert not os.path.exists(out.stdout.strip())  # empty log removed at exit


def test_crashlog_keeps_segv_log(tmp_path, monkeypatch):
    # Not dumpable, so the deliberate crash leaves no apport/coredump report.
    code = ('import ctypes, faulthandler, sys; from voxelmill import crashlog; '
            'sys.platform.startswith("linux") and ctypes.CDLL(None).prctl(4, 0, 0, 0, 0); '
            'crashlog.install("segv"); faulthandler._sigsegv()')
    env = dict(os.environ, XDG_CACHE_HOME=str(tmp_path))
    out = subprocess.run([sys.executable, '-c', code], env=env, capture_output=True, text=True)
    assert out.returncode != 0
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path))
    found = crashlog.previous_crashes()
    assert len(found) == 1 and found[0].name.startswith('segv-')
    assert 'Segmentation fault' in found[0].read_text() or 'Fatal' in found[0].read_text()


@pytest.mark.skipif(not sys.platform.startswith('linux'), reason='prlimit is Linux')
def test_limit_child_memory():
    from voxelmill import _native
    if not hasattr(_native, 'limit_child_memory'):
        pytest.skip('extension lacks sysmem')
    child = subprocess.Popen(['sleep', '30'])
    try:
        cap = 2 * GIB
        assert _native.limit_child_memory(child.pid, cap)
        text = open(f'/proc/{child.pid}/limits').read()
        line = next(x for x in text.splitlines() if x.startswith('Max address space'))
        assert str(cap) in line
        assert _native.process_rss(child.pid) > 0
    finally:
        child.kill()
        child.wait()
