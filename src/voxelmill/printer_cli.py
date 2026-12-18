"""``voxelmill printer ...`` -- discover, inspect and control an SDCP resin printer.

Nothing here polls: ``status --watch`` prints the updates the printer pushes.
Commands that start, stop or delete need ``--yes``; connecting, watching and
closing never send a print command.

Hooking into the main CLI::

    from . import printer_cli
    printer_cli.add_parser(sub)        # sub = parser.add_subparsers(...)
    # printer_cli sets func=printer_cli.run, so main() needs nothing else.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Callable

from .printer import (
    Discovery, PrinterDisconnected, PrinterError, SDCPPrinterAdapter, discover_report,
    safe_destination,
)
from .printer_store import PrinterStore, SavedPrinter

#: Seconds a single printer request may take before the command fails.
DEFAULT_TIMEOUT = 5.0


def _common() -> argparse.ArgumentParser:
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument('--host', help='printer IP address or name (skips saved printers; the MainboardID is '
                                       'learned by unicast discovery)')
    parent.add_argument('--mainboard-id', help='SDCP MainboardID, to skip the discovery lookup')
    parent.add_argument('--printer', help='name of a saved printer (default: the saved default)')
    parent.add_argument('--json', action='store_true', help='machine-readable JSON output')
    parent.add_argument('--timeout', type=float, default=DEFAULT_TIMEOUT, help='request timeout in seconds')
    parent.add_argument('--no-save', action='store_true', help='do not remember printers in printers.json')
    # Test hooks for simulators on loopback; real printers use the defaults.
    parent.add_argument('--ws-port', type=int, default=3030, help=argparse.SUPPRESS)
    parent.add_argument('--discovery-port', type=int, default=3000, help=argparse.SUPPRESS)
    return parent


def add_parser(subparsers: Any) -> argparse.ArgumentParser:
    """Register ``printer`` and its sub-commands on a subparsers object."""
    common = _common()
    printer = subparsers.add_parser('printer', help='discover and control a network resin printer (SDCP)')
    sub = printer.add_subparsers(dest='printer_command', required=True)

    def add(name: str, help_text: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, parents=[common], help=help_text)
        p.set_defaults(func=run)
        return p

    d = add('discover', 'find printers on the network (broadcast, or unicast to --host)')
    d.add_argument('--probe', action='append', default=[], metavar='HOST', help='extra host to ask directly')
    s = add('status', 'show state, job, film use and storage')
    s.add_argument('--watch', action='store_true', help='print pushed updates until interrupted (no polling)')
    s.add_argument('--count', type=int, default=0, help='with --watch, stop after this many updates')
    s.add_argument('--duration', type=float, default=0.0, help='with --watch, stop after this many seconds')
    ls = add('ls', 'list stored files')
    ls.add_argument('path', nargs='?', default='/local/')
    ls.add_argument('--storage', action='store_true', help='also show storage capacity')
    up = add('upload', 'upload a sliced file')
    up.add_argument('file', type=Path)
    up.add_argument('--name', help='name on the printer (default: the file name)')
    up.add_argument('--dir', default='/local', help='destination folder (default /local)')
    up.add_argument('--on-conflict', choices=('error', 'skip', 'overwrite', 'rename'), default='error',
                    help='what to do when the name exists (default: stop with an error)')
    up.add_argument('--no-check', action='store_true', help='skip the printer-side MD5 verification')
    up.add_argument('--chunk-mb', type=float, default=1.0, help='chunk size in MiB (max 1)')
    up.add_argument('--start', action='store_true', help='start printing after the upload (needs --yes)')
    up.add_argument('--yes', action='store_true', help='confirm printing')
    dl = add('download', 'download a stored file (only if the firmware supports it)')
    dl.add_argument('remote')
    dl.add_argument('-o', '--output', type=Path, default=Path('.'))
    rm = add('delete', 'delete stored files')
    rm.add_argument('paths', nargs='+')
    rm.add_argument('--yes', action='store_true', help='confirm deletion')
    st = add('start', 'start printing a stored file')
    st.add_argument('file')
    st.add_argument('--start-layer', type=int, default=0)
    st.add_argument('--yes', action='store_true', help='confirm that the printer may move and print')
    add('pause', 'pause the running print')
    add('resume', 'resume a paused print')
    sp = add('stop', 'stop the running print')
    sp.add_argument('--yes', action='store_true', help='confirm stopping')
    h = add('history', 'print history (cached by task id)')
    h.add_argument('--limit', type=int, default=0, help='newest N entries only')
    h.add_argument('--thumbnails', action='store_true', help='also cache thumbnails')
    h.add_argument('--refresh', action='store_true', help='ignore the cache')
    t = add('timelapse', 'time-lapse switch and videos')
    t.add_argument('action', choices=('on', 'off', 'download'))
    t.add_argument('task', nargs='?', help='task id (for download)')
    t.add_argument('-o', '--output', type=Path, default=Path('.'))
    v = add('video', 'camera stream on/off (prints the RTSP URL)')
    v.add_argument('action', choices=('on', 'off'))
    rn = add('rename', "change the printer's display name")
    rn.add_argument('name')
    mon = add('monitor', 'open the printer window')
    mon.add_argument('--screenshot', metavar='PNG',
                     help='write a PNG of the window after it settles, then close it (works over SSH)')
    mon.add_argument('--screenshot-delay-ms', type=int, default=4000,
                     help='how long to let the window connect and fill in before --screenshot')
    sv = add('saved', 'list or edit saved printers')
    sv.add_argument('--forget', metavar='NAME')
    sv.add_argument('--default', metavar='NAME', dest='make_default')
    return printer


# ----- plumbing -----

def _out(args: argparse.Namespace, data: Any, text: str) -> None:
    if args.json:
        json.dump(data, sys.stdout, indent=2, default=str)
        sys.stdout.write('\n')
    else:
        sys.stdout.write(text.rstrip('\n') + '\n')


def _note(args: argparse.Namespace, text: str) -> None:
    if not args.json:
        sys.stderr.write(text + '\n')


def _need_yes(args: argparse.Namespace, what: str) -> None:
    if not getattr(args, 'yes', False):
        raise PrinterError(f'{what} needs --yes to confirm', 'confirmation_required', {'command': args.printer_command})


def _store(args: argparse.Namespace) -> PrinterStore | None:
    return None if args.no_save else PrinterStore()


def _target(args: argparse.Namespace, store: PrinterStore | None) -> Discovery:
    mainboard = args.mainboard_id or ''
    if args.host:
        found = (store or PrinterStore()).find(args.host)
        mainboard = mainboard or (found.mainboard_id if found and found.host == args.host else '')
        return Discovery('', args.host, '', '', args.host, mainboard)
    reader = store or PrinterStore()
    saved = reader.find(args.printer) if args.printer else reader.default()
    if saved is None:
        raise PrinterError('No printer chosen: pass --host, --printer, or run "voxelmill printer discover" first',
                           'target_required')
    return saved.to_discovery()


class _Connected:
    """Context manager: connect (reads only), remember the printer, close on exit."""

    def __init__(self, args: argparse.Namespace, *, discoverer: Callable[..., Any] | None = None):
        self.args = args
        self.store = _store(args)
        self.adapter = SDCPPrinterAdapter(
            _target(args, self.store), request_timeout=args.timeout, ws_port=args.ws_port,
            discovery_port=args.discovery_port, store=self.store, discoverer=discoverer)

    def __enter__(self) -> SDCPPrinterAdapter:
        self.adapter.connect()
        target = self.adapter.target
        if self.store is not None and target is not None:
            attrs = (self.adapter.attributes or {}).get('Attributes', {})
            self.store.upsert(SavedPrinter(
                str(attrs.get('Name') or target.name), target.host, target.mainboard_id,
                str(attrs.get('MachineName') or target.machine_name),
                str(attrs.get('FirmwareVersion') or target.firmware_version), time.time()))
        return self.adapter

    def __exit__(self, *exc: Any) -> None:
        self.adapter.close()


# ----- command implementations -----

def _cmd_discover(args: argparse.Namespace) -> int:
    hosts = ([args.host] if args.host else []) + list(args.probe)
    report = discover_report(hosts=hosts, broadcast=not args.host, port=args.discovery_port,
                             timeout=max(1.5, args.timeout / 2))
    store = _store(args)
    if store is not None:
        for printer in report.printers:
            store.upsert(printer)
    lines = [f'{p.name}  {p.host}  {p.machine_name}  firmware {p.firmware_version}  id {p.mainboard_id}'
             for p in report.printers]
    _out(args, report.to_dict(), '\n'.join(lines) if lines else report.explain())
    return 0 if report.printers else 1


def _summary(adapter: SDCPPrinterAdapter) -> dict[str, Any]:
    info = adapter.information()
    body, attrs = info['status'], info['attributes']
    pi = body.get('PrintInfo', {}) if isinstance(body.get('PrintInfo'), dict) else {}
    layer, total = pi.get('CurrentLayer'), pi.get('TotalLayer')
    percent = round(layer * 100.0 / total, 1) if isinstance(layer, int) and isinstance(total, int) and total else None
    ticks, ticks_total = pi.get('CurrentTicks'), pi.get('TotalTicks')
    remaining = max(0, ticks_total - ticks) // 1000 if isinstance(ticks, int) and isinstance(ticks_total, int) else None
    return {
        'name': attrs.get('Name'), 'machine': attrs.get('MachineName'), 'firmware': attrs.get('FirmwareVersion'),
        'host': adapter.target.host if adapter.target else None,
        'mainboard_id': adapter.target.mainboard_id if adapter.target else None,
        'machine_status': body.get('CurrentStatus'), 'print_status': pi.get('Status'),
        'file': pi.get('Filename'), 'layer': layer, 'total_layers': total, 'percent': percent,
        'remaining_seconds': remaining, 'task_id': pi.get('TaskId'), 'error_number': pi.get('ErrorNumber'),
        'release_film': info['release_film'], 'uv_led_temp': body.get('TempOfUVLED'),
        'timelapse': body.get('TimeLapseStatus'), 'video_streams': attrs.get('NumberOfVideoStreamConnected'),
        'usb_disk': attrs.get('UsbDiskStatus'),
    }


def _machine_text(codes: Any) -> str:
    from .printer import MACHINE_STATUS_TEXT
    values = codes if isinstance(codes, list) else [codes]
    return ', '.join(MACHINE_STATUS_TEXT.get(v, f'state {v}') for v in values) or 'unknown'


def _print_text(code: Any) -> str:
    from .printer import PRINT_STATUS_TEXT
    return PRINT_STATUS_TEXT.get(code, f'state {code}')


def _summary_text(s: dict[str, Any]) -> str:
    film = s['release_film']
    lines = [f"{s['name']} ({s['machine']}) at {s['host']}, firmware {s['firmware']}",
             f"{_machine_text(s['machine_status'])}; job {_print_text(s['print_status'])}: {s['file'] or '-'}"]
    if s['total_layers']:
        lines.append(f"layer {s['layer']}/{s['total_layers']}"
                     + (f" ({s['percent']}%)" if s['percent'] is not None else '')
                     + (f", {s['remaining_seconds']} s left" if s['remaining_seconds'] is not None else ''))
    lines.append(f"film {film['uses']}/{film['rated_max']} uses")
    return '\n'.join(lines)


def _push_line(event: dict[str, Any]) -> str:
    body = event['message'].get('Status', {})
    pi = body.get('PrintInfo', {}) if isinstance(body.get('PrintInfo'), dict) else {}
    return (f"{_machine_text(body.get('CurrentStatus'))}; job {_print_text(pi.get('Status'))} "
            f"layer {pi.get('CurrentLayer')}/{pi.get('TotalLayer')} {pi.get('Filename') or ''}").strip()


def _cmd_status(args: argparse.Namespace) -> int:
    with _Connected(args) as adapter:
        summary = _summary(adapter)
        _out(args, summary, _summary_text(summary))
        if not args.watch:
            return 0
        deadline = time.monotonic() + args.duration if args.duration > 0 else None
        seen = 0
        try:
            while True:
                wait = None if deadline is None else max(0.0, deadline - time.monotonic())
                if deadline is not None and wait == 0.0:
                    break
                event = adapter.poll_event(timeout=wait)
                if event is None:
                    if deadline is not None:
                        break
                    continue
                kind = event.get('kind')
                if kind == 'disconnect':
                    raise PrinterDisconnected('Printer connection closed while watching')
                if kind not in ('status', 'notice', 'error'):
                    continue
                if args.json:
                    print(json.dumps(event, default=str), flush=True)
                else:
                    print(_push_line(event) if kind == 'status' else f'{kind}: {event["message"]}', flush=True)
                seen += 1
                if args.count and seen >= args.count:
                    break
        except KeyboardInterrupt:
            pass
    return 0


def _cmd_ls(args: argparse.Namespace) -> int:
    with _Connected(args) as adapter:
        files = adapter.list_files(args.path)
        data: dict[str, Any] = {'path': args.path, 'files': files}
        text = '\n'.join(f"{'d' if f['is_dir'] else '-'} {f['path']}" for f in files) or '(empty)'
        if args.storage:
            data['storage'] = adapter.storage()
            for root in data['storage']:
                if root['total_bytes']:
                    text += f"\n{root['name']}: {root['used_bytes']}/{root['total_bytes']} bytes used"
        _out(args, data, text)
    return 0


def _progress_printer(args: argparse.Namespace) -> Callable[[str, int, int], None]:
    last = [0.0]

    def show(stage: str, done: int, total: int) -> None:
        now = time.monotonic()
        if args.json or (now - last[0] < 0.5 and done != total):
            return
        last[0] = now
        sys.stderr.write(f'\r{stage}: {done}/{total or "?"} bytes')
        if done == total:
            sys.stderr.write('\n')
    return show


def _cmd_upload(args: argparse.Namespace) -> int:
    if args.start:
        _need_yes(args, 'Starting a print after upload')
    with _Connected(args) as adapter:
        name = adapter.upload(args.file, progress=_progress_printer(args), check=not args.no_check,
                              chunk_size=int(min(1.0, args.chunk_mb) * 1024 * 1024), remote_name=args.name,
                              on_conflict=args.on_conflict, directory=args.dir)
        result: dict[str, Any] = {'uploaded': name, 'started': False}
        if args.start:
            adapter.start(name)
            result['started'] = True
        _out(args, result, f'uploaded {name}' + (' and started printing' if result['started'] else ''))
    return 0


def _cmd_download(args: argparse.Namespace) -> int:
    with _Connected(args) as adapter:
        if adapter.download_supported() is not True:
            raise PrinterError('This firmware does not serve stored files for download',
                               'download_unsupported')
        path = adapter.download_file(args.remote, args.output, progress=_progress_printer(args))
        _out(args, {'saved': str(path)}, f'saved {path}')
    return 0


def _cmd_delete(args: argparse.Namespace) -> int:
    _need_yes(args, 'Deleting files')
    with _Connected(args) as adapter:
        done = adapter.delete(args.paths)
        _out(args, {'deleted': done}, '\n'.join(f'deleted {p}' for p in done))
    return 0


def _cmd_start(args: argparse.Namespace) -> int:
    _need_yes(args, 'Starting a print')
    with _Connected(args) as adapter:
        adapter.start(args.file, start_layer=args.start_layer)
        _out(args, {'started': args.file}, f'started {args.file}')
    return 0


def _control(args: argparse.Namespace, action: str, verb: str) -> int:
    with _Connected(args) as adapter:
        getattr(adapter, action)()
        _out(args, {verb: True}, verb)
    return 0


def _cmd_history(args: argparse.Namespace) -> int:
    with _Connected(args) as adapter:
        tasks = adapter.history(use_cache=not args.refresh)
        # Newest first, whatever order the printer listed the task ids in.
        tasks = sorted(tasks, key=lambda t: -int(t.get('BeginTime') or 0))
        if args.limit:
            tasks = tasks[:args.limit]
        if args.thumbnails:
            for task in tasks:
                path = adapter.fetch_thumbnail(task)
                if path:
                    task['ThumbnailFile'] = str(path)
        text = '\n'.join(f"{t.get('TaskId')}  {t.get('TaskName')}  status {t.get('TaskStatus')}  "
                         f"layers {t.get('AlreadyPrintLayer')}  timelapse {t.get('TimeLapseVideoStatus')}"
                         for t in tasks) or '(no history)'
        _out(args, {'tasks': tasks}, text)
    return 0


def _cmd_timelapse(args: argparse.Namespace) -> int:
    with _Connected(args) as adapter:
        if args.action in ('on', 'off'):
            adapter.set_timelapse(args.action == 'on')
            _out(args, {'timelapse': args.action}, f'time-lapse {args.action}')
            return 0
        if not args.task:
            raise PrinterError('timelapse download needs a task id (see "printer history")', 'task_required')
        task = next((t for t in adapter.history() if str(t.get('TaskId')) == args.task), None)
        if task is None:
            raise PrinterError(f'No history entry {args.task}', 'task_not_found')
        out = Path(args.output)
        if out.is_dir():
            out = safe_destination(out, Path(str(task.get('TaskName') or task['TaskId'])).stem + '.mp4')
        path = adapter.download_timelapse(task, out, progress=_progress_printer(args))
        _out(args, {'saved': str(path)}, f'saved {path}')
    return 0


def _cmd_video(args: argparse.Namespace) -> int:
    with _Connected(args) as adapter:
        url = adapter.set_video(args.action == 'on')
        _out(args, {'video': args.action, 'url': url}, url or f'video {args.action}')
    return 0


def _cmd_rename(args: argparse.Namespace) -> int:
    with _Connected(args) as adapter:
        adapter.rename(args.name)
        store = _store(args)
        if store is not None and adapter.target is not None:
            store.touch(adapter.target.mainboard_id, name=args.name)
        _out(args, {'name': args.name}, f'renamed to {args.name}')
    return 0


def _cmd_saved(args: argparse.Namespace) -> int:
    store = PrinterStore()
    if args.forget and not store.remove(args.forget):
        raise PrinterError(f'No saved printer {args.forget}', 'not_found')
    if args.make_default and not store.set_default(args.make_default):
        raise PrinterError(f'No saved printer {args.make_default}', 'not_found')
    printers = store.list()
    lines = [f"{'*' if p.default else ' '} {p.name}  {p.host}  {p.machine}  firmware {p.firmware}  id {p.mainboard_id}"
             for p in printers]
    _out(args, {'printers': [vars(p) for p in printers]}, '\n'.join(lines) or '(none saved)')
    return 0


def _cmd_monitor(args: argparse.Namespace) -> int:
    """Open the printer window (the dockable window arrives with the GUI work; the monitor dialog until then)."""
    host, board = args.host or '', args.mainboard_id or ''
    if not host:
        saved = PrinterStore().find(args.printer) if args.printer else PrinterStore().default()
        host, board = (saved.host, saved.mainboard_id) if saved else ('', '')
    try:
        from .gui.printer_window import run_printer_window as launch  # type: ignore[import-not-found]
        return int(launch(host=host, mainboard_id=board, screenshot=args.screenshot,
                          screenshot_delay_ms=args.screenshot_delay_ms) or 0)
    except ImportError:
        pass
    from .gui.printer_monitor import run_monitor
    return int(run_monitor(host=host, mainboard_id=board, screenshot=args.screenshot,
                           screenshot_delay_ms=args.screenshot_delay_ms) or 0)


def _cmd_stop(args: argparse.Namespace) -> int:
    _need_yes(args, 'Stopping the print')
    return _control(args, 'cancel', 'stopped')


_COMMANDS: dict[str, Callable[[argparse.Namespace], int]] = {
    'discover': _cmd_discover, 'status': _cmd_status, 'ls': _cmd_ls, 'upload': _cmd_upload,
    'download': _cmd_download, 'delete': _cmd_delete, 'start': _cmd_start,
    'pause': lambda a: _control(a, 'pause', 'paused'),
    'resume': lambda a: _control(a, 'resume', 'resumed'),
    'stop': _cmd_stop,
    'history': _cmd_history, 'timelapse': _cmd_timelapse, 'video': _cmd_video, 'rename': _cmd_rename,
    'monitor': _cmd_monitor, 'saved': _cmd_saved,
}


def run(args: argparse.Namespace) -> int:
    """Entry point for ``voxelmill printer <command>``; VoxelMillError propagates to main()."""
    return _COMMANDS[args.printer_command](args)
