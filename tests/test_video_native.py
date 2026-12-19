"""Printer camera: RTSP/RTP H.264 client, runtime FFmpeg, loopback server."""
from __future__ import annotations

import base64
import json
import socket
import struct
import time
from pathlib import Path

import numpy as np
import pytest

from voxelmill import ffmpeg_locate

_native = pytest.importorskip("voxelmill._native")
video = getattr(_native, "video", None)
pytestmark = pytest.mark.skipif(video is None, reason="extension built without video support")

SIM_VIDEO = ffmpeg_locate.sim_video_path()


@pytest.fixture(scope="module")
def ffmpeg():
    probe = ffmpeg_locate.ensure_loaded()
    if not probe["available"]:
        pytest.skip(f"FFmpeg unavailable: {probe['reason']}")
    return probe


@pytest.fixture()
def stream_bytes():
    return SIM_VIDEO.read_bytes()


def rtp(seq, payload, ts=1000, marker=False, pt=96, ssrc=0x1234):
    return video.build_rtp(pt, seq & 0xFFFF, ts, ssrc, marker, payload)


def seqs(packets):
    return [struct.unpack("!H", p[2:4])[0] for p in packets]


# --------------------------------------------------------------- parsing

def test_parse_rtsp_url():
    u = video.parse_rtsp_url("rtsp://192.168.1.74/video")
    assert (u["host"], u["port"], u["path"], u["url"]) == ("192.168.1.74", 554, "/video",
                                                           "rtsp://192.168.1.74/video")
    u = video.parse_rtsp_url("rtsp://admin:pw@cam.local:8554/live/ch0?x=1")
    assert (u["host"], u["port"], u["user"], u["password"]) == ("cam.local", 8554, "admin", "pw")
    assert u["path"] == "/live/ch0?x=1" and u["url"] == "rtsp://cam.local:8554/live/ch0?x=1"
    u = video.parse_rtsp_url("rtsp://[fe80::1]:554")
    assert u["host"] == "fe80::1" and u["path"] == "/"
    for bad in ("http://x/", "rtsp://", "rtsp://h:99999/", "rtsp://h:ab/"):
        with pytest.raises(ValueError):
            video.parse_rtsp_url(bad)


SPS = bytes.fromhex("6742c00ad90e")
PPS = bytes.fromhex("68ce3c80")
SDP = (
    "v=0\r\no=- 1 1 IN IP4 192.168.1.74\r\ns=cam\r\nt=0 0\r\na=control:*\r\n"
    "m=audio 0 RTP/AVP 97\r\na=rtpmap:97 MPEG4-GENERIC/16000\r\na=control:track1\r\n"
    "m=video 0 RTP/AVP 96\r\na=rtpmap:96 H264/90000\r\n"
    "a=fmtp:96 packetization-mode=1; profile-level-id=42C00A; sprop-parameter-sets="
    + base64.b64encode(SPS).decode() + "," + base64.b64encode(PPS).decode() + "\r\n"
    "a=framerate:15\r\na=x-dimensions:1280,720\r\na=control:track0\r\n"
)


def test_parse_sdp_picks_h264_and_resolves_control():
    d = video.parse_sdp(SDP, "rtsp://192.168.1.74:554/video/")
    assert d["has_video"] and d["encoding"] == "H264" and d["payload_type"] == 96
    assert d["clock_rate"] == 90000 and d["packetization_mode"] == 1
    assert d["profile_level_id"] == "42C00A"
    assert d["sprop"] == [SPS, PPS]
    assert d["control"] == "track0"
    assert d["control_url"] == "rtsp://192.168.1.74:554/video/track0"
    assert d["session_control"] == "*"
    assert d["framerate"] == 15.0 and (d["width"], d["height"]) == (1280, 720)


