// SDCP discovery: the "M99999" datagram to UDP port 3000.
//
// A plain 255.255.255.255 broadcast follows the default route, which on a
// machine with a VPN goes out tun0 and never reaches the printer's LAN. So
// the probe also goes to each up, non-loopback, non-point-to-point
// interface's directed broadcast address from a socket bound to that
// interface's address, and as unicast to every host the user typed.
// Platform-free header (safe to include next to pybind11).
#pragma once

#include <string>
#include <vector>

namespace voxelmill::net {

struct DiscoveryOptions {
  std::vector<std::string> hosts;  // unicast targets (numeric or names)
  int port = 3000;
  double timeout = 2.0;            // total receive window, seconds
  int retries = 3;                 // number of send rounds
  double interval = 0.4;           // seconds between send rounds
  bool broadcast = true;           // directed + limited broadcast
  std::string payload = "M99999";
};

struct DiscoveryReply {
  std::string sender;     // dotted IPv4 of the UDP sender
  int port = 0;
  std::string payload;    // raw datagram bytes
  std::string interface;  // name of the socket's interface ("" = any)
};

// A probe that could not be sent for an expected reason (no route, address
// gone, broadcast refused by a firewall) or a host that does not resolve.
struct DiscoveryIssue {
  std::string kind;       // "send" or "resolve"
  std::string target;     // destination address or host text
  std::string interface;
  int code = 0;           // errno / WSA error (0 for resolve)
  std::string message;
};

struct DiscoveryResult {
  std::vector<DiscoveryReply> replies;  // deduplicated by (sender, payload)
  std::vector<DiscoveryIssue> issues;
};

// IPv4 interfaces as text, for diagnostics and the Python binding.
struct InterfaceText {
  std::string name, address, netmask, broadcast;
  bool up = false, loopback = false, point_to_point = false;
};
std::vector<InterfaceText> interface_list();

// Blocks for up to options.timeout (less when broadcast is off and every
// unicast host has answered). Unexpected socket errors throw NetError.
DiscoveryResult discover(const DiscoveryOptions& options);

}  // namespace voxelmill::net
