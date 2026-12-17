"""Budget fixes and limits: worker halving, bytes per voxel, CLI checkpoints and crash logs."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import manifold3d as m
import numpy as np
import pytest

from voxelmill import cli, hollow, memory, repair
from voxelmill.config import resolve_settings
from voxelmill.contracts import Layer, ResourceBudget, VoxelMillError
from voxelmill.geometry import manifold_triangles
from voxelmill.raster import RasterGrid
from voxelmill.validation import analyze_layers


def _layers(count=12):
    rng = np.random.default_rng(7)
    layers = []
    for i in range(count):
        mask = np.zeros((40, 40), np.uint8)
        mask[4:36, 4:36] = 1
        mask[rng.integers(8, 30), rng.integers(8, 30)] = 0
        if i % 4 == 2:
            mask[10:20, 10:20] = 0
        layers.append(Layer(i, (i + 0.5) * 0.05, mask))
    return layers


def _analyze(workers):
    settings = resolve_settings()
    return analyze_layers(_layers(), RasterGrid(40, 40, 0, 0, 1., 1.), settings,
                          budget=ResourceBudget(memory_gib=4.0, workers=workers))


def _comparable(report):
    data = report.to_dict()
    for key in ('seconds', 'analysis_workers', 'analysis_workers_reduced'):
        data['metrics'].pop(key, None)
    return json.dumps(data, sort_keys=True, default=str)


def test_memory_error_halves_workers_and_results_are_identical(monkeypatch):
    baseline = _analyze(4)
    assert 'analysis_workers_reduced' not in baseline.metrics
    monkeypatch.setenv('VOXELMILL_TEST_HOOKS', '1')
    monkeypatch.setenv('VOXELMILL_FAIL_ANALYSIS_MEMORY', '2')
    reduced = _analyze(4)
    assert reduced.metrics['analysis_workers_reduced'] == 2
    assert _comparable(reduced) == _comparable(baseline)


def test_memory_error_at_one_worker_is_memory_budget(monkeypatch):
    monkeypatch.setenv('VOXELMILL_TEST_HOOKS', '1')
    monkeypatch.setenv('VOXELMILL_FAIL_ANALYSIS_MEMORY', '1000')
    with pytest.raises(VoxelMillError) as error:
        _analyze(1)
    assert error.value.code == 'memory_budget'
    with pytest.raises(VoxelMillError) as error:  # 4 -> 2 -> 1 -> give up
        _analyze(4)
    assert error.value.code == 'memory_budget'


def test_hook_is_ignored_without_test_hooks(monkeypatch):
    monkeypatch.delenv('VOXELMILL_TEST_HOOKS', raising=False)
    monkeypatch.setenv('VOXELMILL_FAIL_ANALYSIS_MEMORY', '1000')
    assert 'analysis_workers_reduced' not in _analyze(2).metrics


def test_bytes_per_voxel_constants_are_realistic():
    assert hollow.HOLLOW_BYTES_PER_VOXEL >= 20
    assert repair.REPAIR_BYTES_PER_VOXEL >= 20


def test_tiny_budget_refuses_hollow_and_repair_grids_a_byte_estimate_would_allow():
    bounds = [[0, 0, 0], [100, 100, 100]]
    budget = ResourceBudget(memory_gib=0.25)
    ceiling = budget.memory_gib * 1024**3 * hollow.MAX_VOXEL_BYTES_FRACTION
    dims, voxels = repair._grid_bytes(bounds, 0.5)
    assert voxels < ceiling < voxels * hollow.HOLLOW_BYTES_PER_VOXEL  # one byte per voxel would pass
    settings = resolve_settings(overrides={'hollow': {'voxel_size_mm': 0.5},
                                           'repair': {'aggressiveness': 'aggressive',
                                                      'voxel_size_mm': 0.5}})
    with pytest.raises(VoxelMillError) as error:
        hollow.choose_hollow_voxel_size(bounds, settings, budget)
    assert error.value.code == 'hollow_budget'
    with pytest.raises(VoxelMillError) as error:
        repair.choose_voxel_size(bounds, settings, budget)
    assert error.value.code == 'repair_budget'


def test_voxelize_requires_bytes_per_voxel(monkeypatch):
    seen = []
    budget = ResourceBudget(memory_gib=1.0)
    monkeypatch.setattr(budget, 'require', lambda nbytes, op: seen.append(nbytes) or (_ for _ in ()).throw(
        VoxelMillError('memory_budget', op)))
    tri = manifold_triangles(m.Manifold.cube([4, 4, 4])).astype(np.float32)
    bounds = [[0, 0, 0], [4, 4, 4]]
    with pytest.raises(VoxelMillError):
        hollow._voxelize(tri, bounds, 0.5, __import__('voxelmill.contracts').contracts.CancellationToken(),
                         lambda *a: None, budget)
    _, dims = repair._grid(bounds, 0.5)
    assert seen[0] >= int(np.prod(dims + 2)) * hollow.HOLLOW_BYTES_PER_VOXEL


def test_hollow_reserves_its_arrays_in_the_ledger_and_releases_them(monkeypatch):
    seen = []
    real = hollow.wall_thickness_field

    def spy(*args, **kwargs):
        seen.append(memory.ledger().reserved)
        return real(*args, **kwargs)
    monkeypatch.setattr(hollow, 'wall_thickness_field', spy)
    settings = resolve_settings(overrides={
        'hollow': {'enabled': True, 'wall_thickness_mm': 1.5, 'voxel_size_mm': 0.5,
                   'infill': 'none', 'min_wall_thickness_mm': 1.0},
        'resources': {'memory_gib': 1.0}})
    tri = manifold_triangles(m.Manifold.cube([10, 10, 10], True)).astype(np.float32)
    before = memory.ledger().reserved
    hollow.hollow_mesh(tri, settings, add_holes=False, force=True)
    assert seen and min(seen) > before
    assert memory.ledger().reserved == before


# --- CLI ---------------------------------------------------------------------

class _Report:
    passed = True
    metrics = {}

    def to_dict(self):
        return {'passed': True}


def test_checkpoint_precedes_an_injected_failure_and_is_atomic(tmp_path, monkeypatch):
    import voxelmill.pipeline as pipeline
    report_path = tmp_path / 'r.json'
    partial = Path(str(report_path) + '.partial.json')
    during = {}

    def boom(*args, **kwargs):
        during['text'] = partial.read_text()  # complete, parseable JSON before the stage runs
        assert not Path(str(partial) + '.tmp').exists()
        raise VoxelMillError('injected', 'boom')

    monkeypatch.setattr(pipeline, 'validate_stl', boom)
    assert cli.main(['validate', str(tmp_path / 'x.stl'), '--report', str(report_path)]) == 3
    assert json.loads(during['text'])['stage'] == 'validate_stl'
    left = json.loads(partial.read_text())
    assert left['status'] == 'failed' and left['error']['code'] == 'injected'
    assert not report_path.exists()
    assert not Path(str(partial) + '.tmp').exists()


def test_checkpoint_is_replaced_by_the_final_report(tmp_path, monkeypatch):
    import voxelmill.pipeline as pipeline
    monkeypatch.setattr(pipeline, 'validate_stl', lambda *a, **k: _Report())
    report_path = tmp_path / 'r.json'
    assert cli.main(['validate', str(tmp_path / 'x.stl'), '--report', str(report_path)]) == 0
    assert json.loads(report_path.read_text())['command'] == 'validate'
    assert not Path(str(report_path) + '.partial.json').exists()


def test_checkpoint_callback_reaches_entry_points_that_accept_it(tmp_path, monkeypatch):
    import voxelmill.pipeline as pipeline
    got = {}

    def validate_stl(source, settings, *, checkpoint=None, **kwargs):
        got['checkpoint'] = checkpoint
        return _Report()

    monkeypatch.setattr(pipeline, 'validate_stl', validate_stl)
    cli.main(['validate', 'x.stl', '--report', str(tmp_path / 'r.json')])
    assert callable(got['checkpoint'])


def _run_cli(tmp_path, code):
    env = dict(os.environ, XDG_CACHE_HOME=str(tmp_path / 'cache'))
    return subprocess.run([sys.executable, '-c', code], env=env, capture_output=True, text=True,
                          timeout=120)


def test_cli_installs_the_crash_log_and_announces_an_earlier_crash(tmp_path):
    code = ("from voxelmill import cli, crashlog\n"
            "rc = cli.main(['completion', 'bash'])\n"
            "import sys; sys.stderr.write('LOG=%s\\n' % crashlog.log_path())\n")
    first = _run_cli(tmp_path, code)
    assert first.returncode == 0, first.stderr
    line = [x for x in first.stderr.splitlines() if x.startswith('LOG=')][0]
    assert '/voxelmill-faults/cli-' in line
    assert not Path(line[4:]).exists()  # clean exit removed the empty log
    faults = tmp_path / 'cache' / 'voxelmill' / 'voxelmill-faults'
    crashed = faults / 'cli-99999-20260101-000000.log'
    crashed.write_text('Fatal Python error: Segmentation fault\n')
    second = _run_cli(tmp_path, code)
    assert str(crashed) in second.stderr
    third = _run_cli(tmp_path, code)
    assert str(crashed) not in third.stderr  # announced once


def test_native_crash_prints_the_crash_log_path(tmp_path, monkeypatch, capsys):
    log = tmp_path / 'child.log'
    monkeypatch.setattr(cli, 'cmd_completion', lambda args: (_ for _ in ()).throw(
        VoxelMillError('native_crash', 'child died', {'crash_log': str(log)})))
    parser = cli.build_parser()
    args = parser.parse_args(['completion', 'bash'])
    args.func = cli.cmd_completion
    monkeypatch.setattr(cli.argparse.ArgumentParser, 'parse_args', lambda self, argv=None: args)
    assert cli.main(['completion', 'bash']) == 3
    assert f'crash log: {log}' in capsys.readouterr().err
