// RTSP 1.0 (RFC 2326) text handling shared by the client (video_session)
// and the loopback test server (native/net/sim_rtsp.cpp): URL, SDP,
// Transport and Session header parsing, and an incremental message parser.
//
// Platform-free header, safe to include next to pybind11.
#pragma once

#include <cstddef>
#include <cstdint>
#include <string>
#include <utility>
#include <vector>

namespace voxelmill::video {

struct RtspUrl {
  std::string host;
  int port = 554;
  std::string path = "/";      // path plus query, starts with '/'
  std::string user;
  std::string password;
  std::string url;             // rtsp://host[:port]/path without credentials
};
// Accepts rtsp://[user[:password]@]host[:port][/path]; IPv6 hosts in [].
bool parse_rtsp_url(const std::string& text, RtspUrl* out, std::string* error);

struct SdpInfo {
  bool has_video = false;
  int payload_type = -1;
  std::string encoding;              // "H264"
  int clock_rate = 90000;
  std::string session_control;       // session-level a=control
  std::string control;               // media-level a=control (raw)
  std::string control_url;           // resolved against the base URL
  int packetization_mode = 0;
  std::string profile_level_id;
  std::string sprop_text;            // as in the SDP
  std::vector<std::string> sprop;    // decoded NAL units (SPS, PPS, ...)
  double framerate = 0.0;
  int width = 0;                     // a=x-dimensions / a=cliprect, if any
  int height = 0;
};
// Parses the first H.264 (or, failing that, the first) video media section.
SdpInfo parse_sdp(const std::string& text, const std::string& base_url);
// RFC 2326 C.1.1: absolute controls are used as is, "*" means the base,
// anything else is appended to the base with one '/'.
std::string resolve_control(const std::string& base, const std::string& control);

struct TransportInfo {
  bool tcp = false;          // RTP/AVP/TCP or interleaved=
  bool multicast = false;
  int client_rtp = 0, client_rtcp = 0;
  int server_rtp = 0, server_rtcp = 0;
  bool has_ssrc = false;
  uint32_t ssrc = 0;
  std::string source;
};
TransportInfo parse_transport(const std::string& value);

struct SessionInfo {
  std::string id;
  int timeout = 60;          // seconds; RFC 2326 default
};
SessionInfo parse_session(const std::string& value);

struct RtspMessage {
  bool response = false;
  int status = 0;            // responses
  std::string reason;
  std::string method;        // requests
  std::string uri;
  std::vector<std::pair<std::string, std::string>> headers;   // names lower-cased
  std::string body;
  // First header value by lower-case name, "" when absent.
  std::string header(const std::string& lower_name) const;
  bool has_header(const std::string& lower_name) const;
};

// Incremental parser for a byte stream of RTSP messages. Interleaved
// binary frames ('$', channel, 16-bit length) are skipped and counted.
class RtspParser {
 public:
  void feed(const char* data, size_t len) { buf_.append(data, len); }
  // Pops one complete message; false when more bytes are needed. Throws
  // std::runtime_error on a malformed or oversized message.
  bool next(RtspMessage* out);
  uint64_t interleaved_frames() const { return interleaved_; }
  size_t buffered() const { return buf_.size(); }

 private:
  std::string buf_;
  uint64_t interleaved_ = 0;
};

// Lower-cases ASCII.
std::string ascii_lower(std::string s);
// Trims spaces and tabs.
std::string trim(const std::string& s);

}  // namespace voxelmill::video
