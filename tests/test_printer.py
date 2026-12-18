"""SDCP layer tests: fakes (in-memory link) plus the native C++ simulator over loopback sockets."""
from __future__ import annotations

import json
import threading
import time

import pytest

from voxelmill.contracts import CancellationToken, Canceled
from voxelmill.printer import (
    LIFECYCLE_COMMANDS, MOTION_COMMANDS, Discovery, DiscoveryReport, LoopbackLink,
    LoopbackPrinterSimulator, PrinterBusy, PrinterError, PrinterNotConnected, PrinterTimeout,
    SDCPClient, SDCPPrinterAdapter, create_loopback_adapter, discover, discover_report,
    normalize_remote_path, parse_file_list, safe_cache_key, safe_destination, safe_local_name,
    safe_remote_name, unique_remote_name,
)

net_sim = pytest.importorskip("voxelmill._native").net_sim


def sent_cmds(link: LoopbackLink) -> list[int]:
    return [json.loads(text)["Data"]["Cmd"] for text in link.sent]


@pytest.fixture
def sim():
    with net_sim.PrinterSim() as printer:
        yield printer


def adapter_for(sim, **kwargs) -> SDCPPrinterAdapter:
    return SDCPPrinterAdapter(sim.host, ws_port=sim.ws_port, discovery_port=sim.udp_port,
                              request_timeout=3.0, **kwargs)


# ----- discovery -----

class FakeNet:
    def __init__(self, entries):
        self.entries, self.calls = entries, []

    def discover(self, **kwargs):
        self.calls.append(kwargs)
        return self.entries


REPLY = {"Id": "x", "Data": {"Name": "N", "MachineName": "M", "BrandName": "B",
                             "MainboardIP": "10.0.0.9", "MainboardID": "abc", "FirmwareVersion": "V1"}}


def test_discover_report_separates_printers_invalid_replies_and_send_errors():
    fake = FakeNet([
        {"sender": "10.0.0.9", "port": 3000, "interface": "eth0", "reply": REPLY},
        {"sender": "10.0.0.9", "port": 3000, "interface": "eth1", "reply": REPLY},
        {"sender": "10.0.0.5", "port": 3000, "interface": "eth0", "reply": {"Data": {}}},
        {"error": "bad json", "kind": "malformed", "sender": "10.0.0.6", "port": 3000,
         "interface": "eth0", "raw": b"zzz"},
        {"error": "no route", "kind": "send", "target": "255.255.255.255", "interface": "tun0", "errno": 101},
    ])
    report = discover_report(hosts=["10.0.0.9"], native=fake)
    assert [p.mainboard_id for p in report.printers] == ["abc"]
    assert len(report.invalid) == 2 and len(report.send_errors) == 1
    assert fake.calls[0]["hosts"] == ("10.0.0.9",)
    nothing = DiscoveryReport(invalid=report.invalid, send_errors=report.send_errors)
    assert "not valid" in nothing.explain() and "could not be sent" in nothing.explain()
    assert discover(native=FakeNet([{"sender": "1.2.3.4", "port": 1, "interface": "e", "reply": REPLY}]))[0].host == "1.2.3.4"


def test_discovery_prefers_the_sender_address_over_an_advertised_one():
    found = Discovery.from_message(REPLY, "10.0.0.20")
    assert found.host == "10.0.0.20" and found.advertised_host == "10.0.0.9"


def test_discover_report_wraps_socket_errors():
    class Boom:
        def discover(self, **_):
            raise OSError(1, "nope")
    with pytest.raises(PrinterError) as caught:
        discover_report(native=Boom())
    assert caught.value.code == "discovery_failed"


def test_discover_finds_the_simulator_over_udp(sim):
    report = discover_report(hosts=[sim.host], broadcast=False, port=sim.udp_port, timeout=1.0)
    assert [p.mainboard_id for p in report.printers] == [sim.mainboard_id]


# ----- path and name safety -----

@pytest.mark.parametrize("raw,clean", [
    ("/local//a.goo", "/local/a.goo"), ("/local/./x//y.goo", "/local/x/y.goo"),
    ("/usb/dir/", "/usb/dir/"), ("/local", "/local"),
])
def test_remote_paths_are_normalized(raw, clean):
    assert normalize_remote_path(raw) == clean


@pytest.mark.parametrize("bad", ["/local/../etc", "/etc/passwd", "local/a", "/", "", "/local/a\\b",
                                 "/local/a\x00", "/media/mmcblk0p2/x", "/usbx/a"])
