// Python binding for the loopback printer simulator: voxelmill._native.net_sim
//
// Access it as `from voxelmill._native import net_sim` (a pybind11
// submodule). It is a separate submodule from `net` so the production link
// does not depend on the test simulator. Native threads never call Python.
//
// class PrinterSim(name='Sim Mars 5 Ultra', mainboard_id='ba95517be2550100',
//                  ws_port=0, udp_port=0, tick_ms=50, print_layers=20,
//                  seed=True, push_on_connect=True)
//   Everything binds 127.0.0.1. ws_port is TCP for the WebSocket
//   (/websocket) AND the HTTP file server, like the real printer's 3030.
//   start() / stop() (idempotent); also a context manager
//   (`with PrinterSim() as sim:` starts and stops).
//   Properties: running, host ("127.0.0.1"), ws_port, udp_port (valid after
//     start), mainboard_id, name, rtsp_port (read/write: the port Cmd 386's
//     VideoUrl points at when no RTSP factory is registered).
//   set_override(cmd, response, times=-1)   response is a dict or JSON text:
//     the inner response Data (e.g. {"Ack": 3}). "__no_reply": True sends
//     nothing, "__delay_ms": N delays the reply. times=-1 keeps it until
//     clear_overrides(). The override replaces the built-in handler.
//   clear_overrides()
//   drop_connection()     TCP reset on every WebSocket client
//   set_status(patch) / set_attributes(patch)   dict or JSON text, merge
//     patch (None deletes a key); pushes to all clients. Status patches
//     apply to the "Status" object, e.g. {"CurrentStatus": [1],
//     "PrintInfo": {"CurrentLayer": 5}}.
//   status() / attributes() -> dict   current "Status" / "Attributes"
//   received() -> list[str]   raw WebSocket request texts, oldest first
//   clear_received()
//   http_requests() -> list[str]   "METHOD /path" of non-upgrade requests
//   add_file(path, data: bytes)   e.g. "/local/job.goo", any absolute path
//     is downloadable; /local/ and /usb/ .goo/.ctb files are listed by 258
//   remove_file(path) -> bool;  files() -> dict[path, size]
//   get_file(path) -> bytes | None
//   set_download_enabled(bool)   False: GET of /local/ and /usb/ -> 404
//   add_history(task_name, task_status=1, error_reason=0, timelapse=False,
//               thumbnail=True, layers=100) -> task id
//   set_tick_ms(ms), set_print_layers(n)
//   stats() -> dict: ws_connections, ws_open, discovery_requests,
//     http_requests, pushes, uploads_completed, uploads_failed
//
// Module functions: sim_has_rtsp_factory() -> bool.
#include "sim.hpp"

#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

#include <stdexcept>

namespace py = pybind11;
using namespace voxelmill::net;

namespace {

// Accepts a JSON string or any JSON-serialisable Python object.
std::string json_text(const py::object& o) {
  if (py::isinstance<py::str>(o)) return o.cast<std::string>();
  return py::module_::import("json").attr("dumps")(o).cast<std::string>();
}

py::object json_load(const std::string& text) {
  return py::module_::import("json").attr("loads")(py::str(text));
}

template <typename F>
void checked(F&& f) {
  try {
    f();
  } catch (const std::runtime_error& e) {
    if (std::string(e.what()).rfind("bad JSON", 0) == 0) throw py::value_error(e.what());
    throw;
  }
}

}  // namespace

