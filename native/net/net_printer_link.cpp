// PrinterLink implementation; see net_printer_link.hpp.
#include "net_socket.hpp"  // first: Winsock before anything else

#include "net_file.hpp"
#include "net_hash.hpp"
#include "net_http.hpp"
#include "net_printer_link.hpp"
#include "net_random.hpp"
#include "net_websocket.hpp"

#include <algorithm>
#include <cctype>
#include <cerrno>
#include <condition_variable>
#include <deque>
#include <functional>
#include <mutex>
#include <set>
#include <stdexcept>
#include <thread>

namespace voxelmill::net {

namespace {

#ifdef _WIN32
const int kNoBufs = WSAENOBUFS;
#else
const int kNoBufs = ENOBUFS;
#endif
const size_t kMaxSendQueue = 16u << 20;

enum CoalesceKey { kKeyNone = 0, kKeyStatus = 1, kKeyUpload = 2, kKeyDownload = 3 };

int to_ms(double seconds) {
  if (seconds <= 0) return 0;
  double ms = seconds * 1000.0;
  return ms > 1e9 ? 1000000000 : static_cast<int>(ms);
}

// Small fluent builder so event construction reads like the dict it becomes.
struct EventBuilder {
  Event e;
  explicit EventBuilder(const char* type) { e.type = type; }
  EventBuilder& str(const char* k, const std::string& v) {
    EventField f;
    f.kind = EventField::kStr;
    f.s = v;
    e.fields.emplace_back(k, std::move(f));
    return *this;
  }
  EventBuilder& bytes(const char* k, const std::string& v) {
    EventField f;
    f.kind = EventField::kBytes;
    f.s = v;
    e.fields.emplace_back(k, std::move(f));
    return *this;
  }
  EventBuilder& num(const char* k, int64_t v) {
    EventField f;
    f.kind = EventField::kInt;
    f.i = v;
    e.fields.emplace_back(k, std::move(f));
    return *this;
  }
  EventBuilder& flag(const char* k, bool v) {
    EventField f;
    f.kind = EventField::kBool;
    f.b = v;
    e.fields.emplace_back(k, std::move(f));
    return *this;
  }
};

// Bounded event queue. On overflow, superseded coalescible events (status
// pushes and transfer progress) are removed, keeping the newest of each
// kind; everything else, responses included, is never dropped, so the
// queue may exceed its bound when nothing can be coalesced.
class EventQueue {
 public:
  explicit EventQueue(size_t max) : max_(max ? max : 1) {}

  void push(Event e, int key) {
    std::lock_guard<std::mutex> lock(mu_);
    if (q_.size() >= max_) compact(key);
    q_.emplace_back(key, std::move(e));
    if (!signaled_) {
      wake_.signal();
      signaled_ = true;
    }
    cv_.notify_all();
  }

  std::vector<Event> take(size_t max_count) {
    std::lock_guard<std::mutex> lock(mu_);
    std::vector<Event> out;
    size_t n = max_count == 0 ? q_.size() : std::min(max_count, q_.size());
    out.reserve(n);
    for (size_t i = 0; i < n; ++i) {
      out.push_back(std::move(q_.front().second));
      q_.pop_front();
    }
    settle();
    return out;
  }

  bool wait(double timeout, Event* out) {
    std::unique_lock<std::mutex> lock(mu_);
    auto ready = [&] { return !q_.empty(); };
    if (timeout < 0) {
      cv_.wait(lock, ready);
    } else if (!cv_.wait_for(lock, std::chrono::milliseconds(to_ms(timeout)), ready)) {
      return false;
    }
    *out = std::move(q_.front().second);
    q_.pop_front();
    settle();
    return true;
  }

  sock_t fd() const { return wake_.read_fd(); }
  uint64_t coalesced() const {
    std::lock_guard<std::mutex> lock(mu_);
    return coalesced_;
  }
  size_t size() const {
    std::lock_guard<std::mutex> lock(mu_);
    return q_.size();
  }

 private:
  // The wake socket stays readable exactly while events are queued.
  void settle() {
    if (q_.empty() && signaled_) {
      wake_.drain();
      signaled_ = false;
    }
  }

  void compact(int incoming) {
    std::set<int> newer;
    if (incoming != kKeyNone) newer.insert(incoming);
    std::deque<std::pair<int, Event>> kept;
    for (auto it = q_.rbegin(); it != q_.rend(); ++it) {
      if (it->first != kKeyNone && !newer.insert(it->first).second) {
        ++coalesced_;
        continue;
      }
      kept.push_front(std::move(*it));
    }
    q_.swap(kept);
  }