def test_remote_paths_outside_the_roots_or_with_dotdot_are_refused(bad):
    with pytest.raises(PrinterError):
        normalize_remote_path(bad)


def test_file_listing_drops_placeholders_and_unsafe_names():
    items = [{"name": "/local//a.goo", "type": 1}, {"name": "", "type": 0}, {"name": "/local/../mmcblk0p1", "type": 0},
             {"name": "/usb//", "type": 0}, "junk"]
    listing = parse_file_list(items)
    assert [e["path"] for e in listing] == ["/local/a.goo", "/usb/"]
    assert listing[0]["basename"] == "a.goo" and listing[1]["is_dir"]


def test_untrusted_names_cannot_escape_the_destination(tmp_path):
    assert safe_local_name("../../etc/passwd") == "passwd"
    assert safe_local_name("..\\..\\evil.mp4") == "evil.mp4"
    assert safe_local_name("..") == "download" and safe_local_name("") == "download"
    assert safe_local_name("con.txt").startswith("_")
    assert safe_destination(tmp_path, "/abs/../../x.goo").parent == tmp_path.resolve()
    assert "/" not in safe_cache_key("../a/b") and not safe_cache_key("../a/b").startswith(".")
    with pytest.raises(PrinterError):
        safe_cache_key("")
    for bad in ("a/b", "..", 'q"x', "a\nb", ""):
        with pytest.raises(PrinterError):
            safe_remote_name(bad)


def test_unique_remote_name():
    assert unique_remote_name("a.goo", ["b.goo"]) == "a.goo"
    assert unique_remote_name("a.goo", ["A.GOO", "a-1.goo"]) == "a-2.goo"


# ----- command allow-list -----

def test_lifecycle_allow_lists_never_include_motion_commands():
    for entry, allowed in LIFECYCLE_COMMANDS.items():
        assert not (allowed & MOTION_COMMANDS), entry
    assert LIFECYCLE_COMMANDS["connect"] == {0, 1} and LIFECYCLE_COMMANDS["reconnect"] == {0, 1}


def test_connect_reconnect_rehydrate_and_close_send_no_motion_command():
    simulator = LoopbackPrinterSimulator()
    adapter = simulator.make_adapter(request_timeout=1.0)
    try:
        adapter.reconnect()
        adapter.client.rehydrate()
        adapter.set_video(True)
    finally:
        adapter.close(release_video=True)
    cmds = sent_cmds(simulator.transport)
    assert not set(cmds) & MOTION_COMMANDS
    assert cmds[:2] == [1, 0] and cmds[-1] == 386


def test_entry_points_refuse_commands_outside_their_list():
    simulator = LoopbackPrinterSimulator()
    adapter = simulator.make_adapter(request_timeout=1.0)
    try:
        client = adapter.client
        for entry in ("connect", "reconnect", "rehydrate", "close"):
            for cmd in MOTION_COMMANDS:
                with pytest.raises(PrinterError) as caught:
                    client.request(cmd, {}, entry=entry)
                assert caught.value.code == "command_not_allowed"
        with pytest.raises(PrinterError):
            client.request(128, {"Filename": "x"})  # generic requests cannot move the printer
        with pytest.raises(PrinterError):
            client.request(0, {}, entry="motion")
        with pytest.raises(PrinterError):
            client.request(258, {}, entry="connect")
    finally:
        adapter.close()
    assert not set(sent_cmds(simulator.transport)) & MOTION_COMMANDS


def test_close_without_release_video_sends_nothing():
    simulator = LoopbackPrinterSimulator()
    adapter = simulator.make_adapter(request_timeout=1.0)
    before = len(simulator.transport.sent)
    adapter.close()
    assert len(simulator.transport.sent) == before


# ----- client behavior on the fake link -----

def test_client_updates_models_from_pushes_and_resolves_futures():
    simulator = LoopbackPrinterSimulator()
    link = simulator.transport
    client = SDCPClient(simulator.discovery, link_factory=simulator.link_factory)
    events = []
    client.add_listener(events.append)
    attributes, status = client.connect()
    assert client.process_events() > 0
    assert attributes.result(0)["ack"] == 0 and status.result(0)["ack"] == 0
    assert client.attributes["Attributes"]["Name"] == "Loopback Printer"
    assert client.status["Status"]["PrintInfo"]["TotalLayer"] == 1
    assert {e["kind"] for e in events} >= {"connected", "status", "attributes"}
    link.inject({"Status": {"PrintInfo": {"CurrentLayer": 7}}, "MainboardID": "demo-mainboard",
                 "Topic": "sdcp/status/demo-mainboard"})
    client.process_events()
    info = client.status["Status"]["PrintInfo"]
    assert info["CurrentLayer"] == 7 and info["TotalLayer"] == 1  # partial pushes merge
    link.inject({"Status": {}, "MainboardID": "other", "Topic": "sdcp/status/other"})
    generation = client.status_generation
    client.process_events()
    assert client.status_generation == generation  # another mainboard is ignored


