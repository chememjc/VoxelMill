// RtspTestServer: see sim_rtsp.hpp.
//
// net_socket.hpp first (platform socket headers before <windows.h>).
#include "net_socket.hpp"

#include "../video/rtp_h264.hpp"
#include "../video/rtsp.hpp"
#include "net_hash.hpp"
#include "net_random.hpp"
#include "sim_rtsp.hpp"

#ifdef _WIN32
#include <mstcpip.h>
#ifndef SIO_UDP_CONNRESET
#define SIO_UDP_CONNRESET _WSAIOW(IOC_VENDOR, 12)
#endif
#else
#include <arpa/inet.h>
#endif

#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <map>
#include <mutex>
#include <sstream>
#include <thread>

namespace voxelmill::net {

using video::RtspMessage;
using video::RtspParser;

namespace {

double now_s() { return std::chrono::duration<double>(Clock::now().time_since_epoch()).count(); }

std::string hex8(uint32_t v) {
  char buf[16];
  std::snprintf(buf, sizeof(buf), "%08X", v);
  return buf;
}

uint32_t random32() {
  uint8_t r[4];
  random_bytes(r, 4);
  return (static_cast<uint32_t>(r[0]) << 24) | (static_cast<uint32_t>(r[1]) << 16) |
         (static_cast<uint32_t>(r[2]) << 8) | r[3];
}

void put32(std::string* s, uint32_t v) {
  for (int i = 3; i >= 0; --i) s->push_back(static_cast<char>((v >> (8 * i)) & 0xFF));
}

Socket udp_bound(uint32_t ip, int port) {
  Socket s = make_socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
#ifdef _WIN32
  BOOL off = FALSE;
  DWORD bytes = 0;
  WSAIoctl(s.get(), SIO_UDP_CONNRESET, &off, sizeof(off), nullptr, 0, &bytes, nullptr, nullptr);
#endif
  sockaddr_in a{};
  a.sin_family = AF_INET;
  a.sin_addr.s_addr = htonl(ip);
  a.sin_port = htons(static_cast<uint16_t>(port));
  if (::bind(s.get(), reinterpret_cast<sockaddr*>(&a), sizeof(a)) != 0) return Socket();
  set_nonblocking(s.get(), true);
  return s;
}

int sock_port(sock_t s) {
  sockaddr_in a{};
  socklen_t len = sizeof(a);
  if (::getsockname(s, reinterpret_cast<sockaddr*>(&a), &len) != 0) return 0;
  return ntohs(a.sin_port);
}

struct Session {
  std::string id;
  int conn = -1;                 // connection that created it
  uint32_t client_ip = 0;
  int client_rtp = 0, client_rtcp = 0;
  Socket rtp, rtcp;
  int server_rtp = 0;
  bool playing = false;
  size_t au = 0;                 // next access unit
  uint64_t frames = 0;           // frames sent (timestamp clock)
  uint16_t seq = 0;
  uint32_t ts_base = 0;
  uint32_t ssrc = 0;
  double last_activity = 0.0;
  double next_sr = 0.0;
  uint64_t packet_counter = 0;
  uint32_t sent_packets = 0, sent_octets = 0;
  std::string held;              // reorder_every: packet waiting to go after the next
  bool finished = false;         // non-loop stream ended
};

struct Conn {
  Socket sock;
  RtspParser parser;
  uint32_t peer_ip = 0;
  std::string out;
};

}  // namespace

struct RtspTestServer::Impl {
  RtspTestOptions opt;
  std::vector<std::string> sprop;            // SPS, PPS
  std::vector<std::vector<std::string>> units;   // per access unit: RTP payloads (no header)
  std::vector<bool> unit_key;
  std::string profile_level_id;

  Socket listener;
  int port = 0;
  uint32_t host_ip = 0;
  WakePair wake;
  std::thread thread;
  std::atomic<bool> stop{false};
  bool started = false;

  mutable std::mutex mu;
  std::vector<std::string> log;
  RtspTestStats st;

  std::map<int, Conn> conns;
  int next_conn = 1;
  std::map<std::string, Session> sessions;
  double next_frame = 0.0;

