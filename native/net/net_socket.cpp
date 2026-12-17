// Portable socket layer: see net_socket.hpp.
#include "net_socket.hpp"

#ifdef _WIN32
#include <iphlpapi.h>
#include <mstcpip.h>
#include <windows.h>
#else
#include <arpa/inet.h>
#include <cerrno>
#include <cstring>
#include <fcntl.h>
#include <ifaddrs.h>
#include <net/if.h>
#include <netdb.h>
#include <netinet/tcp.h>
#include <unistd.h>
#endif

#include <algorithm>
#include <mutex>

namespace voxelmill::net {

// ---------------------------------------------------------------- errors

#ifdef _WIN32
void ensure_init() {
  static std::once_flag once;
  static int result = 0;
  std::call_once(once, [] {
    WSADATA data;
    result = WSAStartup(MAKEWORD(2, 2), &data);
  });
  if (result != 0) throw NetError(result, "WSAStartup failed");
}
int last_error() { return WSAGetLastError(); }
std::string error_text(int code) {
  char buf[512] = {0};
  DWORD n = FormatMessageA(FORMAT_MESSAGE_FROM_SYSTEM | FORMAT_MESSAGE_IGNORE_INSERTS,
                           nullptr, static_cast<DWORD>(code), 0, buf, sizeof(buf), nullptr);
  std::string text(buf, n);
  while (!text.empty() && (text.back() == '\n' || text.back() == '\r' || text.back() == ' '))
    text.pop_back();
  return text.empty() ? "socket error " + std::to_string(code) : text;
}
bool is_would_block(int code) { return code == WSAEWOULDBLOCK; }
bool is_in_progress(int code) { return code == WSAEWOULDBLOCK || code == WSAEINPROGRESS; }
bool is_interrupted(int code) { return code == WSAEINTR; }
#else
void ensure_init() {}
int last_error() { return errno; }
std::string error_text(int code) { return std::strerror(code); }
bool is_would_block(int code) { return code == EAGAIN || code == EWOULDBLOCK; }
bool is_in_progress(int code) { return code == EINPROGRESS; }
bool is_interrupted(int code) { return code == EINTR; }
#endif

void throw_last(const std::string& what) {
  int code = last_error();
  throw NetError(code, what + ": " + error_text(code));
}

int ms_until(Clock::time_point deadline) {
  auto left = std::chrono::duration_cast<std::chrono::milliseconds>(deadline - Clock::now()).count();
  return left > 0 ? static_cast<int>(std::min<long long>(left, 1 << 30)) : 0;
}

// ---------------------------------------------------------------- Socket

Socket& Socket::operator=(Socket&& o) noexcept {
  if (this != &o) {
    close();
    fd_ = o.fd_;
    o.fd_ = kInvalidSocket;
  }
  return *this;
}

void Socket::close() {
  if (fd_ == kInvalidSocket) return;
#ifdef _WIN32
  ::closesocket(fd_);
#else
  ::close(fd_);
#endif
  fd_ = kInvalidSocket;
}

void Socket::shutdown_both() {
  if (fd_ == kInvalidSocket) return;
#ifdef _WIN32
  ::shutdown(fd_, SD_BOTH);
#else
  ::shutdown(fd_, SHUT_RDWR);
#endif
}

Socket make_socket(int family, int type, int proto) {
  ensure_init();
#if defined(SOCK_CLOEXEC)
  sock_t fd = ::socket(family, type | SOCK_CLOEXEC, proto);
#else
  sock_t fd = ::socket(family, type, proto);
#endif
  if (fd == kInvalidSocket) throw_last("socket");
  Socket s(fd);
#ifdef _WIN32
  // Keep sockets out of child processes (the boolean worker re-launches us).
  SetHandleInformation(reinterpret_cast<HANDLE>(fd), HANDLE_FLAG_INHERIT, 0);
#elif !defined(SOCK_CLOEXEC)
  ::fcntl(fd, F_SETFD, FD_CLOEXEC);
#endif
#ifdef SO_NOSIGPIPE
  // macOS has no MSG_NOSIGNAL; a write to a reset peer would kill the process.
  int one = 1;
  ::setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof(one));
#endif
  return s;
}

