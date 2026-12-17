// Exception types shared by the network layer. Platform-free, so the Python
// binding can translate them without pulling in socket headers.
#pragma once

#include <stdexcept>
#include <string>

namespace voxelmill::net {

// A socket-level failure. `code` is errno (POSIX) or the WSA error (Windows);
// the binding turns it into Python OSError(code, message).
struct NetError : std::runtime_error {
  int code;
  NetError(int c, const std::string& what) : std::runtime_error(what), code(c) {}
};
// The peer did not answer within the allowed time (Python TimeoutError).
struct NetTimeout : std::runtime_error {
  using std::runtime_error::runtime_error;
};
// The peer answered but broke HTTP or WebSocket rules (Python
// _native.net.ProtocolError, a ConnectionError subclass).
struct ProtocolError : std::runtime_error {
  using std::runtime_error::runtime_error;
};
// An operation needs a live connection and there is none (ConnectionError).
struct NotConnected : std::runtime_error {
  using std::runtime_error::runtime_error;
};
// A transfer saw its cancel flag (never escapes to Python).
struct Cancelled : std::runtime_error {
  Cancelled() : std::runtime_error("cancelled") {}
};

}  // namespace voxelmill::net
