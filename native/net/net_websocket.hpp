// RFC 6455 WebSocket client pieces: the opening handshake and the frame
// codec. Socket I/O lives in the printer link's I/O thread; these functions
// only build and parse bytes, so they are easy to test and reuse.
#pragma once

#include "net_http.hpp"

#include <cstddef>
#include <cstdint>
#include <string>

namespace voxelmill::net::ws {

enum Opcode : int { kCont = 0, kText = 1, kBinary = 2, kClose = 8, kPing = 9, kPong = 10 };

// Close codes used locally.
const int kCloseNormal = 1000;
const int kCloseProtocol = 1002;
const int kCloseNoStatus = 1005;
const int kCloseAbnormal = 1006;
const int kCloseTooBig = 1009;

// A violation the peer must hear about with `close_code` before the
// connection drops.
struct WsError : ProtocolError {
  int close_code;
  WsError(int code, const std::string& what) : ProtocolError(what), close_code(code) {}
};

std::string make_key();                             // base64 of 16 random bytes
std::string accept_for(const std::string& key);     // base64(SHA-1(key + GUID))
std::string handshake_request(const std::string& host, int port, const std::string& path,
                              const std::string& key);
// Throws ProtocolError unless `head` is a valid 101 answer to `key`.
void check_handshake(const HttpHead& head, const std::string& key);

// A complete client frame, masked with a fresh random key.
std::string encode_frame(int opcode, const char* data, size_t len, bool fin = true);
std::string encode_close(int code, const std::string& reason);

struct Message {
  int opcode = 0;       // kText, kBinary, kClose, kPing or kPong
  std::string payload;  // reassembled; for kClose the raw close payload
};

// Parses a close payload (code 1005 when empty). Throws WsError on a
// one-byte payload.
void parse_close(const std::string& payload, int* code, std::string* reason);

// Incremental frame decoder. Control frames may arrive between the
// fragments of a data message and are returned at once; data fragments are
// reassembled. Messages above max_message bytes fail with close code 1009
// as soon as the frame header announces them, before the payload is
// buffered.
class Decoder {
 public:
  explicit Decoder(size_t max_message) : max_(max_message) {}
  void feed(const char* p, size_t n);
  bool next(Message* out);  // false when more bytes are needed
  size_t buffered() const { return buf_.size() - pos_; }
 private:
  size_t max_;
  std::string buf_;
  size_t pos_ = 0;
  bool in_message_ = false;
  int message_opcode_ = 0;
  std::string partial_;
};

}  // namespace voxelmill::net::ws
