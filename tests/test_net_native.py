"""Native printer network layer (voxelmill._native.net) against local test servers.

Everything runs on loopback: a minimal RFC 6455 server written here with
plain sockets, an http.server handler, and a UDP responder. Nothing talks to
a real printer.
"""
from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import select
import socket
import struct
import threading
import time

import pytest

from voxelmill import _native

net = getattr(_native, "net", None)
pytestmark = pytest.mark.skipif(net is None, reason="extension built without the network layer")

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


# ---------------------------------------------------------------- hashes


@pytest.mark.parametrize("data, digest", [
    (b"", "d41d8cd98f00b204e9800998ecf8427e"),
    (b"a", "0cc175b9c0f1b6a831c399e269772661"),
    (b"abc", "900150983cd24fb0d6963f7d28e17f72"),
    (b"message digest", "f96b697d7cb7938d525a2f31aaf161d0"),
    (b"abcdefghijklmnopqrstuvwxyz", "c3fcd3d76192e4007dfb496cca67e13b"),
    (b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789",
     "d174ab98d277d9f5a5611c2c9f419d9f"),
    (b"1234567890" * 8, "57edf4a22be3c955ac49da2e2107b67a"),
])
def test_md5_rfc1321_vectors(data, digest):
    assert net.md5_hex(data) == digest


@pytest.mark.parametrize("data, digest", [
    (b"", "da39a3ee5e6b4b0d3255bfef95601890afd80709"),
    (b"abc", "a9993e364706816aba3e25717850c26c9cd0d89d"),
    (b"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq",
     "84983e441c3bd26ebaae4aa1f95129e5e54670f1"),
    (b"a" * 1000000, "34aa973cd4c4daa4f61eeb2bdbad27316534016f"),
])
def test_sha1_fips_vectors(data, digest):
    assert net.sha1_hex(data) == digest


def test_hashes_match_hashlib_across_block_boundaries():
    blob = bytes(range(256)) * 3
    for n in list(range(0, 130)) + [511, 512, 513, 767]:
        assert net.md5_hex(blob[:n]) == hashlib.md5(blob[:n]).hexdigest()
        assert net.sha1_hex(blob[:n]) == hashlib.sha1(blob[:n]).hexdigest()


@pytest.mark.parametrize("raw, text", [
    (b"", ""), (b"f", "Zg=="), (b"fo", "Zm8="), (b"foo", "Zm9v"),
    (b"foob", "Zm9vYg=="), (b"fooba", "Zm9vYmE="), (b"foobar", "Zm9vYmFy"),
])
def test_base64_rfc4648_vectors(raw, text):
    assert net.base64_encode(raw) == text
    assert net.base64_decode(text) == raw


def test_base64_round_trip_and_malformed():
    blob = os.urandom(1000)
    for n in range(0, 40):
        assert net.base64_encode(blob[:n]) == base64.b64encode(blob[:n]).decode()
        assert net.base64_decode(net.base64_encode(blob[:n])) == blob[:n]
    for bad in ("Zm9v!", "Z", "Zm9vY===", "Zm 9v"):
        with pytest.raises(ValueError):
            net.base64_decode(bad)


def test_websocket_accept_rfc6455_example():
    assert net.websocket_accept("dGhlIHNhbXBsZSBub25jZQ==") == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="


def test_md5_file_whole_slice_and_empty(tmp_path):
    data = os.urandom(300000)
    path = tmp_path / "blob.bin"
    path.write_bytes(data)
    assert net.md5_file(path) == hashlib.md5(data).hexdigest()
    assert net.md5_file(str(path), 1000, 5000) == hashlib.md5(data[1000:6000]).hexdigest()
    empty = tmp_path / "empty.bin"
    empty.write_bytes(b"")
    assert net.md5_file(empty) == hashlib.md5(b"").hexdigest()
    with pytest.raises(OSError):
        net.md5_file(tmp_path / "missing.bin")
    with pytest.raises(ValueError):
        net.md5_file(path, len(data) + 1)


def test_sdcp_topic_scan():
    assert net.sdcp_topic('{"Status": {}, "Topic": "sdcp/status/abc"}') == "sdcp/status/abc"
    assert net.sdcp_topic('{"Topic" : "sdcp/response/x", "Data": {}}') == "sdcp/response/x"
    assert net.sdcp_topic('{"Data": {}}') == ""


# ---------------------------------------------------------------- WebSocket test server


