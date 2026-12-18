// VideoSession: see video_session.hpp.
//
// net_socket.hpp comes first: it pulls in the platform socket headers,
// which on Windows must precede anything that includes <windows.h>.
#include "../net/net_socket.hpp"

#include "../net/net_random.hpp"
#include "ffmpeg_dyn.hpp"
#include "rtp_h264.hpp"
#include "rtsp.hpp"
#include "video_session.hpp"

#ifdef _WIN32
#include <mstcpip.h>
#ifndef SIO_UDP_CONNRESET
#define SIO_UDP_CONNRESET _WSAIOW(IOC_VENDOR, 12)
#endif
#else
#include <arpa/inet.h>
#endif

#include <algorithm>
#include <cerrno>
#include <condition_variable>
#include <cstring>
#include <deque>
#include <mutex>
#include <stdexcept>
#include <thread>

namespace voxelmill::video {

using namespace voxelmill::net;

namespace {

double now_s() {
  return std::chrono::duration<double>(Clock::now().time_since_epoch()).count();
}

const double kReportInterval = 5.0;   // RFC 3550 minimum RTCP interval
const size_t kMaxQueuedUnits = 8;     // decode queue; overflow waits for an IDR
const int kTeardownMs = 1000;

struct Counters {
  int64_t packets = 0, bytes = 0, foreign = 0, bad = 0, wrong_pt = 0;
  int64_t units = 0, keyframes = 0, damaged = 0, dropped_overflow = 0;
  int64_t frames_decoded = 0, frames_output = 0, frames_throttled = 0, decode_errors = 0;
  int64_t frames_too_large = 0;
  int64_t keepalives = 0, keepalive_replies = 0, rtcp_sent = 0, rtcp_received = 0;
  int64_t punch = 0, teardown_sent = 0, teardown_ok = 0, server_requests = 0;
  double input_fps = 0.0, output_fps = 0.0;
  int width = 0, height = 0;
  bool skip_nonref = false;
  bool rtcp_bye = false;
  JitterStats jitter;
  DepacketizerStats depack;
  int64_t rtcp_lost = 0;
  double jitter_ms = 0.0;
  int64_t sender_reports = 0;
  // Session facts.
  int session_timeout = 0, client_rtp = 0, client_rtcp = 0, server_rtp = 0, server_rtcp = 0;
  std::string server_address, session_id, control_url, server_name;
};

struct Slot {
  std::shared_ptr<std::vector<uint8_t>> buf;
  int width = 0, height = 0, stride = 0;
  int64_t seq = 0;
  uint32_t ts = 0;
  double t = 0.0;
};

void udp_tune(sock_t s) {
  int size = 2 << 20;   // an IDR at 1080p is ~100 packets arriving at once
  ::setsockopt(s, SOL_SOCKET, SO_RCVBUF, reinterpret_cast<const char*>(&size), sizeof(size));
#ifdef _WIN32
  // Without this, an ICMP port-unreachable caused by our own hole-punch
  // packet makes the next recvfrom fail with WSAECONNRESET.
  BOOL off = FALSE;
  DWORD bytes = 0;
  WSAIoctl(s, SIO_UDP_CONNRESET, &off, sizeof(off), nullptr, 0, &bytes, nullptr, nullptr);
#endif
  set_nonblocking(s, true);
}

bool bind_udp(sock_t s, int port) {
  sockaddr_in a{};
  a.sin_family = AF_INET;
  a.sin_addr.s_addr = htonl(INADDR_ANY);
  a.sin_port = htons(static_cast<uint16_t>(port));
  return ::bind(s, reinterpret_cast<sockaddr*>(&a), sizeof(a)) == 0;
}

int local_port(sock_t s) {
  sockaddr_in a{};
  socklen_t len = sizeof(a);
  if (::getsockname(s, reinterpret_cast<sockaddr*>(&a), &len) != 0) return 0;
  return ntohs(a.sin_port);
}

// An even RTP port and RTP + 1 for RTCP (RFC 3550 11).
void open_udp_pair(int preferred, Socket* rtp, Socket* rtcp) {
  int last_code = 0;
  for (int attempt = 0; attempt < 64; ++attempt) {
    Socket a = make_socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    int want = preferred > 0 ? (preferred & ~1) + 2 * attempt : 0;
    if (want > 65534) break;
    if (!bind_udp(a.get(), want)) {
      last_code = last_error();
      if (preferred > 0) continue;
      throw NetError(last_code, "bind RTP port: " + error_text(last_code));
    }
    int port = local_port(a.get());
    if (port == 0 || (port & 1)) continue;
    Socket b = make_socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (!bind_udp(b.get(), port + 1)) {
      last_code = last_error();
      continue;
    }
    udp_tune(a.get());
    udp_tune(b.get());
    *rtp = std::move(a);
    *rtcp = std::move(b);
    return;
  }
  throw NetError(last_code, "no free even/odd UDP port pair for RTP/RTCP");
}

void send_udp(sock_t s, uint32_t ip, int port, const std::string& data) {
  if (!ip || port <= 0) return;
  sockaddr_in a{};
  a.sin_family = AF_INET;
  a.sin_addr.s_addr = htonl(ip);
  a.sin_port = htons(static_cast<uint16_t>(port));
  // Best effort: a lost RR or punch packet is harmless.
  ::sendto(s, data.data(), static_cast<int>(data.size()), 0, reinterpret_cast<sockaddr*>(&a), sizeof(a));
}

std::string status_text(const RtspMessage& m) {
  return std::to_string(m.status) + (m.reason.empty() ? "" : " " + m.reason);
}

}  // namespace

struct VideoSession::Impl {
  SessionOptions opt;
  RtspUrl url;

