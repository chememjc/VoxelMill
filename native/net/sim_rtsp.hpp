// RtspTestServer: a loopback RTSP 1.0 server that streams an H.264
// Annex-B file over RTP/UDP, for tests, selftest and the GUI demo mode.
//
// It behaves like the Mars 5 Ultra's camera where that matters to the
// client: OPTIONS, DESCRIBE (SDP with sprop-parameter-sets and a relative
// track control URL), SETUP with client_port (RTP/AVP over UDP only: TCP or
// interleaved transports get 461 Unsupported Transport), PLAY, PAUSE,
// GET_PARAMETER, TEARDOWN; a session times out after `session_timeout` s
// without requests (and, with rtcp_keepalive, without RTCP from the
// client). SPS/PPS travel only in the SDP unless inband_params is set.
// Frames are paced at `fps`; drop_every / reorder_every inject loss and
// reordering. One poll() thread; it never calls Python.
//
// The PrinterSim RTSP hook (sim.hpp) uses it: bind_video registers a
// factory that starts one with the data from sim_rtsp_set_video().
//
// Platform-free header (pimpl), safe to include next to pybind11.
#pragma once

#include "sim.hpp"

#include <cstdint>
#include <memory>
#include <string>
#include <vector>

namespace voxelmill::net {

struct RtspTestOptions {
  std::string h264;               // Annex-B stream (bytes)
  std::string host = "127.0.0.1";
  int port = 0;                   // 0 = ephemeral
  std::string path = "/video";
  double fps = 15.0;
  int mtu = 1400;                 // largest RTP payload; bigger NALs use FU-A
  bool inband_params = false;     // also send SPS/PPS before each IDR
  bool stap = true;               // ...aggregated into one STAP-A packet
  bool loop = true;               // false: RTCP BYE after the last frame
  int session_timeout = 60;
  bool rtcp_keepalive = true;     // client RTCP counts as session activity
  bool refuse_tcp = true;
  int max_sessions = 2;
  int drop_every = 0;             // drop every Nth RTP packet (0: never)
  int reorder_every = 0;          // swap every Nth packet with the next
};

struct RtspTestStats {
  int64_t connections = 0;
  int64_t sessions_created = 0;
  int64_t sessions_active = 0;
  int64_t plays = 0;
  int64_t teardowns = 0;
  int64_t timeouts = 0;
  int64_t refused_tcp = 0;
  int64_t keepalives = 0;          // GET_PARAMETER / OPTIONS inside a session
  int64_t packets_sent = 0;
  int64_t bytes_sent = 0;
  int64_t packets_dropped = 0;     // by drop_every
  int64_t frames_sent = 0;
  int64_t rtcp_received = 0;
  int64_t punch_received = 0;      // packets arriving on a server RTP port
  int64_t byes_sent = 0;
};

class RtspTestServer : public SimRtspServer {
 public:
  explicit RtspTestServer(RtspTestOptions options);
  ~RtspTestServer() override;
  RtspTestServer(const RtspTestServer&) = delete;
  RtspTestServer& operator=(const RtspTestServer&) = delete;

  // Parses the stream (throws std::invalid_argument without SPS, PPS and
  // an IDR), binds and starts the thread.
  void start();
  void stop();   // idempotent; joins
  bool running() const;
  int port() const override;
  std::string url() const;   // rtsp://host:port/path
  // One line per request: "METHOD uri" (+ " | Transport: ..." for SETUP).
  std::vector<std::string> requests() const;
  RtspTestStats stats() const;
  int frame_count() const;   // access units in one pass of the stream

 private:
  struct Impl;
  std::unique_ptr<Impl> impl_;
};

// Process-wide stream for the PrinterSim factory (Python passes
// voxelmill/data/sim_video.h264 via video.set_sim_video). Without it the
// factory reads $VOXELMILL_SIM_VIDEO; with neither it returns null and the
// simulator keeps pointing VideoUrl at its fixed rtsp_port, so a plain
// PrinterSim behaves the same whether or not video support is built.
void sim_rtsp_set_video(const std::string& h264);
std::unique_ptr<SimRtspServer> sim_rtsp_factory();

}  // namespace voxelmill::net