class Peer:
    """Server side of one WebSocket connection (frames per RFC 6455)."""

    def __init__(self, conn: socket.socket):
        self.conn = conn
        self.buf = b""
        self.unmasked_client_frames = 0

    def _read(self, n: int, timeout: float) -> bytes:
        deadline = time.monotonic() + timeout
        while len(self.buf) < n:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("peer read timed out")
            self.conn.settimeout(left)
            chunk = self.conn.recv(65536)
            if not chunk:
                raise ConnectionError("client closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def recv_frame(self, timeout: float = 5.0):
        b0, b1 = self._read(2, timeout)
        length = b1 & 0x7F
        if length == 126:
            length = struct.unpack(">H", self._read(2, timeout))[0]
        elif length == 127:
            length = struct.unpack(">Q", self._read(8, timeout))[0]
        if not b1 & 0x80:
            self.unmasked_client_frames += 1
            mask = b"\0\0\0\0"
        else:
            mask = self._read(4, timeout)
        payload = bytearray(self._read(length, timeout))
        for i in range(length):
            payload[i] ^= mask[i & 3]
        return b0 & 0x0F, bytes(payload), bool(b0 & 0x80)

    def recv_data(self, timeout: float = 5.0, answer_pings: bool = False):
        """Next text/binary/close frame; pings and pongs are counted/skipped."""
        while True:
            op, payload, _ = self.recv_frame(timeout)
            if op == 9 and answer_pings:
                self.send(10, payload)
                continue
            if op in (9, 10):
                continue
            return op, payload

    def send(self, opcode: int, payload: bytes | str = b"", fin: bool = True, length_hint=None):
        if isinstance(payload, str):
            payload = payload.encode()
        n = len(payload)
        head = bytes([(0x80 if fin else 0) | opcode])
        if n < 126:
            head += bytes([n])
        elif n <= 0xFFFF:
            head += bytes([126]) + struct.pack(">H", n)
        else:
            head += bytes([127]) + struct.pack(">Q", n)
        self.conn.sendall(head + payload)

    def send_close(self, code: int = 1000, reason: str = ""):
        self.send(8, struct.pack(">H", code) + reason.encode())


class WsServer:
    def __init__(self, script, *, status=101, bad_accept=False):
        self.script = script
        self.status = status
        self.bad_accept = bad_accept
        self.errors: list[BaseException] = []
        self.requests: list[str] = []
        self.done = threading.Event()
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.listener.settimeout(0.1)
        self.port = self.listener.getsockname()[1]
        self._stop = False
        self._threads: list[threading.Thread] = []
        t = threading.Thread(target=self._accept_loop, daemon=True)
        t.start()
        self._threads.append(t)

    def _accept_loop(self):
        while not self._stop:
            try:
                conn, _ = self.listener.accept()
            except (socket.timeout, TimeoutError):
                continue
            except OSError:
                return
            t = threading.Thread(target=self._serve, args=(conn,), daemon=True)
            t.start()
            self._threads.append(t)

    def _serve(self, conn):
        try:
            conn.settimeout(5)
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                data += chunk
            head, rest = data.split(b"\r\n\r\n", 1)
            text = head.decode()
            self.requests.append(text)
            headers = {}
            for line in text.split("\r\n")[1:]:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
            if self.status != 101:
                conn.sendall(f"HTTP/1.1 {self.status} Nope\r\nContent-Length: 0\r\n\r\n".encode())
                return
            accept = base64.b64encode(hashlib.sha1((headers["sec-websocket-key"] + GUID).encode()).digest()).decode()
            if self.bad_accept:
                accept = base64.b64encode(b"x" * 20).decode()
            conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                          f"Connection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n").encode())
            peer = Peer(conn)
            peer.buf = rest
            self.script(peer)
        except BaseException as exc:  # noqa: BLE001 - reported to the test
            self.errors.append(exc)
        finally:
            self.done.set()
            try:
                conn.close()
            except OSError:
                pass

    def close(self):
        self._stop = True
        self.listener.close()


@pytest.fixture
def servers():
    made = []
    links = []

    def make_ws(script, **kw):
        s = WsServer(script, **kw)
        made.append(s)
        return s

    def make_link(port, **kw):
        link = net.PrinterLink("127.0.0.1", port, **kw)
        links.append(link)
        return link

    yield make_ws, make_link
    for link in links:
        link.close(0.2)
    for s in made:
        s.close()


def collect(link, until, timeout=5.0):
    """Gather events until `until(events)` is true."""
    events = []
    deadline = time.monotonic() + timeout
    while not until(events):
        left = deadline - time.monotonic()
        if left <= 0:
            raise AssertionError(f"timed out; events so far: {events}")
        ev = link.wait_event(min(left, 0.5))
        if ev is not None:
            events.append(ev)
    return events


def closed(events):
    return any(e["type"] == "closed" for e in events)