  void prepare() {
    std::vector<std::string> nals =
        video::split_annexb(reinterpret_cast<const uint8_t*>(opt.h264.data()), opt.h264.size());
    std::string sps, pps;
    for (const std::string& n : nals) {
      uint8_t t = static_cast<uint8_t>(n[0]) & 0x1F;
      if (t == 7 && sps.empty()) sps = n;
      if (t == 8 && pps.empty()) pps = n;
    }
    if (sps.empty() || pps.empty()) throw std::invalid_argument("the H.264 stream has no SPS/PPS");
    sprop = {sps, pps};
    if (sps.size() >= 4) {
      char buf[8];
      std::snprintf(buf, sizeof(buf), "%02x%02x%02x", static_cast<uint8_t>(sps[1]), static_cast<uint8_t>(sps[2]),
                    static_cast<uint8_t>(sps[3]));
      profile_level_id = buf;
    }
    size_t mtu = static_cast<size_t>(std::max(16, opt.mtu));
    bool any_key = false;
    for (const auto& au : video::group_access_units(nals)) {
      std::vector<std::string> vcl;
      bool key = false;
      for (const std::string& n : au) {
        uint8_t t = static_cast<uint8_t>(n[0]) & 0x1F;
        if (t == 5) key = true;
        if (t >= 1 && t <= 5) vcl.push_back(n);
      }
      if (vcl.empty()) continue;
      if (!any_key && !key) continue;   // the stream must start at an IDR
      any_key = any_key || key;
      std::vector<std::string> payloads;
      if (key && opt.inband_params) {
        std::string stap = video::build_stap_a(sprop);
        if (opt.stap && stap.size() <= mtu) {
          payloads.push_back(stap);
        } else {
          for (const std::string& p : sprop)
            for (std::string& q : video::packetize_nal(p, mtu)) payloads.push_back(std::move(q));
        }
      }
      for (const std::string& n : vcl)
        for (std::string& q : video::packetize_nal(n, mtu)) payloads.push_back(std::move(q));
      units.push_back(std::move(payloads));
      unit_key.push_back(key);
    }
    if (units.empty()) throw std::invalid_argument("the H.264 stream has no IDR picture");
  }

  std::string base_url() const {
    return "rtsp://" + opt.host + ":" + std::to_string(port) + opt.path;
  }

  std::string sdp() const {
    std::string sp = base64_encode(sprop[0].data(), sprop[0].size()) + "," +
                     base64_encode(sprop[1].data(), sprop[1].size());
    std::ostringstream o;
    o << "v=0\r\n"
      << "o=- " << port << " 1 IN IP4 " << opt.host << "\r\n"
      << "s=VoxelMill RTSP test server\r\n"
      << "c=IN IP4 0.0.0.0\r\n"
      << "t=0 0\r\n"
      << "a=control:*\r\n"
      << "a=range:npt=0-\r\n"
      << "m=video 0 RTP/AVP 96\r\n"
      << "a=rtpmap:96 H264/90000\r\n"
      << "a=fmtp:96 packetization-mode=1;profile-level-id=" << profile_level_id
      << ";sprop-parameter-sets=" << sp << "\r\n"
      << "a=framerate:" << opt.fps << "\r\n"
      << "a=control:track0\r\n";
    return o.str();
  }

  // "rtsp://h:p/video/track0" or "/video/track0" -> "/video/track0".
  static std::string uri_path(const std::string& uri) {
    if (uri.compare(0, 7, "rtsp://") == 0) {
      size_t slash = uri.find('/', 7);
      return slash == std::string::npos ? "/" : uri.substr(slash);
    }
    return uri;
  }

  bool path_ok(const std::string& uri) const {
    if (uri == "*") return true;
    std::string p = uri_path(uri);
    if (p.compare(0, opt.path.size(), opt.path) != 0) return false;
    return p.size() == opt.path.size() || p[opt.path.size()] == '/';
  }

  void reply(Conn& c, const RtspMessage& req, int status, const char* reason,
             const std::vector<std::pair<std::string, std::string>>& headers = {},
             const std::string& body = "") {
    std::string r = "RTSP/1.0 " + std::to_string(status) + " " + reason + "\r\nCSeq: " + req.header("cseq") +
                    "\r\nServer: VoxelMill RTSP test server\r\n";
    for (const auto& kv : headers) r += kv.first + ": " + kv.second + "\r\n";
    if (!body.empty()) r += "Content-Length: " + std::to_string(body.size()) + "\r\n";
    r += "\r\n" + body;
    c.out += r;
  }

  Session* find_session(const RtspMessage& req) {
    std::string id = video::parse_session(req.header("session")).id;
    auto it = sessions.find(id);
    return it == sessions.end() ? nullptr : &it->second;
  }