def test_client_request_times_out_and_late_response_is_ignored():
    clock = [0.0]
    link = LoopbackLink()
    target = Discovery("", "n", "m", "b", "h", "board")
    client = SDCPClient(target, link_factory=lambda *_: link, request_timeout=2.0, clock=lambda: clock[0])
    client.open()
    future = client.request(258, {"Url": "/local/"})
    assert client.next_deadline() == 2.0
    clock[0] = 2.5
    assert client.expire() == 1
    with pytest.raises(PrinterTimeout):
        future.result(0)
    request_id = json.loads(link.sent[0])["Data"]["RequestID"]
    link.inject({"Data": {"Cmd": 258, "Data": {"Ack": 0}, "RequestID": request_id, "MainboardID": "board"},
                 "Topic": "sdcp/response/board"})
    client.process_events()  # must not raise


def test_dropped_link_fails_pending_requests_and_is_never_reopened_automatically():
    simulator = LoopbackPrinterSimulator()
    adapter = simulator.make_adapter(request_timeout=1.0)
    simulator.transport.on_send = lambda *_: None  # printer stops answering
    errors = []
    thread = threading.Thread(target=lambda: errors.append(_expect_error(adapter.list_files)))
    thread.start()
    time.sleep(0.2)
    simulator.transport.drop()
    thread.join(3)
    assert errors and errors[0].code == "disconnected"
    assert not adapter.connected and simulator.transport.connects == 1
    event = adapter.poll_event(timeout=1)
    kinds = []
    while event:
        kinds.append(event["kind"])
        event = adapter.poll_event(timeout=0.1)
    assert "disconnect" in kinds
    adapter.close()


def _expect_error(function):
    try:
        function()
    except PrinterError as error:
        return error


def test_status_refresh_requires_a_new_push():
    simulator = LoopbackPrinterSimulator()
    adapter = simulator.make_adapter(request_timeout=0.5)
    try:
        generation = adapter.client.status_generation
        adapter.status(refresh=True)
        assert adapter.client.status_generation > generation
        simulator.transport.on_send = lambda raw, link: link.inject(
            {"Data": {"Cmd": 0, "Data": {"Ack": 0}, "RequestID": json.loads(raw)["Data"]["RequestID"],
                      "MainboardID": "demo-mainboard"}, "Topic": "sdcp/response/demo-mainboard"})
        with pytest.raises(PrinterTimeout):
            adapter.status(refresh=True)
    finally:
        adapter.close()


def test_loopback_demo_is_public_and_starts_without_network():
    adapter, simulator = create_loopback_adapter(request_timeout=1.0)
    try:
        assert adapter.connected and adapter.information()["release_film"]["assessment"] == "telemetry_only"
        assert adapter.storage()[0]["percent_used"] == pytest.approx(63.8, abs=0.1)
        assert adapter.list_files() == []
        assert adapter.set_video(True) == "rtsp://loopback/demo" and adapter.set_video(False) is None
        adapter.set_timelapse(True)
        assert simulator.timelapse == 1
    finally:
        adapter.close()


def test_connect_without_mainboard_id_learns_it_by_unicast_discovery():
    simulator = LoopbackPrinterSimulator(host="10.1.1.1")
    calls = []

    def discoverer(**kwargs):
        calls.append(kwargs)
        return DiscoveryReport(printers=[simulator.discovery])
    adapter = SDCPPrinterAdapter("10.1.1.1", link_factory=simulator.link_factory, discoverer=discoverer,
                                 request_timeout=1.0)
    try:
        adapter.connect()
        assert calls[0]["hosts"] == ["10.1.1.1"] and calls[0]["broadcast"] is False
        assert adapter.target.mainboard_id == "demo-mainboard"
    finally:
        adapter.close()
    failing = SDCPPrinterAdapter("10.9.9.9", link_factory=simulator.link_factory, request_timeout=1.0,
                                 discoverer=lambda **_: DiscoveryReport(hosts=("10.9.9.9",), broadcast=False))
    with pytest.raises(PrinterError) as caught:
        failing.connect()
    assert caught.value.code == "discovery_failed" and "did not answer" in str(caught.value)