# ---------------------------------------------------------------- WebSocket tests


def test_websocket_echo_masks_frames_and_reports_topic(servers):
    make_ws, make_link = servers
    seen = {}

    def script(peer):
        op, payload = peer.recv_data()
        assert op == 1
        peer.send(1, payload)
        seen["unmasked"] = peer.unmasked_client_frames
        peer.recv_data()  # wait for the close frame

    srv = make_ws(script)
    link = make_link(srv.port, ping_interval=0)
    link.connect(3.0)
    assert link.connected
    msg = json.dumps({"Data": {"Cmd": 0}, "Topic": "sdcp/request/abc"})
    link.send_text(msg)
    events = collect(link, lambda ev: any(e["type"] == "text" for e in ev))
    text = [e for e in events if e["type"] == "text"][0]
    assert text["text"] == msg
    assert text["topic"] == "sdcp/request/abc"
    req = srv.requests[0]
    assert req.startswith("GET /websocket HTTP/1.1\r\n")
    assert "Sec-WebSocket-Version: 13" in req
    link.close(1.0)
    assert seen["unmasked"] == 0
    stats = link.stats()
    assert stats["messages_sent"] == 1 and stats["messages_received"] == 1
    assert stats["ws_bytes_sent"] > len(msg) and not stats["connected"]


def test_websocket_handshake_refusals_raise_protocol_error(servers):
    make_ws, make_link = servers
    bad = make_ws(lambda peer: None, bad_accept=True)
    with pytest.raises(net.ProtocolError, match="Accept"):
        make_link(bad.port).connect(3.0)
    refused = make_ws(lambda peer: None, status=404)
    with pytest.raises(net.ProtocolError, match="404"):
        make_link(refused.port).connect(3.0)
    assert issubclass(net.ProtocolError, ConnectionError)


def test_connect_errors_are_oserror_and_timeout():
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    listener.close()
    with pytest.raises(ConnectionRefusedError):
        net.PrinterLink("127.0.0.1", port).connect(2.0)
    # A listener that never answers the handshake: the handshake times out.
    silent = socket.create_server(("127.0.0.1", 0))
    try:
        link = net.PrinterLink("127.0.0.1", silent.getsockname()[1])
        start = time.monotonic()
        with pytest.raises(TimeoutError):
            link.connect(0.3)
        assert time.monotonic() - start < 2.0
    finally:
        silent.close()
    with pytest.raises(ValueError):
        net.PrinterLink("127.0.0.1", 0)


def test_fragmented_message_with_interleaved_ping(servers):
    make_ws, make_link = servers
    got = {}

    def script(peer):
        peer.send(1, "frag-one|", fin=False)
        peer.send(9, b"hello")
        peer.send(0, "frag-two|", fin=False)
        peer.send(0, "frag-three", fin=True)
        while True:
            op, payload, _ = peer.recv_frame()
            if op == 10:
                got["pong"] = payload
                break
        peer.send(2, b"\x00\x01binary")
        peer.send(1, "x" * 70000)  # 64-bit length form
        peer.recv_data()

    srv = make_ws(script)
    link = make_link(srv.port, ping_interval=0)
    link.connect(3.0)
    events = collect(link, lambda ev: sum(e["type"] in ("text", "binary") for e in ev) >= 3)
    data = [e for e in events if e["type"] in ("text", "binary")]
    assert data[0] == {"type": "text", "text": "frag-one|frag-two|frag-three", "topic": ""}
    assert data[1] == {"type": "binary", "data": b"\x00\x01binary"}
    assert data[2]["text"] == "x" * 70000
    assert got["pong"] == b"hello"


def test_oversized_message_closes_with_1009(servers):
    make_ws, make_link = servers
    got = {}

    def script(peer):
        peer.send(1, "y" * 4096)
        op, payload = peer.recv_data()
        got["close"] = (op, struct.unpack(">H", payload[:2])[0])

    srv = make_ws(script)
    link = make_link(srv.port, ping_interval=0, max_message=2048)
    link.connect(3.0)
    events = collect(link, closed)
    assert [e["type"] for e in events] == ["error", "closed"]
    assert events[-1]["code"] == 1009 and not events[-1]["clean"]
    assert events[-1]["initiator"] == "error"
    srv.done.wait(3)
    assert got["close"] == (8, 1009)
    assert not link.connected


