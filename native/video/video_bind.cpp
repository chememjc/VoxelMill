// Python binding for live printer video: voxelmill._native.video
//
// Access it as `from voxelmill._native import video` (a pybind11 submodule).
// Blocking calls release the GIL; native threads never call Python.
// Socket errors surface as OSError / TimeoutError / net.ProtocolError (the
// translator registered by the net submodule), bad arguments as ValueError.
//
// Python API
// ----------
// FFmpeg (runtime-loaded; see voxelmill.ffmpeg_locate for the paths):
//   ffmpeg_load(paths: dict[str, str]) -> dict
//       keys "avutil", "avcodec", "swscale" (absolute paths, required) and
//       "swresample" (optional). Idempotent once it succeeded. Returns the
//       same dict as ffmpeg_probe().
//   ffmpeg_probe() -> dict: {"available": bool, "reason": str ("" when
//       available), "versions": {"avcodec": "61.19.101", "avutil": ...,
//       "swscale": ..., "swresample": ...}, "paths": {name: path},
//       "attempted": bool}
//   decode_annexb(data: bytes, max_frames=0) -> dict: decodes an Annex-B
//       H.264 stream; {"frames": int, "width": int, "height": int,
//       "errors": int, "last_frame": ndarray (h, w, 4) uint8 BGRA | None}
//
// class VideoSession(url, fps_cap=15.0, timeout=5.0, no_data_timeout=10.0,
//                    decode=True, client_port=0, user_agent="VoxelMill",
//                    jitter_depth=32, jitter_delay_ms=40.0,
//                    max_dimension=4096)
//   RTSP over UDP only (the printer refuses TCP). fps_cap 0 = uncapped.
//   start() -> None    returns at once; raises ValueError for a bad URL,
//       RuntimeError when decode=True and FFmpeg is not loaded or when
//       already started (a session runs once; make a new one to restart)
//   stop(timeout=2.0) -> None   sends TEARDOWN, joins; idempotent; also
//       called by __exit__ and on garbage collection
//   state -> str   "idle" | "connecting" | "playing" | "error" | "stopped"
//   error -> str   first failure ("" if none)
//   url -> str;  fps_cap -> float (read/write, applies at once)
//   frame_seq -> int   seq of the newest frame (0: none yet)
//   wakeup_fd() -> int  readable after a new frame or a state change, until
//       latest_frame() is called (QSocketNotifier)
//   latest_frame(newer_than=0) -> tuple[int, ndarray] | None
//       (seq, frame) when a frame with seq > newer_than exists. frame is a
//       read-only, zero-copy (height, width, 4) uint8 view in B, G, R, A
//       order (QImage.Format_ARGB32 / Format_RGB32 on little-endian;
//       bytesPerLine = frame.strides[0]). The view keeps its buffer alive;
//       the decoder never writes into a buffer a view still references.
//   wait_frame(timeout=5.0, newer_than=0) -> tuple[int, ndarray] | None
//       like latest_frame but waits (GIL released); None on timeout or
//       when the session ended
//   stats() -> dict: state, error, url, decode, fps_cap, packets, bytes,
//       packets_foreign, packets_bad, packets_wrong_pt, lost, late,
//       duplicates, reordered, rtcp_lost, jitter_ms, fu_a, stap_a,
//       sprop_inserted, waiting_for_idr, lost_units, access_units, keyframes,
//       damaged_units, units_dropped, frames_decoded, frames_output,
//       frames_throttled, frames_too_large, decode_errors, skip_nonref,
//       input_fps, output_fps, width, height, frame_seq, keepalives_sent,
//       keepalive_replies, rtcp_sent, rtcp_received, sender_reports,
//       punch_packets, teardown_sent, teardown_ok, server_requests,
//       session_timeout, client_rtp_port, client_rtcp_port,
//       server_rtp_port, server_rtcp_port, server_address, server,
//       session_id, control_url
//
// class TestRtspServer(data, host="127.0.0.1", port=0, path="/video",
//                      fps=15.0, mtu=1400, inband_params=False, stap=True,
//                      loop=True, session_timeout=60, rtcp_keepalive=True,
//                      refuse_tcp=True, max_sessions=2, drop_every=0,
//                      reorder_every=0)
//   data: Annex-B bytes or a path. Loopback RTSP/RTP server (see
//   native/net/sim_rtsp.hpp). start(), stop(), context manager; running,
//   port, url, frame_count; requests() -> list[str] ("METHOD uri", SETUP
//   adds " | Transport: ..."); stats() -> dict: connections,
//   sessions_created, sessions_active, plays, teardowns, timeouts,
//   refused_tcp, keepalives, packets_sent, bytes_sent, packets_dropped,
//   frames_sent, rtcp_received, punch_received, byes_sent
// set_sim_video(data) -> None   bytes or a path (normally
//   ffmpeg_locate.sim_video_path()): from then on a net_sim.PrinterSim
//   answers Cmd 386 Enable 1 with the URL of a TestRtspServer streaming it
//   (one per simulator, started on the first enable). Without it the hook
//   reads $VOXELMILL_SIM_VIDEO; with neither, VideoUrl keeps pointing at
//   PrinterSim.rtsp_port where nothing listens. b"" switches it off again.
//
// Protocol helpers (unit tests):
//   parse_rtsp_url(url) -> dict {host, port, path, user, password, url}
//   parse_sdp(text, base_url="") -> dict {has_video, payload_type,
//       encoding, clock_rate, session_control, control, control_url,
//       packetization_mode, profile_level_id, sprop_text,
//       sprop: list[bytes], framerate, width, height}
//   parse_transport(value) -> dict {tcp, multicast, client_rtp,
//       client_rtcp, server_rtp, server_rtcp, ssrc (int | None), source}
//   split_annexb(data) -> list[bytes];  packetize_nal(nal, max_payload)
//   build_stap_a(nals) -> bytes
//   build_rtp(pt, seq, ts, ssrc, marker, payload) -> bytes
//   class H264Depacketizer(sprop=[]): push(packet: bytes) -> list[dict
//       {data: bytes (Annex-B), timestamp, keyframe, damaged}]; flush();
//       stats() -> dict
//   class JitterBuffer(depth=32, max_delay_ms=40.0): push(packet, now_ms)
//       -> list[bytes] (released RTP packets, in order); poll(now_ms);
//       flush(); next_deadline_ms(now_ms) -> float; stats() -> dict
//
// Only platform-free headers are included here (no Winsock next to Python.h).
#include "ffmpeg_dyn.hpp"
#include "rtp_h264.hpp"
#include "rtsp.hpp"
#include "video_session.hpp"
#ifdef VOXELMILL_NET_SIM
#include "../net/sim_rtsp.hpp"
#endif