  // Threads and lifecycle.
  std::thread net_thread, dec_thread;
  std::atomic<bool> stop{false};
  bool started = false;
  bool stopped = false;
  WakePair net_wake;     // wakes the network thread's poll on stop()
  WakePair frame_wake;   // Python-facing: new frame or state change

  mutable std::mutex mu;   // state, error, counters, ring
  std::string state = "idle";
  std::string error;
  Counters c;
  Slot slots[3];
  int latest_slot = -1;
  int64_t frame_seq = 0;
  std::atomic<double> fps_cap{15.0};

  // Decode queue.
  std::mutex qmu;
  std::condition_variable qcv;
  std::deque<AccessUnit> queue;
  bool need_keyframe = false;
  std::unique_ptr<H264Decoder> decoder;

  // Network-thread-only state.
  Socket ctrl;
  RtspParser parser;
  int cseq = 0;
  std::string session_id;
  int session_timeout = 60;
  std::string play_url;
  bool use_get_parameter = false;
  bool session_up = false;
  Socket rtp, rtcp;
  uint32_t server_ip = 0;
  int server_rtp = 0, server_rtcp = 0;
  int payload_type = 96;
  uint32_t clock_rate = 90000;
  uint32_t own_ssrc = 0;
  int keepalive_cseq = -1;

  std::mutex done_mu;
  std::condition_variable done_cv;
  bool net_done = false, dec_done = false;   // guarded by done_mu

  void mark_done(bool* flag) {
    {
      std::lock_guard<std::mutex> lock(done_mu);
      *flag = true;
    }
    done_cv.notify_all();
  }

  void set_state(const std::string& s) {
    {
      std::lock_guard<std::mutex> lock(mu);
      if (state == "error" && s != "error") return;   // keep the first failure visible
      state = s;
    }
    frame_wake.signal();
  }
  void fail(const std::string& why) {
    {
      std::lock_guard<std::mutex> lock(mu);
      if (state != "error") {
        state = "error";
        error = why;
      }
    }
    frame_wake.signal();
  }

  // ------------------------------------------------------ RTSP requests

  std::string build_request(const std::string& method, const std::string& target,
                            const std::vector<std::pair<std::string, std::string>>& extra, int* cseq_out) {
    int n = ++cseq;
    if (cseq_out) *cseq_out = n;
    std::string text = method + " " + target + " RTSP/1.0\r\nCSeq: " + std::to_string(n) +
                       "\r\nUser-Agent: " + opt.user_agent + "\r\n";
    if (!session_id.empty()) text += "Session: " + session_id + "\r\n";
    for (const auto& kv : extra) text += kv.first + ": " + kv.second + "\r\n";
    text += "\r\n";
    return text;
  }

  // Answers a request the server sent us (rare: ANNOUNCE, SET_PARAMETER,
  // OPTIONS keepalive probes).
  void answer_server_request(const RtspMessage& m) {
    {
      std::lock_guard<std::mutex> lock(mu);
      ++c.server_requests;
    }
    bool ok = m.method == "OPTIONS" || m.method == "GET_PARAMETER";
    std::string reply = std::string("RTSP/1.0 ") + (ok ? "200 OK" : "501 Not Implemented") +
                        "\r\nCSeq: " + m.header("cseq") + "\r\n\r\n";
    try {
      send_all(ctrl.get(), reply.data(), reply.size(), 1000, nullptr);
    } catch (const std::exception&) {
    }
  }

  void note_message(const RtspMessage& m) {
    if (!m.response) {
      answer_server_request(m);
      return;
    }
    if (keepalive_cseq >= 0 && m.header("cseq") == std::to_string(keepalive_cseq)) {
      keepalive_cseq = -1;
      std::lock_guard<std::mutex> lock(mu);
      ++c.keepalive_replies;
    }
  }