def test_uploads_downloads_and_conflicts_on_the_fake_link(tmp_path):
    simulator = LoopbackPrinterSimulator()
    simulator.files.add("part.goo")
    adapter = simulator.make_adapter(request_timeout=1.0)
    try:
        local = tmp_path / "part.goo"
        local.write_bytes(b"abc")
        with pytest.raises(PrinterError) as caught:
            adapter.upload(local)
        assert caught.value.code == "name_exists"
        plan = adapter.plan_upload(local)
        assert plan.exists and plan.size_matches is None and plan.default_action == "rename"
        assert plan.suggested_name == "part-1.goo"
        assert adapter.upload(local, on_conflict="skip") == "part.goo"
        assert not simulator.transport.uploads
        assert adapter.upload(local, on_conflict="rename") == "part-1.goo"
        assert adapter.upload(local, on_conflict="overwrite", check=False) == "part.goo"
        assert [(u["remote_name"], u["check"]) for u in simulator.transport.uploads] == [
            ("part-1.goo", True), ("part.goo", False)]
        with pytest.raises(PrinterError):
            adapter.upload(local, remote_name="../evil.goo", on_conflict="overwrite")
        # printer-supplied URLs: other hosts and traversal are refused
        for bad in ("http://evil.example/x.mp4", "/a/../../etc/passwd", "relative/x"):
            with pytest.raises(PrinterError):
                adapter.download(bad, tmp_path / "x.mp4")
        simulator.transport.http_files["/media/v.mp4"] = b"video"
        assert adapter.download("http://loopback/media/v.mp4", tmp_path / "v.mp4").read_bytes() == b"video"
    finally:
        adapter.close()


def test_delete_and_rename_validate_input():
    simulator = LoopbackPrinterSimulator()
    simulator.files.update({"a.goo", "b.goo"})
    adapter = simulator.make_adapter(request_timeout=1.0)
    try:
        assert adapter.delete(["/local//a.goo"]) == ["/local/a.goo"]
        assert simulator.files == {"b.goo"}
        with pytest.raises(PrinterError) as caught:
            adapter.delete("/local/missing.goo")
        assert caught.value.code == "delete_failed"
        for bad in ("/local", "/usb/", "/local/../x", "/etc/passwd"):
            with pytest.raises(PrinterError):
                adapter.delete(bad)
        adapter.rename("Bench Mars")
        assert adapter.target.name == "Bench Mars"
        for bad in ("", "x" * 65, "a\nb"):
            with pytest.raises(PrinterError):
                adapter.rename(bad)
    finally:
        adapter.close()


def test_history_is_cached_by_task_id(tmp_path):
    from voxelmill.printer_store import PrinterStore
    simulator = LoopbackPrinterSimulator()
    simulator.history = [{"TaskId": "t1", "TaskName": "a", "EndTime": 5, "TimeLapseVideoStatus": 0},
                         {"TaskId": "t2", "TaskName": "b", "EndTime": 6, "TimeLapseVideoStatus": 3}]
    store = PrinterStore(tmp_path / "p.json", tmp_path / "cache")
    adapter = simulator.make_adapter(request_timeout=1.0, store=store)
    try:
        assert [t["TaskId"] for t in adapter.history()] == ["t1", "t2"]
        assert store.cached_task_ids("demo-mainboard") == ["t1"]  # t2's video is still generating
        simulator.transport.sent.clear()
        adapter.history()
        asked = [json.loads(t)["Data"]["Data"] for t in simulator.transport.sent if '"Cmd":321' in t]
        assert asked == [{"Id": ["t2"]}]
    finally:
        adapter.close()


# ----- native simulator over real loopback sockets -----

def test_adapter_against_the_native_simulator(sim, tmp_path):
    adapter = adapter_for(sim)
    try:
        adapter.connect()
        assert adapter.target.mainboard_id == sim.mainboard_id  # learned by unicast discovery
        assert adapter.information()["attributes"]["FirmwareVersion"]
        files = [e["path"] for e in adapter.list_files()]
        assert "/local/demo_a.goo" in files
        local = tmp_path / "new.goo"
        local.write_bytes(b"x" * 5000)
        assert adapter.upload(local) == "new.goo"
        assert sim.get_file("/local/new.goo") == b"x" * 5000
        assert adapter.plan_upload(local).size_matches is True
        assert adapter.plan_upload(local).default_action == "skip"
        assert adapter.upload(local, on_conflict="skip") == "new.goo"
        assert adapter.delete("/local/new.goo") == ["/local/new.goo"]
        assert "/local/new.goo" not in sim.files()
        tasks = adapter.history()
        assert len(tasks) >= 1
        done = [t for t in tasks if t.get("TimeLapseVideoStatus") == 1][0]
        saved = adapter.download_timelapse(done, tmp_path / "t.mp4")
        assert saved.stat().st_size > 0
        thumb = adapter.download(tasks[0]["Thumbnail"], tmp_path / "th.png")
        assert thumb.stat().st_size > 0
    finally:
        adapter.close()


