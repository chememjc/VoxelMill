// Non-cryptographic randomness for WebSocket keys and masks, multipart
// boundaries and upload UUIDs. RFC 6455 masking only has to be unpredictable
// to intermediaries, not secret.
#pragma once

#include <cstddef>
#include <cstdint>
#include <random>
#include <string>

namespace voxelmill::net {

inline std::mt19937_64& random_engine() {
  thread_local std::mt19937_64 engine([] {
    std::random_device rd;
    std::seed_seq seq{rd(), rd(), rd(), rd(), rd(), rd(), rd(), rd()};
    return std::mt19937_64(seq);
  }());
  return engine;
}

inline void random_bytes(uint8_t* out, size_t n) {
  auto& e = random_engine();
  for (size_t i = 0; i < n; i += 8) {
    uint64_t v = e();
    for (size_t j = 0; j < 8 && i + j < n; ++j) out[i + j] = uint8_t(v >> (8 * j));
  }
}

inline std::string random_hex(size_t bytes) {
  static const char* digits = "0123456789abcdef";
  std::string out;
  out.reserve(bytes * 2);
  for (size_t i = 0; i < bytes; ++i) {
    uint8_t b;
    random_bytes(&b, 1);
    out += digits[b >> 4];
    out += digits[b & 15];
  }
  return out;
}

}  // namespace voxelmill::net