void set_nonblocking(sock_t s, bool on) {
#ifdef _WIN32
  u_long mode = on ? 1 : 0;
  if (::ioctlsocket(s, FIONBIO, &mode) != 0) throw_last("ioctlsocket");
#else
  int flags = ::fcntl(s, F_GETFL, 0);
  if (flags < 0) throw_last("fcntl");
  flags = on ? (flags | O_NONBLOCK) : (flags & ~O_NONBLOCK);
  if (::fcntl(s, F_SETFL, flags) < 0) throw_last("fcntl");
#endif
}

void set_nodelay(sock_t s) {
  int one = 1;
  ::setsockopt(s, IPPROTO_TCP, TCP_NODELAY, reinterpret_cast<const char*>(&one), sizeof(one));
}

void set_keepalive(sock_t s, int idle_s, int interval_s, int count) {
  int one = 1;
  ::setsockopt(s, SOL_SOCKET, SO_KEEPALIVE, reinterpret_cast<const char*>(&one), sizeof(one));
#ifdef _WIN32
  (void)count;  // Windows uses 10 probes and does not let us change it here
  tcp_keepalive ka;
  ka.onoff = 1;
  ka.keepalivetime = static_cast<ULONG>(idle_s) * 1000u;
  ka.keepaliveinterval = static_cast<ULONG>(interval_s) * 1000u;
  DWORD bytes = 0;
  WSAIoctl(s, SIO_KEEPALIVE_VALS, &ka, sizeof(ka), nullptr, 0, &bytes, nullptr, nullptr);
#else
#if defined(TCP_KEEPIDLE)
  ::setsockopt(s, IPPROTO_TCP, TCP_KEEPIDLE, &idle_s, sizeof(idle_s));
#elif defined(TCP_KEEPALIVE)
  ::setsockopt(s, IPPROTO_TCP, TCP_KEEPALIVE, &idle_s, sizeof(idle_s));  // macOS
#endif
#if defined(TCP_KEEPINTVL)
  ::setsockopt(s, IPPROTO_TCP, TCP_KEEPINTVL, &interval_s, sizeof(interval_s));
#endif
#if defined(TCP_KEEPCNT)
  ::setsockopt(s, IPPROTO_TCP, TCP_KEEPCNT, &count, sizeof(count));
#endif
  (void)interval_s;
  (void)count;
#endif
}

int send_flags() {
#ifdef MSG_NOSIGNAL
  return MSG_NOSIGNAL;
#else
  return 0;
#endif
}

// ---------------------------------------------------------------- poll

int poll_fds(pollfd_t* fds, size_t n, int timeout_ms) {
  auto deadline = Clock::now() + std::chrono::milliseconds(timeout_ms < 0 ? 0 : timeout_ms);
  for (;;) {
#ifdef _WIN32
    int r = ::WSAPoll(fds, static_cast<ULONG>(n), timeout_ms);
#else
    int r = ::poll(fds, static_cast<nfds_t>(n), timeout_ms);
#endif
    if (r >= 0) return r;
    int code = last_error();
    if (!is_interrupted(code)) throw NetError(code, "poll: " + error_text(code));
    if (timeout_ms >= 0) timeout_ms = ms_until(deadline);
  }
}

short poll_one(sock_t s, short events, int timeout_ms) {
  pollfd_t p{};
  p.fd = s;
  p.events = events;
  int r = poll_fds(&p, 1, timeout_ms);
  return r > 0 ? p.revents : 0;
}

// Waits for `events` in slices so `cancel` is seen promptly; throws
// NetTimeout after idle_timeout_ms without the socket becoming ready.
static short wait_ready(sock_t s, short events, int idle_timeout_ms,
                        const std::atomic<bool>* cancel, const char* what) {
  auto deadline = Clock::now() + std::chrono::milliseconds(idle_timeout_ms);
  for (;;) {
    if (cancel && cancel->load()) throw Cancelled();
    int left = ms_until(deadline);
    if (left <= 0) throw NetTimeout(std::string("timed out waiting to ") + what);
    short re = poll_one(s, events, cancel ? std::min(left, 100) : left);
    if (re) return re;
  }
}

