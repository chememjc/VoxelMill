"""Crash- and memory-safe booleans: tree union, VMMESH1 worker, isolation and fallback."""
import json
import os
import sys
import threading

import manifold3d as m
import numpy as np
import pytest

from voxelmill import geomsafe, geomworker, isolation
from voxelmill.contracts import Canceled, CancellationToken, VoxelMillError
from voxelmill.geomsafe import safe_boolean, safe_union
from voxelmill.geomworker import (VMMesh, overlap_clusters, read_solids, tree_union, write_solids,
                                  write_vmmesh)
from voxelmill.isolation import classify_exit, run_child
from voxelmill.selfexec import self_command

POSIX = os.name == 'posix'


def _cylinders(count, seed, spread=60.0):
    """Random upright cylinders: some overlap, some stand alone."""
    rng = np.random.default_rng(seed)
    out = []
    for _ in range(count):
        x, y = rng.uniform(0, spread, 2)
        solid = m.Manifold.cylinder(float(rng.uniform(2, 10)), float(rng.uniform(.3, 1.5)), -1, 16)
        out.append(solid.translate((float(x), float(y), float(rng.uniform(0, 3)))))
    return out


def _boxes(count, seed):
    rng = np.random.default_rng(seed)
    out = []
    for _ in range(count):
        size = rng.uniform(.5, 4, 3)
        out.append(m.Manifold.cube(tuple(float(v) for v in size)).translate(
            tuple(float(v) for v in rng.uniform(0, 40, 3))))
    return out


@pytest.fixture
def hooks(monkeypatch):
    """Turn the worker's failure hooks on; returns a setter for the mode."""
    monkeypatch.setenv('VOXELMILL_TEST_HOOKS', '1')

    def crash(mode):
        monkeypatch.setenv('VOXELMILL_TEST_GEOMWORKER_CRASH', mode)
    return crash


@pytest.mark.parametrize('count,make', [(10, _cylinders), (10, _boxes),
                                        (600, _cylinders), (600, _boxes)])
def test_tree_union_matches_batch_boolean_in_volume_and_genus(count, make):
    solids = make(count, seed=count)
    reference = m.Manifold.batch_boolean(solids, m.OpType.Add)
    tree = tree_union(solids, chunk=16)
    assert tree.status() == m.Error.NoError
    assert tree.volume() == pytest.approx(reference.volume(), rel=1e-9)
    assert tree.genus() == reference.genus()
    assert len(tree.decompose()) == len(reference.decompose())


def test_overlap_clusters_join_chains_and_keep_strangers_apart():
    lo = np.array([[0, 0, 0], [0.9, 0, 0], [1.8, 0, 0], [10, 0, 0], [0, 10, 0]], float)
    hi = lo + 1.0
    assert overlap_clusters(lo, hi) == [[0, 1, 2], [3], [4]]
    # Touching faces count as overlap: they may share material.
    assert overlap_clusters(np.array([[0, 0, 0], [1, 0, 0]], float),
                            np.array([[1, 1, 1], [2, 1, 1]], float)) == [[0, 1]]


def test_small_plate_is_byte_identical_to_the_direct_batch_boolean():
    solids = _cylinders(10, seed=3)
    outcome = safe_union(solids)
    assert outcome.path == 'batch'
    direct = m.Manifold.batch_boolean(solids, m.OpType.Add).to_mesh64()
    mine = outcome.solid.to_mesh64()
    np.testing.assert_array_equal(np.asarray(mine.vert_properties), np.asarray(direct.vert_properties))
    np.testing.assert_array_equal(np.asarray(mine.tri_verts), np.asarray(direct.tri_verts))
    a, b = _cylinders(2, seed=4)
    sub = safe_boolean(a, b, 'subtract')
    assert sub.path == 'batch'
    np.testing.assert_array_equal(
        np.asarray(sub.solid.to_mesh64().vert_properties),
        np.asarray(m.Manifold.batch_boolean([a, b], m.OpType.Subtract).to_mesh64().vert_properties))