def _ping_count(make_ws, make_link, answer, interval, wait):
    counts = {"ping": 0}
    stop = threading.Event()

    def script(peer):
        while not stop.is_set():
            try:
                op, payload, _ = peer.recv_frame(timeout=0.2)
            except TimeoutError:
                continue
            except ConnectionError:
                return
            if op == 9:
                counts["ping"] += 1
                if answer:
                    peer.send(10, payload)
            elif op == 8:
                peer.send(8, payload)
                return

    srv = make_ws(script)
    link = make_link(srv.port, ping_interval=interval)
    link.connect(3.0)
    time.sleep(wait)
    stats = link.stats()
    link.close(1.0)
    stop.set()
    return counts["ping"], stats


def test_ping_only_after_a_pong_was_seen(servers):
    make_ws, make_link = servers
    silent_pings, silent_stats = _ping_count(make_ws, make_link, answer=False, interval=0.15, wait=1.0)
    assert silent_pings == 1  # the probe only: a printer without pongs gets no pings
    assert not silent_stats["pong_seen"] and silent_stats["connected"]
    answered_pings, answered_stats = _ping_count(make_ws, make_link, answer=True, interval=0.15, wait=1.0)
    assert answered_pings >= 3
    assert answered_stats["pong_seen"] and answered_stats["pongs_received"] >= 3
    none_pings, _ = _ping_count(make_ws, make_link, answer=True, interval=0, wait=0.4)
    assert none_pings == 0


def test_missing_pong_after_pongs_closes_link(servers):
    make_ws, make_link = servers

    def script(peer):
        op, payload, _ = peer.recv_frame()
        assert op == 9
        peer.send(10, payload)  # answer the probe, then go silent
        time.sleep(3)

    srv = make_ws(script)
    link = make_link(srv.port, ping_interval=0.2)
    link.connect(3.0)
    events = collect(link, closed, timeout=4.0)
    assert events[-1]["code"] == 1006 and "ping" in events[-1]["reason"]


def test_local_close_handshake(servers):
    make_ws, make_link = servers
    got = {}

    def script(peer):
        op, payload = peer.recv_data()
        got["close"] = (op, struct.unpack(">H", payload[:2])[0])
        peer.send(8, payload)

    srv = make_ws(script)
    link = make_link(srv.port, ping_interval=0)
    link.connect(3.0)
    link.close(2.0)
    link.close(2.0)  # idempotent
    assert got["close"] == (8, 1000)
    events = link.poll_events()
    assert events == [{"type": "closed", "code": 1000, "reason": "", "clean": True, "initiator": "local"}]
    with pytest.raises(ConnectionError):
        link.send_text("late")


def test_remote_close_is_echoed(servers):
    make_ws, make_link = servers
    got = {}

    def script(peer):
        peer.send_close(1001, "bye")
        op, payload = peer.recv_data()
        got["echo"] = (op, struct.unpack(">H", payload[:2])[0])

    srv = make_ws(script)
    link = make_link(srv.port, ping_interval=0)
    link.connect(3.0)
    events = collect(link, closed)
    assert events[-1] == {"type": "closed", "code": 1001, "reason": "bye", "clean": True, "initiator": "remote"}
    srv.done.wait(3)
    assert got["echo"] == (8, 1001)


def test_drop_then_reconnect_counts(servers):
    make_ws, make_link = servers
    first = threading.Event()

    def script(peer):
        if not first.is_set():
            first.set()
            return  # drop the TCP connection without a close frame
        peer.send(1, '{"Topic": "sdcp/status/x"}')
        peer.recv_data()

    srv = make_ws(script)
    link = make_link(srv.port, ping_interval=0)
    link.connect(3.0)
    events = collect(link, closed)
    assert events[-1]["code"] == 1006 and not events[-1]["clean"] and events[-1]["initiator"] == "remote"
    assert not link.connected
    link.connect(3.0)
    events = collect(link, lambda ev: any(e["type"] == "text" for e in ev))
    assert link.stats()["reconnects"] == 1 and link.stats()["connects"] == 2


def _readable(fd, timeout):
    r, _, _ = select.select([fd], [], [], timeout)
    return bool(r)


def test_wakeup_fd_tracks_queue_and_wait_timeout(servers):
    make_ws, make_link = servers
    go = threading.Event()

    def script(peer):
        go.wait(5)
        for i in range(3):
            peer.send(1, json.dumps({"n": i}))
        peer.recv_data()

    srv = make_ws(script)
    link = make_link(srv.port, ping_interval=0)
    fd = link.wakeup_fd()
    assert isinstance(fd, int) and fd >= 0
    link.connect(3.0)
    assert not _readable(fd, 0.1)
    assert link.wait_event(0.05) is None
    go.set()
    assert _readable(fd, 3.0)
    deadline = time.monotonic() + 3
    while link.stats()["messages_received"] < 3 and time.monotonic() < deadline:
        time.sleep(0.01)
    first = link.poll_events(max=1)
    assert len(first) == 1
    assert _readable(fd, 0)  # still events queued
    rest = link.poll_events()
    assert [json.loads(e["text"])["n"] for e in first + rest] == [0, 1, 2]
    assert not _readable(fd, 0.05)