#include <pybind11/numpy.h>
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

#include <chrono>
#include <cstring>
#include <map>
#include <fstream>
#include <memory>
#include <sstream>
#include <thread>

namespace py = pybind11;
using namespace voxelmill::video;

namespace {

py::dict status_dict(const FfmpegStatus& st) {
  py::dict d;
  d["available"] = st.available;
  d["reason"] = st.available ? std::string() : st.reason;
  d["versions"] = st.versions;
  d["paths"] = st.paths;
  d["attempted"] = st.attempted;
  return d;
}

// Zero-copy BGRA view that owns a reference to its buffer.
py::array frame_array(const FrameRef& f) {
  auto* hold = new std::shared_ptr<std::vector<uint8_t>>(f.buffer);
  py::capsule owner(hold, [](void* p) { delete static_cast<std::shared_ptr<std::vector<uint8_t>>*>(p); });
  py::array a(py::dtype::of<uint8_t>(), {f.height, f.width, 4},
              {static_cast<py::ssize_t>(f.stride), static_cast<py::ssize_t>(4), static_cast<py::ssize_t>(1)},
              (*hold)->data(), owner);
  a.attr("setflags")(py::arg("write") = false);
  return a;
}

py::array copy_bgra(const std::vector<uint8_t>& buf, int w, int h) {
  py::array_t<uint8_t> a({h, w, 4});
  std::memcpy(a.mutable_data(), buf.data(), buf.size());
  return std::move(a);
}

std::string bytes_or_path(const py::object& o) {
  if (py::isinstance<py::bytes>(o)) return o.cast<std::string>();
  if (py::isinstance<py::bytearray>(o) || py::isinstance<py::memoryview>(o))
    return py::bytes(o.attr("tobytes")()).cast<std::string>();
  std::string path = py::module_::import("os").attr("fspath")(o).cast<std::string>();
  std::ifstream f(path, std::ios::binary);
  if (!f) throw std::invalid_argument("cannot read " + path);
  std::ostringstream s;
  s << f.rdbuf();
  return s.str();
}

py::dict stats_dict(const std::vector<Stat>& stats) {
  py::dict d;
  for (const Stat& s : stats) {
    const char* k = s.key.c_str();
    switch (s.kind) {
      case Stat::kInt: d[k] = s.i; break;
      case Stat::kFloat: d[k] = s.d; break;
      case Stat::kStr: d[k] = s.s; break;
      case Stat::kBool: d[k] = s.b; break;
    }
  }
  return d;
}

RtpPacket packet_from(const py::bytes& b) {
  std::string s = b;
  RtpPacket p;
  if (!parse_rtp(reinterpret_cast<const uint8_t*>(s.data()), s.size(), &p))
    throw std::invalid_argument("not an RTP version 2 packet");
  return p;
}

py::bytes packet_bytes(const RtpPacket& p) {
  return py::bytes(build_rtp(p.payload_type, p.seq, p.timestamp, p.ssrc, p.marker, p.payload));
}

py::list packet_list(const std::vector<RtpPacket>& v) {
  py::list out;
  for (const RtpPacket& p : v) out.append(packet_bytes(p));
  return out;
}

py::list units_list(const std::vector<AccessUnit>& v) {
  py::list out;
  for (const AccessUnit& u : v) {
    py::dict d;
    d["data"] = py::bytes(u.data);
    d["timestamp"] = u.timestamp;
    d["keyframe"] = u.keyframe;
    d["damaged"] = u.damaged;
    out.append(d);
  }
  return out;
}

struct GilFreeDelete {
  void operator()(VideoSession* p) const {
    if (PyGILState_Check()) {
      py::gil_scoped_release release;
      delete p;
    } else {
      delete p;
    }
  }
};

py::object latest_frame(VideoSession& s, int64_t newer_than) {
  FrameRef f;
  if (!s.latest(newer_than, &f)) return py::none();
  return py::make_tuple(f.seq, frame_array(f));
}

#ifdef VOXELMILL_NET_SIM
using voxelmill::net::RtspTestOptions;
using voxelmill::net::RtspTestServer;
struct ServerFreeDelete {
  void operator()(RtspTestServer* p) const {
    if (PyGILState_Check()) {
      py::gil_scoped_release release;
      delete p;
    } else {
      delete p;
    }
  }
};
#endif

}  // namespace