  mutable std::mutex mu_;
  std::condition_variable cv_;
  std::deque<std::pair<int, Event>> q_;
  size_t max_;
  WakePair wake_;
  bool signaled_ = false;
  uint64_t coalesced_ = 0;
};

struct OutFrame {
  std::string bytes;
  bool is_close = false;
};

bool valid_md5(const std::string& s) {
  return s.size() == 32 && s.find_first_not_of("0123456789abcdefABCDEF") == std::string::npos;
}

bool unsafe_field(const std::string& s) {
  return s.find_first_of("\r\n\"\\") != std::string::npos || s.find('\0') != std::string::npos;
}

// Finds `"key"` followed by a value in a flat JSON-ish body and returns the
// raw token (string contents without quotes, or the literal). Only used to
// read the upload response's "success" and "code"; semantics stay in Python.
std::string json_token(const std::string& body, const std::string& key) {
  std::string needle = "\"" + key + "\"";
  size_t p = body.find(needle);
  if (p == std::string::npos) return {};
  p += needle.size();
  while (p < body.size() && (body[p] == ' ' || body[p] == '\t' || body[p] == '\r' || body[p] == '\n')) ++p;
  if (p >= body.size() || body[p] != ':') return {};
  ++p;
  while (p < body.size() && (body[p] == ' ' || body[p] == '\t' || body[p] == '\r' || body[p] == '\n')) ++p;
  if (p >= body.size()) return {};
  if (body[p] == '"') {
    size_t end = body.find('"', p + 1);
    return end == std::string::npos ? std::string() : body.substr(p + 1, end - p - 1);
  }
  size_t end = body.find_first_of(",}] \t\r\n", p);
  return body.substr(p, end == std::string::npos ? std::string::npos : end - p);
}

struct ParsedUrl {
  std::string host;
  int port = 0;
  std::string path;
};

ParsedUrl parse_url(const std::string& url, const std::string& host, int port) {
  ParsedUrl u{host, port, url};
  if (url.compare(0, 7, "http://") == 0) {
    size_t slash = url.find('/', 7);
    std::string authority = url.substr(7, slash == std::string::npos ? std::string::npos : slash - 7);
    u.path = slash == std::string::npos ? "/" : url.substr(slash);
    size_t colon = authority.rfind(':');
    if (colon != std::string::npos && authority.find(']') == std::string::npos) {
      u.host = authority.substr(0, colon);
      std::string p = authority.substr(colon + 1);
      if (p.empty() || p.size() > 5 || p.find_first_not_of("0123456789") != std::string::npos)
        throw std::invalid_argument("bad port in URL: " + url);
      u.port = std::stoi(p);
    } else {
      u.host = authority;
      u.port = 80;
    }
    if (u.host.size() > 2 && u.host.front() == '[' && u.host.back() == ']')
      u.host = u.host.substr(1, u.host.size() - 2);
    if (u.host.empty()) throw std::invalid_argument("URL has no host: " + url);
  } else if (url.empty() || url[0] != '/') {
    throw std::invalid_argument("download URL must be an absolute path or an http:// URL");
  }
  return u;
}

}  // namespace

std::string sdcp_topic(const std::string& text) {
  // Topic sits near the end of SDCP messages; search from the back first.
  size_t p = text.rfind("\"Topic\"");
  if (p == std::string::npos) return {};
  p += 7;
  while (p < text.size() && (text[p] == ' ' || text[p] == '\t' || text[p] == '\r' || text[p] == '\n')) ++p;
  if (p >= text.size() || text[p] != ':') return {};
  ++p;
  while (p < text.size() && (text[p] == ' ' || text[p] == '\t' || text[p] == '\r' || text[p] == '\n')) ++p;
  if (p >= text.size() || text[p] != '"') return {};
  size_t end = text.find('"', p + 1);
  if (end == std::string::npos) return {};
  return text.substr(p + 1, end - p - 1);
}

struct PrinterLink::Impl {
  std::string host;
  int port;
  int http_port;
  LinkOptions opt;
  EventQueue events;
  WakePair io_wake;

  // WebSocket state shared with the I/O thread (guarded by mu).
  mutable std::mutex mu;
  std::thread io;
  bool running = false;
  bool close_requested = false;
  Clock::time_point close_deadline;
  std::deque<OutFrame> outq;
  size_t outq_bytes = 0;

  // Counters (atomics: written by worker threads, read by stats()).
  std::atomic<uint64_t> ws_sent{0}, ws_received{0}, msgs_sent{0}, msgs_received{0};
  std::atomic<uint64_t> pings{0}, pongs{0}, connects{0};
  std::atomic<uint64_t> http_sent{0}, http_received{0};
  std::atomic<bool> pong_seen{false};

  std::mutex up_mu;
  std::thread up_thread;
  std::atomic<bool> up_busy{false}, up_cancel{false};
  std::mutex dl_mu;
  std::thread dl_thread;
  std::atomic<bool> dl_busy{false}, dl_cancel{false};