def test_parse_sdp_control_variants():
    absolute = SDP.replace("a=control:track0", "a=control:rtsp://10.0.0.2/stream=0")
    assert video.parse_sdp(absolute, "rtsp://x/")["control_url"] == "rtsp://10.0.0.2/stream=0"
    star = SDP.replace("a=control:track0", "a=control:*")
    assert video.parse_sdp(star, "rtsp://x/video")["control_url"] == "rtsp://x/video"
    none = SDP.replace("a=control:track0\r\n", "")
    assert video.parse_sdp(none, "rtsp://x/video")["control_url"] == "rtsp://x/video"
    # A session-level absolute control replaces the request URL as base.
    session_abs = SDP.replace("a=control:*", "a=control:rtsp://h/agg/")
    assert video.parse_sdp(session_abs, "rtsp://x/video")["control_url"] == "rtsp://h/agg/track0"
    assert not video.parse_sdp("v=0\r\nm=audio 0 RTP/AVP 0\r\n", "")["has_video"]


def test_parse_transport():
    t = video.parse_transport("RTP/AVP;unicast;client_port=5000-5001;server_port=6970-6971;ssrc=1A2B3C4D")
    assert (t["client_rtp"], t["client_rtcp"], t["server_rtp"], t["server_rtcp"]) == (5000, 5001, 6970, 6971)
    assert t["ssrc"] == 0x1A2B3C4D and not t["tcp"]
    assert video.parse_transport("RTP/AVP/TCP;unicast;interleaved=0-1")["tcp"]
    assert video.parse_transport("RTP/AVP;interleaved=0-1")["tcp"]


# ---------------------------------------------------------- depacketizing

def test_single_nal_units_wait_for_idr_and_get_sprop():
    d = video.H264Depacketizer([SPS, PPS])
    assert d.push(rtp(1, b"\x41\x9a\x01", ts=100, marker=True)) == []   # P before any IDR
    out = d.push(rtp(2, b"\x65\x88\x01", ts=200, marker=True))
    assert len(out) == 1 and out[0]["keyframe"] and not out[0]["damaged"]
    sc = b"\x00\x00\x00\x01"
    assert out[0]["data"] == sc + SPS + sc + PPS + sc + b"\x65\x88\x01"
    out = d.push(rtp(3, b"\x41\x9a\x02", ts=300, marker=True))
    assert out[0]["data"] == sc + b"\x41\x9a\x02" and not out[0]["keyframe"]
    st = d.stats()
    assert st["waiting_for_idr"] == 1 and st["sprop_inserted"] == 1 and st["access_units"] == 2


def test_inband_sps_stops_sprop_insertion():
    d = video.H264Depacketizer([SPS, PPS])
    stap = video.build_stap_a([SPS, PPS])
    assert stap[0] & 0x1F == 24
    assert d.push(rtp(1, stap, ts=10)) == []
    out = d.push(rtp(2, b"\x65\x88", ts=10, marker=True))
    sc = b"\x00\x00\x00\x01"
    assert out[0]["data"] == sc + SPS + sc + PPS + sc + b"\x65\x88"
    out = d.push(rtp(3, b"\x65\x88\x02", ts=20, marker=True))
    assert out[0]["data"] == sc + b"\x65\x88\x02"   # stream carries its own SPS now
    assert d.stats()["stap_a"] == 1 and d.stats()["sprop_inserted"] == 0


def test_fu_a_reassembly_and_timestamp_boundary():
    nal = bytes([0x65]) + bytes(range(256)) * 4
    frags = video.packetize_nal(nal, 100)
    assert len(frags) > 5 and all(len(f) <= 100 for f in frags)
    assert frags[0][0] & 0x1F == 28 and frags[0][1] & 0x80 and frags[-1][1] & 0x40
    d = video.H264Depacketizer()
    out = []
    for i, f in enumerate(frags):
        out += d.push(rtp(10 + i, f, ts=500))       # no marker bit at all
    assert out == []
    out = d.push(rtp(10 + len(frags), b"\x41\x01", ts=600, marker=True))   # new timestamp ends the IDR
    assert len(out) == 2
    assert out[0]["data"] == b"\x00\x00\x00\x01" + nal and out[0]["keyframe"]
    assert d.stats()["fu_a"] == len(frags)