void send_all(sock_t s, const char* data, size_t len, int idle_timeout_ms,
              const std::atomic<bool>* cancel) {
  while (len > 0) {
    int chunk = static_cast<int>(std::min<size_t>(len, 1 << 20));
#ifdef _WIN32
    int n = ::send(s, data, chunk, 0);
#else
    ssize_t n = ::send(s, data, static_cast<size_t>(chunk), send_flags());
#endif
    if (n > 0) {
      data += n;
      len -= static_cast<size_t>(n);
      continue;
    }
    int code = last_error();
    if (n < 0 && is_interrupted(code)) continue;
    if (n < 0 && !is_would_block(code)) throw NetError(code, "send: " + error_text(code));
    wait_ready(s, POLLOUT, idle_timeout_ms, cancel, "send");
  }
}

size_t recv_some(sock_t s, char* buf, size_t cap, int idle_timeout_ms,
                 const std::atomic<bool>* cancel) {
  for (;;) {
    wait_ready(s, POLLIN, idle_timeout_ms, cancel, "receive");
    int want = static_cast<int>(std::min<size_t>(cap, 1 << 20));
#ifdef _WIN32
    int n = ::recv(s, buf, want, 0);
#else
    ssize_t n = ::recv(s, buf, static_cast<size_t>(want), 0);
#endif
    if (n >= 0) return static_cast<size_t>(n);
    int code = last_error();
    if (is_interrupted(code) || is_would_block(code)) continue;
    throw NetError(code, "recv: " + error_text(code));
  }
}

// ---------------------------------------------------------------- connect

// Waits for a non-blocking connect. Windows uses select(): WSAPoll did not
// report a refused connect before Windows 10 2004.
static void wait_connected(sock_t s, int timeout_ms) {
#ifdef _WIN32
  fd_set w, e;
  FD_ZERO(&w);
  FD_ZERO(&e);
  FD_SET(s, &w);
  FD_SET(s, &e);
  timeval tv;
  tv.tv_sec = timeout_ms / 1000;
  tv.tv_usec = (timeout_ms % 1000) * 1000;
  int r = ::select(0, nullptr, &w, &e, &tv);
  if (r < 0) throw_last("select");
  if (r == 0) throw NetTimeout("timed out connecting");
#else
  auto deadline = Clock::now() + std::chrono::milliseconds(timeout_ms);
  for (;;) {
    short re = poll_one(s, POLLOUT, ms_until(deadline));
    if (re) break;
    if (ms_until(deadline) <= 0) throw NetTimeout("timed out connecting");
  }
#endif
  int err = 0;
  socklen_t len = sizeof(err);
  if (::getsockopt(s, SOL_SOCKET, SO_ERROR, reinterpret_cast<char*>(&err), &len) != 0)
    throw_last("getsockopt");
  if (err != 0) throw NetError(err, "connect: " + error_text(err));
}

Socket tcp_connect(const std::string& host, int port, int timeout_ms) {
  ensure_init();
  addrinfo hints{};
  hints.ai_family = AF_UNSPEC;
  hints.ai_socktype = SOCK_STREAM;
  hints.ai_protocol = IPPROTO_TCP;
  addrinfo* res = nullptr;
  std::string service = std::to_string(port);
  int rc = ::getaddrinfo(host.c_str(), service.c_str(), &hints, &res);
  if (rc != 0 || !res) {
#ifdef _WIN32
    throw NetError(rc, "cannot resolve " + host + ": " + error_text(rc));
#else
    throw NetError(rc == EAI_SYSTEM ? errno : 0,
                   "cannot resolve " + host + ": " + gai_strerror(rc));
#endif
  }
  auto deadline = Clock::now() + std::chrono::milliseconds(timeout_ms);
  NetError last(0, "no address for " + host);
  bool timed_out = false;
  for (addrinfo* ai = res; ai; ai = ai->ai_next) {
    try {
      Socket s = make_socket(ai->ai_family, ai->ai_socktype, ai->ai_protocol);
      set_nonblocking(s.get(), true);
      int r = ::connect(s.get(), ai->ai_addr, static_cast<socklen_t>(ai->ai_addrlen));
      if (r != 0) {
        int code = last_error();
        if (!is_in_progress(code)) throw NetError(code, "connect: " + error_text(code));
        int left = ms_until(deadline);
        if (left <= 0) throw NetTimeout("timed out connecting");
        wait_connected(s.get(), left);
      }
      ::freeaddrinfo(res);
      return s;
    } catch (const NetTimeout&) {
      timed_out = true;
      break;
    } catch (const NetError& e) {
      last = e;
    }
  }
  ::freeaddrinfo(res);
  if (timed_out) throw NetTimeout("timed out connecting to " + host + ":" + service);
  throw NetError(last.code, std::string(last.what()) + " (" + host + ":" + service + ")");
}

