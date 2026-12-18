// PrinterSim: an in-process fake Elegoo Mars 5 Ultra (SDCP V3) on loopback.
//
// One simulator = one UDP discovery responder, one TCP listener that serves
// the WebSocket (/websocket) AND the HTTP file server on the same port (like
// the real printer's 3030), and one I/O thread running a poll() loop. It
// exists so the native printer link, the Python SDCP layer, the printer
// window and the GUI demo mode can be tested without hardware. Everything
// binds 127.0.0.1; ports default to ephemeral (0) and are read back with
// ws_port() / udp_port().
//
// Behaviour (all scripted, no polling needed by clients):
//   * "M99999" on UDP -> SDCP V3 discovery JSON (Id, Data{Name, MachineName
//     "ELEGOO Mars 5 Ultra", BrandName "ELEGOO", MainboardIP, MainboardID,
//     ProtocolVersion V3.0.0, FirmwareVersion V1.4.3}).
//   * WebSocket: status and attributes are pushed on connect and on every
//     change (the V3 behaviour); Cmd 0/1 re-send them on demand. Pings are
//     answered with pongs.
//   * Commands: 0, 1, 128 (start), 129, 130, 131, 132, 133, 192 (rename),
//     255, 258, 259, 320, 321, 386, 387. Unknown commands get no reply.
//     A started print advances one layer per tick (tick_ms) and ends with a
//     history record and an sdcp/notice (Type 1).
//   * HTTP: POST /uploadFile/upload (multipart chunks, offset tracking, MD5
//     check when Check=1, "111111" failure bodies); GET/HEAD of stored files
//     and thumbnails with Range support (200 / 206 / 416 / 404).
//
// Hooks for tests: set_override, drop_connection, set_status/set_attributes,
// received, add_file, add_history, set_download_enabled, set_rtsp_port and
// the RTSP factory below.
//
// RTSP hook (WP-D2 plugs into this). When a client enables video (Cmd 386
// Enable 1) and the stream slots are not full, the simulator needs an RTSP
// server to point VideoUrl at:
//   1. If a SimRtspFactory is registered (sim_set_rtsp_factory, process-wide;
//      WP-D2's native/net/sim_rtsp.cpp registers one from a static
//      initializer or from its own binding), the simulator calls it ONCE per
//      simulator (lazily, on the first enable) and keeps the returned
//      SimRtspServer until stop() / destruction. VideoUrl is
//      rtsp://127.0.0.1:<server->port()>/video.
//   2. Otherwise VideoUrl uses the port set with set_rtsp_port() (default
//      8554; nothing listens there).
// The factory is called with the simulator's internal lock held: it must
// start its server and return quickly and must not call back into the
// simulator.
//
// Platform-free header (pimpl): safe to include next to pybind11.
#pragma once

#include <cstdint>
#include <functional>
#include <memory>
#include <string>
#include <utility>
#include <vector>

namespace voxelmill::net {

// A running RTSP server owned by a PrinterSim. Destruction must stop it.
struct SimRtspServer {
  virtual ~SimRtspServer() = default;
  virtual int port() const = 0;
};
using SimRtspFactory = std::function<std::unique_ptr<SimRtspServer>()>;
// Registers (or, with an empty function, clears) the process-wide factory.
void sim_set_rtsp_factory(SimRtspFactory factory);
SimRtspFactory sim_get_rtsp_factory();

struct SimOptions {
  std::string name = "Sim Mars 5 Ultra";
  std::string mainboard_id = "ba95517be2550100";
  int ws_port = 0;          // TCP: WebSocket + HTTP; 0 = ephemeral
  int udp_port = 0;         // UDP discovery; 0 = ephemeral
  int tick_ms = 50;         // one simulated print layer per tick
  int print_layers = 20;    // layers of a simulated print
  bool seed = true;         // demo files and print history
  bool push_on_connect = true;
};

struct SimStats {
  int64_t ws_connections = 0;     // accepted WebSocket upgrades (total)
  int64_t ws_open = 0;            // currently open
  int64_t discovery_requests = 0;
  int64_t http_requests = 0;      // non-upgrade HTTP requests
  int64_t pushes = 0;             // status + attributes + notice pushes sent
  int64_t uploads_completed = 0;
  int64_t uploads_failed = 0;
};

class PrinterSim {
 public:
  explicit PrinterSim(SimOptions options = {});
  ~PrinterSim();
  PrinterSim(const PrinterSim&) = delete;
  PrinterSim& operator=(const PrinterSim&) = delete;

  void start();   // binds the sockets and starts the I/O thread; throws on failure
  void stop();    // idempotent; closes everything, joins the thread
  bool running() const;
  int ws_port() const;
  int udp_port() const;
  std::string host() const;          // "127.0.0.1"
  std::string mainboard_id() const;
  std::string name() const;

  // Scripted replies. `json` is the response's inner Data object (e.g.
  // {"Ack": 3}); the simulator wraps it in the response envelope. Special
  // keys, removed before sending: "__no_reply": true sends nothing,
  // "__delay_ms": N delays the reply. times < 0 keeps the override until
  // cleared. An override replaces the built-in handler (no side effects).
  void set_override(int cmd, const std::string& json, int times = -1);
  void clear_overrides();

  // Closes every WebSocket abruptly (TCP reset, no close frame).
  void drop_connection();

  // Merge patches (JSON objects; null deletes a key). Each triggers a push
  // to every connected client. set_status patches the "Status" object.
  void set_status(const std::string& json_patch);
  void set_attributes(const std::string& json_patch);
  std::string status_json() const;       // current "Status" object
  std::string attributes_json() const;   // current "Attributes" object

  // Raw texts of every WebSocket request received (frames from clients),
  // oldest first.
  std::vector<std::string> received() const;
  void clear_received();
  // "METHOD /path" of every non-upgrade HTTP request, oldest first.
  std::vector<std::string> http_requests() const;

  // Stored files: absolute path -> bytes. Paths under /local/ and /usb/ are
  // printable storage (listed by Cmd 258); any path can be downloaded.
  void add_file(const std::string& path, const std::string& data);
  bool remove_file(const std::string& path);
  std::vector<std::pair<std::string, uint64_t>> files() const;
  bool get_file(const std::string& path, std::string* data) const;
  // When false, GET of /local/ and /usb/ files answers 404 (what the real
  // firmware does for stored .goo files); time-lapse and thumbnail paths
  // keep working.
  void set_download_enabled(bool on);

  // Adds a print-history task (Cmd 320 / 321). thumbnail adds a small PNG,
  // timelapse adds a ~200 KB fake mp4 at /media/mmcblk0p2/local_<n>.mp4.
  // Returns the task id. task_status: 0 other, 1 completed, 2 exceptional,
  // 3 stopped.
  std::string add_history(const std::string& task_name, int task_status = 1,
                          int error_reason = 0, bool timelapse = false, bool thumbnail = true,
                          int layers = 100);

  void set_tick_ms(int ms);
  void set_print_layers(int n);
  void set_rtsp_port(int port);          // used when no factory is registered
  int rtsp_port() const;                 // port VideoUrl points at

  SimStats stats() const;

 private:
  struct Impl;
  std::unique_ptr<Impl> impl_;
};

}  // namespace voxelmill::net
