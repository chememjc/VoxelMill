// RTP receive side for H.264 video (RFC 3550 / RFC 6184).
//
// Pure logic, no sockets and no FFmpeg, so every piece is unit-testable
// from Python through _native.video:
// - parse_rtp: header, CSRC list, extension and padding.
// - JitterBuffer: a small reorder buffer keyed by the 16-bit sequence
//   number; it waits a bounded time for a missing packet, then skips it.
// - H264Depacketizer: single NAL, STAP-A and FU-A payloads into Annex-B
//   access units; the SDP's SPS/PPS are inserted before an IDR when the
//   stream has not carried its own.
// - RtcpReceiver: loss and jitter statistics (RFC 3550 A.3 / A.8) and the
//   compound RR + SDES packet sent back to the server.
//
// Platform-free header, safe to include next to pybind11.
#pragma once

#include <cstddef>
#include <cstdint>
#include <deque>
#include <map>
#include <string>
#include <vector>

namespace voxelmill::video {

struct RtpPacket {
  uint8_t version = 0;
  bool marker = false;
  uint8_t payload_type = 0;
  uint16_t seq = 0;
  uint32_t timestamp = 0;
  uint32_t ssrc = 0;
  std::string payload;   // after CSRCs, extension and padding
};

// Returns false (and leaves `out` unspecified) for anything that is not a
// well-formed RTP version 2 packet.
bool parse_rtp(const uint8_t* data, size_t len, RtpPacket* out);

// Signed distance a - b in 16-bit sequence space.
inline int seq_diff(uint16_t a, uint16_t b) { return static_cast<int16_t>(static_cast<uint16_t>(a - b)); }

struct JitterStats {
  uint64_t received = 0;    // packets pushed
  uint64_t released = 0;
  uint64_t lost = 0;        // sequence numbers skipped over
  uint64_t late = 0;        // arrived after their slot was released or skipped
  uint64_t duplicates = 0;
  uint64_t reordered = 0;   // arrived out of order but in time
  uint64_t resyncs = 0;     // large jumps (server restart) that reset the buffer
};

// Reorders packets by sequence number. A gap is waited for until either
// `depth` packets are queued behind it or the oldest queued packet has
// waited `max_delay_ms`; then the gap is declared lost and release resumes.
// Times are caller-supplied milliseconds, so tests are deterministic.
class JitterBuffer {
 public:
  explicit JitterBuffer(size_t depth = 32, double max_delay_ms = 40.0)
      : depth_(depth < 1 ? 1 : depth), max_delay_ms_(max_delay_ms) {}
  // Queues `p` and appends every packet now releasable, in order, to `out`.
  void push(RtpPacket p, double now_ms, std::vector<RtpPacket>* out);
  // Releases whatever the timeout allows (call when no packet arrived).
  void poll(double now_ms, std::vector<RtpPacket>* out);
  // Releases everything queued, skipping gaps.
  void flush(std::vector<RtpPacket>* out);
  // Milliseconds until poll() could release something; -1 when idle.
  double next_deadline_ms(double now_ms) const;
  const JitterStats& stats() const { return stats_; }
  void reset();

 private:
  struct Held {
    RtpPacket pkt;
    double arrival_ms;
  };
  void release_ready(double now_ms, bool force, std::vector<RtpPacket>* out);

  size_t depth_;
  double max_delay_ms_;
  bool started_ = false;
  uint16_t next_ = 0;
  std::map<int64_t, Held> held_;   // key: extended sequence relative to next_
  int64_t base_ext_ = 0;           // extended value of next_
  JitterStats stats_;
};

struct AccessUnit {
  std::string data;        // Annex-B (00 00 00 01 before every NAL)
  uint32_t timestamp = 0;
  bool keyframe = false;   // contains an IDR slice
  bool damaged = false;    // a fragment or packet inside it was lost
  bool has_sps = false;
};

struct DepacketizerStats {
  uint64_t packets = 0;
  uint64_t nals = 0;
  uint64_t access_units = 0;
  uint64_t fu_a = 0;
  uint64_t stap_a = 0;
  uint64_t dropped_fragments = 0;   // FU-A pieces whose start was lost
  uint64_t annexb_payloads = 0;     // payloads carrying their own start codes (non-RFC camera)
  uint64_t truncated_nals = 0;      // FU-A NALs kept up to a lost fragment
  uint64_t unsupported = 0;         // STAP-B, MTAP, FU-B, reserved types
  uint64_t waiting_for_idr = 0;     // access units dropped before the first IDR
  uint64_t sprop_inserted = 0;
  uint64_t lost_units = 0;          // units with nothing left after a loss
};

// Turns in-order RTP payloads into Annex-B access units. An access unit
// ends at the marker bit or at a timestamp change. Sequence gaps (packets
// the jitter buffer gave up on) mark the current unit damaged; an FU-A in
// progress is kept up to the gap (see salvage_fu). Access units before the first IDR are dropped because a
// decoder cannot start from them.
class H264Depacketizer {
 public:
  // sprop: NAL units (no start codes) from sprop-parameter-sets.
  explicit H264Depacketizer(std::vector<std::string> sprop = {}) : sprop_(std::move(sprop)) {}
  void set_sprop(std::vector<std::string> sprop) { sprop_ = std::move(sprop); }
  void push(const RtpPacket& p, std::vector<AccessUnit>* out);
  // Emits a pending unit (end of stream).
  void flush(std::vector<AccessUnit>* out);
  const DepacketizerStats& stats() const { return stats_; }
  bool seen_idr() const { return seen_idr_; }

