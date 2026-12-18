"""Self-test of a built VoxelMill: the checks a frozen bundle must pass.

``voxelmill selftest [--json]`` (hidden from --help) runs four quick checks and
exits 0 when all pass, 1 otherwise. CI runs it against every frozen bundle so a
missing FFmpeg library, a broken isolated-worker re-exec or an unloadable
native extension fails the release build instead of the user's first run.

Checks never raise: each failure is reported as ``{"ok": false, "detail": ...}``.
"""
from __future__ import annotations

import json
import platform
import sys
import time
from typing import Any, Callable

CHECKS = ('sysmem', 'isolated_worker', 'ffmpeg_decode', 'simulator_connect')


def _timed(fn: Callable[[], str]) -> dict[str, Any]:
    started = time.monotonic()
    try:
        detail = fn()
        ok = True
    except Exception as exc:  # a check must report, never raise
        ok = False
        detail = f'{type(exc).__name__}: {exc}'
    return {'ok': ok, 'seconds': round(time.monotonic() - started, 3), 'detail': detail}


def _check_sysmem() -> str:
    from . import memory
    info = memory.sample()
    for key in ('available_bytes', 'total_bytes', 'rss_bytes'):
        if not info.get(key, 0) > 0:
            raise RuntimeError(f'{key} is {info.get(key)!r}')
    gib = 1024 ** 3
    return (f'available {info["available_bytes"] / gib:.1f} GiB, total {info["total_bytes"] / gib:.1f} GiB, '
            f'rss {info["rss_bytes"] / 1024 ** 2:.0f} MiB')


def _check_isolated_worker() -> str:
    import manifold3d as m
    from . import geomsafe
    a = m.Manifold.cube((10, 10, 10))
    b = m.Manifold.cube((10, 10, 10)).translate((5, 0, 0))
    outcome = geomsafe.safe_union([a, b], isolate='always')
    if outcome.solid is None:
        raise RuntimeError(f'exact union unavailable: {outcome.warning}')
    if outcome.path != 'child':
        raise RuntimeError(f'union ran on path {outcome.path!r}, expected the isolated child')
    volume = float(outcome.solid.volume())
    if abs(volume - 1500.0) > 1e-3:
        raise RuntimeError(f'union volume {volume} != 1500')
    return f'path child, volume {volume:g} mm3'


def _ffmpeg_state() -> dict[str, Any]:
    from . import ffmpeg_locate
    return ffmpeg_locate.ensure_loaded()


def _check_ffmpeg(allow_missing: bool) -> dict[str, Any]:
    def run() -> str:
        probe = _ffmpeg_state()
        if not probe.get('available'):
            reason = probe.get('reason') or 'FFmpeg did not load'
            if allow_missing:
                raise _Skipped(f'FFmpeg unavailable: {reason}')
            raise RuntimeError(f'FFmpeg unavailable: {reason}')
        return _decode_sim_video()
    started = time.monotonic()
    try:
        detail = run()
        result: dict[str, Any] = {'ok': True, 'detail': detail}
    except _Skipped as skip:
        result = {'ok': True, 'skipped': True, 'detail': str(skip)}
    except Exception as exc:
        result = {'ok': False, 'detail': f'{type(exc).__name__}: {exc}'}
    result['seconds'] = round(time.monotonic() - started, 3)
    return result


class _Skipped(Exception):
    pass


def _request_video_url(link: Any, mainboard_id: str) -> str:
    link.send_text(json.dumps({'Id': 'selftest', 'Topic': f'sdcp/request/{mainboard_id}',
                               'Data': {'Cmd': 386, 'Data': {'Enable': 1}, 'RequestID': 'selftest-video',
                                        'MainboardID': mainboard_id, 'TimeStamp': 0, 'From': 0}}))
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        event = link.wait_event(0.25)
        if event and event['type'] == 'text':
            message = json.loads(event['text'])
            if str(message.get('Topic', '')).startswith('sdcp/response/'):
                return message['Data']['Data']['VideoUrl']
    raise RuntimeError('the simulator did not answer Cmd 386')