  RtspMessage request(const std::string& method, const std::string& target,
                      const std::vector<std::pair<std::string, std::string>>& extra, int timeout_ms,
                      const std::atomic<bool>* cancel) {
    int n = 0;
    std::string text = build_request(method, target, extra, &n);
    send_all(ctrl.get(), text.data(), text.size(), timeout_ms, cancel);
    std::string want = std::to_string(n);
    auto deadline = Clock::now() + std::chrono::milliseconds(timeout_ms);
    char buf[8192];
    for (;;) {
      RtspMessage m;
      while (parser.next(&m)) {
        if (m.response && (m.header("cseq") == want || !m.has_header("cseq"))) return m;
        note_message(m);
      }
      int left = ms_until(deadline);
      if (left <= 0) throw NetTimeout("timed out waiting for the RTSP " + method + " reply");
      size_t got = recv_some(ctrl.get(), buf, sizeof(buf), left, cancel);
      if (got == 0) throw ProtocolError("the camera closed the RTSP connection during " + method);
      parser.feed(buf, got);
    }
  }

  void expect_ok(const std::string& method, const RtspMessage& m) {
    if (m.status == 200) return;
    std::string why = "RTSP " + method + " failed: " + status_text(m);
    if (m.status == 401) why += " (the camera asks for a login, which VoxelMill does not support)";
    if (m.status == 461) why += " (the camera refused RTP over UDP)";
    if (m.status == 453) why += " (the camera has no free stream slot)";
    throw ProtocolError(why);
  }

  // ------------------------------------------------------------- setup

  void setup() {
    int tmo = static_cast<int>(opt.timeout * 1000);
    ctrl = tcp_connect(url.host, url.port, tmo);
    set_nodelay(ctrl.get());
    // The UDP side is IPv4 (as is the printer); learn the server's address.
    sockaddr_storage peer{};
    socklen_t plen = sizeof(peer);
    if (::getpeername(ctrl.get(), reinterpret_cast<sockaddr*>(&peer), &plen) != 0) throw_last("getpeername");
    if (peer.ss_family != AF_INET)
      throw ProtocolError("the RTSP server answered over IPv6; only IPv4 video is supported");
    server_ip = ntohl(reinterpret_cast<sockaddr_in*>(&peer)->sin_addr.s_addr);
    if (stop) throw Cancelled();

    RtspMessage m = request("OPTIONS", url.url, {}, tmo, &stop);
    expect_ok("OPTIONS", m);
    use_get_parameter = m.header("public").find("GET_PARAMETER") != std::string::npos;
    {
      std::lock_guard<std::mutex> lock(mu);
      c.server_name = m.header("server");
    }

    m = request("DESCRIBE", url.url, {{"Accept", "application/sdp"}}, tmo, &stop);
    expect_ok("DESCRIBE", m);
    std::string base = m.header("content-base");
    if (base.empty()) base = m.header("content-location");
    if (base.empty()) base = url.url;
    SdpInfo sdp = parse_sdp(m.body, base);
    if (!sdp.has_video) throw ProtocolError("the camera's SDP has no video stream");
    if (ascii_lower(sdp.encoding) != "h264")
      throw ProtocolError("the camera's video is " + (sdp.encoding.empty() ? std::string("of unknown type") : sdp.encoding) +
                          ", not H.264");
    if (sdp.packetization_mode > 1)
      throw ProtocolError("H.264 packetization-mode " + std::to_string(sdp.packetization_mode) + " is not supported");
    payload_type = sdp.payload_type;
    clock_rate = sdp.clock_rate > 0 ? static_cast<uint32_t>(sdp.clock_rate) : 90000;
    depack.set_sprop(sdp.sprop);
    rtcp_rx.reset(new RtcpReceiver(own_ssrc, clock_rate));

    // The lower transport is spelled out: the printer's RTSP server
    // (ireader/media-server, Mars 5 Ultra V1.4.3) misreads client_port in a
    // bare "RTP/AVP;unicast" spec and streams to a garbage port.
    open_udp_pair(opt.client_port, &rtp, &rtcp);
    int cport = local_port(rtp.get());
    m = request("SETUP", sdp.control_url,
                {{"Transport", "RTP/AVP/UDP;unicast;client_port=" + std::to_string(cport) + "-" + std::to_string(cport + 1)}},
                tmo, &stop);
    expect_ok("SETUP", m);
    TransportInfo tr = parse_transport(m.header("transport"));
    if (tr.tcp) throw ProtocolError("the camera answered SETUP with a TCP transport");
    server_rtp = tr.server_rtp;
    server_rtcp = tr.server_rtcp;
    uint32_t source = 0;
    if (!tr.source.empty() && resolve_ipv4(tr.source, &source) && source) server_ip = source;
    SessionInfo si = parse_session(m.header("session"));
    if (si.id.empty()) throw ProtocolError("the camera's SETUP reply has no Session");
    session_id = si.id;
    session_timeout = si.timeout;
    session_up = true;
    play_url = sdp.session_control.empty() ? sdp.control_url : resolve_control(base, sdp.session_control);
    {
      std::lock_guard<std::mutex> lock(mu);
      c.session_timeout = session_timeout;
      c.client_rtp = cport;
      c.client_rtcp = cport + 1;
      c.server_rtp = server_rtp;
      c.server_rtcp = server_rtcp;
      c.server_address = ipv4_text(server_ip);
      c.session_id = session_id;
      c.control_url = sdp.control_url;
    }
    punch();

    m = request("PLAY", play_url, {{"Range", "npt=0.000-"}}, tmo, &stop);
    expect_ok("PLAY", m);
    set_state("playing");
  }