def test_large_plate_takes_the_tree_or_the_child_per_policy():
    solids = _cylinders(300, seed=5)
    assert safe_union(solids, isolate='never').path == 'tree'
    assert safe_union(solids).path == 'child'


@pytest.mark.parametrize('dtype', [np.float32, np.float64])
def test_vmmesh_round_trip_is_exact_and_aligned(tmp_path, dtype):
    rng = np.random.default_rng(7)
    meshes = [(rng.normal(size=(n, 3)).astype(dtype),
               rng.integers(0, max(n, 1), size=(t, 3)).astype(np.uint32))
              for n, t in ((5, 3), (0, 0), (17, 40))]
    path = tmp_path / 'a.vmmesh'
    size = write_vmmesh(path, meshes, dtype)
    assert path.stat().st_size == size and size % 64 == 0
    raw = path.read_bytes()
    assert raw[:8] == b'VMMESH1\0'
    assert tuple(np.frombuffer(raw[8:16], dtype='<u4')) == (np.dtype(dtype).itemsize, 4)
    header = np.frombuffer(raw[16:64], dtype='<u8')
    assert tuple(int(x) for x in header[:3]) == (3, 22, 43)
    assert all(int(offset) % 64 == 0 for offset in header[3:6])
    with VMMesh(path) as mapped:
        assert len(mapped.meshes) == 3
        for (v, t), (rv, rt) in zip(meshes, mapped.meshes):
            assert rv.dtype == dtype
            np.testing.assert_array_equal(rv, v)
            np.testing.assert_array_equal(rt, t)
    path.write_bytes(raw[:-64])
    with pytest.raises(ValueError, match='truncated'):
        VMMesh(path)


@pytest.mark.parametrize('dtype,rel', [(np.float32, 1e-5), (np.float64, 0)])
def test_solids_survive_the_mesh_file(tmp_path, dtype, rel):
    solids = _cylinders(4, seed=8) + [m.Manifold.sphere(2, 24)]
    write_solids(tmp_path / 's.vmmesh', solids, dtype)
    back = read_solids(tmp_path / 's.vmmesh')
    for before, after in zip(solids, back):
        assert after.status() == m.Error.NoError
        assert after.num_tri() == before.num_tri()
        assert after.volume() == pytest.approx(before.volume(), rel=rel)


def test_worker_round_trip_matches_the_in_process_union():
    solids = _cylinders(40, seed=9)
    outcome = safe_union(solids, isolate='always')
    assert outcome.path == 'child' and outcome.child['status'] == 'ok'
    reference = m.Manifold.batch_boolean(solids, m.OpType.Add)
    assert outcome.solid.volume() == pytest.approx(reference.volume(), rel=1e-9)
    assert outcome.solid.genus() == reference.genus()
    # float64 exchange: the child's union is the in-process tree union.
    tree = tree_union(solids)
    assert outcome.solid.num_tri() == tree.num_tri()
    np.testing.assert_array_equal(np.asarray(outcome.solid.to_mesh64().vert_properties),
                                  np.asarray(tree.to_mesh64().vert_properties))
    a, b = m.Manifold.cube((4, 4, 4)), m.Manifold.cube((2, 2, 8)).translate((1, 1, -2))
    sub = safe_boolean(a, b, 'subtract', isolate='always')
    assert sub.path == 'child'
    assert sub.solid.volume() == pytest.approx(64 - 16, rel=1e-6)


@pytest.mark.skipif(not POSIX, reason='POSIX signal names')
def test_injected_crash_is_a_native_crash_and_falls_back_to_raster(hooks):
    hooks('segv')
    solids = _cylinders(20, seed=10)
    outcome = safe_union(solids, isolate='always')
    assert outcome.solid is None and outcome.fallback
    warning = outcome.warning
    assert warning['code'] == 'exact_union_unavailable'
    assert warning['reason'] == 'native_crash' and warning['signal'] == 'SIGSEGV'
    assert 'Fatal Python error' in warning['log_tail']
    assert warning['peak_rss_bytes'] >= 0
    # The parent is alive and still does booleans.
    assert m.Manifold.batch_boolean(solids, m.OpType.Add).volume() > 0


