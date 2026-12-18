"""The loopback printer simulator (voxelmill._native.net_sim) driven through the
native link (voxelmill._native.net.PrinterLink and net.discover).

Everything runs on 127.0.0.1 with ephemeral ports. Nothing talks to a real
printer. The simulator is also what the Python SDCP layer and the printer
window tests build on, so these tests pin its scripted behaviour.
"""
from __future__ import annotations

import hashlib
import json
import struct
import time
import zlib

import pytest

from voxelmill import _native
from voxelmill.printer import Discovery

net = getattr(_native, "net", None)
sim_mod = getattr(_native, "net_sim", None)
pytestmark = pytest.mark.skipif(net is None or sim_mod is None,
                                reason="extension built without the network layer or simulator")

MB = "ba95517be2550100"


class Client:
    """A PrinterLink plus request/response bookkeeping."""

    def __init__(self, sim):
        self.link = net.PrinterLink("127.0.0.1", sim.ws_port)
        self.link.connect(timeout=5.0)
        self.events: list[dict] = []
        self.texts: list[dict] = []
        self.counter = 0

    def pump(self, timeout=0.05):
        ev = self.link.wait_event(timeout)
        while ev is not None:
            self.events.append(ev)
            if ev["type"] == "text":
                self.texts.append(json.loads(ev["text"]))
            ev = self.link.wait_event(0)

    def wait_for(self, predicate, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.pump(0.05)
            for e in self.events:
                if predicate(e):
                    return e
        raise AssertionError(f"timed out; events={self.events[-5:]}")

    def wait_text(self, topic_prefix, predicate=lambda m: True, timeout=5.0, skip=0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.pump(0.05)
            hits = [m for m in self.texts if m.get("Topic", "").startswith(topic_prefix) and predicate(m)]
            if len(hits) > skip:
                return hits[skip]
        raise AssertionError(f"no {topic_prefix} message; texts={[m.get('Topic') for m in self.texts]}")

    def command(self, cmd, data=None, timeout=5.0):
        self.counter += 1
        rid = f"req-{cmd}-{self.counter}"
        self.link.send_text(json.dumps({
            "Id": "x", "Topic": f"sdcp/request/{MB}",
            "Data": {"Cmd": cmd, "Data": data or {}, "RequestID": rid, "MainboardID": MB,
                     "TimeStamp": int(time.time()), "From": 0}}))
        msg = self.wait_text("sdcp/response/", lambda m: m["Data"]["RequestID"] == rid, timeout)
        assert msg["Data"]["Cmd"] == cmd
        return msg["Data"]["Data"]

    def close(self):
        self.link.close()


@pytest.fixture()
def sim():
    s = sim_mod.PrinterSim(tick_ms=10, print_layers=5)
    s.start()
    try:
        yield s
    finally:
        s.stop()


@pytest.fixture()
def client(sim):
    c = Client(sim)
    try:
        yield c
    finally:
        c.close()


def test_discovery_unicast_matches_printer_py(sim):
    found = net.discover(hosts=["127.0.0.1"], port=sim.udp_port, timeout=1.0, retries=1, broadcast=False)
    replies = [e for e in found if "reply" in e]
    assert replies, found
    reply = replies[0]["reply"]
    d = Discovery.from_message(reply, replies[0]["sender"])
    assert d.mainboard_id == MB
    assert d.machine_name == "ELEGOO Mars 5 Ultra"
    assert d.protocol_version == "V3.0.0" and d.firmware_version == "V1.4.3"
    assert d.name == "Sim Mars 5 Ultra"
    assert sim.stats()["discovery_requests"] >= 1


def test_connect_pushes_status_and_attributes(client):
    status = client.wait_text("sdcp/status/")
    attrs = client.wait_text("sdcp/attributes/")
    assert status["Status"]["CurrentStatus"] == [0]
    assert status["Status"]["ReleaseFilm"] == 8581
    a = attrs["Attributes"]
    assert a["SupportFileType"] == ["CTB", "GOO"]
    assert a["MaximumVideoStreamAllowed"] == 2 and a["NumberOfVideoStreamConnected"] == 1
    assert a["ReleaseFilmMax"] == 60000 and a["Resolution"] == "8520x4320"
    assert status["MainboardID"] == MB


def test_cmd0_and_cmd1_ack_then_push(client, sim):
    client.wait_text("sdcp/status/")
    assert client.command(0)["Ack"] == 0
    client.wait_text("sdcp/status/", skip=1)
    assert client.command(1)["Ack"] == 0
    client.wait_text("sdcp/attributes/", skip=1)
    assert len(sim.received()) == 2


def test_set_status_and_attributes_push(client, sim):
    client.wait_text("sdcp/status/")
    sim.set_status({"ReleaseFilm": 9000, "PrintInfo": {"Filename": "x.goo"}})
    msg = client.wait_text("sdcp/status/", lambda m: m["Status"]["ReleaseFilm"] == 9000)
    assert msg["Status"]["PrintInfo"]["Filename"] == "x.goo"
    assert msg["Status"]["PrintInfo"]["TotalLayer"] == 0  # merge, not replace
    sim.set_attributes({"UsbDiskStatus": 1})
    client.wait_text("sdcp/attributes/", lambda m: m["Attributes"]["UsbDiskStatus"] == 1, skip=0)
    assert sim.status()["ReleaseFilm"] == 9000
    assert sim.attributes()["UsbDiskStatus"] == 1


def test_file_list_delete_and_storage(client, sim):
    root = client.command(258, {"Url": "/"})
    entry = root["FileList"][0]
    assert entry["name"] == "/local" and entry["totalSize"] > entry["usedSize"] > 0
    listing = client.command(258, {"Url": "/local/"})["FileList"]
    names = sorted(e["name"] for e in listing)
    assert names == ["/local//demo_a.goo", "/local//demo_b.ctb"]  # the doubled separator is real
    sim.add_file("/local/new.goo", b"x" * 10)
    names = [e["name"] for e in client.command(258, {"Url": "/local/"})["FileList"]]
    assert "/local//new.goo" in names
    usb = client.command(258, {"Url": "/usb/"})["FileList"]
    assert usb and all(e["name"] == "" for e in usb)  # no disk: placeholder records
    res = client.command(259, {"FileList": ["/local//new.goo", "/local/ghost.goo"], "FolderList": []})
    assert res["Ack"] == 0 and res["ErrData"] == ["/local/ghost.goo"]
    assert "/local/new.goo" not in sim.files()


def test_history_details_and_thumbnail(client, sim):
    ids = client.command(320)["HistoryData"]
    assert len(ids) == 3
    tid = sim.add_history("job.goo", task_status=1, timelapse=True)
    ids = client.command(320)["HistoryData"]
    assert ids[-1] == tid
    details = client.command(321, {"Id": ids})["HistoryDetailList"]
    assert len(details) == 4
    last = [d for d in details if d["TaskId"] == tid][0]
    assert last["TaskName"] == "job.goo" and last["TaskStatus"] == 1
    assert last["TimeLapseVideoStatus"] == 1 and last["TimeLapseVideoUrl"].endswith(".mp4")
    assert last["BeginTime"] < last["EndTime"] and "SliceInformation" in last
    assert [d for d in details if d["ErrorStatusReason"] == 25]
    status, headers, body = client.link.http_get(last["Thumbnail"].split(str(sim.ws_port), 1)[1])
    assert status == 200 and headers["content-type"] == "image/png"
    assert body[:8] == b"\x89PNG\r\n\x1a\n"
    # Walk the chunks: every CRC must be valid so Qt/PIL can decode it.
    pos = 8
    seen = []
    while pos < len(body):
        (n,) = struct.unpack(">I", body[pos:pos + 4])
        kind = body[pos + 4:pos + 8]
        crc = struct.unpack(">I", body[pos + 8 + n:pos + 12 + n])[0]
        assert crc == zlib.crc32(kind + body[pos + 8:pos + 8 + n])
        seen.append(kind)
        pos += 12 + n
    assert seen == [b"IHDR", b"IDAT", b"IEND"]
    raw = zlib.decompress(body[body.index(b"IDAT") + 4:body.index(b"IEND") - 8])
    assert len(raw) == 16 * (1 + 16 * 3)


def test_rename_and_timelapse_toggle(client, sim):
    client.wait_text("sdcp/status/")
    assert client.command(192, {"Name": "Resin Box"})["Ack"] == 0
    client.wait_text("sdcp/attributes/", lambda m: m["Attributes"]["Name"] == "Resin Box")
    found = net.discover(hosts=["127.0.0.1"], port=sim.udp_port, timeout=1.0, retries=1, broadcast=False)
    assert [e for e in found if "reply" in e][0]["reply"]["Data"]["Name"] == "Resin Box"
    assert client.command(192, {"Name": ""})["Ack"] == 1
    assert client.command(387, {"Enable": 1})["Ack"] == 0
    client.wait_text("sdcp/status/", lambda m: m["Status"]["TimeLapseStatus"] == 1)
    assert client.command(387, {"Enable": 0})["Ack"] == 0
    client.wait_text("sdcp/status/", lambda m: m["Status"]["TimeLapseStatus"] == 0, skip=0)


def test_print_lifecycle_completes_and_records_history(client, sim):
    assert client.command(128, {"Filename": "missing.goo", "StartLayer": 0})["Ack"] == 2
    assert client.command(128, {"Filename": "demo_a.goo", "StartLayer": 0})["Ack"] == 0
    assert client.command(128, {"Filename": "demo_a.goo", "StartLayer": 0})["Ack"] == 1  # busy (or done)
    done = client.wait_text("sdcp/status/", lambda m: m["Status"]["PrintInfo"]["Status"] == 9, timeout=5)
    assert done["Status"]["CurrentStatus"] == [0]
    assert done["Status"]["PrintInfo"]["CurrentLayer"] == 5
    assert done["Status"]["ReleaseFilm"] == 8582
    client.wait_text("sdcp/notice/")
    assert len(client.command(320)["HistoryData"]) == 4


def test_pause_resume_stop(client, sim):
    sim.set_print_layers(1000)
    sim.set_tick_ms(20)
    assert client.command(129)["Ack"] == 1  # nothing to pause
    assert client.command(128, {"Filename": "/local/demo_a.goo"})["Ack"] == 0
    assert client.command(129)["Ack"] == 0
    client.wait_text("sdcp/status/", lambda m: m["Status"]["PrintInfo"]["Status"] == 6)
    layer = sim.status()["PrintInfo"]["CurrentLayer"]
    time.sleep(0.15)
    assert sim.status()["PrintInfo"]["CurrentLayer"] == layer  # paused: no progress
    assert client.command(131)["Ack"] == 0
    client.wait_text("sdcp/status/", lambda m: m["Status"]["PrintInfo"]["Status"] == 3)
    assert client.command(130)["Ack"] == 0
    stopped = client.wait_text("sdcp/status/", lambda m: m["Status"]["PrintInfo"]["Status"] == 8)
    assert stopped["Status"]["CurrentStatus"] == [0]
    hist = client.command(321, {"Id": client.command(320)["HistoryData"][-1:]})["HistoryDetailList"]
    assert hist[0]["TaskStatus"] == 3


def test_overrides(client, sim):
    sim.set_override(258, {"Ack": 5})
    assert client.command(258, {"Url": "/local/"})["Ack"] == 5
    sim.clear_overrides()
    assert client.command(258, {"Url": "/local/"})["Ack"] == 0
    sim.set_override(0, {"Ack": 9}, times=1)
    assert client.command(0)["Ack"] == 9
    assert client.command(0)["Ack"] == 0
    sim.set_override(320, {"__no_reply": True})
    n = len(sim.received())
    client.link.send_text(json.dumps({"Data": {"Cmd": 320, "Data": {}, "RequestID": "silent"}}))
    time.sleep(0.2)
    client.pump()
    assert len(sim.received()) == n + 1
    assert not [m for m in client.texts if m.get("Data", {}).get("RequestID") == "silent"]
    sim.set_override(1, {"Ack": 0, "__delay_ms": 300})
    t0 = time.monotonic()
    client.command(1)
    assert time.monotonic() - t0 >= 0.25
    with pytest.raises(ValueError):
        sim.set_override(1, "{not json")


def test_video_enable_disable_and_full(sim):
    a, b = Client(sim), Client(sim)
    try:
        sim.rtsp_port = 18554
        res = a.command(386, {"Enable": 1})
        assert res["Ack"] == 0 and res["VideoUrl"] == "rtsp://127.0.0.1:18554/video"
        a.wait_text("sdcp/attributes/", lambda m: m["Attributes"]["NumberOfVideoStreamConnected"] == 2)
        assert b.command(386, {"Enable": 1})["Ack"] == 1  # 2 of 2 slots in use
        assert a.command(386, {"Enable": 0})["Ack"] == 0
        a.wait_text("sdcp/attributes/", lambda m: m["Attributes"]["NumberOfVideoStreamConnected"] == 1, skip=0)
        assert b.command(386, {"Enable": 1})["Ack"] == 0
        sim.set_attributes({"CameraStatus": 0})
        assert a.command(386, {"Enable": 1})["Ack"] == 2
        b.close()  # closing a client frees its slot
        deadline = time.monotonic() + 3
        while sim.attributes()["NumberOfVideoStreamConnected"] != 1 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert sim.attributes()["NumberOfVideoStreamConnected"] == 1
    finally:
        a.close()
        b.close()


def test_video_slots_full_by_attribute(client, sim):
    sim.set_attributes({"NumberOfVideoStreamConnected": 2})
    assert client.command(386, {"Enable": 1})["Ack"] == 1


def test_cancel_upload_without_transfer(client):
    assert client.command(255, {"Uuid": "u", "FileName": "f.goo"})["Ack"] == 1


def _upload(client, path, name, **kw):
    uuid = client.link.upload(str(path), name, **kw)
    done = client.wait_for(lambda e: e["type"] == "upload_done" and e["uuid"] == uuid, 15)
    return done


def test_upload_with_md5_check_passes(client, sim, tmp_path):
    data = bytes((i * 7) % 251 for i in range(300_000))
    f = tmp_path / "up.goo"
    f.write_bytes(data)
    done = _upload(client, f, "up.goo", chunk=64 * 1024, check=True)
    assert done["ok"], done
    assert sim.get_file("/local/up.goo") == data
    assert json.loads(done["response"])["code"] == "000000"
    status = client.wait_text("sdcp/status/", lambda m: m["Status"]["CurrentStatus"] == [2])
    assert status
    assert sim.stats()["uploads_completed"] == 1
    names = [e["name"] for e in client.command(258, {"Url": "/local/"})["FileList"]]
    assert "/local//up.goo" in names
    assert client.command(258, {"Url": "/"})["FileList"][0]["usedSize"] > 4303093760


def test_upload_md5_mismatch_returns_111111(client, sim, tmp_path):
    f = tmp_path / "bad.goo"
    f.write_bytes(b"z" * 70_000)
    done = _upload(client, f, "bad.goo", md5="0" * 32, chunk=32 * 1024, check=True)
    assert not done["ok"]
    assert json.loads(done["response"])["code"] == "111111"
    assert "/local/bad.goo" not in sim.files()
    assert sim.stats()["uploads_failed"] == 1
    err = client.wait_text("sdcp/error/")
    assert err["Data"]["Data"]["ErrorCode"] == 1
    st = client.wait_text("sdcp/status/", lambda m: m["Status"]["PrintInfo"]["ErrorNumber"] == 1)
    assert st["Status"]["CurrentStatus"] == [0]


def test_upload_without_check_accepts_wrong_md5(client, sim, tmp_path):
    f = tmp_path / "nocheck.goo"
    f.write_bytes(b"q" * 5000)
    done = _upload(client, f, "nocheck.goo", md5="f" * 32, check=False)
    assert done["ok"], done
    assert sim.get_file("/local/nocheck.goo") == b"q" * 5000


def test_upload_offset_resume_and_mismatch(client, sim, tmp_path):
    data = b"r" * 100_000
    f = tmp_path / "res.goo"
    f.write_bytes(data)
    # A resume at a non-zero offset for an unknown Uuid is an offset mismatch (-2).
    done = _upload(client, f, "res.goo", uuid="u-unknown", offset=1024, chunk=32 * 1024)
    assert not done["ok"]
    body = json.loads(done["response"])
    assert body["code"] == "111111" and body["messages"][0]["message"] == -2


def test_download_range_and_resume(client, sim, tmp_path):
    video = bytes((i * 13) % 256 for i in range(50_000))
    sim.add_file("/media/mmcblk0p2/local_9.mp4", video)
    status, headers, body = client.link.http_get("/media/mmcblk0p2/local_9.mp4", range=(100, 199))
    assert status == 206 and body == video[100:200]
    assert headers["content-range"] == "bytes 100-199/50000"
    status, headers, body = client.link.http_get("/media/mmcblk0p2/local_9.mp4", range=49_990)
    assert status == 206 and body == video[49_990:]
    status, _, body = client.link.http_get("/media/mmcblk0p2/local_9.mp4")
    assert status == 200 and body == video
    status, _, _ = client.link.http_get("/media/mmcblk0p2/local_9.mp4", range=(60_000, None))
    assert status == 416
    status, _, _ = client.link.http_get("/media/mmcblk0p2/nope.mp4")
    assert status == 404
    # Resume a partial file: the link continues from the .part with Range.
    dest = tmp_path / "out.mp4"
    (tmp_path / "out.mp4.part").write_bytes(video[:12_345])
    client.link.download("/media/mmcblk0p2/local_9.mp4", str(dest), resume=True)
    done = client.wait_for(lambda e: e["type"] == "download_done", 10)
    assert done["ok"] and done["resumed_from"] == 12_345, done
    assert dest.read_bytes() == video


def test_stored_files_404_when_download_disabled(client, sim):
    sim.add_file("/local/dl.goo", b"hello")
    assert client.link.http_get("/local/dl.goo")[0] == 200
    sim.set_download_enabled(False)
    assert client.link.http_get("/local/dl.goo")[0] == 404
    assert client.link.http_get("/media/mmcblk0p2/thumbnail/00000000-0000-4000-8000-000000000001.png")[0] == 200
    assert "GET /local/dl.goo" in sim.http_requests()


def test_drop_connection_emits_closed(client, sim):
    client.wait_text("sdcp/status/")
    sim.drop_connection()
    closed = client.wait_for(lambda e: e["type"] == "closed", 5)
    assert closed["clean"] is False
    assert not client.link.connected
    # A new connection works afterwards.
    client.link.connect(timeout=5.0)
    assert client.command(0)["Ack"] == 0
    assert sim.stats()["ws_connections"] == 2


def test_no_polling_over_five_seconds_idle(sim):
    """A client that sends Cmd 0 once on connect sees no further requests in
    5 s of idle, while the simulator's own pushes still arrive."""
    c = Client(sim)
    try:
        c.command(0)
        c.wait_text("sdcp/status/")
        sim.clear_received()
        base = len([m for m in c.texts if m.get("Topic", "").startswith("sdcp/status/")])
        t0 = time.monotonic()
        pushed = False
        while time.monotonic() - t0 < 5.0:
            c.pump(0.1)
            if not pushed and time.monotonic() - t0 > 1.0:
                sim.set_status({"TempOfUVLED": 41.5})
                pushed = True
        c.pump(0.2)
        assert sim.received() == []  # the sim saw no request at all in the idle window
        statuses = [m for m in c.texts if m.get("Topic", "").startswith("sdcp/status/")]
        assert len(statuses) == base + 1
        assert statuses[-1]["Status"]["TempOfUVLED"] == 41.5
        assert c.link.stats()["messages_sent"] == 1
    finally:
        c.close()


def test_stop_is_idempotent_and_restartable():
    s = sim_mod.PrinterSim(ws_port=0, udp_port=0)
    with s:
        assert s.running and s.ws_port > 0 and s.udp_port > 0
        assert s.host == "127.0.0.1" and s.mainboard_id == MB
    assert not s.running
    s.stop()
    s.start()
    assert s.running
    s.stop()


def test_md5_of_simulator_matches_hashlib():
    # Guards the simulator's own MD5 path against the reference implementation.
    assert net.md5_hex(b"abc") == hashlib.md5(b"abc").hexdigest()
