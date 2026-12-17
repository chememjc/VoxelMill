// Python binding for the native printer network layer: voxelmill._native.net
//
// Access it as `from voxelmill._native import net` (a pybind11 submodule;
// `import voxelmill._native.net` does not work because it is not a package).
// Every blocking call releases the GIL. Native threads never call Python:
// they queue events that Python pulls.
//
// Python API
// ----------
// Exceptions: socket failures raise OSError(errno, msg) (WSA codes on
// Windows); timeouts raise TimeoutError; HTTP / WebSocket rule violations
// raise net.ProtocolError (a ConnectionError subclass); send_text on a
// closed link raises ConnectionError; bad arguments raise ValueError; a
// second concurrent upload/download or connect raises RuntimeError.
//
// Constants: DISCOVERY_PORT = 3000, WEBSOCKET_PORT = 3030,
//            UPLOAD_PATH = "/uploadFile/upload", CHUNK_SIZE = 1048576
//
// md5_hex(data: bytes) -> str              sha1_hex(data: bytes) -> str
// base64_encode(data: bytes) -> str        base64_decode(text: str) -> bytes
//     (ValueError on malformed input)
// websocket_accept(key: str) -> str        sdcp_topic(text: str) -> str
// md5_file(path, offset=0, length=-1) -> str   (mmap, GIL released)
// interfaces() -> list[dict]: {"name", "address", "netmask", "broadcast",
//     "up", "loopback", "point_to_point"}
// discover(hosts=(), port=3000, timeout=2.0, retries=3, interval=0.4,
//          broadcast=True) -> list[dict]
//     Sends "M99999" to every up, non-loopback, non-point-to-point
//     interface's directed broadcast (socket bound to that interface),
//     255.255.255.255 and each host, `retries` rounds `interval` s apart,
//     collecting replies for `timeout` s (early return when broadcast=False
//     and every host answered). Entries, replies first:
//       reply:     {"sender": ip, "port": int, "interface": str, "reply": dict}
//       malformed: {"error": str, "kind": "malformed", "sender": ip,
//                   "port": int, "interface": str, "raw": bytes}
//       send/resolve problem (expected errors such as no route):
//                  {"error": str, "kind": "send"|"resolve", "target": str,
//                   "interface": str, "errno": int}
//     "reply" is the parsed JSON object; SDCP field checks stay in Python.
//     Unexpected socket errors raise OSError.
//
// class PrinterLink(host, port=3030, http_port=0, max_events=1024,
//                   max_message=8388608, ping_interval=25.0)
//   http_port 0 means "same as port". ping_interval 0 disables pings; else
//   one probe ping is sent on connect and periodic pings (after
//   ping_interval s without traffic) start only once the printer has
//   answered a pong; a missed pong then closes the link. TCP keepalive
//   (30 s idle) is always on. There is no automatic reconnect: after a
//   "closed" event Python may call connect() again (stats()["reconnects"]).
//   connect(timeout=5.0, path="/websocket") -> None     (blocking)
//   close(timeout=1.0) -> None   close handshake, then cancels and joins any
//       upload/download and drops the http_get connection; idempotent
//   connected -> bool (property)
//   wakeup_fd() -> int   readable while events are queued (QSocketNotifier);
//       poll_events()/wait_event() drain it once the queue is empty
//   send_text(text: str) -> None   queued for the I/O thread
//   poll_events(max=0) -> list[dict]   all queued events when max == 0
//   wait_event(timeout=None) -> dict | None   pops one; None on timeout
//   upload(local_path, remote_name, md5=None, chunk=1048576, check=True,
//          uuid=None, offset=0, path="/uploadFile/upload", timeout=30.0)
//       -> str (upload uuid). Runs on a native thread; multipart fields
//       S-File-MD5, Check, Offset, Uuid, TotalSize, filename, File on every
//       chunk; body streamed from an mmap of the file. md5=None hashes the
//       same mapping before the first chunk. timeout is per wait.
//   cancel_upload() -> bool   (False when nothing runs; does not send Cmd 255)
//   download(url_path, dest, resume=True, timeout=30.0) -> None
//       url_path is "/abs/path" on host:http_port or an "http://" URL.
//       Writes "<dest>.part", resumes it with Range, renames on success.
//   cancel_download() -> bool   (the .part is kept for a later resume)
//   http_get(path, range=None, timeout=10.0, max_body=67108864)
//       -> (status: int, headers: dict[str, str] lowercased, body: bytes)
//       range: None, start (int), or (start, end|None); keep-alive reused.
//   stats() -> dict: ws_bytes_sent, ws_bytes_received, messages_sent,
//       messages_received, pings_sent, pongs_received, connects, reconnects,
//       http_bytes_sent, http_bytes_received, events_coalesced,
//       events_queued (ints), pong_seen, connected (bools)
//
// Events (dicts, "type" first):
//   {"type": "text", "text": str, "topic": str}   topic "" when absent
//   {"type": "binary", "data": bytes}
//   {"type": "error", "source": "websocket", "message": str, "errno": int}
//       always followed by "closed"
//   {"type": "closed", "code": int, "reason": str, "clean": bool,
//    "initiator": "local"|"remote"|"error"}   one per connection
//   {"type": "upload_progress", "uuid": str, "phase": "hash"|"send",
//    "sent": int, "total": int}
//   {"type": "upload_done", "uuid": str, "ok": bool, "cancelled": bool,
//    "sent": int, "total": int, "md5": str, "remote_name": str,
//    "error": str, "error_code": ""|"cancelled"|"timeout"|"protocol"|
//    "transport"|"file"|"file_changed"|"http_status"|"rejected"|"error",
//    "http_status": int, "response": str (last response body)}
//   {"type": "download_progress", "url": str, "dest": str, "received": int,
//    "total": int (-1 unknown)}
//   {"type": "download_done", "url": str, "dest": str, "ok": bool,
//    "cancelled": bool, "received": int, "total": int, "resumed_from": int,
//    "http_status": int, "error": str, "error_code": ""|"cancelled"|
//    "timeout"|"protocol"|"transport"|"http_status"|"incomplete"|"error"}
// Queue: when more than max_events are queued, older "text" events whose
// topic starts with "sdcp/status/" and older progress events are coalesced
// (only the newest of each kind is kept); responses and every other event
// are never dropped.
//
// Only platform-free headers are included here (no Winsock next to Python.h).
#include "net_discovery.hpp"
#include "net_errors.hpp"
#include "net_file.hpp"
#include "net_hash.hpp"
#include "net_printer_link.hpp"