  void handle(int conn_id, Conn& c, const RtspMessage& req) {
    {
      std::lock_guard<std::mutex> lock(mu);
      std::string line = req.method + " " + req.uri;
      if (req.method == "SETUP") line += " | Transport: " + req.header("transport");
      log.push_back(line);
    }
    double t = now_s();
    Session* s = req.has_header("session") ? find_session(req) : nullptr;
    if (s) s->last_activity = t;
    if (req.response) return;
    if (!path_ok(req.uri)) {
      reply(c, req, 404, "Not Found");
      return;
    }
    const std::string& m = req.method;
    if (m == "OPTIONS") {
      if (s) {
        std::lock_guard<std::mutex> lock(mu);
        ++st.keepalives;
      }
      reply(c, req, 200, "OK", {{"Public", "OPTIONS, DESCRIBE, SETUP, PLAY, PAUSE, TEARDOWN, GET_PARAMETER"}});
    } else if (m == "DESCRIBE") {
      reply(c, req, 200, "OK",
            {{"Content-Type", "application/sdp"}, {"Content-Base", base_url() + "/"}}, sdp());
    } else if (m == "SETUP") {
      video::TransportInfo tr = video::parse_transport(req.header("transport"));
      if ((tr.tcp && opt.refuse_tcp) || tr.multicast || tr.client_rtp <= 0) {
        if (tr.tcp) {
          std::lock_guard<std::mutex> lock(mu);
          ++st.refused_tcp;
        }
        reply(c, req, 461, "Unsupported Transport");
        return;
      }
      if (tr.tcp) {
        reply(c, req, 461, "Unsupported Transport");   // interleaving is not implemented
        return;
      }
      if (static_cast<int>(sessions.size()) >= opt.max_sessions) {
        reply(c, req, 453, "Not Enough Bandwidth");
        return;
      }
      // Like the printer's firmware, misread client_port unless the lower
      // transport is spelled out ("RTP/AVP/UDP"): a bare "RTP/AVP;unicast"
      // gets its video sent to a port nobody listens on.
      if (req.header("transport").find("RTP/AVP/UDP") == std::string::npos) {
        tr.client_rtp = 2070112256 & 0xffff;
        tr.client_rtcp = tr.client_rtp + 1;
      }
      Session ns;
      ns.id = hex8(random32()) + hex8(random32());
      ns.conn = conn_id;
      ns.client_ip = c.peer_ip;
      ns.client_rtp = tr.client_rtp;
      ns.client_rtcp = tr.client_rtcp;
      for (int attempt = 0; attempt < 64 && !ns.rtcp.valid(); ++attempt) {
        Socket a = udp_bound(host_ip, 0);
        if (!a.valid()) continue;
        int p = sock_port(a.get());
        if (p & 1) continue;
        Socket b = udp_bound(host_ip, p + 1);
        if (!b.valid()) continue;
        ns.rtp = std::move(a);
        ns.rtcp = std::move(b);
        ns.server_rtp = p;
      }
      if (!ns.rtcp.valid()) {
        reply(c, req, 500, "Internal Server Error");
        return;
      }
      ns.seq = static_cast<uint16_t>(random32());
      ns.ts_base = random32();
      ns.ssrc = random32();
      ns.last_activity = t;
      std::string transport = "RTP/AVP;unicast;client_port=" + std::to_string(tr.client_rtp) + "-" +
                              std::to_string(tr.client_rtcp) + ";server_port=" + std::to_string(ns.server_rtp) +
                              "-" + std::to_string(ns.server_rtp + 1) + ";ssrc=" + hex8(ns.ssrc);
      std::string id = ns.id;
      sessions.emplace(id, std::move(ns));
      {
        std::lock_guard<std::mutex> lock(mu);
        ++st.sessions_created;
        st.sessions_active = static_cast<int64_t>(sessions.size());
      }
      reply(c, req, 200, "OK",
            {{"Transport", transport}, {"Session", id + ";timeout=" + std::to_string(opt.session_timeout)}});
    } else if (m == "PLAY" || m == "PAUSE" || m == "GET_PARAMETER" || m == "TEARDOWN") {
      if (!s) {
        reply(c, req, 454, "Session Not Found");
        return;
      }
      std::string sess = s->id + ";timeout=" + std::to_string(opt.session_timeout);
      if (m == "PLAY") {
        if (!s->playing) {
          s->playing = true;
          s->au = 0;
          s->next_sr = t + 1.0;
        }
        uint32_t rtptime = s->ts_base + static_cast<uint32_t>(s->frames * 90000.0 / opt.fps);
        {
          std::lock_guard<std::mutex> lock(mu);
          ++st.plays;
        }
        reply(c, req, 200, "OK",
              {{"Session", sess},
               {"Range", "npt=0.000-"},
               {"RTP-Info", "url=" + base_url() + "/track0;seq=" + std::to_string(s->seq) +
                                ";rtptime=" + std::to_string(rtptime)}});
      } else if (m == "PAUSE") {
        s->playing = false;
        reply(c, req, 200, "OK", {{"Session", sess}});
      } else if (m == "GET_PARAMETER") {
        {
          std::lock_guard<std::mutex> lock(mu);
          ++st.keepalives;
        }
        reply(c, req, 200, "OK", {{"Session", sess}});
      } else {
        reply(c, req, 200, "OK", {{"Session", sess}});
        std::string gone = s->id;
        sessions.erase(gone);
        std::lock_guard<std::mutex> lock(mu);
        ++st.teardowns;
        st.sessions_active = static_cast<int64_t>(sessions.size());
      }
    } else {
      reply(c, req, 501, "Not Implemented");
    }
  }

