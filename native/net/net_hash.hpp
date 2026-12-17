// MD5, SHA-1 and base64, written from the RFCs (1321, 3174, 4648) so the
// printer link needs no crypto library. MD5 is what SDCP uploads carry;
// SHA-1 + base64 are what the WebSocket handshake needs. Neither hash is used
// for security.
#pragma once

#include <cstddef>
#include <cstdint>
#include <string>

namespace voxelmill::net {

class Md5 {
 public:
  Md5();
  void update(const void* data, size_t len);
  void finish(uint8_t out[16]);
  std::string hex();  // finishes and returns 32 lowercase hex digits
 private:
  void block(const uint8_t* p);
  uint32_t s_[4];
  uint64_t bytes_ = 0;
  uint8_t buf_[64];
  size_t used_ = 0;
};

class Sha1 {
 public:
  Sha1();
  void update(const void* data, size_t len);
  void finish(uint8_t out[20]);
  std::string hex();
 private:
  void block(const uint8_t* p);
  uint32_t s_[5];
  uint64_t bytes_ = 0;
  uint8_t buf_[64];
  size_t used_ = 0;
};

std::string to_hex(const uint8_t* p, size_t n);
std::string base64_encode(const void* data, size_t len);
// Strict decoder: padding optional, whitespace and other bytes rejected.
// Returns false on malformed input.
bool base64_decode(const std::string& text, std::string* out);
// RFC 6455 Sec-WebSocket-Accept for a Sec-WebSocket-Key.
std::string websocket_accept(const std::string& key);

}  // namespace voxelmill::net