// ---------------------------------------------------------------- wake pair

WakePair::WakePair() {
  ensure_init();
#ifdef _WIN32
  Socket listener = make_socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
  sockaddr_in addr{};
  addr.sin_family = AF_INET;
  addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
  addr.sin_port = 0;
  if (::bind(listener.get(), reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) != 0) throw_last("bind");
  if (::listen(listener.get(), 1) != 0) throw_last("listen");
  int len = sizeof(addr);
  if (::getsockname(listener.get(), reinterpret_cast<sockaddr*>(&addr), &len) != 0) throw_last("getsockname");
  Socket client = make_socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
  if (::connect(client.get(), reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) != 0) throw_last("connect");
  sockaddr_in mine{}, peer{};
  int mlen = sizeof(mine);
  ::getsockname(client.get(), reinterpret_cast<sockaddr*>(&mine), &mlen);
  for (;;) {
    int plen = sizeof(peer);
    sock_t fd = ::accept(listener.get(), reinterpret_cast<sockaddr*>(&peer), &plen);
    if (fd == kInvalidSocket) throw_last("accept");
    Socket accepted(fd);
    // Only our own client may become the wake socket; refuse a stray local peer.
    if (peer.sin_port == mine.sin_port) {
      r_ = std::move(accepted);
      break;
    }
  }
  w_ = std::move(client);
  set_nodelay(w_.get());
#else
  int fds[2];
#if defined(SOCK_CLOEXEC)
  if (::socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, fds) != 0) throw_last("socketpair");
#else
  if (::socketpair(AF_UNIX, SOCK_STREAM, 0, fds) != 0) throw_last("socketpair");
  ::fcntl(fds[0], F_SETFD, FD_CLOEXEC);
  ::fcntl(fds[1], F_SETFD, FD_CLOEXEC);
#endif
  r_ = Socket(fds[0]);
  w_ = Socket(fds[1]);
#ifdef SO_NOSIGPIPE
  int one = 1;
  ::setsockopt(fds[1], SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof(one));
#endif
#endif
  set_nonblocking(r_.get(), true);
  set_nonblocking(w_.get(), true);
}

void WakePair::signal() {
  char b = 1;
  ::send(w_.get(), &b, 1, send_flags());  // EAGAIN: already readable
}

void WakePair::drain() {
  char buf[256];
  for (;;) {
    int n = static_cast<int>(::recv(r_.get(), buf, static_cast<int>(sizeof(buf)), 0));
    if (n <= 0) break;
  }
}

// ---------------------------------------------------------------- interfaces

std::string ipv4_text(uint32_t host_order) {
  char buf[INET_ADDRSTRLEN] = {0};
  in_addr a{};
  a.s_addr = htonl(host_order);
  ::inet_ntop(AF_INET, &a, buf, sizeof(buf));
  return buf;
}

bool resolve_ipv4(const std::string& host, uint32_t* host_order) {
  ensure_init();
  in_addr a{};
  if (::inet_pton(AF_INET, host.c_str(), &a) == 1) {
    *host_order = ntohl(a.s_addr);
    return true;
  }
  addrinfo hints{};
  hints.ai_family = AF_INET;
  hints.ai_socktype = SOCK_DGRAM;
  addrinfo* res = nullptr;
  if (::getaddrinfo(host.c_str(), nullptr, &hints, &res) != 0 || !res) return false;
  *host_order = ntohl(reinterpret_cast<sockaddr_in*>(res->ai_addr)->sin_addr.s_addr);
  ::freeaddrinfo(res);
  return true;
}