def test_annexb_payloads_from_the_printer_camera():
    """The Mars 5 Ultra's camera puts start codes inside RTP payloads and says
    NAL type 0 in its FU-A headers; the real NAL header follows the start code."""
    sc = b"\x00\x00\x00\x01"
    d = video.H264Depacketizer()
    assert d.push(rtp(1, sc + SPS, ts=10)) == []                  # single NAL, start code first
    assert d.push(rtp(2, sc + PPS, ts=10)) == []
    assert d.push(rtp(3, b"\x1c\x80" + sc + b"\x65\x88\x01", ts=10)) == []   # FU-A start, type 0
    out = d.push(rtp(4, b"\x1c\x40\x02\x03", ts=10, marker=True))           # FU-A end
    assert len(out) == 1 and out[0]["keyframe"]
    assert out[0]["data"] == sc + SPS + sc + PPS + sc + b"\x65\x88\x01\x02\x03"
    out = d.push(rtp(5, b"\x1c\xc0" + sc + b"\x41\x9a", ts=20, marker=True))  # one-packet P slice
    assert out[0]["data"] == sc + b"\x41\x9a" and not out[0]["keyframe"]
    assert d.stats()["annexb_payloads"] == 4


def test_fu_a_loss_keeps_the_head_and_marks_damage():
    d = video.H264Depacketizer()
    idr = video.packetize_nal(bytes([0x65]) + b"\x11" * 300, 100)
    first = []
    for i, f in enumerate(idr):
        first += d.push(rtp(i, f, ts=1, marker=i == len(idr) - 1))
    assert len(first) == 1 and not first[0]["damaged"]
    nal = bytes([0x41]) + bytes(range(200)) + bytes(range(100))
    p = video.packetize_nal(nal, 100)
    base = len(idr)
    out = d.push(rtp(base, p[0], ts=2))
    out += d.push(rtp(base + 2, p[2], ts=2))            # p[1] lost
    out += d.push(rtp(base + 3, p[3], ts=2, marker=True))
    assert len(out) == 1 and out[0]["damaged"]
    # Only the head before the gap survives; later fragments are dropped.
    assert out[0]["data"] == b"\x00\x00\x00\x01" + nal[:99]
    st = d.stats()
    assert st["truncated_nals"] == 1 and st["dropped_fragments"] == 2
    # A unit whose only NAL lost its start is dropped entirely.
    q = video.packetize_nal(bytes([0x41]) + b"\x33" * 250, 100)
    out = d.push(rtp(base + 5, q[1], ts=3))
    out += d.push(rtp(base + 6, q[2], ts=3, marker=True))
    assert out == [] and d.stats()["lost_units"] == 1


def test_packetize_round_trip_of_the_sim_stream(stream_bytes):
    nals = video.split_annexb(stream_bytes)
    types = {n[0] & 0x1F for n in nals}
    assert {1, 5, 7, 8} <= types and 6 not in types
    d = video.H264Depacketizer()
    seq, ts, out = 0, 0, []
    vcl = [n for n in nals if n[0] & 0x1F in (1, 5)]
    prev = 0
    for n in nals:
        t = n[0] & 0x1F
        # SPS/PPS share the timestamp of the IDR they precede.
        if t == 7 or (t in (1, 5) and prev not in (7, 8)):
            ts += 6000
        prev = t
        frags = video.packetize_nal(n, 200)
        for i, f in enumerate(frags):
            out += d.push(rtp(seq, f, ts=ts, marker=t in (1, 5) and i == len(frags) - 1))
            seq += 1
    assert len(out) == len(vcl)
    joined = b"".join(u["data"] for u in out)
    assert video.split_annexb(joined) == nals
    assert d.stats()["fu_a"] > 0