  std::mutex http_mu;
  std::unique_ptr<HttpConnection> http;

  Impl(std::string h, int p, LinkOptions o)
      : host(std::move(h)), port(p), http_port(o.http_port > 0 ? o.http_port : p), opt(o),
        events(o.max_events) {}

  HttpCounters counters() { return HttpCounters{&http_sent, &http_received}; }

  void push(Event e, int key = kKeyNone) { events.push(std::move(e), key); }

  void io_loop(Socket ws, std::string leftover);
  void upload_main(UploadRequest req, std::string uuid);
  void download_main(DownloadRequest req);
};

// ---------------------------------------------------------------- I/O thread

void PrinterLink::Impl::io_loop(Socket ws, std::string leftover) {
  ws::Decoder dec(opt.max_message);
  std::deque<std::string> ctrl;  // pings, pongs and close echoes jump the queue
  std::string wbuf;
  size_t woff = 0;
  bool wbuf_is_close = false;
  bool close_sent = false, close_received = false, local_close = false;
  int peer_code = ws::kCloseNoStatus;
  std::string peer_reason;
  Clock::time_point closing_deadline{};
  bool awaiting_pong = false;
  Clock::time_point last_rx = Clock::now(), pong_deadline{};
  const auto ping_every = std::chrono::milliseconds(to_ms(opt.ping_interval));
  const bool pings_enabled = opt.ping_interval > 0;

  auto finish = [&](int code, const std::string& reason, bool clean, const char* initiator) {
    ws.close();
    {
      std::lock_guard<std::mutex> lock(mu);
      running = false;
      outq.clear();
      outq_bytes = 0;
    }
    push(EventBuilder("closed").num("code", code).str("reason", reason).flag("clean", clean)
             .str("initiator", initiator).e);
  };
  auto fail = [&](int err, const std::string& message, int code) {
    push(EventBuilder("error").str("source", "websocket").str("message", message).num("errno", err).e);
    finish(code, message, false, "error");
  };

  // One probe ping: periodic pings start only if the printer answers it.
  if (pings_enabled) {
    ctrl.push_back(ws::encode_frame(ws::kPing, "vm", 2));
    pings.fetch_add(1);
  }
  if (!leftover.empty()) dec.feed(leftover.data(), leftover.size());
  std::vector<char> rbuf(64 * 1024);

  for (;;) {
    // Pick the next frame to write: control frames first, then the queue.
    if (wbuf.empty()) {
      if (!ctrl.empty()) {
        wbuf = std::move(ctrl.front());
        ctrl.pop_front();
        wbuf_is_close = false;
      } else if (!close_sent) {
        std::lock_guard<std::mutex> lock(mu);
        if (!outq.empty()) {
          wbuf = std::move(outq.front().bytes);
          wbuf_is_close = outq.front().is_close;
          outq_bytes -= wbuf.size();
          outq.pop_front();
          if (wbuf_is_close) {
            close_sent = true;
            local_close = true;
            closing_deadline = close_deadline;
          }
        }
      }
      woff = 0;
    }

    // Process whatever the decoder already holds (handshake leftovers or a
    // previous read), so messages are delivered before we sleep.
    try {
      ws::Message msg;
      while (dec.next(&msg)) {
        if (msg.opcode == ws::kText) {
          msgs_received.fetch_add(1);
          std::string topic = sdcp_topic(msg.payload);
          int key = topic.compare(0, 12, "sdcp/status/") == 0 ? kKeyStatus : kKeyNone;
          push(EventBuilder("text").str("text", msg.payload).str("topic", topic).e, key);
        } else if (msg.opcode == ws::kBinary) {
          msgs_received.fetch_add(1);
          push(EventBuilder("binary").bytes("data", msg.payload).e);
        } else if (msg.opcode == ws::kPing) {
          if (!close_sent) ctrl.push_back(ws::encode_frame(ws::kPong, msg.payload.data(), msg.payload.size()));
        } else if (msg.opcode == ws::kPong) {
          pongs.fetch_add(1);
          pong_seen.store(true);
          awaiting_pong = false;
        } else if (msg.opcode == ws::kClose) {
          ws::parse_close(msg.payload, &peer_code, &peer_reason);
          close_received = true;
          if (!close_sent) {
            int echo = peer_code == ws::kCloseNoStatus ? ws::kCloseNormal : peer_code;
            ctrl.push_back(ws::encode_close(echo, ""));
            close_sent = true;
            closing_deadline = Clock::now() + std::chrono::seconds(1);
          }
        }
      }
    } catch (const ws::WsError& e) {
      // Best effort, and only on a frame boundary so the close stays parseable.
      if (wbuf.empty() || woff == 0) {
        std::string frame = ws::encode_close(e.close_code, "");
        ::send(ws.get(), frame.data(), static_cast<int>(frame.size()), send_flags());
      }
      fail(0, e.what(), e.close_code);
      return;
    }
    if (wbuf.empty() && !ctrl.empty()) continue;

    if (close_sent && close_received && wbuf.empty() && ctrl.empty()) {
      finish(peer_code, peer_reason, true, local_close ? "local" : "remote");
      return;
    }

    // Timers: keepalive pings (only after a pong proved the printer answers)
    // and the close handshake deadline.
    auto now = Clock::now();
    if (pings_enabled && pong_seen.load() && !awaiting_pong && !close_sent && now - last_rx >= ping_every) {
      ctrl.push_back(ws::encode_frame(ws::kPing, "vm", 2));
      pings.fetch_add(1);
      awaiting_pong = true;
      pong_deadline = now + std::max<Clock::duration>(ping_every, std::chrono::seconds(2));
      continue;
    }
    if (awaiting_pong && now >= pong_deadline) {
      fail(0, "the printer stopped answering WebSocket pings", ws::kCloseAbnormal);
      return;
    }
    if (close_sent && now >= closing_deadline) {
      finish(close_received ? peer_code : ws::kCloseAbnormal, "close handshake timed out", false,
             local_close ? "local" : "remote");
      return;
    }
    int timeout = 1000;
    if (pings_enabled && pong_seen.load() && !awaiting_pong)
      timeout = std::min(timeout, ms_until(last_rx + ping_every) + 1);
    if (awaiting_pong) timeout = std::min(timeout, ms_until(pong_deadline) + 1);
    if (close_sent) timeout = std::min(timeout, ms_until(closing_deadline) + 1);

    pollfd_t fds[2];
    fds[0].fd = ws.get();
    fds[0].events = static_cast<short>(POLLIN | (wbuf.empty() ? 0 : POLLOUT));
    fds[0].revents = 0;
    fds[1].fd = io_wake.read_fd();
    fds[1].events = POLLIN;
    fds[1].revents = 0;
    try {
      poll_fds(fds, 2, timeout);
    } catch (const NetError& e) {
      fail(e.code, e.what(), ws::kCloseAbnormal);
      return;
    }
    if (fds[1].revents) io_wake.drain();

    if (fds[0].revents & (POLLIN | POLLHUP | POLLERR)) {
      for (int i = 0; i < 16; ++i) {
        int n = static_cast<int>(::recv(ws.get(), rbuf.data(), static_cast<int>(rbuf.size()), 0));
        if (n > 0) {
          ws_received.fetch_add(static_cast<uint64_t>(n));
          last_rx = Clock::now();
          awaiting_pong = false;  // any traffic proves the link is alive
          dec.feed(rbuf.data(), static_cast<size_t>(n));
          if (n < static_cast<int>(rbuf.size())) break;
          continue;
        }
        if (n == 0) {
          // EOF. After a completed close exchange this is the normal end.
          if (close_received) {
            finish(peer_code, peer_reason, close_sent, local_close ? "local" : "remote");
          } else {
            finish(ws::kCloseAbnormal, "connection closed by the printer", false, "remote");
          }
          return;
        }
        int err = last_error();
        if (is_would_block(err) || is_interrupted(err)) break;
        fail(err, "recv: " + error_text(err), ws::kCloseAbnormal);
        return;
      }
    }
    if (!wbuf.empty() && (fds[0].revents & POLLOUT)) {
      int n = static_cast<int>(::send(ws.get(), wbuf.data() + woff, static_cast<int>(wbuf.size() - woff),
                                      send_flags()));
      if (n > 0) {
        woff += static_cast<size_t>(n);
        ws_sent.fetch_add(static_cast<uint64_t>(n));
        if (woff == wbuf.size()) {
          wbuf.clear();
          woff = 0;
        }
      } else {
        int err = last_error();
        if (!is_would_block(err) && !is_interrupted(err)) {
          fail(err, "send: " + error_text(err), ws::kCloseAbnormal);
          return;
        }
      }
    }
  }
}

// ---------------------------------------------------------------- upload

void PrinterLink::Impl::upload_main(UploadRequest req, std::string uuid) {
  uint64_t total = 0, sent = req.offset;
  std::string md5 = req.md5;
  int http_status = 0;
  std::string response, error, error_code;
  bool cancelled = false;
  const char* stage = "file";  // error_code for an OSError before the first request
  auto progress = [&](const char* phase, uint64_t done) {
    push(EventBuilder("upload_progress").str("uuid", uuid).str("phase", phase)
             .num("sent", static_cast<int64_t>(done)).num("total", static_cast<int64_t>(total)).e,
         kKeyUpload);
  };
  try {
    FileStamp before = file_stamp(req.local_path);
    MappedFile file(req.local_path);
    total = file.size();
    if (req.offset > total) throw std::invalid_argument("offset is beyond the end of the file");
    if (md5.empty()) {
      // The first chunk must carry the whole-file MD5, so hash the same
      // mapping up front, in slices so cancel stays responsive.
      progress("hash", 0);
      Md5 h;
      const uint64_t slice = 16u << 20;
      for (uint64_t off = 0; off < total; off += slice) {
        if (up_cancel.load()) throw Cancelled();
        uint64_t n = std::min(slice, total - off);
        h.update(file.data() + off, static_cast<size_t>(n));
      }
      md5 = h.hex();
      progress("hash", total);
    }
    stage = "transport";
    HttpConnection conn(host, http_port, counters());
    std::string boundary = "----voxelmill-" + random_hex(16);
    HeaderList headers{{"Content-Type", "multipart/form-data; boundary=" + boundary}};
    int idle = std::max(1, to_ms(req.timeout));
    std::string tail = "\r\n--" + boundary + "--\r\n";
    // Zero-byte files still send one (empty) chunk so the printer sees them.
    bool first = true;
    while (sent < total || (total == 0 && first)) {
      first = false;
      if (up_cancel.load()) throw Cancelled();
      if (file_stamp(req.local_path) != before) {
        error_code = "file_changed";
        throw std::runtime_error("file changed during upload");
      }
      uint64_t n = std::min<uint64_t>(req.chunk, total - sent);
      std::string pre;
      auto field = [&](const char* name, const std::string& value) {
        pre += "--" + boundary + "\r\nContent-Disposition: form-data; name=\"" + name + "\"\r\n\r\n" + value + "\r\n";
      };
      // Same fields and order as printer.py's urllib upload.
      field("S-File-MD5", md5);
      field("Check", req.check ? "1" : "0");
      field("Offset", std::to_string(sent));
      field("Uuid", uuid);
      field("TotalSize", std::to_string(total));
      field("filename", req.remote_name);
      pre += "--" + boundary + "\r\nContent-Disposition: form-data; name=\"File\"; filename=\"" +
             req.remote_name + "\"\r\nContent-Type: application/octet-stream\r\n\r\n";
      std::vector<BodyPart> parts{{pre.data(), pre.size()},
                                  {n ? file.data() + sent : "", static_cast<size_t>(n)},
                                  {tail.data(), tail.size()}};
      HttpResult res = conn.request("POST", req.path, headers, parts, nullptr, 1u << 20, idle, &up_cancel);
      http_status = res.head.status;
      response = res.body;
      if (http_status != 200) {
        error_code = "http_status";
        throw std::runtime_error("printer answered HTTP " + std::to_string(http_status) + " " + res.head.reason);
      }
      if (json_token(response, "success") != "true" || json_token(response, "code") != "000000") {
        error_code = "rejected";
        throw std::runtime_error("printer rejected the chunk at offset " + std::to_string(sent));
      }
      sent += n;
      progress("send", sent);
    }
    if (file_stamp(req.local_path) != before) {
      error_code = "file_changed";
      throw std::runtime_error("file changed during upload");
    }
  } catch (const Cancelled&) {
    cancelled = true;
    error_code = "cancelled";
    error = "upload cancelled";
  } catch (const NetTimeout& e) {
    error_code = "timeout";
    error = e.what();
  } catch (const ProtocolError& e) {
    error_code = "protocol";
    error = e.what();
  } catch (const NetError& e) {
    if (error_code.empty()) error_code = stage;
    error = e.what();
  } catch (const std::exception& e) {
    if (error_code.empty()) error_code = "error";
    error = e.what();
  }
  bool ok = error.empty();
  push(EventBuilder("upload_done").str("uuid", uuid).flag("ok", ok).flag("cancelled", cancelled)
           .num("sent", static_cast<int64_t>(sent)).num("total", static_cast<int64_t>(total))
           .str("md5", md5).str("remote_name", req.remote_name).str("error", error)
           .str("error_code", error_code).num("http_status", http_status).str("response", response).e);
  up_busy.store(false);
}

// ---------------------------------------------------------------- download

namespace {

struct DownloadSink : BodyHandler {
  PrinterLink::Impl* link = nullptr;
  std::string url, dest;
  std::string part;       // "<dest>.part"
  uint64_t start = 0;     // bytes already in .part when the request went out
  uint64_t received = 0;  // bytes now in .part
  int64_t total = -1;     // full file size when known
  int status = 0;
  bool writing = false;
  OutFile out;
  std::string error_body;
  Clock::time_point last_progress{};
  std::function<void(uint64_t, int64_t)> progress;