def test_assembly_falls_back_to_the_raster_union_when_the_worker_crashes(hooks):
    from voxelmill.assembly import assemble, prepare_model
    from voxelmill.config import resolve_settings
    from voxelmill import geometry
    hooks('segv')
    s = resolve_settings(overrides={'assembly': {'isolate_booleans': 'always'}})
    cube = m.Manifold.cube((10, 10, 4)).translate((0, 0, 5))
    model = prepare_model(geometry.manifold_triangles(cube).astype(np.float32), s)
    pillars = [m.Manifold.cylinder(5, .5, .5, 12).translate((2 + 2 * k, 5, 0)) for k in range(4)]
    union = assemble(model, pillars, None)
    assert union.solid is None and union.report['union'] == 'raster'
    found = [f for f in union.report['exact_union_blocked_by']
             if f['code'] == 'exact_union_unavailable']
    assert found and found[0]['reason'] == 'native_crash'
    assert 'worker crashed' in union.diagnostics()[0].message
    strict = resolve_settings(overrides={'assembly': {'isolate_booleans': 'always', 'union': 'exact'}})
    model = prepare_model(geometry.manifold_triangles(cube).astype(np.float32), strict)
    with pytest.raises(VoxelMillError) as error:
        assemble(model, pillars, None)
    assert error.value.code == 'exact_union_unavailable'


def test_exact_policy_raises_instead_of_falling_back(hooks):
    hooks('abort')
    with pytest.raises(VoxelMillError) as error:
        safe_union(_cylinders(5, seed=11), isolate='always', union='exact')
    assert error.value.code == 'exact_union_unavailable'
    assert error.value.details['reason'] == 'native_crash'
    assert error.value.details['findings'][0]['code'] == 'exact_union_unavailable'


def test_memory_error_in_the_worker_is_a_memory_budget_failure(hooks):
    hooks('memoryerror')
    outcome = safe_union(_cylinders(5, seed=12), isolate='always')
    assert outcome.solid is None and outcome.warning['reason'] == 'memory_budget'


def test_a_reservation_that_does_not_fit_never_starts_the_child(hooks, monkeypatch):
    monkeypatch.setenv('VOXELMILL_FAKE_AVAILABLE_BYTES', str(64 * 1024**2))
    outcome = safe_union(_cylinders(5, seed=13), isolate='always')
    assert outcome.solid is None and outcome.warning['reason'] == 'memory_budget'
    assert outcome.child['status'] == 'not_started'


def _job(tmp_path, solids, op='union'):
    write_solids(tmp_path / 'inputs.vmmesh', solids)
    (tmp_path / 'job.json').write_text(json.dumps({
        'format': 1, 'op': op, 'inputs': 'inputs.vmmesh', 'output': 'output.vmmesh'}))
    return ['--geomworker', str(tmp_path)]


def test_watchdog_kills_a_child_past_its_rss_limit(hooks, tmp_path):
    hooks('oom')
    args = _job(tmp_path, _cylinders(3, seed=14))
    result = run_child(args, tmp_path, memory_limit_bytes=8 * 1024**3,
                       rss_limit_bytes=400 * 1024**2, hard_limit=False, timeout=60)
    assert result.status == 'memory_budget'
    assert result.details['watchdog'] == 'rss'
    assert result.peak_rss_bytes > 400 * 1024**2
    assert not (tmp_path / 'output.vmmesh').exists()