  // Outbound packets from both client ports so a NAT or a stateful
  // firewall (Windows Defender included) admits the server's replies. The
  // RTP one is a bare 12-byte header, the RTCP one an empty RR + SDES, as
  // FFmpeg's RTSP demuxer does; servers ignore both.
  void punch() {
    std::string rtp_pkt = build_rtp(static_cast<uint8_t>(payload_type), 0, 0, own_ssrc, false, "");
    std::string rr = rtcp_rx->build_report(now_s(), "voxelmill");
    for (int i = 0; i < 2; ++i) {
      send_udp(rtp.get(), server_ip, server_rtp, rtp_pkt);
      send_udp(rtcp.get(), server_ip, server_rtcp, rr);
    }
    std::lock_guard<std::mutex> lock(mu);
    c.punch += (server_rtp > 0 ? 2 : 0) + (server_rtcp > 0 ? 2 : 0);
  }

  // ------------------------------------------------------- media path

  H264Depacketizer depack;
  JitterBuffer jitter{32, 40.0};
  std::unique_ptr<RtcpReceiver> rtcp_rx;
  std::vector<RtpPacket> released;
  std::vector<AccessUnit> units;
  double last_rtp_s = 0.0;

  void deliver(std::vector<RtpPacket>& pkts) {
    units.clear();
    for (const RtpPacket& p : pkts) depack.push(p, &units);
    pkts.clear();
    if (units.empty()) return;
    {
      std::lock_guard<std::mutex> lock(mu);
      for (const AccessUnit& u : units) {
        ++c.units;
        if (u.keyframe) ++c.keyframes;
        if (u.damaged) ++c.damaged;
      }
    }
    if (!opt.decode) return;
    {
      std::lock_guard<std::mutex> lock(qmu);
      for (AccessUnit& u : units) {
        if (need_keyframe && !u.keyframe) {
          std::lock_guard<std::mutex> l2(mu);
          ++c.dropped_overflow;
          continue;
        }
        need_keyframe = false;
        if (queue.size() >= kMaxQueuedUnits) {
          // The decoder fell behind: drop the backlog and restart at the
          // next IDR rather than decode against missing references.
          std::lock_guard<std::mutex> l2(mu);
          c.dropped_overflow += static_cast<int64_t>(queue.size());
          queue.clear();
          if (!u.keyframe) {
            ++c.dropped_overflow;
            need_keyframe = true;
            continue;
          }
        }
        queue.push_back(std::move(u));
      }
    }
    qcv.notify_one();
  }

  void read_rtp(double t) {
    char buf[65536];
    for (int i = 0; i < 512; ++i) {
      sockaddr_in from{};
      socklen_t flen = sizeof(from);
      int n = static_cast<int>(::recvfrom(rtp.get(), buf, static_cast<int>(sizeof(buf)), 0,
                                          reinterpret_cast<sockaddr*>(&from), &flen));
      if (n < 0) {
        int code = last_error();
        if (is_would_block(code) || is_interrupted(code)) break;
#ifdef _WIN32
        if (code == WSAECONNRESET || code == WSAEMSGSIZE) continue;
#endif
        throw NetError(code, "RTP recvfrom: " + error_text(code));
      }
      if (ntohl(from.sin_addr.s_addr) != server_ip) {
        std::lock_guard<std::mutex> lock(mu);
        ++c.foreign;
        continue;
      }
      RtpPacket p;
      if (!parse_rtp(reinterpret_cast<const uint8_t*>(buf), static_cast<size_t>(n), &p)) {
        std::lock_guard<std::mutex> lock(mu);
        ++c.bad;
        continue;
      }
      if (p.payload_type != payload_type) {
        std::lock_guard<std::mutex> lock(mu);
        ++c.wrong_pt;
        continue;
      }
      last_rtp_s = t;
      {
        std::lock_guard<std::mutex> lock(mu);
        ++c.packets;
        c.bytes += n;
      }
      rtcp_rx->on_rtp(p, t);
      jitter.push(std::move(p), t * 1000.0, &released);
    }
    deliver(released);
  }