#ifdef _WIN32
static std::string utf8_from_wide(const wchar_t* w) {
  if (!w) return {};
  int n = WideCharToMultiByte(CP_UTF8, 0, w, -1, nullptr, 0, nullptr, nullptr);
  if (n <= 1) return {};
  std::string out(static_cast<size_t>(n - 1), '\0');
  WideCharToMultiByte(CP_UTF8, 0, w, -1, &out[0], n, nullptr, nullptr);
  return out;
}

std::vector<Interface> list_interfaces() {
  ensure_init();
  std::vector<Interface> out;
  ULONG size = 16 * 1024;
  std::vector<unsigned char> buf;
  ULONG rc = ERROR_BUFFER_OVERFLOW;
  for (int attempt = 0; attempt < 4 && rc == ERROR_BUFFER_OVERFLOW; ++attempt) {
    buf.resize(size);
    rc = GetAdaptersAddresses(AF_INET,
                              GAA_FLAG_SKIP_ANYCAST | GAA_FLAG_SKIP_MULTICAST | GAA_FLAG_SKIP_DNS_SERVER,
                              nullptr, reinterpret_cast<IP_ADAPTER_ADDRESSES*>(buf.data()), &size);
  }
  if (rc != NO_ERROR) throw NetError(static_cast<int>(rc), "GetAdaptersAddresses failed");
  for (auto* a = reinterpret_cast<IP_ADAPTER_ADDRESSES*>(buf.data()); a; a = a->Next) {
    for (auto* u = a->FirstUnicastAddress; u; u = u->Next) {
      if (u->Address.lpSockaddr->sa_family != AF_INET) continue;
      Interface it;
      it.name = utf8_from_wide(a->FriendlyName);
      it.address = ntohl(reinterpret_cast<sockaddr_in*>(u->Address.lpSockaddr)->sin_addr.s_addr);
      unsigned prefix = u->OnLinkPrefixLength;
      it.netmask = prefix == 0 ? 0u : (prefix >= 32 ? 0xFFFFFFFFu : ~((1u << (32 - prefix)) - 1u));
      it.broadcast = it.address | ~it.netmask;
      it.up = a->OperStatus == IfOperStatusUp;
      it.loopback = a->IfType == IF_TYPE_SOFTWARE_LOOPBACK;
      it.point_to_point = a->IfType == IF_TYPE_PPP || a->IfType == IF_TYPE_TUNNEL || prefix >= 32;
      out.push_back(it);
    }
  }
  return out;
}
#else
std::vector<Interface> list_interfaces() {
  std::vector<Interface> out;
  ifaddrs* list = nullptr;
  if (::getifaddrs(&list) != 0) throw_last("getifaddrs");
  for (ifaddrs* i = list; i; i = i->ifa_next) {
    if (!i->ifa_addr || i->ifa_addr->sa_family != AF_INET) continue;
    Interface it;
    it.name = i->ifa_name ? i->ifa_name : "";
    it.address = ntohl(reinterpret_cast<sockaddr_in*>(i->ifa_addr)->sin_addr.s_addr);
    if (i->ifa_netmask && i->ifa_netmask->sa_family == AF_INET)
      it.netmask = ntohl(reinterpret_cast<sockaddr_in*>(i->ifa_netmask)->sin_addr.s_addr);
    it.up = (i->ifa_flags & IFF_UP) && (i->ifa_flags & IFF_RUNNING);
    it.loopback = (i->ifa_flags & IFF_LOOPBACK) != 0;
    it.point_to_point = (i->ifa_flags & IFF_POINTOPOINT) != 0 || it.netmask == 0xFFFFFFFFu;
    it.broadcast = it.address | ~it.netmask;
    // ifa_broadaddr shares storage with the point-to-point peer address, so
    // read it only for broadcast-capable interfaces.
    if ((i->ifa_flags & IFF_BROADCAST) && i->ifa_broadaddr && i->ifa_broadaddr->sa_family == AF_INET) {
      uint32_t b = ntohl(reinterpret_cast<sockaddr_in*>(i->ifa_broadaddr)->sin_addr.s_addr);
      if (b != 0) it.broadcast = b;
    }
    out.push_back(it);
  }
  ::freeifaddrs(list);
  return out;
}
#endif

}  // namespace voxelmill::net
