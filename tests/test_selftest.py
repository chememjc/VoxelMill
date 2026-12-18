"""The hidden ``selftest`` command CI runs against every frozen bundle."""
import json
import subprocess
import sys

import pytest

_native = pytest.importorskip('voxelmill._native')
if not hasattr(_native, 'net_sim'):
    pytest.skip('extension built without the printer simulator', allow_module_level=True)

from voxelmill import selftest  # noqa: E402


def test_every_check_passes_here_and_is_quick():
    report = selftest.run()
    failed = {name: c['detail'] for name, c in report['checks'].items() if not c['ok']}
    assert not failed, failed
    assert report['ok'] and set(report['checks']) == set(selftest.CHECKS)
    assert report['seconds'] < 15
    assert 'voxelmill' in report['versions'] and 'net_sim' in report['versions']['native']
    assert not report['checks']['ffmpeg_decode'].get('skipped')


def test_a_failing_check_is_reported_not_raised(monkeypatch):
    def boom():
        raise RuntimeError('nope')
    monkeypatch.setattr(selftest, '_check_sysmem', boom)
    report = selftest.run()
    assert not report['ok'] and 'RuntimeError: nope' in report['checks']['sysmem']['detail']
    assert 'FAIL' in selftest.format_text(report)


def test_missing_ffmpeg_fails_unless_explicitly_allowed(monkeypatch):
    monkeypatch.setattr(selftest, '_ffmpeg_state', lambda: {'available': False, 'reason': 'no libGL'})
    strict = selftest.run()['checks']['ffmpeg_decode']
    assert not strict['ok'] and 'no libGL' in strict['detail']
    relaxed = selftest.run(allow_missing_ffmpeg=True)['checks']['ffmpeg_decode']
    assert relaxed['ok'] and relaxed['skipped'] and 'no libGL' in relaxed['detail']


def test_cli_selftest_json_and_hidden_from_help():
    done = subprocess.run([sys.executable, '-m', 'voxelmill.cli', 'selftest', '--json'],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    assert json.loads(done.stdout)['ok'] is True
    helped = subprocess.run([sys.executable, '-m', 'voxelmill.cli', '--help'],
                            capture_output=True, text=True, timeout=60)
    assert 'selftest' not in helped.stdout