  void read_rtcp(double t) {
    char buf[4096];
    for (int i = 0; i < 64; ++i) {
      sockaddr_in from{};
      socklen_t flen = sizeof(from);
      int n = static_cast<int>(::recvfrom(rtcp.get(), buf, static_cast<int>(sizeof(buf)), 0,
                                          reinterpret_cast<sockaddr*>(&from), &flen));
      if (n < 0) {
        int code = last_error();
        if (is_would_block(code) || is_interrupted(code)) break;
#ifdef _WIN32
        if (code == WSAECONNRESET || code == WSAEMSGSIZE) continue;
#endif
        throw NetError(code, "RTCP recvfrom: " + error_text(code));
      }
      if (ntohl(from.sin_addr.s_addr) != server_ip) continue;
      bool bye = rtcp_rx->on_rtcp(reinterpret_cast<const uint8_t*>(buf), static_cast<size_t>(n), t);
      std::lock_guard<std::mutex> lock(mu);
      ++c.rtcp_received;
      if (bye) c.rtcp_bye = true;
    }
  }

  void read_control() {
    char buf[8192];
    int n = static_cast<int>(::recv(ctrl.get(), buf, static_cast<int>(sizeof(buf)), 0));
    if (n == 0) {
      session_up = false;
      throw ProtocolError("the camera closed the RTSP control connection");
    }
    if (n < 0) {
      int code = last_error();
      if (is_would_block(code) || is_interrupted(code)) return;
      session_up = false;
      throw NetError(code, "RTSP control connection: " + error_text(code));
    }
    parser.feed(buf, static_cast<size_t>(n));
    RtspMessage m;
    while (parser.next(&m)) note_message(m);
  }

  void send_keepalive() {
    // Sent without waiting; the reply is matched in read_control.
    std::string text = build_request(use_get_parameter ? "GET_PARAMETER" : "OPTIONS",
                                     use_get_parameter ? play_url : url.url, {}, &keepalive_cseq);
    send_all(ctrl.get(), text.data(), text.size(), static_cast<int>(opt.timeout * 1000), &stop);
    std::lock_guard<std::mutex> lock(mu);
    ++c.keepalives;
  }

  void send_report(double t) {
    send_udp(rtcp.get(), server_ip, server_rtcp, rtcp_rx->build_report(t, "voxelmill"));
    std::lock_guard<std::mutex> lock(mu);
    ++c.rtcp_sent;
  }

  void loop() {
    double t0 = now_s();
    double keepalive_period = std::max(1.0, session_timeout / 2.0);
    double next_keepalive = t0 + keepalive_period;
    double next_report = t0 + 1.0;   // first RR soon: some servers time out on RTCP silence
    last_rtp_s = t0;
    while (!stop) {
      double t = now_s();
      if (t >= next_keepalive) {
        send_keepalive();
        next_keepalive = t + keepalive_period;
      }
      if (t >= next_report) {
        send_report(t);
        next_report = t + kReportInterval;
      }
      if (opt.no_data_timeout > 0 && t - last_rtp_s > opt.no_data_timeout) {
        std::lock_guard<std::mutex> lock(mu);
        bool any = c.packets > 0;
        throw ProtocolError(any ? "the video stream stopped (no packets for " +
                                      std::to_string(static_cast<int>(opt.no_data_timeout)) + " s)"
                                : "no video packets arrived (a firewall may block inbound UDP)");
      }
      {
        std::lock_guard<std::mutex> lock(mu);
        if (c.rtcp_bye) throw ProtocolError("the camera ended the stream (RTCP BYE)");
      }
      double wait = std::min(next_keepalive, next_report) - t;
      if (opt.no_data_timeout > 0) wait = std::min(wait, last_rtp_s + opt.no_data_timeout - t + 0.01);
      double jd = jitter.next_deadline_ms(t * 1000.0);
      if (jd >= 0) wait = std::min(wait, jd / 1000.0);
      int wait_ms = std::max(0, static_cast<int>(wait * 1000.0) + 1);
      pollfd_t fds[4];
      std::memset(fds, 0, sizeof(fds));
      fds[0].fd = net_wake.read_fd();
      fds[1].fd = ctrl.get();
      fds[2].fd = rtp.get();
      fds[3].fd = rtcp.get();
      for (auto& f : fds) f.events = POLLIN;
      poll_fds(fds, 4, wait_ms);
      if (stop) break;
      t = now_s();
      if (fds[2].revents & (POLLIN | POLLERR)) read_rtp(t);
      if (fds[3].revents & (POLLIN | POLLERR)) read_rtcp(t);
      if (fds[1].revents & (POLLIN | POLLERR | POLLHUP)) read_control();
      jitter.poll(t * 1000.0, &released);
      deliver(released);
      {
        std::lock_guard<std::mutex> lock(mu);
        c.jitter = jitter.stats();
        c.depack = depack.stats();
        c.rtcp_lost = rtcp_rx->cumulative_lost();
        c.jitter_ms = rtcp_rx->jitter_s() * 1000.0;
        c.sender_reports = static_cast<int64_t>(rtcp_rx->sender_reports());
      }
    }
  }