#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

#include <memory>

namespace py = pybind11;
using namespace voxelmill::net;

namespace {

py::str utf8_replace(const std::string& s) {
  PyObject* o = PyUnicode_DecodeUTF8(s.data(), static_cast<Py_ssize_t>(s.size()), "replace");
  if (!o) throw py::error_already_set();
  return py::reinterpret_steal<py::str>(o);
}

py::dict event_dict(const Event& e) {
  py::dict d;
  d["type"] = e.type;
  for (const auto& kv : e.fields) {
    const EventField& f = kv.second;
    const char* k = kv.first.c_str();
    switch (f.kind) {
      case EventField::kStr: d[k] = utf8_replace(f.s); break;
      case EventField::kBytes: d[k] = py::bytes(f.s); break;
      case EventField::kInt: d[k] = py::int_(f.i); break;
      case EventField::kFloat: d[k] = py::float_(f.d); break;
      case EventField::kBool: d[k] = py::bool_(f.b); break;
    }
  }
  return d;
}

std::string fspath(const py::object& o) {
  // str or bytes; both cast to std::string (UTF-8 for str).
  return py::module_::import("os").attr("fspath")(o).cast<std::string>();
}

// Deletes a PrinterLink with the GIL released: its destructor joins native
// threads, which never need the GIL but may take a moment.
struct GilFreeDelete {
  void operator()(PrinterLink* p) const {
    if (PyGILState_Check()) {
      py::gil_scoped_release release;
      delete p;
    } else {
      delete p;
    }
  }
};

py::list discovery_entries(const DiscoveryResult& res) {
  py::object loads = py::module_::import("json").attr("loads");
  py::list out;
  for (const DiscoveryReply& r : res.replies) {
    std::string text = r.payload;
    while (!text.empty() && (text.back() == '\0' || text.back() == '\n' || text.back() == '\r' ||
                             text.back() == ' ' || text.back() == '\t'))
      text.pop_back();
    py::dict d;
    std::string error;
    py::object value;
    PyObject* s = PyUnicode_DecodeUTF8(text.data(), static_cast<Py_ssize_t>(text.size()), "strict");
    if (!s) {
      PyErr_Clear();
      error = "reply is not UTF-8";
    } else {
      py::str str = py::reinterpret_steal<py::str>(s);
      try {
        value = loads(str);
        if (!py::isinstance<py::dict>(value)) error = "reply is not a JSON object";
      } catch (py::error_already_set& e) {
        error = std::string("reply is not JSON: ") + e.what();
      }
    }
    if (error.empty()) {
      d["sender"] = r.sender;
      d["port"] = r.port;
      d["interface"] = r.interface;
      d["reply"] = value;
    } else {
      d["error"] = error;
      d["kind"] = "malformed";
      d["sender"] = r.sender;
      d["port"] = r.port;
      d["interface"] = r.interface;
      d["raw"] = py::bytes(r.payload);
    }
    out.append(d);
  }
  for (const DiscoveryIssue& i : res.issues) {
    py::dict d;
    d["error"] = i.message;
    d["kind"] = i.kind;
    d["target"] = i.target;
    d["interface"] = i.interface;
    d["errno"] = i.code;
    out.append(d);
  }
  return out;
}

}  // namespace

