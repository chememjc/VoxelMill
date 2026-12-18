// VideoSession: one RTSP-over-UDP H.264 stream, decoded to BGRA frames.
//
// Threads (neither ever calls Python):
// - the network thread runs the RTSP control connection (OPTIONS, DESCRIBE,
//   SETUP with an even/odd UDP client port pair, hole-punch packets, PLAY,
//   GET_PARAMETER keepalive every session-timeout / 2, TEARDOWN on stop)
//   and receives RTP/RTCP: jitter buffer -> depacketizer -> access units,
//   plus an RTCP receiver report every 5 s;
// - the decode thread feeds access units to FFmpeg (runtime-loaded, see
//   ffmpeg_dyn.hpp), throttles output to fps_cap (non-reference pictures
//   are not even decoded while the stream runs faster than the cap) and
//   converts kept pictures to BGRA into a 3-buffer ring.
//
// latest() hands out a shared reference to the newest ring buffer; a buffer
// still referenced (e.g. by a numpy view in Python) is never overwritten:
// the writer replaces it with a fresh allocation instead.
//
// The printer refuses RTSP over TCP (interleaved), so there is no TCP
// fallback; a firewall that drops inbound UDP shows up as the "no video
// packets" error after no_data_timeout.
//
// Platform-free header (pimpl), safe to include next to pybind11.
#pragma once

#include <cstdint>
#include <memory>
#include <string>
#include <utility>
#include <vector>

namespace voxelmill::video {

struct SessionOptions {
  std::string url;
  double fps_cap = 15.0;            // 0: no cap
  double timeout = 5.0;             // connect / per-request timeout (s)
  double no_data_timeout = 10.0;    // error when PLAY yields no RTP (0: never)
  bool decode = true;               // false: RTSP/RTP only (statistics)
  int client_port = 0;              // even RTP port to bind; 0 = any free pair
  std::string user_agent = "VoxelMill";
  int jitter_depth = 32;            // packets queued behind a gap at most
  double jitter_delay_ms = 40.0;    // longest wait for a missing packet
  int max_dimension = 4096;         // larger pictures are rejected
};

struct FrameRef {
  std::shared_ptr<std::vector<uint8_t>> buffer;   // BGRA, height * stride bytes
  int width = 0;
  int height = 0;
  int stride = 0;
  int64_t seq = 0;            // 1, 2, 3 ... per published frame
  uint32_t rtp_timestamp = 0;
  double time_s = 0.0;        // steady-clock seconds when published
};

struct Stat {
  enum Kind { kInt, kFloat, kStr, kBool } kind = kInt;
  std::string key;
  int64_t i = 0;
  double d = 0.0;
  std::string s;
  bool b = false;
};

class VideoSession {
 public:
  explicit VideoSession(SessionOptions options);
  ~VideoSession();   // stops (TEARDOWN) and joins
  VideoSession(const VideoSession&) = delete;
  VideoSession& operator=(const VideoSession&) = delete;

  // Validates the URL and, when decoding, creates the decoder (throws
  // std::invalid_argument / std::runtime_error), then starts the threads and
  // returns at once. state() moves connecting -> playing, or -> error.
  // Throws std::logic_error when already started.
  void start();
  // Signals the threads (the network thread sends TEARDOWN, at most 1 s)
  // and joins them. When they have not finished within `timeout` seconds
  // (a connect to an unreachable host still waiting out its own timeout)
  // they are detached and finish on their own; they own the shared state,
  // so nothing dangles. Idempotent.
  void stop(double timeout = 2.0);
  // "idle", "connecting", "playing", "error", "stopped"
  std::string state() const;
  std::string error() const;
  // Newest frame when its seq > newer_than; false otherwise. Also drains
  // the wake socket.
  bool latest(int64_t newer_than, FrameRef* out);
  int64_t frame_seq() const;
  // Readable while a frame or state change has not been collected with
  // latest(); for QSocketNotifier.
  int64_t wakeup_fd() const;
  void set_fps_cap(double fps);
  double fps_cap() const;
  const SessionOptions& options() const;
  std::vector<Stat> stats() const;

 private:
  struct Impl;
  std::shared_ptr<Impl> impl_;   // shared with the threads (see stop)
};

}  // namespace voxelmill::video