def test_event_queue_coalesces_status_but_keeps_responses(servers):
    make_ws, make_link = servers

    def script(peer):
        for i in range(20):
            peer.send(1, json.dumps({"Status": {"seq": i}, "Topic": "sdcp/status/abc"}))
            if i % 5 == 0:
                peer.send(1, json.dumps({"Data": {"RequestID": f"r{i}"}, "Topic": "sdcp/response/abc"}))
        peer.recv_data()

    srv = make_ws(script)
    link = make_link(srv.port, ping_interval=0, max_events=4)
    link.connect(3.0)
    deadline = time.monotonic() + 5
    while link.stats()["messages_received"] < 24 and time.monotonic() < deadline:
        time.sleep(0.01)
    events = link.poll_events()
    responses = [json.loads(e["text"])["Data"]["RequestID"] for e in events if "response" in e["topic"]]
    statuses = [json.loads(e["text"])["Status"]["seq"] for e in events if "status" in e["topic"]]
    assert responses == ["r0", "r5", "r10", "r15"]
    assert statuses[-1] == 19
    assert statuses == sorted(statuses)
    assert len(events) < 24
    assert link.stats()["events_coalesced"] == 24 - len(events)


def test_destroying_a_connected_link_does_not_hang(servers):
    make_ws, _ = servers

    def script(peer):
        try:
            op, payload = peer.recv_data()
            peer.send(8, payload)
        except ConnectionError:
            pass

    srv = make_ws(script)
    link = net.PrinterLink("127.0.0.1", srv.port, ping_interval=0)
    link.connect(3.0)
    start = time.monotonic()
    del link
    assert time.monotonic() - start < 3.0


# ---------------------------------------------------------------- HTTP test server


class FileHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "TestPrinter/1.0"

    def log_message(self, *args):  # keep pytest output clean
        pass

    def _send(self, status, body=b"", headers=()):
        self.send_response(status)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802 - http.server API
        state = self.server.state
        state["clients"].append(self.client_address[1])
        state["ranges"].append(self.headers.get("Range"))
        if self.path == "/chunked":
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for piece in (b"alpha-", b"beta-" * 1000, b"gamma"):
                self.wfile.write(b"%x;ext=1\r\n%s\r\n" % (len(piece), piece))
            self.wfile.write(b"0\r\nX-Trailer: 1\r\n\r\n")
            return
        if self.path not in state["files"]:
            self._send(404, b"not found")
            return
        data = state["files"][self.path]
        rng = self.headers.get("Range")
        if rng and state.get("honour_range", True):
            first, _, last = rng.split("=", 1)[1].partition("-")
            first = int(first)
            last = int(last) if last else len(data) - 1
            if first >= len(data):
                self._send(416, b"", [("Content-Range", f"bytes */{len(data)}")])
                return
            last = min(last, len(data) - 1)
            self._send(206, data[first:last + 1], [("Content-Range", f"bytes {first}-{last}/{len(data)}")])
            return
        self._send(200, data)

    def do_POST(self):  # noqa: N802 - http.server API
        state = self.server.state
        state["clients"].append(self.client_address[1])
        length = int(self.headers["Content-Length"])
        body = self.rfile.read(length)
        boundary = self.headers["Content-Type"].split("boundary=", 1)[1].encode()
        fields = {}
        for part in body.split(b"--" + boundary)[1:]:
            if part.startswith(b"--"):
                break
            head, _, value = part[2:].partition(b"\r\n\r\n")
            value = value[:-2]  # CRLF before the next boundary
            name = head.split(b'name="', 1)[1].split(b'"', 1)[0].decode()
            if name == "File":
                fields["File.filename"] = head.split(b'filename="', 1)[1].split(b'"', 1)[0].decode()
                fields[name] = value
            else:
                fields[name] = value.decode()
        state["posts"].append(fields)
        delay = state.get("post_delay", 0)
        if delay:
            time.sleep(delay)
        if state.get("reject"):
            reply = {"code": "111111", "messages": [{"field": "common_field", "message": -2}],
                     "data": None, "success": False}
        else:
            state["upload"][int(fields["Offset"]):] = fields["File"]
            reply = {"code": "000000", "messages": None, "data": {}, "success": True}
        self._send(200, json.dumps(reply).encode(), [("Content-Type", "application/json")])


