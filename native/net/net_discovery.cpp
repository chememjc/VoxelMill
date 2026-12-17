// SDCP discovery; see net_discovery.hpp.
#include "net_socket.hpp"  // first: Winsock before anything else

#include "net_discovery.hpp"

#ifdef _WIN32
#include <mstcpip.h>
#ifndef SIO_UDP_CONNRESET
#define SIO_UDP_CONNRESET _WSAIOW(IOC_VENDOR, 12)
#endif
#else
#include <arpa/inet.h>
#include <cerrno>
#endif

#include <algorithm>
#include <set>
#include <stdexcept>
#include <utility>

namespace voxelmill::net {

namespace {

struct Sender {
  Socket sock;
  std::string iface;
  std::vector<std::pair<uint32_t, std::string>> targets;  // address, label
};

// Errors that mean "this route or interface cannot carry the probe" rather
// than a bug: they become issues, everything else raises.
bool expected_send_error(int code) {
#ifdef _WIN32
  return code == WSAENETUNREACH || code == WSAEHOSTUNREACH || code == WSAEADDRNOTAVAIL ||
         code == WSAENETDOWN || code == WSAEACCES || code == WSAEHOSTDOWN || code == WSAENOBUFS;
#else
  return code == ENETUNREACH || code == EHOSTUNREACH || code == EADDRNOTAVAIL || code == ENETDOWN ||
         code == EACCES || code == EPERM || code == EHOSTDOWN || code == ENOBUFS;
#endif
}

bool expected_recv_error(int code) {
#ifdef _WIN32
  // An ICMP port-unreachable from a unicast probe surfaces as WSAECONNRESET.
  return code == WSAECONNRESET || code == WSAENETRESET || code == WSAEMSGSIZE;
#else
  return code == ECONNREFUSED || code == EHOSTUNREACH || code == ENETUNREACH;
#endif
}

Socket udp_socket(uint32_t bind_addr, std::string* why, int* code) {
  Socket s = make_socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
  int one = 1;
  ::setsockopt(s.get(), SOL_SOCKET, SO_BROADCAST, reinterpret_cast<const char*>(&one), sizeof(one));
#ifdef _WIN32
  BOOL off = FALSE;
  DWORD bytes = 0;
  WSAIoctl(s.get(), SIO_UDP_CONNRESET, &off, sizeof(off), nullptr, 0, &bytes, nullptr, nullptr);
#endif
  sockaddr_in a{};
  a.sin_family = AF_INET;
  a.sin_addr.s_addr = htonl(bind_addr);
  a.sin_port = 0;
  if (::bind(s.get(), reinterpret_cast<sockaddr*>(&a), sizeof(a)) != 0) {
    *code = last_error();
    if (!expected_send_error(*code)) throw NetError(*code, "bind: " + error_text(*code));
    *why = "bind: " + error_text(*code);
    return Socket();
  }
  set_nonblocking(s.get(), true);
  return s;
}

}  // namespace

std::vector<InterfaceText> interface_list() {
  std::vector<InterfaceText> out;
  for (const Interface& it : list_interfaces()) {
    InterfaceText t;
    t.name = it.name;
    t.address = ipv4_text(it.address);
    t.netmask = ipv4_text(it.netmask);
    t.broadcast = ipv4_text(it.broadcast);
    t.up = it.up;
    t.loopback = it.loopback;
    t.point_to_point = it.point_to_point;
    out.push_back(t);
  }
  return out;
}

DiscoveryResult discover(const DiscoveryOptions& opt) {
  ensure_init();
  if (opt.port <= 0 || opt.port > 65535) throw std::invalid_argument("port must be 1..65535");
  if (opt.timeout <= 0) throw std::invalid_argument("timeout must be positive");
  if (opt.retries < 1) throw std::invalid_argument("retries must be at least 1");
  DiscoveryResult result;
  std::vector<Sender> senders;

  if (opt.broadcast) {
    for (const Interface& it : list_interfaces()) {
      if (!it.up || it.loopback || it.point_to_point || it.address == 0) continue;
      std::string why;
      int code = 0;
      Socket s = udp_socket(it.address, &why, &code);
      if (!s.valid()) {
        result.issues.push_back({"send", ipv4_text(it.broadcast), it.name, code, why});
        continue;
      }
      Sender snd;
      snd.sock = std::move(s);
      snd.iface = it.name;
      snd.targets.emplace_back(it.broadcast, ipv4_text(it.broadcast));
      senders.push_back(std::move(snd));
    }
  }
  std::set<uint32_t> unicast;
  {
    Sender any;
    any.iface = "";
    if (opt.broadcast) any.targets.emplace_back(0xFFFFFFFFu, "255.255.255.255");
    for (const std::string& host : opt.hosts) {
      uint32_t addr = 0;
      if (!resolve_ipv4(host, &addr)) {
        result.issues.push_back({"resolve", host, "", 0, "cannot resolve " + host});
        continue;
      }
      if (unicast.insert(addr).second) any.targets.emplace_back(addr, host);
    }
    if (!any.targets.empty()) {
      std::string why;
      int code = 0;
      any.sock = udp_socket(0, &why, &code);
      if (!any.sock.valid()) throw NetError(code, why);
      senders.push_back(std::move(any));
    }
  }
  if (senders.empty()) return result;

  auto start = Clock::now();
  auto deadline = start + std::chrono::milliseconds(static_cast<long long>(opt.timeout * 1000));
  auto interval = std::chrono::milliseconds(static_cast<long long>(opt.interval * 1000));
  int rounds = 0;
  auto next_send = start;
  std::set<std::pair<std::string, std::string>> seen;
  std::set<uint32_t> answered;
  std::vector<char> buf(65536);
  std::set<std::string> reported;  // one issue per (target, interface) and errno

  for (;;) {
    auto now = Clock::now();
    if (rounds < opt.retries && now >= next_send) {
      for (Sender& s : senders) {
        for (const auto& t : s.targets) {
          sockaddr_in to{};
          to.sin_family = AF_INET;
          to.sin_addr.s_addr = htonl(t.first);
          to.sin_port = htons(static_cast<uint16_t>(opt.port));
          int n = static_cast<int>(::sendto(s.sock.get(), opt.payload.data(),
                                            static_cast<int>(opt.payload.size()), send_flags(),
                                            reinterpret_cast<sockaddr*>(&to), sizeof(to)));
          if (n >= 0) continue;
          int code = last_error();
          if (is_would_block(code) || is_interrupted(code)) continue;
          if (!expected_send_error(code))
            throw NetError(code, "sendto " + t.second + ": " + error_text(code));
          std::string key = t.second + "|" + s.iface + "|" + std::to_string(code);
          if (reported.insert(key).second)
            result.issues.push_back({"send", t.second, s.iface, code, error_text(code)});
        }
      }
      ++rounds;
      next_send = start + interval * rounds;
    }
    if (!opt.broadcast && !unicast.empty() &&
        std::all_of(unicast.begin(), unicast.end(), [&](uint32_t a) { return answered.count(a) > 0; }))
      break;
    int wait = ms_until(deadline);
    if (wait <= 0) break;
    if (rounds < opt.retries) wait = std::min(wait, std::max(0, ms_until(next_send)));

    std::vector<pollfd_t> fds(senders.size());
    for (size_t i = 0; i < senders.size(); ++i) {
      fds[i].fd = senders[i].sock.get();
      fds[i].events = POLLIN;
      fds[i].revents = 0;
    }
    if (poll_fds(fds.data(), fds.size(), wait) <= 0) continue;
    for (size_t i = 0; i < senders.size(); ++i) {
      if (!fds[i].revents) continue;
      for (;;) {
        sockaddr_in from{};
        socklen_t flen = sizeof(from);
        int n = static_cast<int>(::recvfrom(senders[i].sock.get(), buf.data(), static_cast<int>(buf.size()), 0,
                                            reinterpret_cast<sockaddr*>(&from), &flen));
        if (n < 0) {
          int code = last_error();
          if (is_would_block(code)) break;
          if (is_interrupted(code) || expected_recv_error(code)) continue;
          throw NetError(code, "recvfrom: " + error_text(code));
        }
        uint32_t addr = ntohl(from.sin_addr.s_addr);
        DiscoveryReply r;
        r.sender = ipv4_text(addr);
        r.port = ntohs(from.sin_port);
        r.payload.assign(buf.data(), static_cast<size_t>(n));
        r.interface = senders[i].iface;
        // Our own broadcast can loop back to us on some stacks: skip echoes.
        if (r.payload == opt.payload) continue;
        answered.insert(addr);
        if (seen.insert({r.sender, r.payload}).second) result.replies.push_back(std::move(r));
      }
    }
  }
  return result;
}

}  // namespace voxelmill::net