def test_download_support_is_probed_once_per_firmware_and_cached(sim, tmp_path):
    from voxelmill.printer_store import PrinterStore
    store = PrinterStore(tmp_path / "p.json", tmp_path / "cache")
    store.upsert(Discovery("", "Sim", "M", "B", sim.host, sim.mainboard_id, "", "V1.4.3"))
    adapter = adapter_for(sim, store=store)
    try:
        adapter.connect()
        sim.set_download_enabled(False)
        assert adapter.download_supported() is False
        with pytest.raises(PrinterError) as caught:
            adapter.download_file("/local/demo_a.goo", tmp_path)
        assert caught.value.code == "download_unsupported"
        sim.clear_received()
        before = len(sim.http_requests())
        assert adapter.download_supported() is False
        assert len(sim.http_requests()) == before  # cached, no new probe
        assert store.download_probe(sim.mainboard_id, adapter._firmware())["supported"] is False
    finally:
        adapter.close()
    sim.set_download_enabled(True)
    fresh = adapter_for(sim, store=PrinterStore(tmp_path / "p.json", tmp_path / "cache"))
    try:
        fresh.connect()
        assert fresh.download_supported() is False  # remembered for this firmware
        assert fresh.download_supported(refresh=True) is True
        path = fresh.download_file("/local/demo_a.goo", tmp_path)
        assert path.name == "demo_a.goo" and path.stat().st_size == 4096
    finally:
        fresh.close()


def test_reconnect_after_drop_only_reads_state_and_start_is_confirmed(sim):
    adapter = adapter_for(sim)
    try:
        adapter.connect()
        sim.clear_received()
        sim.drop_connection()
        deadline = time.monotonic() + 3
        while adapter.connected and time.monotonic() < deadline:
            time.sleep(0.02)
        assert not adapter.connected
        adapter.reconnect()
        cmds = [json.loads(t)["Data"]["Cmd"] for t in sim.received()]
        assert sorted(cmds) == [0, 1]
        adapter.start("demo_a.goo")
        assert 128 in [json.loads(t)["Data"]["Cmd"] for t in sim.received()]
        with pytest.raises(PrinterBusy):
            adapter.start("demo_a.goo")
        adapter.pause()
        adapter.resume()
        adapter.cancel()
    finally:
        adapter.close()


def test_start_rejected_ack_is_reported(sim):
    adapter = adapter_for(sim)
    try:
        adapter.connect()
        sim.set_override(128, {"Ack": 3})
        with pytest.raises(PrinterError) as caught:
            adapter.start("demo_a.goo")
        assert caught.value.code == "command_rejected"
    finally:
        adapter.close()


def test_upload_can_be_canceled(sim, tmp_path):
    adapter = adapter_for(sim)
    try:
        adapter.connect()
        local = tmp_path / "c.goo"
        local.write_bytes(b"z" * 1000)
        token = CancellationToken()
        token.cancel()
        with pytest.raises(Canceled):
            adapter.upload(local, cancel=token)
        assert "/local/c.goo" not in sim.files()
    finally:
        adapter.close()


def test_calls_after_close_raise_not_connected(sim):
    adapter = adapter_for(sim)
    adapter.connect()
    adapter.close()
    with pytest.raises(PrinterNotConnected):
        adapter.list_files()
    adapter.close()  # idempotent


def test_wakeup_fd_driven_dispatch_without_a_pump(sim):
    target = Discovery("", "n", "m", "b", sim.host, sim.mainboard_id)
    client = SDCPClient(target, ws_port=sim.ws_port, request_timeout=3.0)
    try:
        attrs, status = client.connect()
        import select
        fd = client.wakeup_fd()
        deadline = time.monotonic() + 3
        while not (attrs.done() and status.done()) and time.monotonic() < deadline:
            select.select([fd], [], [], 0.2)
            client.process_events()
        assert attrs.result(0)["ack"] == 0 and client.status is not None
    finally:
        client.close()