# ---------------------------------------------------------------- jitter

def test_jitter_reorders_within_the_delay():
    j = video.JitterBuffer(depth=8, max_delay_ms=40)
    assert seqs(j.push(rtp(100, b"\x41"), 0.0)) == [100]
    assert j.push(rtp(102, b"\x41"), 1.0) == []
    assert j.push(rtp(103, b"\x41"), 2.0) == []
    assert seqs(j.push(rtp(101, b"\x41"), 3.0)) == [101, 102, 103]
    st = j.stats()
    assert st["reordered"] == 1 and st["lost"] == 0 and st["released"] == 4


def test_jitter_gives_up_on_a_lost_packet():
    j = video.JitterBuffer(depth=8, max_delay_ms=40)
    j.push(rtp(1, b"\x41"), 0.0)
    assert j.push(rtp(3, b"\x41"), 10.0) == []
    assert j.next_deadline_ms(10.0) == pytest.approx(40.0)
    assert j.poll(30.0) == []
    assert seqs(j.poll(50.0)) == [3]
    assert j.stats()["lost"] == 1
    assert j.push(rtp(2, b"\x41"), 60.0) == []          # too late now
    assert j.stats()["late"] == 1
    j.push(rtp(4, b"\x41"), 61.0)
    assert j.push(rtp(4, b"\x41"), 62.0) == [] and j.stats()["late"] == 2


def test_jitter_depth_overflow_wraparound_and_resync():
    j = video.JitterBuffer(depth=3, max_delay_ms=1000)
    j.push(rtp(65534, b"\x41"), 0)
    out = []
    for s in (0, 1, 2):                                  # 65535 missing, sequence wraps
        out += j.push(rtp(s, b"\x41"), 1)
    assert seqs(out) == [0, 1, 2] and j.stats()["lost"] == 1
    assert seqs(j.push(rtp(3, b"\x41"), 2)) == [3]
    assert seqs(j.push(rtp(40000, b"\x41"), 3)) == [40000]   # server restart
    assert j.stats()["resyncs"] == 1
    j.push(rtp(40002, b"\x41"), 4)
    assert seqs(j.flush()) == [40002]
    with pytest.raises(ValueError):
        j.push(b"\x00" * 4, 5)


# ---------------------------------------------------------------- FFmpeg

def test_ffmpeg_probe_on_this_machine(ffmpeg):
    probe = video.ffmpeg_probe()
    assert probe["available"] and probe["reason"] == ""
    majors = {k: int(v.split(".")[0]) for k, v in probe["versions"].items()}
    # The loader's supported range (FFmpeg 6 to 9; PySide6 6.12 ships 9).
    assert 60 <= majors["avcodec"] <= 63 and 58 <= majors["avutil"] <= 61
    assert 7 <= majors["swscale"] <= 10
    assert all(Path(p).is_absolute() for p in probe["paths"].values())


def test_decode_annexb_sim_stream(ffmpeg, stream_bytes):
    d = video.decode_annexb(stream_bytes)
    assert d["frames"] == 90 and (d["width"], d["height"]) == (64, 48) and d["errors"] == 0
    frame = d["last_frame"]
    assert frame.shape == (48, 64, 4) and frame.dtype == np.uint8
    assert (frame[..., 3] == 255).all() and frame[..., :3].std() > 10


def test_ffmpeg_load_rejects_bad_paths():
    # Once loaded, ffmpeg_load is idempotent and ignores new paths, so only
    # check the refusal when nothing is loaded yet in this process.
    if video.ffmpeg_probe()["available"]:
        assert video.ffmpeg_load({"avutil": "relative.so"})["available"]
        return
    r = video.ffmpeg_load({"avutil": "relative.so", "avcodec": "/x", "swscale": "/y"})
    assert not r["available"] and "absolute" in r["reason"]


# -------------------------------------------------------- ffmpeg_locate