def test_watchdog_stops_the_child_when_free_memory_runs_low(hooks, tmp_path, monkeypatch):
    hooks('hang')
    args = _job(tmp_path, _cylinders(3, seed=15))
    monkeypatch.setenv('VOXELMILL_FAKE_AVAILABLE_BYTES', str(100 * 1024**2))
    result = run_child(args, tmp_path, memory_limit_bytes=8 * 1024**3,
                       floor_bytes=256 * 1024**2, hard_limit=False, timeout=60)
    assert result.status == 'memory_budget' and result.details['watchdog'] == 'free_memory'


@pytest.mark.skipif(not sys.platform.startswith('linux'), reason='address-space cap is Linux')
def test_hard_cap_turns_runaway_growth_into_memory_budget(hooks, tmp_path):
    hooks('oom')
    args = _job(tmp_path, _cylinders(3, seed=16))
    cap = isolation.address_space_headroom() + 1024**3
    result = run_child(args, tmp_path, memory_limit_bytes=cap,
                       rss_limit_bytes=64 * 1024**3, timeout=60)
    assert result.hard_limit_applied
    assert result.status == 'memory_budget'


def test_cancel_kills_the_child(hooks, tmp_path):
    hooks('hang')
    args = _job(tmp_path, _cylinders(3, seed=17))
    token = CancellationToken()
    timer = threading.Timer(1.0, token.cancel)
    timer.start()
    try:
        with pytest.raises(Canceled):
            run_child(args, tmp_path, memory_limit_bytes=8 * 1024**3, hard_limit=False,
                      cancel=token, timeout=60)
    finally:
        timer.cancel()
    pid = int((tmp_path / 'worker.pid').read_text())
    if POSIX:
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


def test_cancel_reaches_safe_union(hooks):
    hooks('hang')
    token = CancellationToken()
    timer = threading.Timer(0.5, token.cancel)
    timer.start()
    try:
        with pytest.raises(Canceled):
            safe_union(_cylinders(5, seed=18), isolate='always', cancel=token)
    finally:
        timer.cancel()


@pytest.mark.parametrize('code,tail,status,name', [
    (0, '', 'ok', None),
    (-11, '', 'native_crash', 'SIGSEGV'),
    (-6, '', 'native_crash', 'SIGABRT'),
    (-9, '', 'memory_budget', 'SIGKILL'),
    (-15, '', 'killed', 'SIGTERM'),
    (0xC0000005, '', 'native_crash', 'EXCEPTION_ACCESS_VIOLATION'),
    (-1073741819, '', 'native_crash', 'EXCEPTION_ACCESS_VIOLATION'),
    (0xC0000017, '', 'memory_budget', 'STATUS_NO_MEMORY'),
    (0xC000012D, '', 'memory_budget', 'STATUS_COMMITMENT_LIMIT'),
    (3, 'x\nVOXELMILL_WORKER_MEMORYERROR\n', 'memory_budget', None),
    (1, 'Traceback ...\nValueError: nope', 'worker_error', None),
])
def test_classify_exit(code, tail, status, name):
    if not POSIX and code < 0 and code > -64:
        pytest.skip('POSIX signals')
    got_status, got_name, _ = classify_exit(code, tail)
    assert (got_status, got_name) == (status, name)


def test_classify_exit_prefers_the_parents_reason():
    assert classify_exit(-9, '', 'memory')[0] == 'memory_budget'
    assert classify_exit(-9, '', 'timeout')[0] == 'timeout'


def test_self_command(monkeypatch):
    assert self_command() == [sys.executable, '-m', 'voxelmill']
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    assert self_command() == [sys.executable]


def test_invalid_isolation_policy_is_refused():
    with pytest.raises(VoxelMillError):
        safe_union(_cylinders(2, seed=19), isolate='sometimes')


def test_module_constants_follow_the_plan():
    assert geomsafe.SMALL_SOLIDS == 256 and geomsafe.SMALL_FACES == 200_000
    assert geomworker.DEFAULT_CHUNK == 64
    assert isolation.POLL_SECONDS == 0.1