  void send_to(Session& s, sock_t from, int dst_port, const std::string& data) {
    sockaddr_in a{};
    a.sin_family = AF_INET;
    a.sin_addr.s_addr = htonl(s.client_ip);
    a.sin_port = htons(static_cast<uint16_t>(dst_port));
    ::sendto(from, data.data(), static_cast<int>(data.size()), 0, reinterpret_cast<sockaddr*>(&a), sizeof(a));
  }

  void send_rtp(Session& s, const std::string& pkt) {
    ++s.packet_counter;
    if (opt.drop_every > 0 && s.packet_counter % static_cast<uint64_t>(opt.drop_every) == 0) {
      std::lock_guard<std::mutex> lock(mu);
      ++st.packets_dropped;
      return;
    }
    if (opt.reorder_every > 0 && s.held.empty() &&
        s.packet_counter % static_cast<uint64_t>(opt.reorder_every) == 0) {
      s.held = pkt;
      return;
    }
    send_to(s, s.rtp.get(), s.client_rtp, pkt);
    size_t n = pkt.size();
    int64_t count = 1;
    if (!s.held.empty()) {
      ++count;
      send_to(s, s.rtp.get(), s.client_rtp, s.held);
      n += s.held.size();
      s.held.clear();
    }
    std::lock_guard<std::mutex> lock(mu);
    st.packets_sent += count;
    st.bytes_sent += static_cast<int64_t>(n);
  }

  void send_frame(Session& s) {
    if (s.finished) return;
    if (s.au >= units.size()) {
      if (!opt.loop) {
        // RTCP BYE: the stream is over.
        std::string bye;
        bye.push_back(static_cast<char>(0x81));
        bye.push_back(static_cast<char>(203));
        bye.push_back(0);
        bye.push_back(1);
        put32(&bye, s.ssrc);
        send_to(s, s.rtcp.get(), s.client_rtcp, bye);
        s.finished = true;
        std::lock_guard<std::mutex> lock(mu);
        ++st.byes_sent;
        return;
      }
      s.au = 0;
    }
    const std::vector<std::string>& pl = units[s.au++];
    uint32_t ts = s.ts_base + static_cast<uint32_t>(s.frames * 90000.0 / opt.fps);
    ++s.frames;
    for (size_t i = 0; i < pl.size(); ++i) {
      std::string pkt = video::build_rtp(96, s.seq++, ts, s.ssrc, i + 1 == pl.size(), pl[i]);
      ++s.sent_packets;
      s.sent_octets += static_cast<uint32_t>(pl[i].size());
      send_rtp(s, pkt);
    }
    std::lock_guard<std::mutex> lock(mu);
    ++st.frames_sent;
  }

  void send_sr(Session& s, double t) {
    std::string sr;
    sr.push_back(static_cast<char>(0x80));
    sr.push_back(static_cast<char>(200));
    sr.push_back(0);
    sr.push_back(6);
    put32(&sr, s.ssrc);
    double ntp = t + 2208988800.0;
    uint32_t msw = static_cast<uint32_t>(ntp);
    uint32_t lsw = static_cast<uint32_t>((ntp - msw) * 4294967296.0);
    put32(&sr, msw);
    put32(&sr, lsw);
    put32(&sr, s.ts_base + static_cast<uint32_t>(s.frames * 90000.0 / opt.fps));
    put32(&sr, s.sent_packets);
    put32(&sr, s.sent_octets);
    send_to(s, s.rtcp.get(), s.client_rtcp, sr);
  }