  void teardown() {
    if (!session_up || !ctrl.valid()) return;
    session_up = false;
    {
      std::lock_guard<std::mutex> lock(mu);
      ++c.teardown_sent;
    }
    try {
      RtspMessage m = request("TEARDOWN", play_url, {}, kTeardownMs, nullptr);
      if (m.status == 200) {
        std::lock_guard<std::mutex> lock(mu);
        ++c.teardown_ok;
      }
    } catch (const std::exception&) {
      // The camera drops the session on its own after the timeout.
    }
  }

  void run_net() {
    try {
      setup();
      loop();
    } catch (const Cancelled&) {
    } catch (const NetTimeout& e) {
      fail(std::string("timeout: ") + e.what());
    } catch (const NetError& e) {
      fail(e.what());
    } catch (const std::exception& e) {
      fail(e.what());
    }
    teardown();
    ctrl.close();
    rtp.close();
    rtcp.close();
    {
      std::lock_guard<std::mutex> lock(qmu);
      dec_stop = true;
    }
    qcv.notify_all();
  }

  // ------------------------------------------------------------ decode

  bool dec_stop = false;   // guarded by qmu
  double next_output = 0.0;
  double window_start = 0.0;
  int window_frames = 0;

  // The input rate is counted on arrival over windows of at least 1 s, not
  // from RTP timestamps: the printer's SDP declares a 9000 Hz clock for a
  // stream stamped at 90 kHz, which made a 30 fps camera read as 2.7 fps and
  // kept the non-reference skip off.
  double in_window_start = 0.0;
  int in_window_units = 0;

  void update_input_rate(uint32_t ts) {
    (void)ts;
    double t = now_s();
    if (in_window_start <= 0.0) in_window_start = t;
    ++in_window_units;
    double elapsed = t - in_window_start;
    if (elapsed >= 1.0) {
      double fps = in_window_units / elapsed;
      std::lock_guard<std::mutex> lock(mu);
      c.input_fps = c.input_fps <= 0 ? fps : c.input_fps * 0.5 + fps * 0.5;
      in_window_start = t;
      in_window_units = 0;
    }
  }

  void publish(uint32_t ts) {
    int w = decoder->width(), h = decoder->height();
    if (w <= 0 || h <= 0 || w > opt.max_dimension || h > opt.max_dimension) {
      std::lock_guard<std::mutex> lock(mu);
      ++c.frames_too_large;
      return;
    }
    int stride = w * 4;
    size_t need = static_cast<size_t>(stride) * static_cast<size_t>(h);
    int idx = -1;
    std::shared_ptr<std::vector<uint8_t>> buf;
    {
      std::lock_guard<std::mutex> lock(mu);
      for (int i = 0; i < 3 && idx < 0; ++i)
        if (i != latest_slot && (!slots[i].buf || slots[i].buf.use_count() == 1)) idx = i;
      if (idx < 0) {
        // Every other buffer is still referenced from Python: leave those
        // alone and give this slot a fresh buffer.
        idx = latest_slot == 0 ? 1 : 0;
        slots[idx].buf.reset();
      }
      if (!slots[idx].buf) slots[idx].buf = std::make_shared<std::vector<uint8_t>>();
      buf = slots[idx].buf;
      slots[idx].seq = 0;   // not readable until published
    }
    // Only this thread writes the buffer and Python only reads the latest
    // slot, so the conversion runs without the lock.
    if (buf->size() != need) buf->assign(need, 0);
    if (!decoder->to_bgra(buf->data(), stride)) {
      std::lock_guard<std::mutex> lock(mu);
      ++c.decode_errors;
      return;
    }
    double t = now_s();
    {
      std::lock_guard<std::mutex> lock(mu);
      Slot& s = slots[idx];
      s.width = w;
      s.height = h;
      s.stride = stride;
      s.ts = ts;
      s.t = t;
      s.seq = ++frame_seq;
      latest_slot = idx;
      ++c.frames_output;
      c.width = w;
      c.height = h;
      // Rate over windows of at least a second: the decoder can hand out
      // two pictures back to back after a loss, which would swamp an
      // average of instantaneous rates.
      if (window_start <= 0) window_start = t;
      ++window_frames;
      if (t - window_start >= 1.0) {
        c.output_fps = window_frames / (t - window_start);
        window_start = t;
        window_frames = 0;
      }
    }
    buf.reset();
    frame_wake.signal();
  }