class QuietServer(http.server.ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass  # a cancelled upload hangs up before the reply; that is expected


@pytest.fixture
def http_server():
    srv = QuietServer(("127.0.0.1", 0), FileHandler)
    srv.daemon_threads = True
    srv.state = {"files": {}, "clients": [], "ranges": [], "posts": [], "upload": bytearray()}
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    links = []

    def link(**kw):
        lk = net.PrinterLink("127.0.0.1", srv.server_address[1], **kw)
        links.append(lk)
        return lk

    yield srv, link
    for lk in links:
        lk.close(0.2)
    srv.shutdown()
    srv.server_close()


def test_http_get_keep_alive_range_and_chunked(http_server):
    srv, make_link = http_server
    data = os.urandom(10000)
    srv.state["files"]["/media/mmcblk0p2/local_1.mp4"] = data
    link = make_link()
    status, headers, body = link.http_get("/media/mmcblk0p2/local_1.mp4")
    assert status == 200 and body == data and headers["content-length"] == "10000"
    status, headers, body = link.http_get("/media/mmcblk0p2/local_1.mp4", range=(100, 199))
    assert status == 206 and body == data[100:200]
    assert headers["content-range"] == "bytes 100-199/10000"
    status, _, body = link.http_get("/media/mmcblk0p2/local_1.mp4", range=9990)
    assert status == 206 and body == data[9990:]
    status, _, body = link.http_get("/chunked")
    assert status == 200 and body == b"alpha-" + b"beta-" * 1000 + b"gamma"
    status, _, body = link.http_get("/missing")
    assert status == 404 and body == b"not found"
    # Every request went over one kept-alive TCP connection.
    assert len(set(srv.state["clients"])) == 1
    assert srv.state["ranges"][1:3] == ["bytes=100-199", "bytes=9990-"]
    assert link.stats()["http_bytes_received"] > 15000
    with pytest.raises(ValueError):
        link.http_get("no-slash")
    with pytest.raises(net.ProtocolError):
        link.http_get("/media/mmcblk0p2/local_1.mp4", max_body=100)


def _upload_events(link, timeout=10.0):
    return collect(link, lambda ev: any(e["type"] == "upload_done" for e in ev), timeout)


def test_multipart_upload_fields_and_body_md5(http_server, tmp_path):
    srv, make_link = http_server
    data = os.urandom(5500)
    src = tmp_path / "part.goo"
    src.write_bytes(data)
    link = make_link()
    uuid = link.upload(src, "part.goo", chunk=1000, check=True)
    events = _upload_events(link)
    done = events[-1]
    md5 = hashlib.md5(data).hexdigest()
    assert done["ok"] and not done["cancelled"] and done["error"] == "" and done["error_code"] == ""
    assert done["uuid"] == uuid and len(uuid) == 32
    assert done["md5"] == md5 and done["sent"] == done["total"] == 5500
    posts = srv.state["posts"]
    assert [p["Offset"] for p in posts] == [str(n) for n in range(0, 5500, 1000)]
    assert list(posts[0]) == ["S-File-MD5", "Check", "Offset", "Uuid", "TotalSize", "filename",
                              "File.filename", "File"]
    assert {p["S-File-MD5"] for p in posts} == {md5}
    assert {p["Uuid"] for p in posts} == {uuid}
    assert {p["TotalSize"] for p in posts} == {"5500"}
    assert {p["Check"] for p in posts} == {"1"}
    assert {p["filename"] for p in posts} == {"part.goo"}
    assert {p["File.filename"] for p in posts} == {"part.goo"}
    assert hashlib.md5(bytes(srv.state["upload"])).hexdigest() == md5
    assert len(set(srv.state["clients"])) == 1  # keep-alive across chunks
    phases = [(e["phase"], e["sent"]) for e in events if e["type"] == "upload_progress"]
    assert phases[0] == ("hash", 0) and ("hash", 5500) in phases and phases[-1] == ("send", 5500)


def test_upload_uses_caller_md5_uuid_and_offset(http_server, tmp_path):
    srv, make_link = http_server
    data = os.urandom(3000)
    src = tmp_path / "x.goo"
    src.write_bytes(data)
    link = make_link()
    given = "ABCDEF0123456789abcdef0123456789"
    srv.state["upload"] = bytearray(data[:1000])
    uuid = link.upload(str(src), "x.goo", md5=given, chunk=1024, check=False, uuid="u-1", offset=1000)
    events = _upload_events(link)
    assert uuid == "u-1" and events[-1]["ok"]
    assert not any(e.get("phase") == "hash" for e in events)
    posts = srv.state["posts"]
    assert {p["S-File-MD5"] for p in posts} == {given.lower()}
    assert [p["Offset"] for p in posts] == ["1000", "2024"]
    assert {p["Check"] for p in posts} == {"0"}
    assert bytes(srv.state["upload"]) == data


def test_upload_rejection_and_empty_file(http_server, tmp_path):
    srv, make_link = http_server
    src = tmp_path / "r.goo"
    src.write_bytes(b"abc")
    link = make_link()
    srv.state["reject"] = True
    link.upload(src, "r.goo")
    done = _upload_events(link)[-1]
    assert not done["ok"] and done["error_code"] == "rejected" and "111111" in done["response"]
    assert done["http_status"] == 200 and done["sent"] == 0
    srv.state["reject"] = False
    srv.state["posts"].clear()
    empty = tmp_path / "e.goo"
    empty.write_bytes(b"")
    link.upload(empty, "e.goo")
    done = _upload_events(link)[-1]
    assert done["ok"] and done["total"] == 0
    assert len(srv.state["posts"]) == 1 and srv.state["posts"][0]["File"] == b""
    assert srv.state["posts"][0]["S-File-MD5"] == hashlib.md5(b"").hexdigest()


def test_upload_argument_checks_and_cancel(http_server, tmp_path):
    srv, make_link = http_server
    src = tmp_path / "c.goo"
    src.write_bytes(os.urandom(20000))
    link = make_link()
    for bad in ('a"b', "a\r\nb", "", "a\\b"):
        with pytest.raises(ValueError):
            link.upload(src, bad)
    with pytest.raises(ValueError):
        link.upload(src, "ok.goo", md5="xyz")
    assert link.cancel_upload() is False
    srv.state["post_delay"] = 0.3
    link.upload(src, "c.goo", chunk=1000)
    with pytest.raises(RuntimeError):
        link.upload(src, "c.goo")
    collect(link, lambda ev: any(e.get("phase") == "send" for e in ev))
    assert link.cancel_upload() is True
    done = _upload_events(link)[-1]
    assert done["cancelled"] and not done["ok"] and done["error_code"] == "cancelled"
    assert 0 < done["sent"] < 20000
    missing = link.upload(tmp_path / "nope.goo", "nope.goo")
    done = _upload_events(link)[-1]
    assert done["uuid"] == missing and done["error_code"] == "file" and not done["ok"]


def _download_events(link, timeout=10.0):
    return collect(link, lambda ev: any(e["type"] == "download_done" for e in ev), timeout)


def test_download_full_resume_and_errors(http_server, tmp_path):
    srv, make_link = http_server
    data = os.urandom(200000)
    srv.state["files"]["/media/mmcblk0p2/local_7.mp4"] = data
    link = make_link()
    dest = tmp_path / "sub" / "video.mp4"
    link.download("/media/mmcblk0p2/local_7.mp4", dest)
    events = _download_events(link)
    done = events[-1]
    assert done["ok"] and done["received"] == done["total"] == len(data) and done["resumed_from"] == 0
    assert dest.read_bytes() == data and not (tmp_path / "sub" / "video.mp4.part").exists()
    assert any(e["type"] == "download_progress" for e in events)

    # Resume from an existing .part with Range.
    dest2 = tmp_path / "resume.mp4"
    (tmp_path / "resume.mp4.part").write_bytes(data[:50000])
    link.download(f"http://127.0.0.1:{srv.server_address[1]}/media/mmcblk0p2/local_7.mp4", str(dest2))
    done = _download_events(link)[-1]
    assert done["ok"] and done["resumed_from"] == 50000 and done["http_status"] == 206
    assert dest2.read_bytes() == data and srv.state["ranges"][-1] == "bytes=50000-"

    # A server that ignores Range sends everything: the .part restarts.
    srv.state["honour_range"] = False
    dest3 = tmp_path / "norange.mp4"
    (tmp_path / "norange.mp4.part").write_bytes(b"garbage")
    link.download("/media/mmcblk0p2/local_7.mp4", dest3)
    done = _download_events(link)[-1]
    assert done["ok"] and done["http_status"] == 200 and dest3.read_bytes() == data
    srv.state["honour_range"] = True

    # A complete .part gets 416 and is simply renamed.
    dest4 = tmp_path / "complete.mp4"
    (tmp_path / "complete.mp4.part").write_bytes(data)
    link.download("/media/mmcblk0p2/local_7.mp4", dest4)
    done = _download_events(link)[-1]
    assert done["ok"] and done["http_status"] == 416 and dest4.read_bytes() == data

    # 404 leaves nothing behind.
    dest5 = tmp_path / "missing.mp4"
    link.download("/nope.goo", dest5)
    done = _download_events(link)[-1]
    assert not done["ok"] and done["error_code"] == "http_status" and done["http_status"] == 404
    assert not dest5.exists() and not (tmp_path / "missing.mp4.part").exists()
    with pytest.raises(ValueError):
        link.download("relative/path", tmp_path / "x")
    assert link.cancel_download() is False


# ---------------------------------------------------------------- discovery


class UdpResponder:
    def __init__(self, reply, ignore_first=0):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.1)
        self.port = self.sock.getsockname()[1]
        self.reply = reply
        self.ignore_first = ignore_first
        self.probes: list[bytes] = []
        self._stop = False
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        while not self._stop:
            try:
                data, addr = self.sock.recvfrom(2048)
            except (socket.timeout, TimeoutError):
                continue
            except OSError:
                return
            self.probes.append(data)
            if len(self.probes) > self.ignore_first:
                self.sock.sendto(self.reply, addr)

    def close(self):
        self._stop = True
        self.thread.join(2)
        self.sock.close()