void bind_net_sim(py::module_& parent) {
  py::module_ m = parent.def_submodule("net_sim", "Loopback SDCP printer simulator (for tests and demo mode)");

  m.def("sim_has_rtsp_factory", [] { return static_cast<bool>(sim_get_rtsp_factory()); });

  py::class_<PrinterSim>(m, "PrinterSim")
      .def(py::init([](const std::string& name, const std::string& mainboard_id, int ws_port, int udp_port,
                       int tick_ms, int print_layers, bool seed, bool push_on_connect) {
             SimOptions o;
             o.name = name;
             o.mainboard_id = mainboard_id;
             o.ws_port = ws_port;
             o.udp_port = udp_port;
             o.tick_ms = tick_ms;
             o.print_layers = print_layers;
             o.seed = seed;
             o.push_on_connect = push_on_connect;
             return std::make_unique<PrinterSim>(o);
           }),
           py::arg("name") = "Sim Mars 5 Ultra", py::arg("mainboard_id") = "ba95517be2550100",
           py::arg("ws_port") = 0, py::arg("udp_port") = 0, py::arg("tick_ms") = 50,
           py::arg("print_layers") = 20, py::arg("seed") = true, py::arg("push_on_connect") = true)
      .def("start", &PrinterSim::start, py::call_guard<py::gil_scoped_release>())
      .def("stop", &PrinterSim::stop, py::call_guard<py::gil_scoped_release>())
      .def("__enter__", [](py::object self) {
        self.cast<PrinterSim&>().start();
        return self;
      })
      .def("__exit__", [](PrinterSim& self, py::args) { self.stop(); })
      .def_property_readonly("running", &PrinterSim::running)
      .def_property_readonly("host", &PrinterSim::host)
      .def_property_readonly("ws_port", &PrinterSim::ws_port)
      .def_property_readonly("udp_port", &PrinterSim::udp_port)
      .def_property_readonly("mainboard_id", &PrinterSim::mainboard_id)
      .def_property_readonly("name", &PrinterSim::name)
      .def_property("rtsp_port", &PrinterSim::rtsp_port, &PrinterSim::set_rtsp_port)
      .def("set_override",
           [](PrinterSim& self, int cmd, const py::object& response, int times) {
             std::string text = json_text(response);
             checked([&] { self.set_override(cmd, text, times); });
           },
           py::arg("cmd"), py::arg("response"), py::arg("times") = -1)
      .def("clear_overrides", &PrinterSim::clear_overrides)
      .def("drop_connection", &PrinterSim::drop_connection)
      .def("set_status",
           [](PrinterSim& self, const py::object& patch) {
             std::string text = json_text(patch);
             checked([&] { self.set_status(text); });
           })
      .def("set_attributes",
           [](PrinterSim& self, const py::object& patch) {
             std::string text = json_text(patch);
             checked([&] { self.set_attributes(text); });
           })
      .def("status", [](const PrinterSim& self) { return json_load(self.status_json()); })
      .def("attributes", [](const PrinterSim& self) { return json_load(self.attributes_json()); })
      .def("received", &PrinterSim::received)
      .def("clear_received", &PrinterSim::clear_received)
      .def("http_requests", &PrinterSim::http_requests)
      .def("add_file",
           [](PrinterSim& self, const std::string& path, const py::bytes& data) {
             self.add_file(path, std::string(data));
           })
      .def("remove_file", &PrinterSim::remove_file)
      .def("files",
           [](const PrinterSim& self) {
             py::dict d;
             for (const auto& kv : self.files()) d[py::str(kv.first)] = kv.second;
             return d;
           })
      .def("get_file",
           [](const PrinterSim& self, const std::string& path) -> py::object {
             std::string data;
             if (!self.get_file(path, &data)) return py::none();
             return py::bytes(data);
           })
      .def("set_download_enabled", &PrinterSim::set_download_enabled)
      .def("add_history", &PrinterSim::add_history, py::arg("task_name"), py::arg("task_status") = 1,
           py::arg("error_reason") = 0, py::arg("timelapse") = false, py::arg("thumbnail") = true,
           py::arg("layers") = 100)
      .def("set_tick_ms", &PrinterSim::set_tick_ms)
      .def("set_print_layers", &PrinterSim::set_print_layers)
      .def("stats", [](const PrinterSim& self) {
        SimStats s = self.stats();
        py::dict d;
        d["ws_connections"] = s.ws_connections;
        d["ws_open"] = s.ws_open;
        d["discovery_requests"] = s.discovery_requests;
        d["http_requests"] = s.http_requests;
        d["pushes"] = s.pushes;
        d["uploads_completed"] = s.uploads_completed;
        d["uploads_failed"] = s.uploads_failed;
        return d;
      });
}