  void drain_udp(Session& s, bool rtcp_port, double t) {
    char buf[2048];
    for (int i = 0; i < 64; ++i) {
      int n = static_cast<int>(::recv(rtcp_port ? s.rtcp.get() : s.rtp.get(), buf, sizeof(buf), 0));
      if (n < 0) break;
      std::lock_guard<std::mutex> lock(mu);
      if (rtcp_port) {
        ++st.rtcp_received;
        if (opt.rtcp_keepalive) s.last_activity = t;
      } else {
        ++st.punch_received;
      }
    }
  }

  void accept_all() {
    for (;;) {
      sockaddr_in a{};
      socklen_t len = sizeof(a);
      sock_t fd = ::accept(listener.get(), reinterpret_cast<sockaddr*>(&a), &len);
      if (fd == kInvalidSocket) return;
      Conn c;
      c.sock = Socket(fd);
      set_nonblocking(fd, true);
      c.peer_ip = ntohl(a.sin_addr.s_addr);
      conns.emplace(next_conn++, std::move(c));
      std::lock_guard<std::mutex> lock(mu);
      ++st.connections;
    }
  }

  // Returns false when the connection should be closed.
  bool service_conn(int id, Conn& c) {
    char buf[8192];
    for (;;) {
      int n = static_cast<int>(::recv(c.sock.get(), buf, sizeof(buf), 0));
      if (n == 0) return false;
      if (n < 0) {
        int code = last_error();
        if (is_would_block(code) || is_interrupted(code)) break;
        return false;
      }
      c.parser.feed(buf, static_cast<size_t>(n));
    }
    try {
      RtspMessage m;
      while (c.parser.next(&m)) handle(id, c, m);
    } catch (const std::exception&) {
      return false;
    }
    return flush(c);
  }

  bool flush(Conn& c) {
    while (!c.out.empty()) {
      int n = static_cast<int>(::send(c.sock.get(), c.out.data(), static_cast<int>(c.out.size()), send_flags()));
      if (n > 0) {
        c.out.erase(0, static_cast<size_t>(n));
        continue;
      }
      int code = last_error();
      if (n < 0 && (is_would_block(code) || is_interrupted(code))) return true;
      return false;
    }
    return true;
  }