SDCP_REPLY = json.dumps({"Id": "xxx", "Data": {
    "Name": "Mars", "MachineName": "Mars 5 Ultra", "BrandName": "ELEGOO", "MainboardIP": "127.0.0.1",
    "MainboardID": "ba95517be2550100", "ProtocolVersion": "V3.0.0", "FirmwareVersion": "V1.4.3"}}).encode()


def test_discovery_unicast_reply_returns_early():
    responder = UdpResponder(SDCP_REPLY)
    try:
        start = time.monotonic()
        entries = net.discover(hosts=["127.0.0.1"], port=responder.port, broadcast=False, timeout=2.0)
        elapsed = time.monotonic() - start
    finally:
        responder.close()
    assert responder.probes[0] == b"M99999"
    assert len(entries) == 1
    entry = entries[0]
    assert entry["sender"] == "127.0.0.1" and entry["port"] == responder.port
    assert entry["reply"]["Data"]["MainboardID"] == "ba95517be2550100"
    assert elapsed < 1.0


def test_discovery_retries_three_times_400ms_apart():
    responder = UdpResponder(SDCP_REPLY, ignore_first=2)
    try:
        start = time.monotonic()
        entries = net.discover(hosts=["127.0.0.1"], port=responder.port, broadcast=False)
        elapsed = time.monotonic() - start
    finally:
        responder.close()
    assert len(responder.probes) == 3
    assert [e["sender"] for e in entries] == ["127.0.0.1"]
    assert 0.7 < elapsed < 1.6