void bind_net(py::module_& parent) {
  py::module_ m = parent.def_submodule("net", "Native SDCP network layer (discovery, WebSocket, HTTP)");

  // A deliberately leaked reference: a static py::object would be released
  // after the interpreter is gone.
  static PyObject* protocol_error =
      PyErr_NewException("voxelmill._native.net.ProtocolError", PyExc_ConnectionError, nullptr);
  if (!protocol_error) throw py::error_already_set();
  m.attr("ProtocolError") = py::handle(protocol_error);
  py::register_exception_translator([](std::exception_ptr p) {
    try {
      if (p) std::rethrow_exception(p);
    } catch (const NetTimeout& e) {
      PyErr_SetString(PyExc_TimeoutError, e.what());
    } catch (const NetError& e) {
      PyObject* args = Py_BuildValue("(is)", e.code, e.what());
      PyErr_SetObject(PyExc_OSError, args);
      Py_XDECREF(args);
    } catch (const ProtocolError& e) {
      PyErr_SetString(protocol_error, e.what());
    } catch (const NotConnected& e) {
      PyErr_SetString(PyExc_ConnectionError, e.what());
    }
  });

  m.attr("DISCOVERY_PORT") = 3000;
  m.attr("WEBSOCKET_PORT") = 3030;
  m.attr("UPLOAD_PATH") = "/uploadFile/upload";
  m.attr("CHUNK_SIZE") = 1 << 20;

  m.def("md5_hex", [](py::bytes data) {
    std::string s = data;
    py::gil_scoped_release release;
    Md5 h;
    h.update(s.data(), s.size());
    return h.hex();
  }, py::arg("data"));
  m.def("sha1_hex", [](py::bytes data) {
    std::string s = data;
    Sha1 h;
    h.update(s.data(), s.size());
    return h.hex();
  }, py::arg("data"));
  m.def("base64_encode", [](py::bytes data) {
    std::string s = data;
    return base64_encode(s.data(), s.size());
  }, py::arg("data"));
  m.def("base64_decode", [](const std::string& text) {
    std::string out;
    if (!base64_decode(text, &out)) throw py::value_error("malformed base64");
    return py::bytes(out);
  }, py::arg("text"));
  m.def("websocket_accept", &websocket_accept, py::arg("key"));
  m.def("sdcp_topic", &sdcp_topic, py::arg("text"));
  m.def("md5_file", [](const py::object& path, uint64_t offset, int64_t length) {
    std::string p = fspath(path);
    py::gil_scoped_release release;
    return md5_file(p, offset, length);
  }, py::arg("path"), py::arg("offset") = 0, py::arg("length") = -1);

  m.def("interfaces", [] {
    std::vector<InterfaceText> list;
    {
      py::gil_scoped_release release;
      list = interface_list();
    }
    py::list out;
    for (const InterfaceText& it : list) {
      py::dict d;
      d["name"] = it.name;
      d["address"] = it.address;
      d["netmask"] = it.netmask;
      d["broadcast"] = it.broadcast;
      d["up"] = it.up;
      d["loopback"] = it.loopback;
      d["point_to_point"] = it.point_to_point;
      out.append(d);
    }
    return out;
  });

  m.def("discover", [](const std::vector<std::string>& hosts, int port, double timeout, int retries,
                       double interval, bool broadcast) {
    DiscoveryOptions opt;
    opt.hosts = hosts;
    opt.port = port;
    opt.timeout = timeout;
    opt.retries = retries;
    opt.interval = interval;
    opt.broadcast = broadcast;
    DiscoveryResult res;
    {
      py::gil_scoped_release release;
      res = discover(opt);
    }
    return discovery_entries(res);
  }, py::arg("hosts") = std::vector<std::string>{}, py::arg("port") = 3000, py::arg("timeout") = 2.0,
     py::arg("retries") = 3, py::arg("interval") = 0.4, py::arg("broadcast") = true);

  using Holder = std::unique_ptr<PrinterLink, GilFreeDelete>;
  py::class_<PrinterLink, Holder>(m, "PrinterLink")
      .def(py::init([](const std::string& host, int port, int http_port, size_t max_events,
                       size_t max_message, double ping_interval) {
             LinkOptions o;
             o.http_port = http_port;
             o.max_events = max_events;
             o.max_message = max_message;
             o.ping_interval = ping_interval;
             return Holder(new PrinterLink(host, port, o));
           }),
           py::arg("host"), py::arg("port") = 3030, py::arg("http_port") = 0, py::arg("max_events") = 1024,
           py::arg("max_message") = size_t(8u << 20), py::arg("ping_interval") = 25.0)
      .def("connect", &PrinterLink::connect, py::arg("timeout") = 5.0, py::arg("path") = "/websocket",
           py::call_guard<py::gil_scoped_release>())
      .def("close", &PrinterLink::close, py::arg("timeout") = 1.0, py::call_guard<py::gil_scoped_release>())
      .def_property_readonly("connected", &PrinterLink::connected)
      .def("wakeup_fd", [](const PrinterLink& l) { return static_cast<long long>(l.wakeup_fd()); })
      .def("send_text", [](PrinterLink& l, const std::string& text) {
             py::gil_scoped_release release;
             l.send_text(text);
           }, py::arg("text"))
      .def("poll_events", [](PrinterLink& l, size_t max) {
             std::vector<Event> evs;
             {
               py::gil_scoped_release release;
               evs = l.poll_events(max);
             }
             py::list out;
             for (const Event& e : evs) out.append(event_dict(e));
             return out;
           }, py::arg("max") = 0)
      .def("wait_event", [](PrinterLink& l, py::object timeout) -> py::object {
             double t = timeout.is_none() ? -1.0 : timeout.cast<double>();
             Event e;
             bool got;
             {
               py::gil_scoped_release release;
               got = l.wait_event(t, &e);
             }
             if (!got) return py::none();
             return event_dict(e);
           }, py::arg("timeout") = py::none())
      .def("upload", [](PrinterLink& l, const py::object& local_path, const std::string& remote_name,
                        py::object md5, uint64_t chunk, bool check, py::object uuid, uint64_t offset,
                        const std::string& path, double timeout) {
             UploadRequest r;
             r.local_path = fspath(local_path);
             r.remote_name = remote_name;
             r.md5 = md5.is_none() ? "" : md5.cast<std::string>();
             r.uuid = uuid.is_none() ? "" : uuid.cast<std::string>();
             r.chunk = chunk;
             r.check = check;
             r.offset = offset;
             r.path = path;
             r.timeout = timeout;
             py::gil_scoped_release release;
             return l.upload(r);
           },
           py::arg("local_path"), py::arg("remote_name"), py::arg("md5") = py::none(),
           py::arg("chunk") = uint64_t(1u << 20), py::arg("check") = true, py::arg("uuid") = py::none(),
           py::arg("offset") = 0, py::arg("path") = "/uploadFile/upload", py::arg("timeout") = 30.0)
      .def("cancel_upload", &PrinterLink::cancel_upload)
      .def("download", [](PrinterLink& l, const std::string& url_path, const py::object& dest, bool resume,
                          double timeout) {
             DownloadRequest r;
             r.url = url_path;
             r.dest = fspath(dest);
             r.resume = resume;
             r.timeout = timeout;
             py::gil_scoped_release release;
             l.download(r);
           },
           py::arg("url_path"), py::arg("dest"), py::arg("resume") = true, py::arg("timeout") = 30.0)
      .def("cancel_download", &PrinterLink::cancel_download)
      .def("http_get", [](PrinterLink& l, const std::string& path, py::object range, double timeout,
                          uint64_t max_body) {
             int64_t start = -1, end = -1;
             if (!range.is_none()) {
               if (py::isinstance<py::int_>(range)) {
                 start = range.cast<int64_t>();
               } else {
                 py::tuple t = range.cast<py::tuple>();
                 if (t.size() != 2) throw py::value_error("range must be start or (start, end)");
                 start = t[0].cast<int64_t>();
                 end = t[1].is_none() ? -1 : t[1].cast<int64_t>();
               }
               if (start < 0) throw py::value_error("range start must be >= 0");
             }
             HttpGetResult res;
             {
               py::gil_scoped_release release;
               res = l.http_get(path, start, end, timeout, max_body);
             }
             py::dict headers;
             for (const auto& h : res.headers) {
               py::str k(h.first);
               if (headers.contains(k)) {
                 headers[k] = py::str(headers[k].cast<std::string>() + ", " + h.second);
               } else {
                 headers[k] = utf8_replace(h.second);
               }
             }
             return py::make_tuple(res.status, headers, py::bytes(res.body));
           },
           py::arg("path"), py::arg("range") = py::none(), py::arg("timeout") = 10.0,
           py::arg("max_body") = uint64_t(64u << 20))
      .def("stats", [](const PrinterLink& l) {
             LinkStats s = l.stats();
             py::dict d;
             d["ws_bytes_sent"] = s.ws_bytes_sent;
             d["ws_bytes_received"] = s.ws_bytes_received;
             d["messages_sent"] = s.messages_sent;
             d["messages_received"] = s.messages_received;
             d["pings_sent"] = s.pings_sent;
             d["pongs_received"] = s.pongs_received;
             d["connects"] = s.connects;
             d["reconnects"] = s.reconnects;
             d["http_bytes_sent"] = s.http_bytes_sent;
             d["http_bytes_received"] = s.http_bytes_received;
             d["events_coalesced"] = s.events_coalesced;
             d["events_queued"] = s.events_queued;
             d["pong_seen"] = s.pong_seen;
             d["connected"] = s.connected;
             return d;
           });
}