def _decode_sim_video() -> str:
    from . import ffmpeg_locate
    from ._native import net, net_sim, video
    video.set_sim_video(ffmpeg_locate.sim_video_path())
    sim = net_sim.PrinterSim()
    link = None
    try:
        sim.start()
        link = net.PrinterLink('127.0.0.1', port=sim.ws_port)
        link.connect()
        url = _request_video_url(link, sim.mainboard_id)
        with video.VideoSession(url) as session:
            got = session.wait_frame(6.0)
            if got is None:
                raise RuntimeError(f'no frame decoded; stats {session.stats()}')
            shape = tuple(got[1].shape)
        if shape[:2] != (48, 64):
            raise RuntimeError(f'frame is {shape}, expected 48x64')
        return f'decoded a {shape[1]}x{shape[0]} frame through the simulator'
    finally:
        if link is not None:
            link.close()
        sim.stop()
        video.set_sim_video(b'')


def _check_simulator_connect() -> str:
    from ._native import net, net_sim
    sim = net_sim.PrinterSim()
    link = None
    try:
        sim.start()
        link = net.PrinterLink('127.0.0.1', port=sim.ws_port)
        link.connect()
        # Ask for a status so the check does not depend on the simulator pushing unprompted.
        mb = sim.mainboard_id
        link.send_text(json.dumps({'Id': 'selftest', 'Topic': f'sdcp/request/{mb}',
                                   'Data': {'Cmd': 0, 'Data': {}, 'RequestID': 'selftest-status',
                                            'MainboardID': mb, 'TimeStamp': 0, 'From': 0}}))
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            event = link.wait_event(0.25)
            if event and event['type'] == 'text' and 'status' in str(event.get('topic', '')).lower():
                return f'connected to the simulator and received {event["topic"]}'
        raise RuntimeError('no status message from the simulator within 5 s')
    finally:
        if link is not None:
            link.close()
        sim.stop()


def _versions() -> dict[str, Any]:
    from . import __version__
    out: dict[str, Any] = {'voxelmill': __version__, 'python': platform.python_version(),
                           'platform': platform.platform(), 'frozen': bool(getattr(sys, 'frozen', False))}
    try:
        from . import _native
        out['native'] = sorted(name for name in ('net', 'net_sim', 'video') if hasattr(_native, name))
    except ImportError as exc:
        out['native'] = f'unavailable: {exc}'
    try:
        out['ffmpeg'] = dict(_ffmpeg_state().get('versions') or {})
    except Exception as exc:
        out['ffmpeg'] = f'unavailable: {exc}'
    return out


def run(*, allow_missing_ffmpeg: bool = False) -> dict[str, Any]:
    """Run every check; returns ``{'ok', 'checks', 'versions', 'seconds'}`` and never raises."""
    started = time.monotonic()
    checks = {
        'sysmem': _timed(_check_sysmem),
        'isolated_worker': _timed(_check_isolated_worker),
        'ffmpeg_decode': _check_ffmpeg(allow_missing_ffmpeg),
        'simulator_connect': _timed(_check_simulator_connect),
    }
    try:
        versions = _versions()
    except Exception as exc:
        versions = {'error': f'{type(exc).__name__}: {exc}'}
    return {'ok': all(c['ok'] for c in checks.values()), 'checks': checks, 'versions': versions,
            'seconds': round(time.monotonic() - started, 3)}


def format_text(report: dict[str, Any]) -> str:
    lines = []
    for name, check in report['checks'].items():
        mark = 'SKIP' if check.get('skipped') else 'ok' if check['ok'] else 'FAIL'
        lines.append(f'{mark:>4}  {name:<18} {check["seconds"]:>6.2f}s  {check["detail"]}')
    lines.append(f'{"ok" if report["ok"] else "FAILED"} in {report["seconds"]:.1f}s')
    return '\n'.join(lines)


def main(*, as_json: bool = False, allow_missing_ffmpeg: bool = False) -> int:
    report = run(allow_missing_ffmpeg=allow_missing_ffmpeg)
    print(json.dumps(report, indent=2, default=str) if as_json else format_text(report))
    return 0 if report['ok'] else 1