def test_discovery_without_reply_waits_the_window_and_dedupes():
    responder = UdpResponder(b"", ignore_first=99)
    try:
        start = time.monotonic()
        entries = net.discover(hosts=["127.0.0.1", "127.0.0.1"], port=responder.port,
                               broadcast=False, timeout=0.6, retries=2, interval=0.2)
        elapsed = time.monotonic() - start
    finally:
        responder.close()
    assert entries == []
    assert len(responder.probes) == 2  # duplicate hosts are probed once per round
    assert 0.5 < elapsed < 1.5


def test_discovery_malformed_reply_becomes_error_entry():
    responder = UdpResponder(b"not json at all")
    try:
        entries = net.discover(hosts=["127.0.0.1"], port=responder.port, broadcast=False, timeout=1.0)
    finally:
        responder.close()
    assert len(entries) == 1
    assert entries[0]["kind"] == "malformed" and entries[0]["sender"] == "127.0.0.1"
    assert "JSON" in entries[0]["error"] and entries[0]["raw"] == b"not json at all"
    responder = UdpResponder(b"[1, 2]\x00")
    try:
        entries = net.discover(hosts=["127.0.0.1"], port=responder.port, broadcast=False, timeout=1.0)
    finally:
        responder.close()
    assert entries[0]["error"] == "reply is not a JSON object"


def test_discovery_argument_checks_and_resolve_issue():
    with pytest.raises(ValueError):
        net.discover(port=0)
    with pytest.raises(ValueError):
        net.discover(timeout=0)
    entries = net.discover(hosts=["no-such-printer.invalid"], broadcast=False, timeout=0.2)
    assert entries and entries[0]["kind"] == "resolve" and entries[0]["target"] == "no-such-printer.invalid"


def test_interfaces_report_loopback_and_flags():
    items = net.interfaces()
    assert any(i["loopback"] and i["address"].startswith("127.") for i in items)
    for item in items:
        assert set(item) == {"name", "address", "netmask", "broadcast", "up", "loopback", "point_to_point"}
        socket.inet_aton(item["broadcast"])
