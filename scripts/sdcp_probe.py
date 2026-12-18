#!/usr/bin/env python3
"""Probe an SDCP printer.  Read-only by default.

  sdcp_probe.py HOST                 discovery, status, attributes, storage, file list, history
  sdcp_probe.py HOST --allow-write   also: upload a tiny test file (name prefix voxelmill-test-),
                                     list it, delete it, and toggle video and time-lapse, restoring both

This script has no code path that starts, pauses, stops or resumes a print or
moves anything: it only uses SDCPPrinterAdapter methods that are read-only or
write test files, and it never calls start(), pause(), resume() or cancel().
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from voxelmill.printer import SDCPPrinterAdapter, discover_report  # noqa: E402

TEST_PREFIX = 'voxelmill-test-'


def step(results: dict, name: str, function):
    try:
        results[name] = {'ok': True, 'value': function()}
    except Exception as error:  # a probe reports every failure, it does not stop on the first
        results[name] = {'ok': False, 'error': f'{type(error).__name__}: {error}'}
    print(f'{name}: {"ok" if results[name]["ok"] else results[name]["error"]}', file=sys.stderr)
    return results[name].get('value')


def write_checks(adapter: SDCPPrinterAdapter, results: dict) -> None:
    status = (adapter.status(refresh=True).get('Status') or {})
    timelapse_before = status.get('TimeLapseStatus')
    streams_before = ((adapter.attributes or {}).get('Attributes') or {}).get('NumberOfVideoStreamConnected')
    name = f'{TEST_PREFIX}{uuid.uuid4().hex[:8]}.goo'
    with tempfile.TemporaryDirectory() as folder:
        local = Path(folder) / name
        local.write_bytes(b'voxelmill probe test file, not a real slice\n' * 16)
        uploaded = step(results, 'upload', lambda: adapter.upload(local, check=True, on_conflict='error'))
    if uploaded:
        step(results, 'list_after_upload', lambda: [f['path'] for f in adapter.list_files('/local/')
                                                    if f['basename'] == uploaded])
        step(results, 'delete', lambda: adapter.delete(f'/local/{uploaded}'))
        step(results, 'list_after_delete', lambda: [f['path'] for f in adapter.list_files('/local/')
                                                    if f['basename'] == uploaded])
    if streams_before is not None and (adapter.attributes or {}).get('Attributes', {}).get('CameraStatus'):
        step(results, 'video_on', lambda: adapter.set_video(True))
        step(results, 'video_off', lambda: adapter.set_video(False))
    if timelapse_before in (0, 1):
        step(results, 'timelapse_toggle', lambda: adapter.set_timelapse(not timelapse_before))
        step(results, 'timelapse_restore', lambda: adapter.set_timelapse(bool(timelapse_before)))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('host')
    parser.add_argument('--allow-write', action='store_true',
                        help='upload/list/delete a small test file and toggle video and time-lapse (restored)')
    parser.add_argument('--ws-port', type=int, default=3030)
    parser.add_argument('--discovery-port', type=int, default=3000)
    parser.add_argument('--timeout', type=float, default=5.0)
    args = parser.parse_args(argv)

    results: dict = {}
    step(results, 'discovery', lambda: discover_report(
        hosts=[args.host], broadcast=False, port=args.discovery_port, timeout=2.0).to_dict())
    adapter = SDCPPrinterAdapter(args.host, request_timeout=args.timeout, ws_port=args.ws_port,
                                 discovery_port=args.discovery_port)
    try:
        if step(results, 'connect', lambda: bool(adapter.connect())):
            step(results, 'information', adapter.information)
            step(results, 'storage', adapter.storage)
            step(results, 'files', lambda: [f['path'] for f in adapter.list_files('/local/')])
            step(results, 'history_ids', adapter.history_ids)
            step(results, 'download_supported', adapter.download_supported)
            if args.allow_write:
                write_checks(adapter, results)
    finally:
        adapter.close()
    json.dump(results, sys.stdout, indent=2, default=str)
    sys.stdout.write('\n')
    return 0 if all(r['ok'] for r in results.values()) else 1


if __name__ == '__main__':
    raise SystemExit(main())