def test_library_names_per_platform():
    assert ffmpeg_locate.library_name("avcodec", 61, "linux") == "libavcodec.so.61"
    assert ffmpeg_locate.library_name("avcodec", 61, "darwin") == "libavcodec.61.dylib"
    assert ffmpeg_locate.library_name("avcodec", 61, "win32") == "avcodec-61.dll"


def test_find_in_prefers_the_newest_full_set(tmp_path, monkeypatch):
    for name in ("libavutil.so.58", "libavcodec.so.60", "libswscale.so.7"):
        (tmp_path / name).write_bytes(b"")
    found = ffmpeg_locate.find_in(tmp_path, "linux")
    assert found and found.release == "6" and set(found.paths) == {"avutil", "avcodec", "swscale"}
    for name in ("libavutil.so.59", "libavcodec.so.61"):
        (tmp_path / name).write_bytes(b"")
    assert ffmpeg_locate.find_in(tmp_path, "linux").release == "6"   # 7 lacks swscale
    (tmp_path / "libswscale.so.8").write_bytes(b"")
    (tmp_path / "libswresample.so.5").write_bytes(b"")
    found = ffmpeg_locate.find_in(tmp_path, "linux")
    assert found.release == "7" and "swresample" in found.paths
    for name in ("libavutil.so.61", "libavcodec.so.63", "libswscale.so.10"):   # PySide6 6.12
        (tmp_path / name).write_bytes(b"")
    assert ffmpeg_locate.find_in(tmp_path, "linux").release == "9"
    for name in ("libavutil.so.61", "libavcodec.so.63", "libswscale.so.10"):
        (tmp_path / name).unlink()
    assert all(Path(p).is_absolute() for p in found.paths.values())
    assert ffmpeg_locate.find_in(tmp_path / "missing") is None
    monkeypatch.setenv("VOXELMILL_FFMPEG_DIR", str(tmp_path))
    monkeypatch.setenv("APPDIR", str(tmp_path / "appdir"))
    dirs = ffmpeg_locate.candidate_dirs()
    assert dirs[0] == tmp_path and dirs[-1] == tmp_path / "appdir" / "usr" / "lib"


def test_ensure_loaded_reports_search(ffmpeg):
    probe = ffmpeg_locate.ensure_loaded()
    assert probe["available"] and probe["searched"]


# ------------------------------------------------------------ end to end