 private:
  void add_nal(const uint8_t* nal, size_t len);
  void add_one_nal(const uint8_t* nal, size_t len);
  void salvage_fu();
  void finish_unit(std::vector<AccessUnit>* out);

  std::vector<std::string> sprop_;
  bool inband_sps_ = false;
  bool seen_idr_ = false;
  bool have_last_seq_ = false;
  uint16_t last_seq_ = 0;
  bool in_unit_ = false;
  uint32_t unit_ts_ = 0;
  AccessUnit cur_;
  std::string fu_;        // FU-A reassembly (NAL with header), empty when idle
  bool fu_active_ = false;
  DepacketizerStats stats_;
};

// Receiver-side RTCP: statistics for one source and the RR it sends.
class RtcpReceiver {
 public:
  explicit RtcpReceiver(uint32_t own_ssrc, uint32_t clock_rate = 90000)
      : own_ssrc_(own_ssrc), clock_rate_(clock_rate) {}
  // Every arriving RTP packet, before reordering, with its arrival time.
  void on_rtp(const RtpPacket& p, double arrival_s);
  // An incoming RTCP compound packet; returns true when it carried a BYE.
  bool on_rtcp(const uint8_t* data, size_t len, double arrival_s);
  // RR (one report block once a source is known) + SDES CNAME.
  std::string build_report(double now_s, const std::string& cname);
  bool have_source() const { return have_source_; }
  uint64_t expected() const;
  int64_t cumulative_lost() const;
  double jitter_s() const { return jitter_ / clock_rate_; }
  uint64_t sender_reports() const { return sender_reports_; }

 private:
  uint32_t own_ssrc_;
  uint32_t clock_rate_;
  bool have_source_ = false;
  uint32_t source_ssrc_ = 0;
  uint16_t max_seq_ = 0;
  uint32_t cycles_ = 0;
  uint32_t base_seq_ = 0;
  uint64_t received_ = 0;
  uint64_t expected_prior_ = 0;
  uint64_t received_prior_ = 0;
  double jitter_ = 0.0;     // in timestamp units
  bool have_transit_ = false;
  double transit_ = 0.0;
  uint32_t lsr_ = 0;        // middle 32 bits of the last SR's NTP time
  double lsr_arrival_s_ = -1.0;
  uint64_t sender_reports_ = 0;
};

// Builds a minimal RTP header (12 bytes) with the given fields and payload.
std::string build_rtp(uint8_t pt, uint16_t seq, uint32_t ts, uint32_t ssrc, bool marker,
                      const std::string& payload);

// Splits an Annex-B byte stream into NAL units (start codes removed).
std::vector<std::string> split_annexb(const uint8_t* data, size_t len);

// Groups NAL units into access units: a new unit starts at an AUD, SPS,
// PPS or SEI that follows a slice, or at a slice whose first_mb_in_slice is
// 0 when the current unit already has a slice. Enough for encoder output
// (one picture per unit); not a full 7.4.1.2.3 implementation.
std::vector<std::vector<std::string>> group_access_units(const std::vector<std::string>& nals);

// Packetizes one NAL (no start code) into RTP payloads no larger than
// `max_payload`: a single NAL packet when it fits, else FU-A fragments.
std::vector<std::string> packetize_nal(const std::string& nal, size_t max_payload);
// Aggregates NALs into one STAP-A payload (caller checks the size).
std::string build_stap_a(const std::vector<std::string>& nals);

}  // namespace voxelmill::video
