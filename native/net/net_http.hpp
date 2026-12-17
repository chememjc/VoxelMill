// Minimal HTTP/1.1 client for the printer's file server on port 3030.
//
// One HttpConnection is one keep-alive TCP connection used by one thread at
// a time. Bodies may be Content-Length, chunked or read-to-EOF. Request
// bodies are a list of borrowed byte ranges, so a multipart upload can send
// its small preamble, a slice of a memory-mapped file and the closing
// boundary without copying the slice.
#pragma once

#include "net_socket.hpp"

#include <atomic>
#include <cstdint>
#include <string>
#include <utility>
#include <vector>

namespace voxelmill::net {

using HeaderList = std::vector<std::pair<std::string, std::string>>;

struct HttpHead {
  std::string version;  // "HTTP/1.1"
  int status = 0;
  std::string reason;
  HeaderList headers;   // names lowercased, in arrival order
  // Last value of a header (name lowercase), or null.
  const std::string* get(const std::string& lname) const;
  // True when a comma-separated header contains `token` (case-insensitive).
  bool has_token(const std::string& lname, const std::string& token) const;
};

std::string ascii_lower(std::string s);
std::string trim(const std::string& s);
// Parses a status line and headers (the text before the blank line).
// Throws ProtocolError.
HttpHead parse_response_head(const std::string& text);

struct BodyPart {
  const char* data;
  size_t len;
};

// Receives a response as it arrives. head() runs once before any data().
// Either may throw to abort the request (the connection is then dropped).
struct BodyHandler {
  virtual ~BodyHandler() = default;
  virtual void head(const HttpHead&) {}
  virtual void data(const char* p, size_t n) = 0;
};

struct HttpResult {
  HttpHead head;
  std::string body;          // filled only when no handler was given
  uint64_t body_bytes = 0;
};

struct HttpCounters {
  std::atomic<uint64_t>* sent = nullptr;
  std::atomic<uint64_t>* received = nullptr;
};

class HttpConnection {
 public:
  HttpConnection(std::string host, int port, HttpCounters counters = {});
  // Sends one request and reads its response. A kept-alive socket is
  // reused; if it turns out stale (send fails, or EOF/reset before the first
  // response byte), the request is retried once on a fresh connection, so
  // `parts` must stay valid for the whole call. Without a handler the body
  // collects into HttpResult::body and may not exceed max_body bytes.
  // idle_timeout_ms bounds each wait, not the whole transfer.
  HttpResult request(const std::string& method, const std::string& path,
                     const HeaderList& headers, const std::vector<BodyPart>& parts,
                     BodyHandler* handler, uint64_t max_body, int idle_timeout_ms,
                     const std::atomic<bool>* cancel = nullptr);
  void close();
  int connects() const { return connects_; }

 private:
  HttpResult attempt(const std::string& method, const std::string& head_text,
                     const std::vector<BodyPart>& parts, BodyHandler* handler,
                     uint64_t max_body, int idle_timeout_ms, const std::atomic<bool>* cancel,
                     bool* got_bytes);
  void fill(int idle_timeout_ms, const std::atomic<bool>* cancel, bool* got_bytes);
  std::string read_line(int idle_timeout_ms, const std::atomic<bool>* cancel, bool* got_bytes);
  void deliver(size_t n, BodyHandler* handler, HttpResult* res, uint64_t max_body);

  std::string host_;
  int port_;
  HttpCounters counters_;
  Socket sock_;
  std::string rbuf_;
  size_t rpos_ = 0;
  bool eof_ = false;
  int connects_ = 0;
};

}  // namespace voxelmill::net