  void run_decode() {
    for (;;) {
      AccessUnit u;
      {
        std::unique_lock<std::mutex> lock(qmu);
        qcv.wait(lock, [&] { return dec_stop || stop || !queue.empty(); });
        if (dec_stop || stop) return;
        u = std::move(queue.front());
        queue.pop_front();
      }
      update_input_rate(u.timestamp);
      double cap = fps_cap.load();
      bool skip = false;
      {
        std::lock_guard<std::mutex> lock(mu);
        skip = cap > 0 && c.input_fps > cap * 1.15;
        c.skip_nonref = skip;
      }
      decoder->set_skip_nonref(skip);
      int rc = decoder->send(reinterpret_cast<const uint8_t*>(u.data.data()), u.data.size());
      if (rc < 0) {
        std::lock_guard<std::mutex> lock(mu);
        ++c.decode_errors;
      }
      while (decoder->receive()) {
        {
          std::lock_guard<std::mutex> lock(mu);
          ++c.frames_decoded;
        }
        double t = now_s();
        if (cap > 0) {
          double period = 1.0 / cap;
          // A quarter period of slack keeps a stream at exactly the cap
          // from losing every other frame to arrival jitter.
          if (t < next_output - 0.25 * period) {
            std::lock_guard<std::mutex> lock(mu);
            ++c.frames_throttled;
            continue;
          }
          next_output = std::max(next_output + period, t - period);
        }
        publish(u.timestamp);
      }
    }
  }
};

// ------------------------------------------------------------ public API

VideoSession::VideoSession(SessionOptions options) : impl_(std::make_shared<Impl>()) {
  impl_->opt = std::move(options);
  impl_->fps_cap = impl_->opt.fps_cap < 0 ? 0.0 : impl_->opt.fps_cap;
  if (impl_->opt.timeout <= 0) impl_->opt.timeout = 5.0;
  impl_->jitter = JitterBuffer(static_cast<size_t>(std::max(1, impl_->opt.jitter_depth)),
                               std::max(0.0, impl_->opt.jitter_delay_ms));
}

VideoSession::~VideoSession() {
  try {
    stop(1.0);
  } catch (...) {
  }
}

void VideoSession::start() {
  Impl& d = *impl_;
  if (d.started) throw std::logic_error("VideoSession.start() was already called");
  std::string why;
  if (!parse_rtsp_url(d.opt.url, &d.url, &why)) throw std::invalid_argument("bad RTSP URL: " + why);
  if (d.opt.decode) d.decoder.reset(new H264Decoder());   // throws when FFmpeg is unavailable
  uint8_t r[4];
  random_bytes(r, 4);
  d.own_ssrc = (static_cast<uint32_t>(r[0]) << 24) | (static_cast<uint32_t>(r[1]) << 16) |
               (static_cast<uint32_t>(r[2]) << 8) | r[3];
  d.rtcp_rx.reset(new RtcpReceiver(d.own_ssrc));
  d.started = true;
  d.set_state("connecting");
  std::shared_ptr<Impl> keep = impl_;
  d.net_thread = std::thread([keep] {
    keep->run_net();
    keep->mark_done(&keep->net_done);
  });
  if (d.opt.decode) {
    d.dec_thread = std::thread([keep] {
      keep->run_decode();
      keep->mark_done(&keep->dec_done);
    });
  } else {
    d.dec_done = true;
  }
}

void VideoSession::stop(double timeout) {
  Impl& d = *impl_;
  if (!d.started || d.stopped) return;
  d.stopped = true;
  d.stop = true;
  d.net_wake.signal();
  {
    std::lock_guard<std::mutex> lock(d.qmu);
    d.dec_stop = true;
  }
  d.qcv.notify_all();
  bool finished;
  {
    std::unique_lock<std::mutex> lock(d.done_mu);
    finished = d.done_cv.wait_for(lock, std::chrono::duration<double>(std::max(0.0, timeout)),
                                  [&] { return d.net_done && d.dec_done; });
  }
  for (std::thread* t : {&d.net_thread, &d.dec_thread}) {
    if (!t->joinable()) continue;
    if (finished) t->join();
    else t->detach();
  }
  d.set_state("stopped");
}

std::string VideoSession::state() const {
  std::lock_guard<std::mutex> lock(impl_->mu);
  return impl_->state;
}

std::string VideoSession::error() const {
  std::lock_guard<std::mutex> lock(impl_->mu);
  return impl_->error;
}

bool VideoSession::latest(int64_t newer_than, FrameRef* out) {
  Impl& d = *impl_;
  d.frame_wake.drain();
  std::lock_guard<std::mutex> lock(d.mu);
  if (d.latest_slot < 0) return false;
  const Slot& s = d.slots[d.latest_slot];
  if (s.seq <= newer_than) return false;
  out->buffer = s.buf;
  out->width = s.width;
  out->height = s.height;
  out->stride = s.stride;
  out->seq = s.seq;
  out->rtp_timestamp = s.ts;
  out->time_s = s.t;
  return true;
}

int64_t VideoSession::frame_seq() const {
  std::lock_guard<std::mutex> lock(impl_->mu);
  return impl_->frame_seq;
}

int64_t VideoSession::wakeup_fd() const { return static_cast<int64_t>(impl_->frame_wake.read_fd()); }

void VideoSession::set_fps_cap(double fps) { impl_->fps_cap = fps < 0 ? 0.0 : fps; }
double VideoSession::fps_cap() const { return impl_->fps_cap.load(); }
const SessionOptions& VideoSession::options() const { return impl_->opt; }

std::vector<Stat> VideoSession::stats() const {
  const Impl& d = *impl_;
  std::lock_guard<std::mutex> lock(d.mu);
  const Counters& c = d.c;
  std::vector<Stat> out;
  auto i = [&](const char* k, int64_t v) {
    Stat s;
    s.kind = Stat::kInt;
    s.key = k;
    s.i = v;
    out.push_back(s);
  };
  auto f = [&](const char* k, double v) {
    Stat s;
    s.kind = Stat::kFloat;
    s.key = k;
    s.d = v;
    out.push_back(s);
  };
  auto str = [&](const char* k, const std::string& v) {
    Stat s;
    s.kind = Stat::kStr;
    s.key = k;
    s.s = v;
    out.push_back(s);
  };
  auto b = [&](const char* k, bool v) {
    Stat s;
    s.kind = Stat::kBool;
    s.key = k;
    s.b = v;
    out.push_back(s);
  };
  str("state", d.state);
  str("error", d.error);
  str("url", d.url.url.empty() ? d.opt.url : d.url.url);
  b("decode", d.opt.decode);
  f("fps_cap", d.fps_cap.load());
  i("packets", c.packets);
  i("bytes", c.bytes);
  i("packets_foreign", c.foreign);
  i("packets_bad", c.bad);
  i("packets_wrong_pt", c.wrong_pt);
  i("lost", static_cast<int64_t>(c.jitter.lost));
  i("late", static_cast<int64_t>(c.jitter.late));
  i("duplicates", static_cast<int64_t>(c.jitter.duplicates));
  i("reordered", static_cast<int64_t>(c.jitter.reordered));
  i("rtcp_lost", c.rtcp_lost);
  f("jitter_ms", c.jitter_ms);
  i("fu_a", static_cast<int64_t>(c.depack.fu_a));
  i("stap_a", static_cast<int64_t>(c.depack.stap_a));
  i("sprop_inserted", static_cast<int64_t>(c.depack.sprop_inserted));
  i("waiting_for_idr", static_cast<int64_t>(c.depack.waiting_for_idr));
  i("lost_units", static_cast<int64_t>(c.depack.lost_units));
  i("truncated_nals", static_cast<int64_t>(c.depack.truncated_nals));
  i("annexb_payloads", static_cast<int64_t>(c.depack.annexb_payloads));
  i("access_units", c.units);
  i("keyframes", c.keyframes);
  i("damaged_units", c.damaged);
  i("units_dropped", c.dropped_overflow);
  i("frames_decoded", c.frames_decoded);
  i("frames_output", c.frames_output);
  i("frames_throttled", c.frames_throttled);
  i("frames_too_large", c.frames_too_large);
  i("decode_errors", c.decode_errors);
  b("skip_nonref", c.skip_nonref);
  f("input_fps", c.input_fps);
  f("output_fps", c.output_fps);
  i("width", c.width);
  i("height", c.height);
  i("frame_seq", d.frame_seq);
  i("keepalives_sent", c.keepalives);
  i("keepalive_replies", c.keepalive_replies);
  i("rtcp_sent", c.rtcp_sent);
  i("rtcp_received", c.rtcp_received);
  i("sender_reports", c.sender_reports);
  i("punch_packets", c.punch);
  i("teardown_sent", c.teardown_sent);
  i("teardown_ok", c.teardown_ok);
  i("server_requests", c.server_requests);
  i("session_timeout", c.session_timeout);
  i("client_rtp_port", c.client_rtp);
  i("client_rtcp_port", c.client_rtcp);
  i("server_rtp_port", c.server_rtp);
  i("server_rtcp_port", c.server_rtcp);
  str("server_address", c.server_address);
  str("server", c.server_name);
  str("session_id", c.session_id);
  str("control_url", c.control_url);
  return out;
}

}  // namespace voxelmill::video
