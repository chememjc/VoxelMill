// Portable socket layer for the native printer link (POSIX and Winsock).
//
// This header pulls in the platform socket headers. On Windows it must be
// included before anything that might include <windows.h> (pybind11 / Python
// headers), so a translation unit that also binds to Python includes this
// first. net_bind.cpp avoids the problem by including only platform-free
// headers (net_hash.hpp, net_discovery.hpp, net_printer_link.hpp).
#pragma once

#ifdef _WIN32
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0601
#endif
#include <winsock2.h>
#include <ws2tcpip.h>
#else
#include <sys/types.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <poll.h>
#endif

#include "net_errors.hpp"

#include <atomic>
#include <chrono>
#include <cstdint>
#include <stdexcept>
#include <string>
#include <vector>

namespace voxelmill::net {

#ifdef _WIN32
using sock_t = SOCKET;
const sock_t kInvalidSocket = INVALID_SOCKET;
using pollfd_t = WSAPOLLFD;
#else
using sock_t = int;
const sock_t kInvalidSocket = -1;
using pollfd_t = struct pollfd;
#endif

using Clock = std::chrono::steady_clock;

// Winsock needs WSAStartup before the first socket call; this does it once
// per process (no-op on POSIX, where it also ignores nothing: SIGPIPE is
// avoided per send instead of process-wide).
void ensure_init();

int last_error();                       // errno / WSAGetLastError()
std::string error_text(int code);       // strerror-like text
bool is_would_block(int code);          // EAGAIN / EWOULDBLOCK / WSAEWOULDBLOCK
bool is_in_progress(int code);          // EINPROGRESS / WSAEWOULDBLOCK
bool is_interrupted(int code);          // EINTR
[[noreturn]] void throw_last(const std::string& what);

// Move-only RAII socket handle.
class Socket {
 public:
  Socket() = default;
  explicit Socket(sock_t fd) : fd_(fd) {}
  Socket(const Socket&) = delete;
  Socket& operator=(const Socket&) = delete;
  Socket(Socket&& o) noexcept : fd_(o.fd_) { o.fd_ = kInvalidSocket; }
  Socket& operator=(Socket&& o) noexcept;
  ~Socket() { close(); }
  sock_t get() const { return fd_; }
  bool valid() const { return fd_ != kInvalidSocket; }
  void close();
  void shutdown_both();
 private:
  sock_t fd_ = kInvalidSocket;
};

// socket() with close-on-exec and no SIGPIPE where the platform allows it.
Socket make_socket(int family, int type, int proto);
void set_nonblocking(sock_t s, bool on);
void set_nodelay(sock_t s);
// Enables TCP keepalive: first probe after idle_s, then every interval_s,
// giving up after count probes (count is fixed by the OS on Windows).
void set_keepalive(sock_t s, int idle_s = 30, int interval_s = 10, int count = 3);

// Resolves host (IPv4 or IPv6, numeric or a name) and connects to the first
// address that answers within the remaining timeout. Returns a NON-blocking
// socket (send_all / recv_some poll before every call). Throws NetTimeout /
// NetError.
Socket tcp_connect(const std::string& host, int port, int timeout_ms);

// poll() / WSAPoll() with EINTR retried; returns the poll result (>= 0).
int poll_fds(pollfd_t* fds, size_t n, int timeout_ms);
// Waits for one socket; returns revents (0 on timeout).
short poll_one(sock_t s, short events, int timeout_ms);

// Flags for send(): MSG_NOSIGNAL where it exists (Linux).
int send_flags();
// Sends all bytes on a blocking or non-blocking socket, polling while the
// kernel buffer is full. Each wait is bounded by idle_timeout_ms (reset on
// progress); `cancel` (may be null) is checked about every 100 ms.
void send_all(sock_t s, const char* data, size_t len, int idle_timeout_ms,
              const std::atomic<bool>* cancel = nullptr);
// One recv after waiting for readability (same timeout / cancel rules).
// Returns 0 on orderly EOF.
size_t recv_some(sock_t s, char* buf, size_t cap, int idle_timeout_ms,
                 const std::atomic<bool>* cancel = nullptr);

// A connected pair of local stream sockets used to wake a poll loop: a
// write to `w` makes `r` readable. socketpair() on POSIX, a loopback TCP
// pair on Windows (so QSocketNotifier and WSAPoll both accept it).
class WakePair {
 public:
  WakePair();
  void signal();   // never blocks; a full buffer already means "readable"
  void drain();    // empties the read side
  sock_t read_fd() const { return r_.get(); }
 private:
  Socket r_, w_;
};

struct Interface {
  std::string name;
  uint32_t address = 0;    // host byte order
  uint32_t netmask = 0;
  uint32_t broadcast = 0;  // directed broadcast (reported or computed)
  bool up = false;
  bool loopback = false;
  bool point_to_point = false;
};
// IPv4 interfaces (one entry per address). getifaddrs / GetAdaptersAddresses.
std::vector<Interface> list_interfaces();

std::string ipv4_text(uint32_t host_order);
// Resolves an IPv4 host (numeric or name); returns false if it cannot.
bool resolve_ipv4(const std::string& host, uint32_t* host_order);

// Remaining milliseconds until `deadline` (never negative).
int ms_until(Clock::time_point deadline);

}  // namespace voxelmill::net