  void run() {
    next_frame = now_s();
    double period = 1.0 / (opt.fps > 0 ? opt.fps : 15.0);
    while (!stop) {
      double t = now_s();
      // Pace frames; after a stall skip ahead instead of bursting.
      if (t >= next_frame) {
        for (auto& kv : sessions)
          if (kv.second.playing) send_frame(kv.second);
        next_frame += period;
        if (next_frame < t - period) next_frame = t + period;
      }
      for (auto it = sessions.begin(); it != sessions.end();) {
        Session& s = it->second;
        if (s.playing && t >= s.next_sr) {
          send_sr(s, t);
          s.next_sr = t + 5.0;
        }
        if (t - s.last_activity > opt.session_timeout) {
          it = sessions.erase(it);
          std::lock_guard<std::mutex> lock(mu);
          ++st.timeouts;
          st.sessions_active = static_cast<int64_t>(sessions.size());
        } else {
          ++it;
        }
      }
      std::vector<pollfd_t> fds;
      std::vector<std::pair<int, std::string>> owners;   // 0 wake, 1 listener, 2 conn, 3 rtp, 4 rtcp
      auto add = [&](sock_t s, int kind, const std::string& key, short ev) {
        pollfd_t p{};
        p.fd = s;
        p.events = ev;
        fds.push_back(p);
        owners.emplace_back(kind, key);
      };
      add(wake.read_fd(), 0, "", POLLIN);
      add(listener.get(), 1, "", POLLIN);
      for (auto& kv : conns)
        add(kv.second.sock.get(), 2, std::to_string(kv.first),
            static_cast<short>(POLLIN | (kv.second.out.empty() ? 0 : POLLOUT)));
      for (auto& kv : sessions) {
        add(kv.second.rtp.get(), 3, kv.first, POLLIN);
        add(kv.second.rtcp.get(), 4, kv.first, POLLIN);
      }
      int wait_ms = std::max(0, static_cast<int>((next_frame - now_s()) * 1000.0));
      poll_fds(fds.data(), fds.size(), std::min(wait_ms, 200));
      if (stop) break;
      t = now_s();
      for (size_t i = 0; i < fds.size(); ++i) {
        if (!fds[i].revents) continue;
        int kind = owners[i].first;
        const std::string& key = owners[i].second;
        if (kind == 0) {
          wake.drain();
        } else if (kind == 1) {
          accept_all();
        } else if (kind == 2) {
          int id = std::atoi(key.c_str());
          auto it = conns.find(id);
          if (it == conns.end()) continue;
          if (!service_conn(id, it->second)) conns.erase(it);
        } else {
          auto it = sessions.find(key);
          if (it != sessions.end()) drain_udp(it->second, kind == 4, t);
        }
      }
    }
  }
};

RtspTestServer::RtspTestServer(RtspTestOptions options) : impl_(new Impl) { impl_->opt = std::move(options); }

RtspTestServer::~RtspTestServer() { stop(); }

void RtspTestServer::start() {
  Impl& d = *impl_;
  if (d.started) return;
  if (d.opt.fps <= 0) d.opt.fps = 15.0;
  if (d.opt.session_timeout <= 0) d.opt.session_timeout = 60;
  if (d.opt.path.empty() || d.opt.path[0] != '/') d.opt.path = "/" + d.opt.path;
  while (d.opt.path.size() > 1 && d.opt.path.back() == '/') d.opt.path.pop_back();
  d.prepare();
  if (!resolve_ipv4(d.opt.host, &d.host_ip)) throw std::invalid_argument("cannot resolve " + d.opt.host);
  d.listener = make_socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
  int one = 1;
  ::setsockopt(d.listener.get(), SOL_SOCKET, SO_REUSEADDR, reinterpret_cast<const char*>(&one), sizeof(one));
  sockaddr_in a{};
  a.sin_family = AF_INET;
  a.sin_addr.s_addr = htonl(d.host_ip);
  a.sin_port = htons(static_cast<uint16_t>(d.opt.port));
  if (::bind(d.listener.get(), reinterpret_cast<sockaddr*>(&a), sizeof(a)) != 0) throw_last("bind RTSP");
  if (::listen(d.listener.get(), 8) != 0) throw_last("listen RTSP");
  set_nonblocking(d.listener.get(), true);
  d.port = sock_port(d.listener.get());
  d.stop = false;
  d.started = true;
  d.thread = std::thread([&d] { d.run(); });
}

void RtspTestServer::stop() {
  Impl& d = *impl_;
  if (!d.started) return;
  d.stop = true;
  d.wake.signal();
  if (d.thread.joinable()) d.thread.join();
  d.conns.clear();
  d.sessions.clear();
  d.listener.close();
  d.started = false;
  std::lock_guard<std::mutex> lock(d.mu);
  d.st.sessions_active = 0;
}

bool RtspTestServer::running() const { return impl_->started; }
int RtspTestServer::port() const { return impl_->port; }
std::string RtspTestServer::url() const { return impl_->base_url(); }
int RtspTestServer::frame_count() const { return static_cast<int>(impl_->units.size()); }

std::vector<std::string> RtspTestServer::requests() const {
  std::lock_guard<std::mutex> lock(impl_->mu);
  return impl_->log;
}

RtspTestStats RtspTestServer::stats() const {
  std::lock_guard<std::mutex> lock(impl_->mu);
  return impl_->st;
}

// ------------------------------------------------------ simulator hook

namespace {

std::mutex g_video_mu;
std::string g_video;

bool read_file(const std::string& path, std::string* out) {
  std::ifstream f(path, std::ios::binary);
  if (!f) return false;
  std::ostringstream o;
  o << f.rdbuf();
  *out = o.str();
  return !out->empty();
}

}  // namespace

void sim_rtsp_set_video(const std::string& h264) {
  std::lock_guard<std::mutex> lock(g_video_mu);
  g_video = h264;
}

std::unique_ptr<SimRtspServer> sim_rtsp_factory() {
  std::string data;
  {
    std::lock_guard<std::mutex> lock(g_video_mu);
    data = g_video;
  }
  if (data.empty()) {
    const char* env = std::getenv("VOXELMILL_SIM_VIDEO");
    if (env && *env) read_file(env, &data);
  }
  if (data.empty()) return nullptr;
  RtspTestOptions o;
  o.h264 = data;
  try {
    std::unique_ptr<RtspTestServer> s(new RtspTestServer(o));
    s->start();
    return s;
  } catch (const std::exception&) {
    return nullptr;
  }
}

}  // namespace voxelmill::net
