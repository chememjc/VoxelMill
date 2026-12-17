// Minimal HTTP/1.1 client; see net_http.hpp.
#include "net_http.hpp"

#include <algorithm>
#include <cerrno>
#include <cstdlib>
#include <stdexcept>

namespace voxelmill::net {

namespace {
const size_t kMaxHead = 64 * 1024;
const size_t kReadSize = 256 * 1024;
#ifdef _WIN32
const int kConnReset = WSAECONNRESET;
#else
const int kConnReset = ECONNRESET;
#endif

bool has_ctl(const std::string& s) {
  return s.find_first_of("\r\n") != std::string::npos || s.find('\0') != std::string::npos;
}
}  // namespace

std::string ascii_lower(std::string s) {
  for (char& c : s)
    if (c >= 'A' && c <= 'Z') c = char(c - 'A' + 'a');
  return s;
}

std::string trim(const std::string& s) {
  size_t a = s.find_first_not_of(" \t");
  if (a == std::string::npos) return {};
  size_t b = s.find_last_not_of(" \t");
  return s.substr(a, b - a + 1);
}

const std::string* HttpHead::get(const std::string& lname) const {
  const std::string* found = nullptr;
  for (const auto& h : headers)
    if (h.first == lname) found = &h.second;
  return found;
}

bool HttpHead::has_token(const std::string& lname, const std::string& token) const {
  std::string want = ascii_lower(token);
  for (const auto& h : headers) {
    if (h.first != lname) continue;
    std::string v = ascii_lower(h.second);
    size_t start = 0;
    while (start <= v.size()) {
      size_t comma = v.find(',', start);
      if (comma == std::string::npos) comma = v.size();
      if (trim(v.substr(start, comma - start)) == want) return true;
      start = comma + 1;
    }
  }
  return false;
}

HttpHead parse_response_head(const std::string& text) {
  HttpHead head;
  size_t eol = text.find("\r\n");
  std::string status_line = text.substr(0, eol);
  size_t sp1 = status_line.find(' ');
  if (sp1 == std::string::npos || status_line.compare(0, 5, "HTTP/") != 0)
    throw ProtocolError("malformed HTTP status line: " + status_line.substr(0, 80));
  head.version = status_line.substr(0, sp1);
  size_t sp2 = status_line.find(' ', sp1 + 1);
  std::string code = status_line.substr(sp1 + 1, sp2 == std::string::npos ? std::string::npos : sp2 - sp1 - 1);
  if (code.size() != 3 || !std::all_of(code.begin(), code.end(), [](char c) { return c >= '0' && c <= '9'; }))
    throw ProtocolError("malformed HTTP status code: " + status_line.substr(0, 80));
  head.status = std::atoi(code.c_str());
  head.reason = sp2 == std::string::npos ? "" : status_line.substr(sp2 + 1);
  size_t pos = eol == std::string::npos ? text.size() : eol + 2;
  while (pos < text.size()) {
    size_t end = text.find("\r\n", pos);
    if (end == std::string::npos) end = text.size();
    std::string line = text.substr(pos, end - pos);
    pos = end + 2;
    if (line.empty()) continue;
    size_t colon = line.find(':');
    if (colon == std::string::npos || colon == 0)
      throw ProtocolError("malformed HTTP header: " + line.substr(0, 80));
    head.headers.emplace_back(ascii_lower(trim(line.substr(0, colon))), trim(line.substr(colon + 1)));
  }
  return head;
}

HttpConnection::HttpConnection(std::string host, int port, HttpCounters counters)
    : host_(std::move(host)), port_(port), counters_(counters) {}

void HttpConnection::close() {
  sock_.close();
  rbuf_.clear();
  rpos_ = 0;
  eof_ = false;
}

void HttpConnection::fill(int idle_timeout_ms, const std::atomic<bool>* cancel, bool* got_bytes) {
  if (rpos_ > 0 && (rpos_ == rbuf_.size() || rpos_ > (1u << 20))) {
    rbuf_.erase(0, rpos_);
    rpos_ = 0;
  }
  size_t old = rbuf_.size();
  rbuf_.resize(old + kReadSize);
  size_t n;
  try {
    n = recv_some(sock_.get(), &rbuf_[old], kReadSize, idle_timeout_ms, cancel);
  } catch (...) {
    rbuf_.resize(old);
    throw;
  }
  rbuf_.resize(old + n);
  if (n == 0) {
    eof_ = true;
    return;
  }
  *got_bytes = true;
  if (counters_.received) counters_.received->fetch_add(n);
}

std::string HttpConnection::read_line(int idle_timeout_ms, const std::atomic<bool>* cancel, bool* got_bytes) {
  for (;;) {
    size_t eol = rbuf_.find("\r\n", rpos_);
    if (eol != std::string::npos) {
      std::string line = rbuf_.substr(rpos_, eol - rpos_);
      rpos_ = eol + 2;
      return line;
    }
    if (rbuf_.size() - rpos_ > kMaxHead) throw ProtocolError("HTTP line too long");
    if (eof_) throw ProtocolError("HTTP response truncated");
    fill(idle_timeout_ms, cancel, got_bytes);
  }
}

void HttpConnection::deliver(size_t n, BodyHandler* handler, HttpResult* res, uint64_t max_body) {
  if (n == 0) return;
  const char* p = rbuf_.data() + rpos_;
  if (handler) {
    handler->data(p, n);
  } else {
    if (res->body.size() + n > max_body) throw ProtocolError("HTTP body exceeds the size limit");
    res->body.append(p, n);
  }
  res->body_bytes += n;
  rpos_ += n;
}

HttpResult HttpConnection::attempt(const std::string& method, const std::string& head_text,
                                   const std::vector<BodyPart>& parts, BodyHandler* handler,
                                   uint64_t max_body, int idle_timeout_ms,
                                   const std::atomic<bool>* cancel, bool* got_bytes) {
  if (!sock_.valid()) {
    close();
    sock_ = tcp_connect(host_, port_, idle_timeout_ms);
    set_nodelay(sock_.get());
    set_keepalive(sock_.get());
    ++connects_;
  }
  send_all(sock_.get(), head_text.data(), head_text.size(), idle_timeout_ms, cancel);
  uint64_t sent = head_text.size();
  for (const BodyPart& part : parts) {
    send_all(sock_.get(), part.data, part.len, idle_timeout_ms, cancel);
    sent += part.len;
  }
  if (counters_.sent) counters_.sent->fetch_add(sent);

  HttpResult res;
  for (;;) {
    size_t end = rbuf_.find("\r\n\r\n", rpos_);
    if (end == std::string::npos) {
      if (rbuf_.size() - rpos_ > kMaxHead) throw ProtocolError("HTTP response head too large");
      if (eof_) {
        if (!*got_bytes) throw NetError(kConnReset, "connection closed before the HTTP response");
        throw ProtocolError("HTTP response head truncated");
      }
      fill(idle_timeout_ms, cancel, got_bytes);
      continue;
    }
    res.head = parse_response_head(rbuf_.substr(rpos_, end - rpos_));
    rpos_ = end + 4;
    // Skip interim responses such as 100 Continue.
    if (res.head.status >= 100 && res.head.status < 200 && res.head.status != 101) continue;
    break;
  }
  if (handler) handler->head(res.head);

  bool http11 = res.head.version == "HTTP/1.1";
  bool reusable = http11 ? !res.head.has_token("connection", "close")
                         : res.head.has_token("connection", "keep-alive");
  int st = res.head.status;
  bool no_body = method == "HEAD" || st == 204 || st == 304 || (st >= 100 && st < 200);
  const std::string* te = res.head.get("transfer-encoding");
  const std::string* cl = res.head.get("content-length");

  auto read_exact = [&](uint64_t n) {
    while (n > 0) {
      size_t avail = rbuf_.size() - rpos_;
      if (avail == 0) {
        if (eof_) throw ProtocolError("HTTP body truncated");
        fill(idle_timeout_ms, cancel, got_bytes);
        continue;
      }
      size_t take = static_cast<size_t>(std::min<uint64_t>(avail, n));
      deliver(take, handler, &res, max_body);
      n -= take;
    }
  };

  if (no_body) {
    // nothing to read
  } else if (te && ascii_lower(*te).find("chunked") != std::string::npos) {
    for (;;) {
      std::string line = read_line(idle_timeout_ms, cancel, got_bytes);
      size_t semi = line.find(';');
      std::string hex = trim(semi == std::string::npos ? line : line.substr(0, semi));
      if (hex.empty() || hex.size() > 15 ||
          hex.find_first_not_of("0123456789abcdefABCDEF") != std::string::npos)
        throw ProtocolError("malformed chunk size: " + line.substr(0, 40));
      uint64_t size = std::strtoull(hex.c_str(), nullptr, 16);
      if (size == 0) {
        while (!read_line(idle_timeout_ms, cancel, got_bytes).empty()) {
        }
        break;
      }
      read_exact(size);
      if (!read_line(idle_timeout_ms, cancel, got_bytes).empty())
        throw ProtocolError("missing CRLF after chunk");
    }
  } else if (cl) {
    std::string v = trim(*cl);
    if (v.empty() || v.size() > 18 || v.find_first_not_of("0123456789") != std::string::npos)
      throw ProtocolError("malformed Content-Length: " + v.substr(0, 40));
    read_exact(std::strtoull(v.c_str(), nullptr, 10));
  } else {
    reusable = false;
    for (;;) {
      deliver(rbuf_.size() - rpos_, handler, &res, max_body);
      if (eof_) break;
      fill(idle_timeout_ms, cancel, got_bytes);
    }
  }
  if (!reusable || eof_) close();
  return res;
}

HttpResult HttpConnection::request(const std::string& method, const std::string& path,
                                   const HeaderList& headers, const std::vector<BodyPart>& parts,
                                   BodyHandler* handler, uint64_t max_body, int idle_timeout_ms,
                                   const std::atomic<bool>* cancel) {
  if (path.empty() || path[0] != '/' || has_ctl(path) || path.find(' ') != std::string::npos)
    throw std::invalid_argument("HTTP path must start with '/' and contain no spaces or line breaks");
  std::string host = host_.find(':') != std::string::npos ? "[" + host_ + "]" : host_;
  std::string head = method + " " + path + " HTTP/1.1\r\nHost: " + host;
  if (port_ != 80) head += ":" + std::to_string(port_);
  head += "\r\nUser-Agent: VoxelMill\r\nAccept-Encoding: identity\r\nConnection: keep-alive\r\n";
  for (const auto& h : headers) {
    if (has_ctl(h.first) || has_ctl(h.second)) throw std::invalid_argument("HTTP header contains a line break");
    head += h.first + ": " + h.second + "\r\n";
  }
  uint64_t body_len = 0;
  for (const BodyPart& p : parts) body_len += p.len;
  if (!parts.empty() || method == "POST" || method == "PUT")
    head += "Content-Length: " + std::to_string(body_len) + "\r\n";
  head += "\r\n";

  bool reused = sock_.valid();
  bool got_bytes = false;
  try {
    return attempt(method, head, parts, handler, max_body, idle_timeout_ms, cancel, &got_bytes);
  } catch (const NetError&) {
    close();
    // A kept-alive socket the server already dropped fails before any
    // response byte: retry once on a fresh connection.
    if (!reused || got_bytes) throw;
  } catch (...) {
    close();
    throw;
  }
  got_bytes = false;
  try {
    return attempt(method, head, parts, handler, max_body, idle_timeout_ms, cancel, &got_bytes);
  } catch (...) {
    close();
    throw;
  }
}

}  // namespace voxelmill::net