  static bool parse_content_range(const std::string& v, int64_t* first, int64_t* size) {
    // "bytes a-b/N" or "bytes */N"
    std::string s = trim(v);
    if (s.compare(0, 6, "bytes ") != 0) return false;
    s = s.substr(6);
    size_t slash = s.find('/');
    if (slash == std::string::npos) return false;
    std::string range = s.substr(0, slash), n = s.substr(slash + 1);
    *size = (n == "*" || n.empty()) ? -1 : std::stoll(n);
    if (range == "*") {
      *first = -1;
      return true;
    }
    size_t dash = range.find('-');
    if (dash == std::string::npos) return false;
    *first = std::stoll(range.substr(0, dash));
    return true;
  }

  void head(const HttpHead& h) override {
    status = h.status;
    const std::string* cr = h.get("content-range");
    const std::string* cl = h.get("content-length");
    int64_t first = -1, size = -1;
    if (status == 206) {
      if (!cr || !parse_content_range(*cr, &first, &size)) throw ProtocolError("206 without a usable Content-Range");
      if (first != static_cast<int64_t>(start)) throw ProtocolError("Content-Range does not start at the resume offset");
      total = size;
      out.open(part, true);
      received = start;
    } else if (status == 200) {
      start = 0;
      received = 0;
      total = cl ? std::stoll(*cl) : -1;
      out.open(part, false);
    } else {
      if (status == 416 && cr && parse_content_range(*cr, &first, &size)) total = size;
      return;  // body is an error page; keep a little of it for the message
    }
    writing = true;
  }