void bind_video(py::module_& parent) {
  py::module_ m = parent.def_submodule("video", "Printer camera: RTSP/RTP H.264 client with runtime FFmpeg");

  m.def("ffmpeg_load", [](const std::map<std::string, std::string>& paths) {
    FfmpegStatus st;
    {
      py::gil_scoped_release release;
      st = ffmpeg_load(paths);
    }
    return status_dict(st);
  }, py::arg("paths"));
  m.def("ffmpeg_probe", [] { return status_dict(ffmpeg_status()); });

  m.def("decode_annexb", [](py::bytes data, int max_frames) {
    std::string s = data;
    int frames = 0, errors = 0, w = 0, h = 0;
    std::vector<uint8_t> last;
    {
      py::gil_scoped_release release;
      H264Decoder dec;
      auto nals = split_annexb(reinterpret_cast<const uint8_t*>(s.data()), s.size());
      for (const auto& au : group_access_units(nals)) {
        std::string buf;
        for (const std::string& n : au) {
          buf.append("\0\0\0\1", 4);
          buf += n;
        }
        if (dec.send(reinterpret_cast<const uint8_t*>(buf.data()), buf.size()) < 0) ++errors;
        while (dec.receive()) {
          ++frames;
          w = dec.width();
          h = dec.height();
          last.assign(static_cast<size_t>(w) * h * 4, 0);
          if (!dec.to_bgra(last.data(), w * 4)) ++errors;
          if (max_frames > 0 && frames >= max_frames) break;
        }
        if (max_frames > 0 && frames >= max_frames) break;
      }
    }
    py::dict d;
    d["frames"] = frames;
    d["width"] = w;
    d["height"] = h;
    d["errors"] = errors;
    d["last_frame"] = frames ? py::object(copy_bgra(last, w, h)) : py::object(py::none());
    return d;
  }, py::arg("data"), py::arg("max_frames") = 0);

  // ---------------------------------------------------------- session
  py::class_<VideoSession, std::unique_ptr<VideoSession, GilFreeDelete>>(m, "VideoSession")
      .def(py::init([](const std::string& url, double fps_cap, double timeout, double no_data_timeout, bool decode,
                       int client_port, const std::string& user_agent, int jitter_depth, double jitter_delay_ms,
                       int max_dimension) {
             SessionOptions o;
             o.url = url;
             o.fps_cap = fps_cap;
             o.timeout = timeout;
             o.no_data_timeout = no_data_timeout;
             o.decode = decode;
             o.client_port = client_port;
             o.user_agent = user_agent;
             o.jitter_depth = jitter_depth;
             o.jitter_delay_ms = jitter_delay_ms;
             o.max_dimension = max_dimension;
             return std::unique_ptr<VideoSession, GilFreeDelete>(new VideoSession(o));
           }),
           py::arg("url"), py::arg("fps_cap") = 15.0, py::arg("timeout") = 5.0, py::arg("no_data_timeout") = 10.0,
           py::arg("decode") = true, py::arg("client_port") = 0, py::arg("user_agent") = "VoxelMill",
           py::arg("jitter_depth") = 32, py::arg("jitter_delay_ms") = 40.0, py::arg("max_dimension") = 4096)
      .def("start", &VideoSession::start, py::call_guard<py::gil_scoped_release>())
      .def("stop", &VideoSession::stop, py::arg("timeout") = 2.0, py::call_guard<py::gil_scoped_release>())
      .def_property_readonly("state", &VideoSession::state)
      .def_property_readonly("error", &VideoSession::error)
      .def_property_readonly("url", [](const VideoSession& s) { return s.options().url; })
      .def_property("fps_cap", &VideoSession::fps_cap, &VideoSession::set_fps_cap)
      .def_property_readonly("frame_seq", &VideoSession::frame_seq)
      .def("wakeup_fd", &VideoSession::wakeup_fd)
      .def("latest_frame", &latest_frame, py::arg("newer_than") = 0)
      .def("wait_frame", [](VideoSession& s, double timeout, int64_t newer_than) -> py::object {
        auto deadline = std::chrono::steady_clock::now() + std::chrono::duration<double>(timeout);
        for (;;) {
          py::object f = latest_frame(s, newer_than);
          if (!f.is_none()) return f;
          std::string st = s.state();
          if (st == "error" || st == "stopped") return py::none();
          if (std::chrono::steady_clock::now() >= deadline) return py::none();
          py::gil_scoped_release release;
          std::this_thread::sleep_for(std::chrono::milliseconds(10));
        }
      }, py::arg("timeout") = 5.0, py::arg("newer_than") = 0)
      .def("stats", [](const VideoSession& s) { return stats_dict(s.stats()); })
      .def("__enter__", [](VideoSession& s) -> VideoSession& {
        {
          py::gil_scoped_release release;
          s.start();
        }
        return s;
      }, py::return_value_policy::reference)
      .def("__exit__", [](VideoSession& s, py::args) {
        py::gil_scoped_release release;
        s.stop();
      });

  // ---------------------------------------------------------- helpers
  m.def("parse_rtsp_url", [](const std::string& text) {
    RtspUrl u;
    std::string err;
    if (!parse_rtsp_url(text, &u, &err)) throw std::invalid_argument("bad RTSP URL: " + err);
    py::dict d;
    d["host"] = u.host;
    d["port"] = u.port;
    d["path"] = u.path;
    d["user"] = u.user;
    d["password"] = u.password;
    d["url"] = u.url;
    return d;
  }, py::arg("url"));
  m.def("parse_sdp", [](const std::string& text, const std::string& base) {
    SdpInfo s = parse_sdp(text, base);
    py::dict d;
    d["has_video"] = s.has_video;
    d["payload_type"] = s.payload_type;
    d["encoding"] = s.encoding;
    d["clock_rate"] = s.clock_rate;
    d["session_control"] = s.session_control;
    d["control"] = s.control;
    d["control_url"] = s.control_url;
    d["packetization_mode"] = s.packetization_mode;
    d["profile_level_id"] = s.profile_level_id;
    d["sprop_text"] = s.sprop_text;
    py::list sp;
    for (const std::string& n : s.sprop) sp.append(py::bytes(n));
    d["sprop"] = sp;
    d["framerate"] = s.framerate;
    d["width"] = s.width;
    d["height"] = s.height;
    return d;
  }, py::arg("text"), py::arg("base_url") = "");
  m.def("parse_transport", [](const std::string& value) {
    TransportInfo t = parse_transport(value);
    py::dict d;
    d["tcp"] = t.tcp;
    d["multicast"] = t.multicast;
    d["client_rtp"] = t.client_rtp;
    d["client_rtcp"] = t.client_rtcp;
    d["server_rtp"] = t.server_rtp;
    d["server_rtcp"] = t.server_rtcp;
    d["ssrc"] = t.has_ssrc ? py::object(py::int_(t.ssrc)) : py::object(py::none());
    d["source"] = t.source;
    return d;
  }, py::arg("value"));
  m.def("split_annexb", [](py::bytes data) {
    std::string s = data;
    py::list out;
    for (const std::string& n : split_annexb(reinterpret_cast<const uint8_t*>(s.data()), s.size()))
      out.append(py::bytes(n));
    return out;
  }, py::arg("data"));
  m.def("packetize_nal", [](py::bytes nal, size_t max_payload) {
    py::list out;
    for (const std::string& p : packetize_nal(nal, max_payload)) out.append(py::bytes(p));
    return out;
  }, py::arg("nal"), py::arg("max_payload"));
  m.def("build_stap_a", [](const std::vector<py::bytes>& nals) {
    std::vector<std::string> v;
    for (const py::bytes& b : nals) v.push_back(b);
    return py::bytes(build_stap_a(v));
  }, py::arg("nals"));
  m.def("build_rtp", [](int pt, int seq, uint32_t ts, uint32_t ssrc, bool marker, py::bytes payload) {
    return py::bytes(build_rtp(static_cast<uint8_t>(pt), static_cast<uint16_t>(seq), ts, ssrc, marker, payload));
  }, py::arg("pt"), py::arg("seq"), py::arg("ts"), py::arg("ssrc"), py::arg("marker"), py::arg("payload"));

  py::class_<H264Depacketizer>(m, "H264Depacketizer")
      .def(py::init([](const std::vector<py::bytes>& sprop) {
             std::vector<std::string> v;
             for (const py::bytes& b : sprop) v.push_back(b);
             return new H264Depacketizer(v);
           }),
           py::arg("sprop") = std::vector<py::bytes>())
      .def("push", [](H264Depacketizer& d, py::bytes packet) {
        std::vector<AccessUnit> out;
        d.push(packet_from(packet), &out);
        return units_list(out);
      }, py::arg("packet"))
      .def("flush", [](H264Depacketizer& d) {
        std::vector<AccessUnit> out;
        d.flush(&out);
        return units_list(out);
      })
      .def("stats", [](const H264Depacketizer& d) {
        const DepacketizerStats& s = d.stats();
        py::dict r;
        r["packets"] = s.packets;
        r["nals"] = s.nals;
        r["access_units"] = s.access_units;
        r["fu_a"] = s.fu_a;
        r["stap_a"] = s.stap_a;
        r["dropped_fragments"] = s.dropped_fragments;
        r["truncated_nals"] = s.truncated_nals;
        r["annexb_payloads"] = s.annexb_payloads;
        r["unsupported"] = s.unsupported;
        r["waiting_for_idr"] = s.waiting_for_idr;
        r["sprop_inserted"] = s.sprop_inserted;
        r["lost_units"] = s.lost_units;
        return r;
      });

  py::class_<JitterBuffer>(m, "JitterBuffer")
      .def(py::init([](size_t depth, double max_delay_ms) { return new JitterBuffer(depth, max_delay_ms); }),
           py::arg("depth") = 32, py::arg("max_delay_ms") = 40.0)
      .def("push", [](JitterBuffer& j, py::bytes packet, double now_ms) {
        std::vector<RtpPacket> out;
        j.push(packet_from(packet), now_ms, &out);
        return packet_list(out);
      }, py::arg("packet"), py::arg("now_ms"))
      .def("poll", [](JitterBuffer& j, double now_ms) {
        std::vector<RtpPacket> out;
        j.poll(now_ms, &out);
        return packet_list(out);
      }, py::arg("now_ms"))
      .def("flush", [](JitterBuffer& j) {
        std::vector<RtpPacket> out;
        j.flush(&out);
        return packet_list(out);
      })
      .def("next_deadline_ms", &JitterBuffer::next_deadline_ms, py::arg("now_ms"))
      .def("stats", [](const JitterBuffer& j) {
        const JitterStats& s = j.stats();
        py::dict r;
        r["received"] = s.received;
        r["released"] = s.released;
        r["lost"] = s.lost;
        r["late"] = s.late;
        r["duplicates"] = s.duplicates;
        r["reordered"] = s.reordered;
        r["resyncs"] = s.resyncs;
        return r;
      });

#ifdef VOXELMILL_NET_SIM
  // ------------------------------------------------- loopback server
  py::class_<RtspTestServer, std::unique_ptr<RtspTestServer, ServerFreeDelete>>(m, "TestRtspServer")
      .def(py::init([](const py::object& data, const std::string& host, int port, const std::string& path,
                       double fps, int mtu, bool inband_params, bool stap, bool loop, int session_timeout,
                       bool rtcp_keepalive, bool refuse_tcp, int max_sessions, int drop_every, int reorder_every) {
             RtspTestOptions o;
             o.h264 = bytes_or_path(data);
             o.host = host;
             o.port = port;
             o.path = path;
             o.fps = fps;
             o.mtu = mtu;
             o.inband_params = inband_params;
             o.stap = stap;
             o.loop = loop;
             o.session_timeout = session_timeout;
             o.rtcp_keepalive = rtcp_keepalive;
             o.refuse_tcp = refuse_tcp;
             o.max_sessions = max_sessions;
             o.drop_every = drop_every;
             o.reorder_every = reorder_every;
             return std::unique_ptr<RtspTestServer, ServerFreeDelete>(new RtspTestServer(o));
           }),
           py::arg("data"), py::arg("host") = "127.0.0.1", py::arg("port") = 0, py::arg("path") = "/video",
           py::arg("fps") = 15.0, py::arg("mtu") = 1400, py::arg("inband_params") = false, py::arg("stap") = true,
           py::arg("loop") = true, py::arg("session_timeout") = 60, py::arg("rtcp_keepalive") = true,
           py::arg("refuse_tcp") = true, py::arg("max_sessions") = 2, py::arg("drop_every") = 0,
           py::arg("reorder_every") = 0)
      .def("start", &RtspTestServer::start, py::call_guard<py::gil_scoped_release>())
      .def("stop", &RtspTestServer::stop, py::call_guard<py::gil_scoped_release>())
      .def_property_readonly("running", &RtspTestServer::running)
      .def_property_readonly("port", &RtspTestServer::port)
      .def_property_readonly("url", &RtspTestServer::url)
      .def_property_readonly("frame_count", &RtspTestServer::frame_count)
      .def("requests", &RtspTestServer::requests)
      .def("stats", [](const RtspTestServer& s) {
        voxelmill::net::RtspTestStats st = s.stats();
        py::dict d;
        d["connections"] = st.connections;
        d["sessions_created"] = st.sessions_created;
        d["sessions_active"] = st.sessions_active;
        d["plays"] = st.plays;
        d["teardowns"] = st.teardowns;
        d["timeouts"] = st.timeouts;
        d["refused_tcp"] = st.refused_tcp;
        d["keepalives"] = st.keepalives;
        d["packets_sent"] = st.packets_sent;
        d["bytes_sent"] = st.bytes_sent;
        d["packets_dropped"] = st.packets_dropped;
        d["frames_sent"] = st.frames_sent;
        d["rtcp_received"] = st.rtcp_received;
        d["punch_received"] = st.punch_received;
        d["byes_sent"] = st.byes_sent;
        return d;
      })
      .def("__enter__", [](RtspTestServer& s) -> RtspTestServer& {
        {
          py::gil_scoped_release release;
          s.start();
        }
        return s;
      }, py::return_value_policy::reference)
      .def("__exit__", [](RtspTestServer& s, py::args) {
        py::gil_scoped_release release;
        s.stop();
      });

  m.def("set_sim_video", [](const py::object& data) { voxelmill::net::sim_rtsp_set_video(bytes_or_path(data)); },
        py::arg("data"));
  // The PrinterSim (net_sim) asks this factory for an RTSP server on the
  // first Cmd 386 Enable 1. Registered here, not from a static
  // initializer, because sim.cpp's factory slot is itself a dynamically
  // initialized global (initialization order across files is unspecified).
  voxelmill::net::sim_set_rtsp_factory(&voxelmill::net::sim_rtsp_factory);
#endif
}
