// PrinterLink: one printer's persistent WebSocket plus HTTP transfers.
//
// Threads: an I/O thread owns the WebSocket socket (reads, the writer
// queue, pings, the close handshake); an upload and a download each run on
// their own thread with their own keep-alive HTTP connection; http_get runs
// on the caller's thread. NONE of these threads ever calls into Python:
// they only append to a bounded event queue that Python drains with
// poll_events() / wait_event(), woken by wakeup_fd().
//
// Platform-free header (pimpl), safe to include next to pybind11.
#pragma once

#include <cstdint>
#include <memory>
#include <string>
#include <utility>
#include <vector>

namespace voxelmill::net {

struct EventField {
  enum Kind { kStr, kBytes, kInt, kFloat, kBool } kind = kStr;
  std::string s;  // kStr (UTF-8, may be invalid) and kBytes
  int64_t i = 0;
  double d = 0.0;
  bool b = false;
};

struct Event {
  std::string type;
  std::vector<std::pair<std::string, EventField>> fields;
};

struct LinkOptions {
  int http_port = 0;                    // 0: same as the WebSocket port
  size_t max_events = 1024;             // queue size before coalescing
  size_t max_message = 8u << 20;        // largest WebSocket message accepted
  double ping_interval = 25.0;          // 0 disables WebSocket pings entirely
};

struct UploadRequest {
  std::string local_path;
  std::string remote_name;
  std::string md5;                      // "" -> hashed from the mapped file
  std::string uuid;                     // "" -> random 32 hex digits
  uint64_t chunk = 1u << 20;
  bool check = true;
  uint64_t offset = 0;                  // resume point (bytes already accepted)
  std::string path = "/uploadFile/upload";
  double timeout = 30.0;                // idle timeout per wait
};

struct DownloadRequest {
  std::string url;                      // "/abs/path" or "http://host[:port]/path"
  std::string dest;                     // final file; "<dest>.part" while running
  bool resume = true;
  double timeout = 30.0;
};

struct HttpGetResult {
  int status = 0;
  std::vector<std::pair<std::string, std::string>> headers;  // lowercased names
  std::string body;
};

struct LinkStats {
  uint64_t ws_bytes_sent = 0, ws_bytes_received = 0;
  uint64_t messages_sent = 0, messages_received = 0;
  uint64_t pings_sent = 0, pongs_received = 0;
  uint64_t connects = 0, reconnects = 0;
  uint64_t http_bytes_sent = 0, http_bytes_received = 0;
  uint64_t events_coalesced = 0, events_queued = 0;
  bool pong_seen = false, connected = false;
};

class PrinterLink {
 public:
  PrinterLink(std::string host, int port, LinkOptions options);
  ~PrinterLink();
  PrinterLink(const PrinterLink&) = delete;
  PrinterLink& operator=(const PrinterLink&) = delete;

  // Blocking: TCP connect + handshake within `timeout` seconds, then the I/O
  // thread starts. Valid again after a drop (counts as a reconnect).
  void connect(double timeout, const std::string& path);
  // Close handshake (waits up to `timeout` s for the echo), then cancels and
  // joins any transfer and drops the HTTP connection. Idempotent.
  void close(double timeout);
  bool connected() const;
  intptr_t wakeup_fd() const;
  void send_text(const std::string& text);
  std::vector<Event> poll_events(size_t max_count);
  // Pops the oldest event; false on timeout. timeout < 0 waits forever.
  bool wait_event(double timeout, Event* out);
  std::string upload(const UploadRequest& request);  // returns the upload UUID
  bool cancel_upload();
  void download(const DownloadRequest& request);
  bool cancel_download();
  // range_start < 0: no Range header; range_end < 0: open-ended range.
  HttpGetResult http_get(const std::string& path, int64_t range_start, int64_t range_end,
                         double timeout, uint64_t max_body);
  LinkStats stats() const;

  struct Impl;

 private:
  std::unique_ptr<Impl> impl_;
};

// The SDCP topic of a JSON text message ("" when absent), found by a cheap
// scan for the "Topic" key; used to coalesce status pushes.
std::string sdcp_topic(const std::string& text);

}  // namespace voxelmill::net