  void data(const char* p, size_t n) override {
    if (!writing) {
      if (error_body.size() < 512) error_body.append(p, std::min<size_t>(n, 512 - error_body.size()));
      return;
    }
    out.write(p, n);
    received += n;
    auto now = Clock::now();
    if (now - last_progress >= std::chrono::milliseconds(100)) {
      last_progress = now;
      progress(received, total);
    }
  }
};

}  // namespace

void PrinterLink::Impl::download_main(DownloadRequest req) {
  std::string error, error_code;
  bool cancelled = false;
  int status = 0;
  uint64_t received = 0, resumed_from = 0;
  int64_t total = -1;
  try {
    ParsedUrl u = parse_url(req.url, host, http_port);
    std::string part = req.dest + ".part";
    make_parent_dirs(req.dest);
    HttpConnection conn(u.host, u.port, counters());
    int idle = std::max(1, to_ms(req.timeout));
    for (int attempt = 0; attempt < 2; ++attempt) {
      uint64_t have = 0;
      if (req.resume && attempt == 0) {
        int64_t sz = file_size_or_missing(part);
        if (sz > 0) have = static_cast<uint64_t>(sz);
      } else {
        remove_file(part);
      }
      DownloadSink sink;
      sink.link = this;
      sink.url = req.url;
      sink.dest = req.dest;
      sink.part = part;
      sink.start = have;
      sink.progress = [&](uint64_t got, int64_t size) {
        push(EventBuilder("download_progress").str("url", req.url).str("dest", req.dest)
                 .num("received", static_cast<int64_t>(got)).num("total", size).e,
             kKeyDownload);
      };
      HeaderList headers;
      if (have > 0) headers.emplace_back("Range", "bytes=" + std::to_string(have) + "-");
      resumed_from = have;
      conn.request("GET", u.path, headers, {}, &sink, 0, idle, &dl_cancel);
      sink.out.commit();
      status = sink.status;
      total = sink.total;
      received = sink.writing ? sink.received : have;
      if (status == 416 && have > 0) {
        if (total == static_cast<int64_t>(have)) {
          received = have;  // the .part already holds the whole file
        } else {
          continue;         // stale .part: start over once
        }
      } else if (!sink.writing) {
        error_code = "http_status";
        error = "HTTP " + std::to_string(status) + (sink.error_body.empty() ? "" : ": " + sink.error_body.substr(0, 200));
        if (have == 0) remove_file(part);
        break;
      }
      if (total >= 0 && received != static_cast<uint64_t>(total)) {
        error_code = "incomplete";
        error = "download ended at " + std::to_string(received) + " of " + std::to_string(total) + " bytes";
        break;
      }
      sink.progress(received, total);
      replace_file(part, req.dest);
      break;
    }
  } catch (const Cancelled&) {
    cancelled = true;
    error_code = "cancelled";
    error = "download cancelled";
  } catch (const NetTimeout& e) {
    error_code = "timeout";
    error = e.what();
  } catch (const ProtocolError& e) {
    error_code = "protocol";
    error = e.what();
  } catch (const NetError& e) {
    error_code = "transport";
    error = e.what();
  } catch (const std::exception& e) {
    error_code = "error";
    error = e.what();
  }
  push(EventBuilder("download_done").str("url", req.url).str("dest", req.dest).flag("ok", error.empty())
           .flag("cancelled", cancelled).num("received", static_cast<int64_t>(received)).num("total", total)
           .num("resumed_from", static_cast<int64_t>(resumed_from)).num("http_status", status)
           .str("error", error).str("error_code", error_code).e);
  dl_busy.store(false);
}

// ---------------------------------------------------------------- public API

PrinterLink::PrinterLink(std::string host, int port, LinkOptions options) {
  if (host.empty()) throw std::invalid_argument("host must not be empty");
  if (port <= 0 || port > 65535) throw std::invalid_argument("port must be 1..65535");
  if (options.http_port < 0 || options.http_port > 65535) throw std::invalid_argument("http_port must be 0..65535");
  if (options.max_message < 1024) throw std::invalid_argument("max_message must be at least 1024");
  ensure_init();
  impl_ = std::make_unique<Impl>(std::move(host), port, options);
}

PrinterLink::~PrinterLink() {
  try {
    close(1.0);
  } catch (...) {
  }
}

void PrinterLink::connect(double timeout, const std::string& path) {
  Impl& m = *impl_;
  if (path.empty() || path[0] != '/' || path.find_first_of(" \r\n") != std::string::npos)
    throw std::invalid_argument("path must start with '/'");
  {
    std::unique_lock<std::mutex> lock(m.mu);
    if (m.running) throw std::runtime_error("already connected");
  }
  if (m.io.joinable()) m.io.join();  // a dropped connection's finished thread

  auto deadline = Clock::now() + std::chrono::milliseconds(std::max(1, to_ms(timeout)));
  Socket s = tcp_connect(m.host, m.port, ms_until(deadline));
  set_nodelay(s.get());
  set_keepalive(s.get(), 30, 10, 3);
  std::string key = ws::make_key();
  std::string req = ws::handshake_request(m.host, m.port, path, key);
  std::string buf;
  try {
    send_all(s.get(), req.data(), req.size(), std::max(1, ms_until(deadline)));
    char tmp[4096];
    size_t end;
    while ((end = buf.find("\r\n\r\n")) == std::string::npos) {
      if (buf.size() > 16384) throw ProtocolError("WebSocket handshake response too large");
      int left = ms_until(deadline);
      if (left <= 0) throw NetTimeout("timed out");
      size_t n = recv_some(s.get(), tmp, sizeof(tmp), left);
      if (n == 0) throw ProtocolError("connection closed during the WebSocket handshake");
      buf.append(tmp, n);
    }
    HttpHead head = parse_response_head(buf.substr(0, end));
    ws::check_handshake(head, key);
    buf.erase(0, end + 4);
  } catch (const NetTimeout&) {
    throw NetTimeout("timed out during the WebSocket handshake with " + m.host);
  }
  m.ws_sent.fetch_add(req.size());
  std::lock_guard<std::mutex> lock(m.mu);
  m.running = true;
  m.close_requested = false;
  m.outq.clear();
  m.outq_bytes = 0;
  m.pong_seen.store(false);
  m.connects.fetch_add(1);
  m.io = std::thread(&Impl::io_loop, &m, std::move(s), std::move(buf));
}

void PrinterLink::close(double timeout) {
  Impl& m = *impl_;
  {
    std::lock_guard<std::mutex> lock(m.mu);
    if (m.running && !m.close_requested) {
      m.close_requested = true;
      m.close_deadline = Clock::now() + std::chrono::milliseconds(to_ms(timeout));
      OutFrame f;
      f.bytes = ws::encode_close(ws::kCloseNormal, "");
      f.is_close = true;
      m.outq_bytes += f.bytes.size();
      m.outq.push_back(std::move(f));
      m.io_wake.signal();
    }
  }
  if (m.io.joinable()) m.io.join();
  m.up_cancel.store(true);
  m.dl_cancel.store(true);
  {
    std::lock_guard<std::mutex> lock(m.up_mu);
    if (m.up_thread.joinable()) m.up_thread.join();
  }
  {
    std::lock_guard<std::mutex> lock(m.dl_mu);
    if (m.dl_thread.joinable()) m.dl_thread.join();
  }
  std::lock_guard<std::mutex> lock(m.http_mu);
  m.http.reset();
}

bool PrinterLink::connected() const {
  std::lock_guard<std::mutex> lock(impl_->mu);
  return impl_->running && !impl_->close_requested;
}

intptr_t PrinterLink::wakeup_fd() const { return static_cast<intptr_t>(impl_->events.fd()); }

void PrinterLink::send_text(const std::string& text) {
  Impl& m = *impl_;
  std::string frame = ws::encode_frame(ws::kText, text.data(), text.size());
  std::lock_guard<std::mutex> lock(m.mu);
  if (!m.running || m.close_requested) throw NotConnected("the printer link is not connected");
  if (m.outq_bytes + frame.size() > kMaxSendQueue)
    throw NetError(kNoBufs, "WebSocket send queue is full (the printer is not reading)");
  m.outq_bytes += frame.size();
  OutFrame f;
  f.bytes = std::move(frame);
  m.outq.push_back(std::move(f));
  m.msgs_sent.fetch_add(1);
  m.io_wake.signal();
}

std::vector<Event> PrinterLink::poll_events(size_t max_count) { return impl_->events.take(max_count); }

bool PrinterLink::wait_event(double timeout, Event* out) { return impl_->events.wait(timeout, out); }

std::string PrinterLink::upload(const UploadRequest& request) {
  Impl& m = *impl_;
  UploadRequest req = request;
  if (req.remote_name.empty() || unsafe_field(req.remote_name))
    throw std::invalid_argument("remote_name must be non-empty without quotes, backslashes or line breaks");
  if (!req.md5.empty() && !valid_md5(req.md5)) throw std::invalid_argument("md5 must be 32 hex digits");
  for (char& c : req.md5) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
  if (req.chunk == 0 || req.chunk > (16u << 20)) throw std::invalid_argument("chunk must be 1 byte .. 16 MiB");
  if (unsafe_field(req.uuid)) throw std::invalid_argument("uuid contains unsafe characters");
  if (req.path.empty() || req.path[0] != '/') throw std::invalid_argument("path must start with '/'");
  std::string uuid = req.uuid.empty() ? random_hex(16) : req.uuid;
  std::lock_guard<std::mutex> lock(m.up_mu);
  if (m.up_busy.load()) throw std::runtime_error("an upload is already running");
  if (m.up_thread.joinable()) m.up_thread.join();
  m.up_cancel.store(false);
  m.up_busy.store(true);
  m.up_thread = std::thread(&Impl::upload_main, &m, std::move(req), uuid);
  return uuid;
}

bool PrinterLink::cancel_upload() {
  if (!impl_->up_busy.load()) return false;
  impl_->up_cancel.store(true);
  return true;
}

void PrinterLink::download(const DownloadRequest& request) {
  Impl& m = *impl_;
  if (request.dest.empty()) throw std::invalid_argument("dest must name a file");
  parse_url(request.url, m.host, m.http_port);  // validate before starting
  std::lock_guard<std::mutex> lock(m.dl_mu);
  if (m.dl_busy.load()) throw std::runtime_error("a download is already running");
  if (m.dl_thread.joinable()) m.dl_thread.join();
  m.dl_cancel.store(false);
  m.dl_busy.store(true);
  m.dl_thread = std::thread(&Impl::download_main, &m, request);
}

bool PrinterLink::cancel_download() {
  if (!impl_->dl_busy.load()) return false;
  impl_->dl_cancel.store(true);
  return true;
}

HttpGetResult PrinterLink::http_get(const std::string& path, int64_t range_start, int64_t range_end,
                                    double timeout, uint64_t max_body) {
  Impl& m = *impl_;
  HeaderList headers;
  if (range_start >= 0) {
    if (range_end >= 0 && range_end < range_start) throw std::invalid_argument("range end is before its start");
    headers.emplace_back("Range", "bytes=" + std::to_string(range_start) + "-" +
                                      (range_end >= 0 ? std::to_string(range_end) : std::string()));
  }
  std::lock_guard<std::mutex> lock(m.http_mu);
  if (!m.http) m.http = std::make_unique<HttpConnection>(m.host, m.http_port, m.counters());
  HttpResult res = m.http->request("GET", path, headers, {}, nullptr, max_body, std::max(1, to_ms(timeout)));
  HttpGetResult out;
  out.status = res.head.status;
  out.headers = std::move(res.head.headers);
  out.body = std::move(res.body);
  return out;
}

LinkStats PrinterLink::stats() const {
  const Impl& m = *impl_;
  LinkStats s;
  s.ws_bytes_sent = m.ws_sent.load();
  s.ws_bytes_received = m.ws_received.load();
  s.messages_sent = m.msgs_sent.load();
  s.messages_received = m.msgs_received.load();
  s.pings_sent = m.pings.load();
  s.pongs_received = m.pongs.load();
  s.connects = m.connects.load();
  s.reconnects = s.connects > 0 ? s.connects - 1 : 0;
  s.http_bytes_sent = m.http_sent.load();
  s.http_bytes_received = m.http_received.load();
  s.events_coalesced = m.events.coalesced();
  s.events_queued = m.events.size();
  s.pong_seen = m.pong_seen.load();
  {
    std::lock_guard<std::mutex> lock(m.mu);
    s.connected = m.running && !m.close_requested;
  }
  return s;
}

}  // namespace voxelmill::net
