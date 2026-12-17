// RFC 6455 handshake and frame codec; see net_websocket.hpp.
#include "net_websocket.hpp"

#include "net_hash.hpp"
#include "net_random.hpp"

#include <cstring>

namespace voxelmill::net::ws {

std::string make_key() {
  uint8_t raw[16];
  random_bytes(raw, sizeof(raw));
  return base64_encode(raw, sizeof(raw));
}

std::string accept_for(const std::string& key) { return websocket_accept(key); }

std::string handshake_request(const std::string& host, int port, const std::string& path,
                              const std::string& key) {
  std::string h = host.find(':') != std::string::npos ? "[" + host + "]" : host;
  return "GET " + path + " HTTP/1.1\r\nHost: " + h + ":" + std::to_string(port) +
         "\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: " + key +
         "\r\nSec-WebSocket-Version: 13\r\nUser-Agent: VoxelMill\r\n\r\n";
}

void check_handshake(const HttpHead& head, const std::string& key) {
  if (head.status != 101)
    throw ProtocolError("WebSocket handshake refused: HTTP " + std::to_string(head.status) + " " + head.reason);
  const std::string* upgrade = head.get("upgrade");
  if (!upgrade || ascii_lower(*upgrade) != "websocket")
    throw ProtocolError("WebSocket handshake: missing 'Upgrade: websocket'");
  if (!head.has_token("connection", "upgrade"))
    throw ProtocolError("WebSocket handshake: missing 'Connection: Upgrade'");
  const std::string* accept = head.get("sec-websocket-accept");
  if (!accept || *accept != accept_for(key))
    throw ProtocolError("WebSocket handshake: Sec-WebSocket-Accept does not match the key");
  if (head.get("sec-websocket-extensions"))
    throw ProtocolError("WebSocket handshake: server chose an extension we did not offer");
}

std::string encode_frame(int opcode, const char* data, size_t len, bool fin) {
  std::string f;
  f.reserve(len + 14);
  f.push_back(char((fin ? 0x80 : 0x00) | (opcode & 0x0F)));
  if (len < 126) {
    f.push_back(char(0x80 | len));
  } else if (len <= 0xFFFF) {
    f.push_back(char(0x80 | 126));
    f.push_back(char((len >> 8) & 0xFF));
    f.push_back(char(len & 0xFF));
  } else {
    f.push_back(char(0x80 | 127));
    for (int i = 7; i >= 0; --i) f.push_back(char((uint64_t(len) >> (8 * i)) & 0xFF));
  }
  uint8_t mask[4];
  random_bytes(mask, 4);
  f.append(reinterpret_cast<const char*>(mask), 4);
  size_t start = f.size();
  f.append(data, len);
  for (size_t i = 0; i < len; ++i) f[start + i] = char(uint8_t(f[start + i]) ^ mask[i & 3]);
  return f;
}

std::string encode_close(int code, const std::string& reason) {
  std::string p;
  p.push_back(char((code >> 8) & 0xFF));
  p.push_back(char(code & 0xFF));
  p += reason.substr(0, 123);
  return encode_frame(kClose, p.data(), p.size());
}

void parse_close(const std::string& payload, int* code, std::string* reason) {
  if (payload.empty()) {
    *code = kCloseNoStatus;
    reason->clear();
    return;
  }
  if (payload.size() == 1) throw WsError(kCloseProtocol, "one-byte close payload");
  *code = (uint8_t(payload[0]) << 8) | uint8_t(payload[1]);
  *reason = payload.substr(2);
}

void Decoder::feed(const char* p, size_t n) {
  if (pos_ > 0 && (pos_ == buf_.size() || pos_ > (1u << 16))) {
    buf_.erase(0, pos_);
    pos_ = 0;
  }
  buf_.append(p, n);
}

bool Decoder::next(Message* out) {
  for (;;) {
    size_t avail = buf_.size() - pos_;
    if (avail < 2) return false;
    const uint8_t* h = reinterpret_cast<const uint8_t*>(buf_.data() + pos_);
    bool fin = (h[0] & 0x80) != 0;
    if (h[0] & 0x70) throw WsError(kCloseProtocol, "reserved WebSocket bits set");
    int opcode = h[0] & 0x0F;
    bool masked = (h[1] & 0x80) != 0;
    uint64_t len = h[1] & 0x7F;
    size_t hlen = 2;
    if (len == 126) {
      if (avail < 4) return false;
      len = (uint64_t(h[2]) << 8) | h[3];
      hlen = 4;
    } else if (len == 127) {
      if (avail < 10) return false;
      len = 0;
      for (int i = 0; i < 8; ++i) len = (len << 8) | h[2 + i];
      if (len >> 63) throw WsError(kCloseProtocol, "WebSocket length has the top bit set");
      hlen = 10;
    }
    bool control = opcode >= 8;
    if (control) {
      if (opcode != kClose && opcode != kPing && opcode != kPong)
        throw WsError(kCloseProtocol, "unknown WebSocket control opcode " + std::to_string(opcode));
      if (!fin || len > 125) throw WsError(kCloseProtocol, "fragmented or oversized control frame");
    } else {
      if (opcode != kCont && opcode != kText && opcode != kBinary)
        throw WsError(kCloseProtocol, "unknown WebSocket opcode " + std::to_string(opcode));
      if (opcode == kCont && !in_message_) throw WsError(kCloseProtocol, "continuation without a message");
      if (opcode != kCont && in_message_) throw WsError(kCloseProtocol, "new message inside a fragmented one");
      if (partial_.size() + len > max_)
        throw WsError(kCloseTooBig, "WebSocket message exceeds " + std::to_string(max_) + " bytes");
    }
    // RFC 6455 says a server must not mask; tolerate it anyway (a firmware
    // quirk should not cost the connection) and simply unmask.
    if (masked) hlen += 4;
    if (avail < hlen + len) return false;
    const char* payload = buf_.data() + pos_ + hlen;
    std::string data(payload, static_cast<size_t>(len));
    if (masked) {
      const uint8_t* mk = h + hlen - 4;
      for (size_t i = 0; i < data.size(); ++i) data[i] = char(uint8_t(data[i]) ^ mk[i & 3]);
    }
    pos_ += hlen + static_cast<size_t>(len);
    if (control) {
      out->opcode = opcode;
      out->payload = std::move(data);
      return true;
    }
    if (opcode != kCont) {
      in_message_ = true;
      message_opcode_ = opcode;
      partial_.clear();
    }
    partial_ += data;
    if (fin) {
      in_message_ = false;
      out->opcode = message_opcode_;
      out->payload = std::move(partial_);
      partial_.clear();
      return true;
    }
  }
}

}  // namespace voxelmill::net::ws