def wait_until(pred, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


def test_stream_frames_and_teardown(ffmpeg):
    with video.TestRtspServer(SIM_VIDEO) as srv:
        assert srv.frame_count == 90 and srv.url.startswith("rtsp://127.0.0.1:")
        s = video.VideoSession(srv.url)
        s.start()
        got = s.wait_frame(5.0)
        assert got is not None, s.stats()
        seq, frame = got
        assert s.state == "playing" and seq >= 1
        assert frame.shape == (48, 64, 4) and frame.dtype == np.uint8
        assert not frame.flags.writeable and frame.strides == (256, 4, 1)
        nxt = s.wait_frame(2.0, newer_than=seq)
        assert nxt is not None and nxt[0] > seq
        st = s.stats()
        assert st["width"] == 64 and st["height"] == 48 and st["fu_a"] > 0
        assert st["sprop_inserted"] >= 1 and st["punch_packets"] == 4
        assert st["client_rtp_port"] % 2 == 0 and st["client_rtcp_port"] == st["client_rtp_port"] + 1
        assert st["control_url"] == srv.url + "/track0"
        s.stop()
        assert s.state == "stopped"
        st = s.stats()
        assert st["teardown_sent"] == 1 and st["teardown_ok"] == 1
        methods = [r.split()[0] for r in srv.requests()]
        assert methods == ["OPTIONS", "DESCRIBE", "SETUP", "PLAY", "TEARDOWN"]
        assert "client_port=" in srv.requests()[2]
        # The printer misreads client_port without the explicit lower transport.
        assert "RTP/AVP/UDP;unicast" in srv.requests()[2]
        sst = srv.stats()
        assert sst["teardowns"] == 1 and sst["sessions_active"] == 0
        assert sst["punch_received"] >= 1 and sst["rtcp_received"] >= 1
        s.stop()   # idempotent


def test_tcp_interleaved_is_refused():
    with video.TestRtspServer(SIM_VIDEO) as srv:
        with socket.create_connection(("127.0.0.1", srv.port), timeout=5) as c:
            c.sendall(f"SETUP {srv.url}/track0 RTSP/1.0\r\nCSeq: 1\r\n"
                      "Transport: RTP/AVP/TCP;unicast;interleaved=0-1\r\n\r\n".encode())
            reply = c.recv(4096).decode()
        assert reply.startswith("RTSP/1.0 461"), reply
        assert srv.stats()["refused_tcp"] == 1 and srv.stats()["sessions_created"] == 0


def test_server_rejects_unknown_path_and_missing_session():
    with video.TestRtspServer(SIM_VIDEO) as srv:
        with socket.create_connection(("127.0.0.1", srv.port), timeout=5) as c:
            c.sendall(f"DESCRIBE rtsp://127.0.0.1:{srv.port}/other RTSP/1.0\r\nCSeq: 1\r\n\r\n".encode())
            assert c.recv(4096).startswith(b"RTSP/1.0 404")
            c.sendall(f"PLAY {srv.url} RTSP/1.0\r\nCSeq: 2\r\nSession: nope\r\n\r\n".encode())
            assert c.recv(4096).startswith(b"RTSP/1.0 454")


def test_session_survives_loss_and_reordering(ffmpeg):
    with video.TestRtspServer(SIM_VIDEO, mtu=120, drop_every=37, reorder_every=5) as srv:
        with video.VideoSession(srv.url) as s:
            assert wait_until(lambda: s.frame_seq >= 45, 8.0), s.stats()
            st = s.stats()
        assert srv.stats()["packets_dropped"] > 0
        assert st["reordered"] > 0 and st["lost"] > 0
        assert st["damaged_units"] + st["lost_units"] > 0
        assert st["state"] == "playing"


def test_stap_a_inband_parameters(ffmpeg):
    with video.TestRtspServer(SIM_VIDEO, inband_params=True) as srv:
        with video.VideoSession(srv.url) as s:
            assert s.wait_frame(5.0) is not None
            st = s.stats()
        assert st["stap_a"] >= 1 and st["sprop_inserted"] == 0


def test_keepalive_holds_the_session(ffmpeg):
    with video.TestRtspServer(SIM_VIDEO, session_timeout=2, rtcp_keepalive=False) as srv:
        with video.VideoSession(srv.url, decode=False) as s:
            time.sleep(3.5)
            st = s.stats()
            assert st["state"] == "playing", st
            assert st["keepalives_sent"] >= 2 and st["keepalive_replies"] >= 1
            assert srv.stats()["timeouts"] == 0 and srv.stats()["keepalives"] >= 2
            assert st["access_units"] > 20 and st["frames_output"] == 0


def test_fps_cap_throttles_output(ffmpeg):
    with video.TestRtspServer(SIM_VIDEO, fps=30) as srv:
        with video.VideoSession(srv.url, fps_cap=10) as s:
            assert s.wait_frame(5.0) is not None
            start_seq = s.frame_seq
            time.sleep(2.0)
            produced = s.frame_seq - start_seq
            st = s.stats()
        assert 14 <= produced <= 24, st
        assert st["frames_throttled"] > 10 and st["skip_nonref"]
        assert st["input_fps"] == pytest.approx(30, rel=0.2)


def test_views_pin_their_buffers(ffmpeg):
    with video.TestRtspServer(SIM_VIDEO, fps=30) as srv:
        with video.VideoSession(srv.url, fps_cap=0) as s:
            held = []
            seq = 0
            for _ in range(6):                     # hold more views than ring slots
                got = s.wait_frame(3.0, newer_than=seq)
                assert got is not None
                seq, frame = got
                held.append((frame, frame.copy()))
            assert s.wait_frame(3.0, newer_than=seq + 10) is not None
            for frame, snapshot in held:
                assert np.array_equal(frame, snapshot)
            assert s.latest_frame(newer_than=s.frame_seq) is None


def test_connection_refused_and_bad_url():
    with pytest.raises(ValueError):
        video.VideoSession("http://nope/").start()
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    s = video.VideoSession(f"rtsp://127.0.0.1:{port}/video", decode=False, timeout=1.0)
    s.start()
    assert wait_until(lambda: s.state == "error", 5.0)
    assert s.error
    with pytest.raises(RuntimeError):
        s.start()
    s.stop()
    assert s.state == "error"


def test_no_data_timeout_reports_firewall(ffmpeg):
    # A server that stops after the first pass and sends BYE ends the session.
    with video.TestRtspServer(SIM_VIDEO, fps=90, loop=False) as srv:
        with video.VideoSession(srv.url, decode=False, no_data_timeout=3.0) as s:
            assert wait_until(lambda: s.state == "error", 6.0), s.stats()
            assert "BYE" in s.error or "packets" in s.error
        assert srv.stats()["byes_sent"] == 1


def test_wakeup_fd_signals_frames(ffmpeg):
    import select
    with video.TestRtspServer(SIM_VIDEO) as srv:
        with video.VideoSession(srv.url) as s:
            fd = s.wakeup_fd()
            r, _, _ = select.select([fd], [], [], 5.0)
            assert r
            assert wait_until(lambda: s.frame_seq > 0, 5.0)
            assert s.latest_frame() is not None
            s.latest_frame(newer_than=s.frame_seq)
            # Drained: not readable again until the next frame.
            seq = s.frame_seq
            r, _, _ = select.select([fd], [], [], 2.0)
            assert r and wait_until(lambda: s.frame_seq > seq, 2.0)


net_sim = getattr(_native, "net_sim", None)


@pytest.mark.skipif(net_sim is None, reason="extension built without the printer simulator")
def test_printer_sim_rtsp_hook(ffmpeg):
    net = _native.net
    video.set_sim_video(SIM_VIDEO)
    try:
        sim = net_sim.PrinterSim()
        sim.start()
        link = net.PrinterLink("127.0.0.1", port=sim.ws_port)
        try:
            link.connect()
            mb = sim.mainboard_id
            link.send_text(json.dumps({"Id": "x", "Topic": f"sdcp/request/{mb}",
                                       "Data": {"Cmd": 386, "Data": {"Enable": 1}, "RequestID": "v1",
                                                "MainboardID": mb, "TimeStamp": 0, "From": 0}}))
            url = None
            deadline = time.monotonic() + 5
            while url is None and time.monotonic() < deadline:
                ev = link.wait_event(0.5)
                if ev and ev["type"] == "text":
                    msg = json.loads(ev["text"])
                    if msg.get("Topic", "").startswith("sdcp/response/"):
                        url = msg["Data"]["Data"]["VideoUrl"]
            assert url and url.endswith("/video") and str(sim.rtsp_port) in url
            with video.VideoSession(url) as s:
                got = s.wait_frame(5.0)
                assert got is not None and got[1].shape == (48, 64, 4)
        finally:
            link.close()
            sim.stop()
    finally:
        video.set_sim_video(b"")


def test_stop_does_not_wait_out_a_hanging_connect():
    # TEST-NET-1 is never routed: the connect hangs until its own timeout.
    s = video.VideoSession("rtsp://192.0.2.1/video", decode=False, timeout=3.0)
    s.start()
    time.sleep(0.1)
    t0 = time.monotonic()
    s.stop(timeout=0.2)
    assert time.monotonic() - t0 < 1.0
    assert s.state in ("stopped", "error")
