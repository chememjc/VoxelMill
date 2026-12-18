// PrinterSim implementation. See sim.hpp for the behaviour and the hooks.
//
// Concurrency: ONE mutex (Impl::mu) guards all state, including the
// connection list. The I/O thread holds it while it processes input and
// timers and releases it only inside poll(); public methods lock it, change
// state, append frames to connection output buffers and signal the wake
// socket. Connections are only created, flushed and closed by the I/O
// thread.
#include "net_socket.hpp"

#include "net_hash.hpp"
#include "sim.hpp"

#include <algorithm>
#include <cctype>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <deque>
#include <map>
#include <mutex>
#include <thread>

namespace voxelmill::net {

// ------------------------------------------------------------ RTSP hook

namespace {
std::mutex g_factory_mu;
SimRtspFactory g_factory;
}  // namespace

void sim_set_rtsp_factory(SimRtspFactory factory) {
  std::lock_guard<std::mutex> lock(g_factory_mu);
  g_factory = std::move(factory);
}
SimRtspFactory sim_get_rtsp_factory() {
  std::lock_guard<std::mutex> lock(g_factory_mu);
  return g_factory;
}

namespace {

// ------------------------------------------------------------ tiny JSON

struct Json {
  enum Type { kNull, kBool, kInt, kDouble, kString, kArray, kObject } t = kNull;
  bool b = false;
  int64_t i = 0;
  double d = 0.0;
  std::string s;
  std::vector<Json> a;
  std::vector<std::pair<std::string, Json>> o;

  Json() = default;
  static Json boolean(bool v) { Json j; j.t = kBool; j.b = v; return j; }
  static Json integer(int64_t v) { Json j; j.t = kInt; j.i = v; return j; }
  static Json number(double v) { Json j; j.t = kDouble; j.d = v; return j; }
  static Json str(const std::string& v) { Json j; j.t = kString; j.s = v; return j; }
  static Json array() { Json j; j.t = kArray; return j; }
  static Json object() { Json j; j.t = kObject; return j; }

  Json* find(const std::string& k) {
    for (auto& kv : o) if (kv.first == k) return &kv.second;
    return nullptr;
  }
  const Json* find(const std::string& k) const {
    for (const auto& kv : o) if (kv.first == k) return &kv.second;
    return nullptr;
  }
  Json& operator[](const std::string& k) {
    if (t != kObject) { *this = object(); }
    if (Json* f = find(k)) return *f;
    o.emplace_back(k, Json());
    return o.back().second;
  }
  const Json& operator[](const std::string& k) const {
    static const Json kNullJson;
    const Json* f = find(k);
    return f ? *f : kNullJson;
  }
  void erase(const std::string& k) {
    o.erase(std::remove_if(o.begin(), o.end(), [&](const auto& kv) { return kv.first == k; }), o.end());
  }
  void push(Json v) { if (t != kArray) *this = array(); a.push_back(std::move(v)); }
  int64_t as_int(int64_t def = 0) const {
    if (t == kInt) return i;
    if (t == kDouble) return static_cast<int64_t>(d);
    if (t == kBool) return b ? 1 : 0;
    if (t == kString) { try { return std::stoll(s); } catch (...) { return def; } }
    return def;
  }
  std::string as_str(const std::string& def = "") const { return t == kString ? s : def; }
  bool is_obj() const { return t == kObject; }

  std::string dump() const { std::string out; write(out); return out; }
  void write(std::string& out) const;
  static Json parse(const std::string& text);
};

void write_string(std::string& out, const std::string& s) {
  out += '"';
  for (unsigned char c : s) {
    switch (c) {
      case '"': out += "\\\""; break;
      case '\\': out += "\\\\"; break;
      case '\n': out += "\\n"; break;
      case '\r': out += "\\r"; break;
      case '\t': out += "\\t"; break;
      default:
        if (c < 0x20) {
          char buf[8];
          std::snprintf(buf, sizeof buf, "\\u%04x", c);
          out += buf;
        } else {
          out += static_cast<char>(c);
        }
    }
  }
  out += '"';
}

void Json::write(std::string& out) const {
  switch (t) {
    case kNull: out += "null"; break;
    case kBool: out += b ? "true" : "false"; break;
    case kInt: out += std::to_string(i); break;
    case kDouble: {
      char buf[48];
      std::snprintf(buf, sizeof buf, "%.10g", d);
      out += buf;
      break;
    }
    case kString: write_string(out, s); break;
    case kArray:
      out += '[';
      for (size_t k = 0; k < a.size(); ++k) {
        if (k) out += ',';
        a[k].write(out);
      }
      out += ']';
      break;
    case kObject:
      out += '{';
      for (size_t k = 0; k < o.size(); ++k) {
        if (k) out += ',';
        write_string(out, o[k].first);
        out += ':';
        o[k].second.write(out);
      }
      out += '}';
      break;
  }
}

struct JsonParser {
  const std::string& x;
  size_t p = 0;
  explicit JsonParser(const std::string& text) : x(text) {}
  [[noreturn]] void fail(const char* what) { throw std::runtime_error(std::string("bad JSON: ") + what); }
  void ws() { while (p < x.size() && (x[p] == ' ' || x[p] == '\t' || x[p] == '\r' || x[p] == '\n')) ++p; }
  static void utf8(std::string& out, uint32_t cp) {
    if (cp < 0x80) out += static_cast<char>(cp);
    else if (cp < 0x800) { out += static_cast<char>(0xC0 | (cp >> 6)); out += static_cast<char>(0x80 | (cp & 0x3F)); }
    else if (cp < 0x10000) {
      out += static_cast<char>(0xE0 | (cp >> 12)); out += static_cast<char>(0x80 | ((cp >> 6) & 0x3F));
      out += static_cast<char>(0x80 | (cp & 0x3F));
    } else {
      out += static_cast<char>(0xF0 | (cp >> 18)); out += static_cast<char>(0x80 | ((cp >> 12) & 0x3F));
      out += static_cast<char>(0x80 | ((cp >> 6) & 0x3F)); out += static_cast<char>(0x80 | (cp & 0x3F));
    }
  }
  uint32_t hex4() {
    if (p + 4 > x.size()) fail("short \\u escape");
    uint32_t v = 0;
    for (int k = 0; k < 4; ++k) {
      char c = x[p++];
      v <<= 4;
      if (c >= '0' && c <= '9') v |= static_cast<uint32_t>(c - '0');
      else if (c >= 'a' && c <= 'f') v |= static_cast<uint32_t>(c - 'a' + 10);
      else if (c >= 'A' && c <= 'F') v |= static_cast<uint32_t>(c - 'A' + 10);
      else fail("bad \\u escape");
    }
    return v;
  }
  std::string string_() {
    ++p;  // opening quote
    std::string out;
    while (true) {
      if (p >= x.size()) fail("unterminated string");
      char c = x[p++];
      if (c == '"') return out;
      if (c != '\\') { out += c; continue; }
      if (p >= x.size()) fail("bad escape");
      char e = x[p++];
      switch (e) {
        case '"': out += '"'; break;
        case '\\': out += '\\'; break;
        case '/': out += '/'; break;
        case 'b': out += '\b'; break;
        case 'f': out += '\f'; break;
        case 'n': out += '\n'; break;
        case 'r': out += '\r'; break;
        case 't': out += '\t'; break;
        case 'u': {
          uint32_t cp = hex4();
          if (cp >= 0xD800 && cp < 0xDC00 && p + 1 < x.size() && x[p] == '\\' && x[p + 1] == 'u') {
            p += 2;
            uint32_t lo = hex4();
            cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
          }
          utf8(out, cp);
          break;
        }
        default: fail("bad escape");
      }
    }
  }
  Json value(int depth) {
    if (depth > 64) fail("too deep");
    ws();
    if (p >= x.size()) fail("unexpected end");
    char c = x[p];
    if (c == '{') {
      ++p;
      Json j = Json::object();
      ws();
      if (p < x.size() && x[p] == '}') { ++p; return j; }
      while (true) {
        ws();
        if (p >= x.size() || x[p] != '"') fail("expected key");
        std::string k = string_();
        ws();
        if (p >= x.size() || x[p] != ':') fail("expected colon");
        ++p;
        j[k] = value(depth + 1);
        ws();
        if (p < x.size() && x[p] == ',') { ++p; continue; }
        if (p < x.size() && x[p] == '}') { ++p; return j; }
        fail("expected , or }");
      }
    }
    if (c == '[') {
      ++p;
      Json j = Json::array();
      ws();
      if (p < x.size() && x[p] == ']') { ++p; return j; }
      while (true) {
        j.a.push_back(value(depth + 1));
        ws();
        if (p < x.size() && x[p] == ',') { ++p; continue; }
        if (p < x.size() && x[p] == ']') { ++p; return j; }
        fail("expected , or ]");
      }
    }
    if (c == '"') return Json::str(string_());
    if (x.compare(p, 4, "true") == 0) { p += 4; return Json::boolean(true); }
    if (x.compare(p, 5, "false") == 0) { p += 5; return Json::boolean(false); }
    if (x.compare(p, 4, "null") == 0) { p += 4; return Json(); }
    size_t start = p;
    bool real = false;
    if (p < x.size() && (x[p] == '-' || x[p] == '+')) ++p;
    while (p < x.size() && (std::isdigit(static_cast<unsigned char>(x[p])) || x[p] == '.' || x[p] == 'e' ||
                            x[p] == 'E' || x[p] == '-' || x[p] == '+')) {
      if (x[p] == '.' || x[p] == 'e' || x[p] == 'E') real = true;
      ++p;
    }
    if (p == start) fail("unexpected character");
    std::string num = x.substr(start, p - start);
    try {
      return real ? Json::number(std::stod(num)) : Json::integer(std::stoll(num));
    } catch (...) { fail("bad number"); }
  }
};

Json Json::parse(const std::string& text) {
  JsonParser ps(text);
  Json v = ps.value(0);
  ps.ws();
  if (ps.p != text.size()) ps.fail("trailing data");
  return v;
}

// Recursive merge patch: objects merge, null deletes, anything else replaces.
void merge_patch(Json& target, const Json& patch) {
  if (!patch.is_obj()) { target = patch; return; }
  if (!target.is_obj()) target = Json::object();
  for (const auto& kv : patch.o) {
    if (kv.second.t == Json::kNull) { target.erase(kv.first); continue; }
    if (kv.second.is_obj()) {
      Json& sub = target[kv.first];
      merge_patch(sub, kv.second);
    } else {
      target[kv.first] = kv.second;
    }
  }
}

// ------------------------------------------------------------ helpers

int64_t unix_now() { return static_cast<int64_t>(std::time(nullptr)); }

uint32_t crc32_of(const std::string& data, uint32_t crc = 0) {
  static uint32_t table[256];
  static bool init = false;
  if (!init) {
    for (uint32_t n = 0; n < 256; ++n) {
      uint32_t c = n;
      for (int k = 0; k < 8; ++k) c = (c & 1) ? 0xEDB88320u ^ (c >> 1) : c >> 1;
      table[n] = c;
    }
    init = true;
  }
  uint32_t c = crc ^ 0xFFFFFFFFu;
  for (unsigned char ch : data) c = table[(c ^ ch) & 0xFF] ^ (c >> 8);
  return c ^ 0xFFFFFFFFu;
}

void be32(std::string& out, uint32_t v) {
  for (int s = 24; s >= 0; s -= 8) out += static_cast<char>((v >> s) & 0xFF);
}

void png_chunk(std::string& out, const char* type, const std::string& data) {
  be32(out, static_cast<uint32_t>(data.size()));
  std::string body = std::string(type, 4) + data;
  out += body;
  be32(out, crc32_of(body));
}

// A valid w x h RGB PNG (stored deflate block, so no zlib needed): a colour
// gradient seeded by `seed`, so different thumbnails differ.
std::string make_png(int w, int h, int seed) {
  std::string raw;
  for (int y = 0; y < h; ++y) {
    raw += '\0';
    for (int x = 0; x < w; ++x) {
      raw += static_cast<char>((x * 255 / std::max(1, w - 1)));
      raw += static_cast<char>((y * 255 / std::max(1, h - 1)));
      raw += static_cast<char>((seed * 67) & 0xFF);
    }
  }
  uint32_t a = 1, b = 0;
  for (unsigned char c : raw) { a = (a + c) % 65521u; b = (b + a) % 65521u; }
  std::string z = "\x78\x01";
  z += '\x01';
  z += static_cast<char>(raw.size() & 0xFF); z += static_cast<char>((raw.size() >> 8) & 0xFF);
  z += static_cast<char>(~raw.size() & 0xFF); z += static_cast<char>((~raw.size() >> 8) & 0xFF);
  z += raw;
  be32(z, (b << 16) | a);
  std::string ihdr;
  be32(ihdr, static_cast<uint32_t>(w)); be32(ihdr, static_cast<uint32_t>(h));
  ihdr += std::string("\x08\x02\x00\x00\x00", 5);
  std::string out("\x89PNG\r\n\x1a\n", 8);
  png_chunk(out, "IHDR", ihdr);
  png_chunk(out, "IDAT", z);
  png_chunk(out, "IEND", "");
  return out;
}

std::string collapse_slashes(const std::string& p) {
  std::string out;
  for (char c : p) {
    if (c == '/' && !out.empty() && out.back() == '/') continue;
    out += c;
  }
  return out;
}

// "/local//x.goo", "x.goo", "/local/x.goo" -> "/local/x.goo"; "/usb/x" stays.
std::string storage_path(const std::string& name) {
  std::string p = collapse_slashes(name);
  if (p.empty()) return p;
  if (p[0] != '/') return "/local/" + p;
  if (p.compare(0, 7, "/local/") == 0 || p.compare(0, 5, "/usb/") == 0) return p;
  return "/local" + p;
}

bool printable_name(const std::string& path) {
  size_t dot = path.rfind('.');
  if (dot == std::string::npos) return false;
  std::string ext = path.substr(dot + 1);
  for (char& c : ext) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
  return ext == "goo" || ext == "ctb" || ext == "cbddlp" || ext == "photon";
}

std::string lower(std::string s) {
  for (char& c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
  return s;
}

std::string trim_ws(const std::string& s) {
  size_t a = 0, b = s.size();
  while (a < b && std::isspace(static_cast<unsigned char>(s[a]))) ++a;
  while (b > a && std::isspace(static_cast<unsigned char>(s[b - 1]))) --b;
  return s.substr(a, b - a);
}

std::string url_decode(const std::string& s) {
  std::string out;
  for (size_t k = 0; k < s.size(); ++k) {
    if (s[k] == '%' && k + 2 < s.size() + 0 && std::isxdigit(static_cast<unsigned char>(s[k + 1])) &&
        std::isxdigit(static_cast<unsigned char>(s[k + 2]))) {
      out += static_cast<char>(std::stoi(s.substr(k + 1, 2), nullptr, 16));
      k += 2;
    } else {
      out += s[k];
    }
  }
  return out;
}

const char* content_type_for(const std::string& path) {
  std::string p = lower(path);
  auto ends = [&](const char* e) { size_t n = std::strlen(e); return p.size() >= n && p.compare(p.size() - n, n, e) == 0; };
  if (ends(".png")) return "image/png";
  if (ends(".mp4")) return "video/mp4";
  if (ends(".jpg") || ends(".jpeg")) return "image/jpeg";
  return "application/octet-stream";
}

const int64_t kStorageTotal = 6742212608LL;
const int64_t kStorageBaseUsed = 4303093760LL;

struct Override {
  std::string json;
  int remaining = -1;
};

struct Upload {
  std::string uuid, name, md5;
  uint64_t total = 0;
  std::string data;
  bool check = true;
};

struct HistoryTask {
  std::string id, name;
  int64_t begin = 0, end = 0;
  int status = 1, reason = 0, layers = 100;
  std::string thumbnail, timelapse;  // URL paths, "" when absent
};

struct Conn {
  uint64_t id = 0;
  Socket sock;
  std::string in, out;
  bool ws = false;
  bool close_after_flush = false;
  bool kill = false;
  bool video = false;
  int frag_op = 0;
  std::string frag;
};

struct Delayed {
  Clock::time_point when;
  uint64_t conn;
  std::string frame;
};

}  // namespace

// ------------------------------------------------------------ Impl

struct PrinterSim::Impl {
  SimOptions opt;
  mutable std::mutex mu;
  std::thread io;
  bool running = false;
  bool stopping = false;
  Socket listener, udp;
  WakePair wake;
  int ws_port = 0, udp_port = 0;

  Json status = Json::object();      // the "Status" object
  Json attrs = Json::object();       // the "Attributes" object
  std::string name;
  std::map<std::string, std::string> files;     // path -> bytes
  std::map<std::string, Upload> uploads;        // by uuid
  std::vector<HistoryTask> history;
  std::map<int, Override> overrides;
  std::vector<std::string> requests;
  std::vector<std::string> http_log;
  std::deque<Delayed> delayed;
  std::vector<std::unique_ptr<Conn>> conns;
  uint64_t next_conn = 1;
  SimStats st;
  bool download_enabled = true;
  int tick_ms;
  int print_layers;
  int rtsp_port_fixed = 8554;
  std::unique_ptr<SimRtspServer> rtsp;
  int64_t task_counter = 0;
  int64_t timelapse_counter = 0;
  Clock::time_point next_tick;
  int pause_phase = 0;   // 0 none
  bool print_pausing = false, print_stopping = false;

  explicit Impl(SimOptions o) : opt(std::move(o)), tick_ms(opt.tick_ms), print_layers(opt.print_layers) {
    name = opt.name;
    reset_state();
    if (opt.seed) seed_data();
  }

  // ---- state construction

  void reset_state() {
    status = Json::object();
    Json cur = Json::array();
    cur.push(Json::integer(0));
    status["CurrentStatus"] = cur;
    status["PreviousStatus"] = Json::integer(0);
    status["PrintScreen"] = Json::integer(0);
    status["ReleaseFilm"] = Json::integer(8581);
    status["TempOfUVLED"] = Json::number(30.3);
    status["TimeLapseStatus"] = Json::integer(0);
    status["TempOfBox"] = Json::integer(0);
    status["TempTargetBox"] = Json::integer(0);
    Json pi = Json::object();
    pi["Status"] = Json::integer(0);
    pi["CurrentLayer"] = Json::integer(0);
    pi["TotalLayer"] = Json::integer(0);
    pi["CurrentTicks"] = Json::integer(0);
    pi["TotalTicks"] = Json::integer(0);
    pi["ErrorNumber"] = Json::integer(0);
    pi["Filename"] = Json::str("");
    pi["TaskId"] = Json::str("");
    status["PrintInfo"] = pi;

    attrs = Json::object();
    attrs["Name"] = Json::str(name);
    attrs["MachineName"] = Json::str("Mars 5 Ultra");
    attrs["BrandName"] = Json::str("ELEGOO");
    attrs["ProtocolVersion"] = Json::str("V3.0.0");
    attrs["FirmwareVersion"] = Json::str("V1.4.3");
    attrs["Resolution"] = Json::str("8520x4320");
    attrs["XYZsize"] = Json::str("218.88x128.88x220");
    attrs["MainboardIP"] = Json::str("127.0.0.1");
    attrs["MainboardID"] = Json::str(opt.mainboard_id);
    attrs["SDCPStatus"] = Json::integer(0);
    attrs["MaximumCloudSDCPSercicesAllowed"] = Json::integer(0);
    attrs["NumberOfCloudSDCPServicesConnected"] = Json::integer(0);
    attrs["NumberOfVideoStreamConnected"] = Json::integer(1);  // someone else holds one slot
    attrs["MaximumVideoStreamAllowed"] = Json::integer(2);
    attrs["NetworkStatus"] = Json::str("wlan");
    attrs["UsbDiskStatus"] = Json::integer(0);
    Json caps = Json::array();
    for (const char* c : {"FILE_TRANSFER", "PRINT_CONTROL", "VIDEO_STREAM"}) caps.push(Json::str(c));
    attrs["Capabilities"] = caps;
    Json types = Json::array();
    types.push(Json::str("CTB")); types.push(Json::str("GOO"));
    attrs["SupportFileType"] = types;
    Json dev = Json::object();
    dev["TempSensorStatusOfUVLED"] = Json::integer(1);
    dev["LCDStatus"] = Json::integer(1);
    dev["SgStatus"] = Json::integer(1);
    dev["ZMotorStatus"] = Json::integer(1);
    dev["RotateMotorStatus"] = Json::integer(1);
    dev["RelaseFilmState"] = Json::integer(1);
    attrs["DevicesStatus"] = dev;
    attrs["ReleaseFilmMax"] = Json::integer(60000);
    attrs["TempOfUVLEDMax"] = Json::integer(60);
    attrs["CameraStatus"] = Json::integer(1);
    attrs["RemainingMemory"] = Json::integer(0);
    attrs["TLPNoCapPos"] = Json::integer(50);
    attrs["TLPStartCapPos"] = Json::integer(30);
    attrs["TLPInterLayers"] = Json::integer(10);
    update_remaining();
  }

  void seed_data() {
    files["/local/demo_a.goo"] = std::string(4096, 'a');
    files["/local/demo_b.ctb"] = std::string(2048, 'b');
    update_remaining();
    add_history_locked("demo_a.goo", 1, 0, true, true, 120);
    add_history_locked("demo_b.ctb", 3, 0, false, true, 80);
    add_history_locked("demo_c.goo", 2, 25, false, true, 40);
  }

  int64_t used_bytes() const {
    int64_t used = kStorageBaseUsed;
    for (const auto& kv : files)
      if (kv.first.compare(0, 7, "/local/") == 0) used += static_cast<int64_t>(kv.second.size());
    return used;
  }
  void update_remaining() { attrs["RemainingMemory"] = Json::integer(std::max<int64_t>(0, kStorageTotal - used_bytes())); }

  std::string new_task_id() {
    char buf[48];
    std::snprintf(buf, sizeof buf, "00000000-0000-4000-8000-%012llx",
                  static_cast<unsigned long long>(++task_counter));
    return buf;
  }

  std::string add_history_locked(const std::string& task_name, int task_status, int reason, bool timelapse,
                                 bool thumbnail, int layers) {
    HistoryTask t;
    t.id = new_task_id();
    t.name = task_name;
    t.end = unix_now() - 3600 * (50 - task_counter);
    t.begin = t.end - 60 * layers / 4;
    t.status = task_status;
    t.reason = reason;
    t.layers = layers;
    if (thumbnail) {
      t.thumbnail = "/media/mmcblk0p2/thumbnail/" + t.id + ".png";
      files[t.thumbnail] = make_png(16, 16, static_cast<int>(task_counter));
    }
    if (timelapse) {
      t.timelapse = "/media/mmcblk0p2/local_" + std::to_string(++timelapse_counter) + ".mp4";
      std::string video(200 * 1024, '\0');
      uint32_t x = 12345u + static_cast<uint32_t>(timelapse_counter);
      for (char& c : video) { x = x * 1664525u + 1013904223u; c = static_cast<char>(x >> 24); }
      files[t.timelapse] = video;
    }
    history.push_back(t);
    return t.id;
  }

  // ---- envelopes

  std::string stamp() const { return std::to_string(unix_now()); }

  std::string status_message() {
    Json m = Json::object();
    m["Status"] = status;
    m["MainboardID"] = Json::str(opt.mainboard_id);
    m["TimeStamp"] = Json::integer(unix_now());
    m["Topic"] = Json::str("sdcp/status/" + opt.mainboard_id);
    return m.dump();
  }
  std::string attributes_message() {
    Json m = Json::object();
    m["Attributes"] = attrs;
    m["MainboardID"] = Json::str(opt.mainboard_id);
    m["TimeStamp"] = Json::integer(unix_now());
    m["Topic"] = Json::str("sdcp/attributes/" + opt.mainboard_id);
    return m.dump();
  }
  std::string notice_message(const std::string& text) {
    Json inner = Json::object();
    inner["Message"] = Json::str(text);
    inner["Type"] = Json::integer(1);
    Json d = Json::object();
    d["Data"] = inner;
    d["MainboardID"] = Json::str(opt.mainboard_id);
    d["TimeStamp"] = Json::integer(unix_now());
    Json m = Json::object();
    m["Id"] = Json::str("0");
    m["Data"] = d;
    m["Topic"] = Json::str("sdcp/notice/" + opt.mainboard_id);
    return m.dump();
  }
  std::string error_message(int code) {
    Json inner = Json::object();
    inner["ErrorCode"] = Json::integer(code);
    inner["ErrorMsg"] = Json::str(code == 1 ? "MD5 check failed" : "error");
    Json d = Json::object();
    d["Data"] = inner;
    d["MainboardID"] = Json::str(opt.mainboard_id);
    d["TimeStamp"] = Json::integer(unix_now());
    Json m = Json::object();
    m["Id"] = Json::str("0");
    m["Data"] = d;
    m["Topic"] = Json::str("sdcp/error/" + opt.mainboard_id);
    return m.dump();
  }
  std::string response_message(int64_t cmd, const std::string& request_id, const Json& data) {
    Json inner = Json::object();
    inner["Cmd"] = Json::integer(cmd);
    inner["Data"] = data;
    inner["RequestID"] = Json::str(request_id);
    inner["MainboardID"] = Json::str(opt.mainboard_id);
    inner["TimeStamp"] = Json::integer(unix_now());
    Json m = Json::object();
    m["Id"] = Json::str("0");
    m["Data"] = inner;
    m["Topic"] = Json::str("sdcp/response/" + opt.mainboard_id);
    return m.dump();
  }

  // ---- connection output

  static std::string ws_frame(int opcode, const std::string& payload) {
    std::string f;
    f += static_cast<char>(0x80 | opcode);
    size_t n = payload.size();
    if (n < 126) f += static_cast<char>(n);
    else if (n < 65536) { f += static_cast<char>(126); f += static_cast<char>(n >> 8); f += static_cast<char>(n & 0xFF); }
    else {
      f += static_cast<char>(127);
      for (int s = 56; s >= 0; s -= 8) f += static_cast<char>((static_cast<uint64_t>(n) >> s) & 0xFF);
    }
    return f + payload;
  }
  void send_text(Conn& c, const std::string& text) { c.out += ws_frame(1, text); }
  void broadcast(const std::string& text) {
    for (auto& c : conns)
      if (c->ws && !c->kill) { send_text(*c, text); ++st.pushes; }
    wake.signal();
  }
  void push_status() { broadcast(status_message()); }
  void push_attributes() { broadcast(attributes_message()); }

  Conn* find_conn(uint64_t id) {
    for (auto& c : conns) if (c->id == id) return c.get();
    return nullptr;
  }

  // ---- status helpers

  Json& print_info() { return status["PrintInfo"]; }
  std::vector<int64_t> machine_statuses() {
    std::vector<int64_t> v;
    const Json* cur = status.find("CurrentStatus");
    if (!cur) return v;
    if (cur->t == Json::kArray) { for (const auto& e : cur->a) v.push_back(e.as_int()); }
    else v.push_back(cur->as_int());
    return v;
  }
  bool has_machine_status(int64_t s) {
    for (int64_t v : machine_statuses()) if (v == s) return true;
    return false;
  }
  void set_machine_status(int64_t s) {
    int64_t prev = machine_statuses().empty() ? 0 : machine_statuses()[0];
    Json arr = Json::array();
    arr.push(Json::integer(s));
    status["CurrentStatus"] = arr;
    status["PreviousStatus"] = Json::integer(prev);
  }
  bool printing() { return has_machine_status(1); }

  // ---- print simulation

  void start_print(const std::string& file) {
    set_machine_status(1);
    Json& pi = print_info();
    pi["Status"] = Json::integer(1);  // homing
    pi["CurrentLayer"] = Json::integer(0);
    pi["TotalLayer"] = Json::integer(print_layers);
    pi["CurrentTicks"] = Json::integer(0);
    pi["TotalTicks"] = Json::integer(static_cast<int64_t>(print_layers) * 5000);
    pi["ErrorNumber"] = Json::integer(0);
    pi["Filename"] = Json::str(file);
    pi["TaskId"] = Json::str(new_task_id());
    print_pausing = print_stopping = false;
    next_tick = Clock::now() + std::chrono::milliseconds(tick_ms);
    push_status();
  }

  void finish_print(int task_status) {
    Json& pi = print_info();
    set_machine_status(0);
    pi["Status"] = Json::integer(task_status == 1 ? 9 : 8);
    HistoryTask t;
    t.id = pi["TaskId"].as_str();
    t.name = pi["Filename"].as_str();
    t.end = unix_now();
    t.begin = t.end - 60;
    t.status = task_status;
    t.layers = static_cast<int>(pi["CurrentLayer"].as_int());
    t.thumbnail = "/media/mmcblk0p2/thumbnail/" + t.id + ".png";
    files[t.thumbnail] = make_png(16, 16, static_cast<int>(history.size()) + 7);
    history.push_back(t);
    status["ReleaseFilm"] = Json::integer(status["ReleaseFilm"].as_int() + 1);
    push_status();
    broadcast(notice_message("history synchronized"));
  }

  void tick() {
    if (!printing()) return;
    Json& pi = print_info();
    int64_t sub = pi["Status"].as_int();
    if (print_stopping) {
      if (sub == 7) { finish_print(3); print_stopping = false; }
      return;
    }
    if (sub == 6) return;  // paused: nothing advances
    if (print_pausing) {
      pi["Status"] = Json::integer(6);
      print_pausing = false;
      push_status();
      return;
    }
    int64_t layer = pi["CurrentLayer"].as_int() + 1;
    int64_t total = pi["TotalLayer"].as_int();
    pi["CurrentLayer"] = Json::integer(layer);
    pi["CurrentTicks"] = Json::integer(layer * 5000);
    pi["Status"] = Json::integer(layer >= total ? 9 : 3);
    if (layer >= total) { finish_print(1); return; }
    push_status();
  }

  // ---- command handling

  Json ack(int code) {
    Json d = Json::object();
    d["Ack"] = Json::integer(code);
    return d;
  }

  void reply(Conn& c, int64_t cmd, const std::string& rid, const Json& data) {
    send_text(c, response_message(cmd, rid, data));
  }

  void handle_request(Conn& c, const std::string& text) {
    requests.push_back(text);
    Json req;
    try {
      req = Json::parse(text);
    } catch (const std::exception&) {
      return;
    }
    const Json* outer = req.find("Data");
    if (!outer || !outer->is_obj()) return;
    const Json* cmdj = outer->find("Cmd");
    if (!cmdj) return;
    int64_t cmd = cmdj->as_int(-1);
    const Json* ridj = outer->find("RequestID");
    std::string rid = ridj ? ridj->as_str() : "";
    Json payload = Json::object();
    if (const Json* p = outer->find("Data")) payload = *p;

    auto ov = overrides.find(static_cast<int>(cmd));
    if (ov != overrides.end()) {
      Json data;
      try { data = Json::parse(ov->second.json); } catch (...) { data = ack(3); }
      if (ov->second.remaining > 0 && --ov->second.remaining == 0) overrides.erase(ov);
      bool silent = false;
      int64_t delay = 0;
      if (data.is_obj()) {
        if (const Json* n = data.find("__no_reply")) silent = n->as_int() != 0;
        if (const Json* d = data.find("__delay_ms")) delay = d->as_int();
        data.erase("__no_reply");
        data.erase("__delay_ms");
      }
      if (silent) return;
      std::string frame = ws_frame(1, response_message(cmd, rid, data));
      if (delay > 0) delayed.push_back({Clock::now() + std::chrono::milliseconds(delay), c.id, frame});
      else c.out += frame;
      return;
    }

    Json data = ack(0);
    bool known = true;
    switch (cmd) {
      case 0: reply(c, cmd, rid, data); send_text(c, status_message()); ++st.pushes; return;
      case 1: reply(c, cmd, rid, data); send_text(c, attributes_message()); ++st.pushes; return;
      case 128: data = cmd_start(payload); break;
      case 129:
        if (printing() && print_info()["Status"].as_int() != 6 && !print_pausing && !print_stopping) {
          print_info()["Status"] = Json::integer(5);
          print_pausing = true;
          reply(c, cmd, rid, data);
          push_status();
          return;
        }
        data = ack(1);
        break;
      case 130:
        if (printing() && !print_stopping) {
          print_info()["Status"] = Json::integer(7);
          print_stopping = true;
          print_pausing = false;
          reply(c, cmd, rid, data);
          push_status();
          return;
        }
        data = ack(1);
        break;
      case 131:
        if (printing() && (print_info()["Status"].as_int() == 6 || print_pausing)) {
          print_pausing = false;
          print_info()["Status"] = Json::integer(3);
          reply(c, cmd, rid, data);
          push_status();
          return;
        }
        data = ack(1);
        break;
      case 132: case 133: break;
      case 192: {
        std::string nm = payload["Name"].as_str();
        if (nm.empty()) { data = ack(1); break; }
        name = nm;
        attrs["Name"] = Json::str(nm);
        reply(c, cmd, rid, data);
        push_attributes();
        return;
      }
      case 255: data = cmd_cancel_upload(payload); if (data["Ack"].as_int() == 0) { reply(c, cmd, rid, data); push_status(); return; } break;
      case 258: data = cmd_list(payload); break;
      case 259: data = cmd_delete(payload); reply(c, cmd, rid, data); push_attributes(); return;
      case 320: {
        data = ack(0);
        Json ids = Json::array();
        for (const auto& t : history) ids.push(Json::str(t.id));
        data["HistoryData"] = ids;
        break;
      }
      case 321: data = cmd_details(payload); break;
      case 386: {
        data = cmd_video(c, payload);
        reply(c, cmd, rid, data);
        if (data["Ack"].as_int() == 0) push_attributes();
        return;
      }
      case 387: {
        int64_t on = payload["Enable"].as_int();
        status["TimeLapseStatus"] = Json::integer(on ? 1 : 0);
        reply(c, cmd, rid, data);
        push_status();
        return;
      }
      default: known = false;
    }
    if (known) reply(c, cmd, rid, data);
  }

  Json cmd_start(const Json& payload) {
    if (printing() || has_machine_status(2)) return ack(1);
    std::string fname = payload["Filename"].as_str();
    std::string path = storage_path(fname);
    if (fname.empty() || !files.count(path)) return ack(2);
    if (!printable_name(path)) return ack(6);
    start_print(fname);
    return ack(0);
  }

  Json cmd_cancel_upload(const Json& payload) {
    std::string uuid = payload["Uuid"].as_str();
    if (uploads.empty()) return ack(1);
    auto it = uploads.find(uuid);
    if (it == uploads.end()) return ack(3);
    uploads.erase(it);
    if (uploads.empty()) set_machine_status(0);
    return ack(0);
  }

  Json cmd_list(const Json& payload) {
    Json d = ack(0);
    Json list = Json::array();
    std::string url = collapse_slashes(payload["Url"].as_str());
    if (url == "/") {
      Json root = Json::object();
      root["name"] = Json::str("/local");
      root["usedSize"] = Json::integer(used_bytes());
      root["totalSize"] = Json::integer(kStorageTotal);
      root["storageType"] = Json::integer(0);
      root["type"] = Json::integer(0);
      list.push(root);
    } else {
      std::string dir = storage_path(url.empty() ? "/local/" : url);
      if (dir.back() != '/') dir += '/';
      if (dir.compare(0, 5, "/usb/") == 0 && attrs["UsbDiskStatus"].as_int() == 0) {
        // Real firmware: unnamed placeholder records when no disk is present.
        for (int k = 0; k < 16; ++k) {
          Json e = Json::object();
          e["name"] = Json::str("");
          e["usedSize"] = Json::integer(0);
          e["totalSize"] = Json::integer(0);
          e["storageType"] = Json::integer(1);
          e["type"] = Json::integer(0);
          list.push(e);
        }
      } else {
        std::string prefix = dir.compare(0, 5, "/usb/") == 0 ? "/usb" : "/local";
        for (const auto& kv : files) {
          if (kv.first.compare(0, dir.size(), dir) != 0 || !printable_name(kv.first)) continue;
          Json e = Json::object();
          // The real firmware doubles the separator after the storage prefix.
          e["name"] = Json::str(prefix + "/" + kv.first.substr(prefix.size()));
          e["type"] = Json::integer(1);
          list.push(e);
        }
      }
    }
    d["FileList"] = list;
    return d;
  }

  Json cmd_delete(const Json& payload) {
    Json d = ack(0);
    Json errs = Json::array();
    for (const char* key : {"FileList", "FolderList"}) {
      const Json* arr = payload.find(key);
      if (!arr || arr->t != Json::kArray) continue;
      for (const auto& e : arr->a) {
        std::string p = storage_path(e.as_str());
        bool dir = std::strcmp(key, "FolderList") == 0;
        bool ok = false;
        if (!dir) {
          ok = files.erase(p) > 0;
        } else {
          std::string pre = p.back() == '/' ? p : p + "/";
          for (auto it = files.begin(); it != files.end();) {
            if (it->first.compare(0, pre.size(), pre) == 0) { it = files.erase(it); ok = true; }
            else ++it;
          }
        }
        if (!ok) errs.push(Json::str(e.as_str()));
      }
    }
    update_remaining();
    if (!errs.a.empty()) d["ErrData"] = errs;
    return d;
  }

  Json cmd_details(const Json& payload) {
    Json d = ack(0);
    Json list = Json::array();
    const Json* ids = payload.find("Id");
    std::string base = "http://127.0.0.1:" + std::to_string(ws_port);
    if (ids && ids->t == Json::kArray) {
      for (const auto& idj : ids->a) {
        for (const auto& t : history) {
          if (t.id != idj.as_str()) continue;
          Json e = Json::object();
          e["Thumbnail"] = Json::str(t.thumbnail.empty() ? "" : base + t.thumbnail);
          e["TaskName"] = Json::str(t.name);
          e["BeginTime"] = Json::integer(t.begin);
          e["EndTime"] = Json::integer(t.end);
          e["TaskStatus"] = Json::integer(t.status);
          Json slice = Json::object();
          slice["TotalLayers"] = Json::integer(t.layers);
          e["SliceInformation"] = slice;
          e["AlreadyPrintLayer"] = Json::integer(t.status == 1 ? t.layers : t.layers / 2);
          e["TaskId"] = Json::str(t.id);
          e["MD5"] = Json::str("");
          e["CurrentLayerTalVolume"] = Json::number(12.5);
          e["TimeLapseVideoStatus"] = Json::integer(t.timelapse.empty() ? 0 : 1);
          e["TimeLapseVideoUrl"] = Json::str(t.timelapse.empty() ? "" : base + t.timelapse);
          e["ErrorStatusReason"] = Json::integer(t.reason);
          list.push(e);
        }
      }
    }
    d["HistoryDetailList"] = list;
    return d;
  }

  int rtsp_port_now() {
    if (rtsp) return rtsp->port();
    return rtsp_port_fixed;
  }

  Json cmd_video(Conn& c, const Json& payload) {
    Json d = ack(0);
    int64_t enable = payload["Enable"].as_int();
    int64_t connected = attrs["NumberOfVideoStreamConnected"].as_int();
    int64_t maximum = attrs["MaximumVideoStreamAllowed"].as_int();
    if (!enable) {
      if (c.video) {
        c.video = false;
        attrs["NumberOfVideoStreamConnected"] = Json::integer(std::max<int64_t>(0, connected - 1));
      }
      d["VideoUrl"] = Json::str("");
      return d;
    }
    if (attrs["CameraStatus"].as_int() == 0) return ack(2);
    if (c.video) {  // already enabled by this client: same URL, no new slot
      d["VideoUrl"] = Json::str("rtsp://127.0.0.1:" + std::to_string(rtsp_port_now()) + "/video");
      return d;
    }
    if (connected >= maximum) return ack(1);
    if (!rtsp) {
      SimRtspFactory f = sim_get_rtsp_factory();
      if (f) rtsp = f();
    }
    c.video = true;
    attrs["NumberOfVideoStreamConnected"] = Json::integer(connected + 1);
    d["VideoUrl"] = Json::str("rtsp://127.0.0.1:" + std::to_string(rtsp_port_now()) + "/video");
    return d;
  }

  // ---- WebSocket input

  // Returns false when the connection must close.
  bool ws_input(Conn& c) {
    while (true) {
      const std::string& b = c.in;
      if (b.size() < 2) return true;
      unsigned char b0 = static_cast<unsigned char>(b[0]), b1 = static_cast<unsigned char>(b[1]);
      int opcode = b0 & 0x0F;
      bool fin = (b0 & 0x80) != 0, masked = (b1 & 0x80) != 0;
      uint64_t len = b1 & 0x7F;
      size_t pos = 2;
      if (len == 126) {
        if (b.size() < 4) return true;
        len = (static_cast<uint64_t>(static_cast<unsigned char>(b[2])) << 8) | static_cast<unsigned char>(b[3]);
        pos = 4;
      } else if (len == 127) {
        if (b.size() < 10) return true;
        len = 0;
        for (int k = 2; k < 10; ++k) len = (len << 8) | static_cast<unsigned char>(b[static_cast<size_t>(k)]);
        pos = 10;
      }
      if (!masked) { close_ws(c, 1002); return true; }
      if (len > (64u << 20)) { close_ws(c, 1009); return true; }
      if (b.size() < pos + 4 + len) return true;
      unsigned char key[4];
      for (int k = 0; k < 4; ++k) key[k] = static_cast<unsigned char>(b[pos + static_cast<size_t>(k)]);
      std::string payload(b, pos + 4, static_cast<size_t>(len));
      for (size_t k = 0; k < payload.size(); ++k) payload[k] = static_cast<char>(payload[k] ^ key[k & 3]);
      c.in.erase(0, pos + 4 + static_cast<size_t>(len));
      if (opcode == 8) {
        c.out += ws_frame(8, payload.size() >= 2 ? payload.substr(0, 2) : std::string());
        c.close_after_flush = true;
        return true;
      }
      if (opcode == 9) { c.out += ws_frame(10, payload); continue; }
      if (opcode == 10) continue;
      if (opcode == 1 || opcode == 2) { c.frag_op = opcode; c.frag = payload; }
      else if (opcode == 0) c.frag += payload;
      else continue;
      if (fin) {
        if (c.frag_op == 1) handle_request(c, c.frag);
        c.frag.clear();
        c.frag_op = 0;
      }
    }
  }

  void close_ws(Conn& c, int code) {
    std::string p;
    p += static_cast<char>(code >> 8);
    p += static_cast<char>(code & 0xFF);
    c.out += ws_frame(8, p);
    c.close_after_flush = true;
  }

  // ---- HTTP

  static std::string http_response(int code, const char* reason, const std::string& ctype, const std::string& body,
                                   const std::string& extra = "", bool include_body = true) {
    std::string r = "HTTP/1.1 " + std::to_string(code) + " " + reason + "\r\n";
    r += "Content-Type: " + ctype + "\r\nContent-Length: " + std::to_string(body.size()) + "\r\n";
    r += extra;
    r += "\r\n";
    if (include_body) r += body;
    return r;
  }

  // Returns false when the connection must close at once.
  bool http_input(Conn& c) {
    while (!c.ws) {
      size_t end = c.in.find("\r\n\r\n");
      if (end == std::string::npos) return c.in.size() < 65536;
      std::string head = c.in.substr(0, end);
      size_t eol = head.find("\r\n");
      std::string line = head.substr(0, eol);
      std::map<std::string, std::string> hdr;
      if (eol != std::string::npos) {
        size_t pos = eol + 2;
        while (pos < head.size()) {
          size_t nl = head.find("\r\n", pos);
          std::string h = head.substr(pos, nl == std::string::npos ? std::string::npos : nl - pos);
          size_t colon = h.find(':');
          if (colon != std::string::npos) hdr[lower(trim_ws(h.substr(0, colon)))] = trim_ws(h.substr(colon + 1));
          if (nl == std::string::npos) break;
          pos = nl + 2;
        }
      }
      size_t sp1 = line.find(' '), sp2 = line.rfind(' ');
      if (sp1 == std::string::npos || sp2 == sp1) return false;
      std::string method = line.substr(0, sp1);
      std::string target = line.substr(sp1 + 1, sp2 - sp1 - 1);
      size_t body_len = 0;
      auto cl = hdr.find("content-length");
      if (cl != hdr.end()) {
        try { body_len = static_cast<size_t>(std::stoull(cl->second)); } catch (...) { return false; }
      }
      if (body_len > (512u << 20)) return false;
      if (c.in.size() < end + 4 + body_len) return true;  // wait for the body
      std::string body = c.in.substr(end + 4, body_len);
      c.in.erase(0, end + 4 + body_len);

      std::string path = target.substr(0, target.find('?'));
      auto conn_hdr = hdr.find("connection");
      bool close_it = conn_hdr != hdr.end() && lower(conn_hdr->second) == "close";

      auto up = hdr.find("upgrade");
      if (method == "GET" && path == "/websocket" && up != hdr.end() && lower(up->second) == "websocket") {
        auto key = hdr.find("sec-websocket-key");
        if (key == hdr.end()) {
          c.out += http_response(400, "Bad Request", "text/plain", "missing key");
          c.close_after_flush = true;
          return true;
        }
        c.out += "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                 "Sec-WebSocket-Accept: " + websocket_accept(key->second) + "\r\n\r\n";
        c.ws = true;
        ++st.ws_connections;
        if (opt.push_on_connect) {
          send_text(c, status_message());
          send_text(c, attributes_message());
          st.pushes += 2;
        }
        return true;  // leftover bytes in c.in are WebSocket frames
      }

      ++st.http_requests;
      http_log.push_back(method + " " + path);
      if (method == "POST" && path == "/uploadFile/upload") {
        auto ct = hdr.find("content-type");
        c.out += handle_upload(ct == hdr.end() ? "" : ct->second, body);
      } else if (method == "GET" || method == "HEAD") {
        auto rg = hdr.find("range");
        c.out += handle_get(url_decode(path), rg == hdr.end() ? "" : rg->second, method == "GET");
      } else {
        c.out += http_response(404, "Not Found", "text/plain", "not found");
      }
      if (close_it) { c.close_after_flush = true; return true; }
    }
    return true;
  }

  std::string handle_get(const std::string& path, const std::string& range, bool with_body) {
    bool storage = path.compare(0, 7, "/local/") == 0 || path.compare(0, 5, "/usb/") == 0;
    auto it = files.find(collapse_slashes(path));
    if (it == files.end() || (storage && !download_enabled))
      return http_response(404, "Not Found", "text/plain", "not found", "", with_body);
    const std::string& data = it->second;
    const char* ctype = content_type_for(path);
    uint64_t size = data.size();
    if (range.compare(0, 6, "bytes=") == 0) {
      std::string spec = range.substr(6);
      size_t dash = spec.find('-');
      uint64_t a = 0, b = size ? size - 1 : 0;
      bool ok = dash != std::string::npos;
      try {
        if (ok && dash == 0) {  // suffix
          uint64_t n = std::stoull(spec.substr(1));
          a = n >= size ? 0 : size - n;
        } else if (ok) {
          a = std::stoull(spec.substr(0, dash));
          if (dash + 1 < spec.size()) b = std::min<uint64_t>(std::stoull(spec.substr(dash + 1)), size ? size - 1 : 0);
        }
      } catch (...) { ok = false; }
      if (ok) {
        if (a >= size || a > b)
          return http_response(416, "Range Not Satisfiable", "text/plain", "", "Content-Range: bytes */" + std::to_string(size) + "\r\n", with_body);
        std::string extra = "Accept-Ranges: bytes\r\nContent-Range: bytes " + std::to_string(a) + "-" + std::to_string(b) +
                            "/" + std::to_string(size) + "\r\n";
        return http_response(206, "Partial Content", ctype, data.substr(a, b - a + 1), extra, with_body);
      }
    }
    return http_response(200, "OK", ctype, data, "Accept-Ranges: bytes\r\n", with_body);
  }

  static std::string upload_failure(const Json& messages) {
    Json r = Json::object();
    r["code"] = Json::str("111111");
    r["messages"] = messages;
    r["data"] = Json();
    r["success"] = Json::boolean(false);
    return http_response(200, "OK", "application/json", r.dump());
  }
  static std::string upload_failure_code(int code) {
    Json m = Json::array();
    Json e = Json::object();
    e["field"] = Json::str("common_field");
    e["message"] = Json::integer(code);
    m.push(e);
    return upload_failure(m);
  }
  static std::string upload_failure_field(const std::string& field, const std::string& text) {
    Json m = Json::array();
    Json e = Json::object();
    e["field"] = Json::str(field);
    e["message"] = Json::str(text);
    m.push(e);
    return upload_failure(m);
  }

  struct Part {
    std::string name, filename, data;
  };
  static std::vector<Part> parse_multipart(const std::string& body, const std::string& boundary) {
    std::vector<Part> parts;
    std::string delim = "--" + boundary;
    size_t pos = body.find(delim);
    while (pos != std::string::npos) {
      pos += delim.size();
      if (body.compare(pos, 2, "--") == 0) break;
      if (body.compare(pos, 2, "\r\n") != 0) break;
      pos += 2;
      size_t hend = body.find("\r\n\r\n", pos);
      if (hend == std::string::npos) break;
      std::string heads = body.substr(pos, hend - pos);
      size_t dstart = hend + 4;
      size_t next = body.find("\r\n" + delim, dstart);
      if (next == std::string::npos) break;
      Part p;
      p.data = body.substr(dstart, next - dstart);
      size_t n = heads.find("name=\"");
      // Find name= that is not part of filename=.
      size_t scan = 0;
      while ((n = heads.find("name=\"", scan)) != std::string::npos) {
        if (n == 0 || heads[n - 1] != 'e') break;  // "filename=" ends in 'e'
        scan = n + 1;
      }
      if (n != std::string::npos) {
        size_t q = heads.find('"', n + 6);
        if (q != std::string::npos) p.name = heads.substr(n + 6, q - n - 6);
      }
      size_t f = heads.find("filename=\"");
      if (f != std::string::npos) {
        size_t q = heads.find('"', f + 10);
        if (q != std::string::npos) p.filename = heads.substr(f + 10, q - f - 10);
      }
      parts.push_back(std::move(p));
      pos = next + 2;
    }
    return parts;
  }

  std::string handle_upload(const std::string& content_type, const std::string& body) {
    size_t b = content_type.find("boundary=");
    if (lower(content_type).find("multipart/form-data") == std::string::npos || b == std::string::npos)
      return upload_failure_field("common_field", "not multipart");
    std::string boundary = content_type.substr(b + 9);
    if (!boundary.empty() && boundary[0] == '"') boundary = boundary.substr(1, boundary.find('"', 1) - 1);
    else boundary = boundary.substr(0, boundary.find(';'));
    std::map<std::string, std::string> f;
    const Part* file = nullptr;
    std::vector<Part> parts = parse_multipart(body, boundary);
    for (const auto& p : parts) {
      if (p.name == "File") file = &p;
      else f[p.name] = p.data;
    }
    std::string name = f.count("filename") ? f["filename"] : (file ? file->filename : "");
    if (name.empty()) return upload_failure_field("filename", "Cannot be empty");
    if (!file) return upload_failure_field("File", "Cannot be empty");
    if (!f.count("Uuid") || f["Uuid"].empty()) return upload_failure_field("Uuid", "Cannot be empty");
    if (!f.count("TotalSize")) return upload_failure_field("TotalSize", "Cannot be empty");
    int64_t offset = 0, total = 0;
    try {
      offset = f.count("Offset") ? std::stoll(f["Offset"]) : 0;
      total = std::stoll(f["TotalSize"]);
    } catch (...) { return upload_failure_field("Offset", "Invalid"); }
    if (offset < 0) return upload_failure_code(-1);
    std::string uuid = f["Uuid"];
    bool check = f.count("Check") && f["Check"] == "1";

    auto it = uploads.find(uuid);
    if (it == uploads.end()) {
      if (offset != 0) return upload_failure_code(-2);
      Upload u;
      u.uuid = uuid;
      u.name = name;
      u.total = static_cast<uint64_t>(total);
      it = uploads.emplace(uuid, std::move(u)).first;
      Json& pi = print_info();
      pi["ErrorNumber"] = Json::integer(0);
      set_machine_status(2);
      push_status();
    }
    Upload& u = it->second;
    u.md5 = f.count("S-File-MD5") ? f["S-File-MD5"] : "";
    u.check = check;
    if (static_cast<uint64_t>(offset) != u.data.size()) return upload_failure_code(-2);
    if (u.data.size() + file->data.size() > u.total) return upload_failure_code(-4);
    u.data += file->data;
    if (u.data.size() == u.total) return finish_upload(uuid);
    Json ok = Json::object();
    ok["code"] = Json::str("000000");
    ok["messages"] = Json();
    ok["data"] = Json::object();
    ok["success"] = Json::boolean(true);
    return http_response(200, "OK", "application/json", ok.dump());
  }

  std::string finish_upload(const std::string& uuid) {
    Upload u = std::move(uploads[uuid]);
    uploads.erase(uuid);
    if (u.check) {
      Md5 h;
      h.update(u.data.data(), u.data.size());
      if (lower(h.hex()) != lower(u.md5)) {
        ++st.uploads_failed;
        Json& pi = print_info();
        set_machine_status(0);
        pi["ErrorNumber"] = Json::integer(1);
        pi["Status"] = Json::integer(10);
        push_status();
        broadcast(error_message(1));
        return upload_failure_code(100001);
      }
    }
    files[storage_path(u.name)] = std::move(u.data);
    update_remaining();
    ++st.uploads_completed;
    set_machine_status(0);
    push_status();
    push_attributes();
    Json ok = Json::object();
    ok["code"] = Json::str("000000");
    ok["messages"] = Json();
    ok["data"] = Json::object();
    ok["success"] = Json::boolean(true);
    return http_response(200, "OK", "application/json", ok.dump());
  }

  // ---- UDP

  void udp_input() {
    char buf[512];
    while (true) {
      sockaddr_in from{};
      socklen_t fl = sizeof from;
      auto n = ::recvfrom(udp.get(), buf, static_cast<int>(sizeof buf), 0, reinterpret_cast<sockaddr*>(&from), &fl);
      if (n < 0) return;  // would block (or a spurious ICMP reset on Windows)
      std::string msg = trim_ws(std::string(buf, static_cast<size_t>(n)));
      if (msg != "M99999") continue;
      ++st.discovery_requests;
      Json d = Json::object();
      d["Name"] = Json::str(name);
      d["MachineName"] = Json::str("ELEGOO Mars 5 Ultra");
      d["BrandName"] = Json::str("ELEGOO");
      d["MainboardIP"] = Json::str("127.0.0.1");
      d["MainboardID"] = Json::str(opt.mainboard_id);
      d["ProtocolVersion"] = Json::str("V3.0.0");
      d["FirmwareVersion"] = Json::str("V1.4.3");
      Json m = Json::object();
      m["Id"] = Json::str("00000000000000000000000000000000");
      m["Data"] = d;
      std::string text = m.dump();
      ::sendto(udp.get(), text.data(), static_cast<int>(text.size()), 0, reinterpret_cast<sockaddr*>(&from), fl);
    }
  }

  // ---- I/O loop

  void flush(Conn& c) {
    while (!c.out.empty()) {
      auto n = ::send(c.sock.get(), c.out.data(), static_cast<int>(std::min<size_t>(c.out.size(), 1u << 20)), send_flags());
      if (n > 0) { c.out.erase(0, static_cast<size_t>(n)); continue; }
      int e = last_error();
      if (n < 0 && (is_would_block(e) || is_interrupted(e))) return;
      c.kill = true;
      return;
    }
  }

  void abort_conn(Conn& c) {
    linger lg{};
    lg.l_onoff = 1;
    lg.l_linger = 0;
    ::setsockopt(c.sock.get(), SOL_SOCKET, SO_LINGER, reinterpret_cast<const char*>(&lg), sizeof lg);
    c.sock.close();
  }

  void remove_dead() {
    for (auto it = conns.begin(); it != conns.end();) {
      Conn& c = **it;
      bool done = c.kill || (c.close_after_flush && c.out.empty());
      if (!done) { ++it; continue; }
      if (c.video) {
        attrs["NumberOfVideoStreamConnected"] = Json::integer(std::max<int64_t>(0, attrs["NumberOfVideoStreamConnected"].as_int() - 1));
        c.video = false;
        pending_attr_push = true;
      }
      if (c.kill) abort_conn(c);
      it = conns.erase(it);
    }
  }
  bool pending_attr_push = false;

  void accept_all() {
    while (true) {
      sock_t fd = ::accept(listener.get(), nullptr, nullptr);
      if (fd == kInvalidSocket) return;
      auto c = std::make_unique<Conn>();
      c->id = next_conn++;
      c->sock = Socket(fd);
      set_nonblocking(fd, true);
      set_nodelay(fd);
      conns.push_back(std::move(c));
    }
  }

  void read_conn(Conn& c) {
    char buf[65536];
    while (true) {
      auto n = ::recv(c.sock.get(), buf, static_cast<int>(sizeof buf), 0);
      if (n > 0) {
        c.in.append(buf, static_cast<size_t>(n));
        if (c.ws ? !ws_input(c) : !http_input(c)) { c.kill = true; return; }
        // http_input may have upgraded the connection; process leftover frames.
        if (c.ws && !c.in.empty() && !ws_input(c)) { c.kill = true; return; }
        continue;
      }
      if (n == 0) { c.kill = true; return; }
      int e = last_error();
      if (is_would_block(e) || is_interrupted(e)) return;
      c.kill = true;
      return;
    }
  }

  void loop() {
    std::unique_lock<std::mutex> lock(mu);
    while (!stopping) {
      for (auto& c : conns) if (!c->kill) flush(*c);
      remove_dead();
      if (pending_attr_push) { pending_attr_push = false; push_attributes(); }

      std::vector<pollfd_t> fds;
      std::vector<uint64_t> ids;
      auto add = [&](sock_t s, short ev, uint64_t id) {
        pollfd_t p{};
        p.fd = s;
        p.events = ev;
        fds.push_back(p);
        ids.push_back(id);
      };
      add(wake.read_fd(), POLLIN, 0);
      add(listener.get(), POLLIN, 1);
      add(udp.get(), POLLIN, 2);
      for (auto& c : conns) add(c->sock.get(), static_cast<short>(POLLIN | (c->out.empty() ? 0 : POLLOUT)), 100 + c->id);

      auto now = Clock::now();
      int timeout = 1000;
      if (printing()) timeout = std::min(timeout, std::max(0, ms_until(next_tick)));
      for (const auto& d : delayed) timeout = std::min(timeout, std::max(0, ms_until(d.when)));

      lock.unlock();
      poll_fds(fds.data(), fds.size(), timeout);
      lock.lock();
      if (stopping) break;
      (void)now;

      if (fds[0].revents) wake.drain();
      if (fds[1].revents) accept_all();
      if (fds[2].revents) udp_input();
      for (size_t k = 3; k < fds.size(); ++k) {
        Conn* c = find_conn(ids[k] - 100);
        if (!c || c->kill) continue;
        if (fds[k].revents & (POLLIN | POLLHUP | POLLERR)) read_conn(*c);
      }
      auto t = Clock::now();
      if (printing() && t >= next_tick) {
        tick();
        next_tick = t + std::chrono::milliseconds(tick_ms);
      }
      for (auto it = delayed.begin(); it != delayed.end();) {
        if (t >= it->when) {
          if (Conn* c = find_conn(it->conn)) c->out += it->frame;
          it = delayed.erase(it);
        } else {
          ++it;
        }
      }
    }
  }

  // ---- lifecycle

  Socket bound_socket(int type, int port, int* actual) {
    Socket s = make_socket(AF_INET, type, 0);
#ifndef _WIN32
    int one = 1;
    ::setsockopt(s.get(), SOL_SOCKET, SO_REUSEADDR, reinterpret_cast<const char*>(&one), sizeof one);
#endif
    sockaddr_in a{};
    a.sin_family = AF_INET;
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    a.sin_port = htons(static_cast<uint16_t>(port));
    if (::bind(s.get(), reinterpret_cast<sockaddr*>(&a), sizeof a) != 0) throw_last("simulator bind");
    socklen_t l = sizeof a;
    ::getsockname(s.get(), reinterpret_cast<sockaddr*>(&a), &l);
    *actual = ntohs(a.sin_port);
    set_nonblocking(s.get(), true);
    return s;
  }

  void start() {
    std::lock_guard<std::mutex> lock(mu);
    if (running) return;
    ensure_init();
    listener = bound_socket(SOCK_STREAM, opt.ws_port, &ws_port);
    if (::listen(listener.get(), 16) != 0) throw_last("simulator listen");
    udp = bound_socket(SOCK_DGRAM, opt.udp_port, &udp_port);
    stopping = false;
    running = true;
    io = std::thread([this] { loop(); });
  }

  void stop() {
    {
      std::lock_guard<std::mutex> lock(mu);
      if (!running) return;
      stopping = true;
      wake.signal();
    }
    if (io.joinable()) io.join();
    std::lock_guard<std::mutex> lock(mu);
    conns.clear();
    listener.close();
    udp.close();
    rtsp.reset();
    uploads.clear();
    running = false;
    // Ports are meaningless once closed, but keep the last values readable.
  }
};

// ------------------------------------------------------------ PrinterSim

PrinterSim::PrinterSim(SimOptions options) : impl_(std::make_unique<Impl>(std::move(options))) {}
PrinterSim::~PrinterSim() { stop(); }

void PrinterSim::start() { impl_->start(); }
void PrinterSim::stop() { impl_->stop(); }
bool PrinterSim::running() const { std::lock_guard<std::mutex> l(impl_->mu); return impl_->running; }
int PrinterSim::ws_port() const { std::lock_guard<std::mutex> l(impl_->mu); return impl_->ws_port; }
int PrinterSim::udp_port() const { std::lock_guard<std::mutex> l(impl_->mu); return impl_->udp_port; }
std::string PrinterSim::host() const { return "127.0.0.1"; }
std::string PrinterSim::mainboard_id() const { return impl_->opt.mainboard_id; }
std::string PrinterSim::name() const { std::lock_guard<std::mutex> l(impl_->mu); return impl_->name; }

void PrinterSim::set_override(int cmd, const std::string& json, int times) {
  Json::parse(json);  // validate now; throws std::runtime_error
  std::lock_guard<std::mutex> l(impl_->mu);
  Override o;
  o.json = json;
  o.remaining = times < 0 ? -1 : times;
  if (times == 0) { impl_->overrides.erase(cmd); return; }
  impl_->overrides[cmd] = o;
}
void PrinterSim::clear_overrides() { std::lock_guard<std::mutex> l(impl_->mu); impl_->overrides.clear(); }

void PrinterSim::drop_connection() {
  std::lock_guard<std::mutex> l(impl_->mu);
  for (auto& c : impl_->conns) if (c->ws) c->kill = true;
  impl_->wake.signal();
}

void PrinterSim::set_status(const std::string& json_patch) {
  Json patch = Json::parse(json_patch);
  std::lock_guard<std::mutex> l(impl_->mu);
  merge_patch(impl_->status, patch);
  impl_->push_status();
}
void PrinterSim::set_attributes(const std::string& json_patch) {
  Json patch = Json::parse(json_patch);
  std::lock_guard<std::mutex> l(impl_->mu);
  merge_patch(impl_->attrs, patch);
  if (const Json* n = impl_->attrs.find("Name")) impl_->name = n->as_str();
  impl_->push_attributes();
}
std::string PrinterSim::status_json() const { std::lock_guard<std::mutex> l(impl_->mu); return impl_->status.dump(); }
std::string PrinterSim::attributes_json() const { std::lock_guard<std::mutex> l(impl_->mu); return impl_->attrs.dump(); }

std::vector<std::string> PrinterSim::received() const { std::lock_guard<std::mutex> l(impl_->mu); return impl_->requests; }
void PrinterSim::clear_received() { std::lock_guard<std::mutex> l(impl_->mu); impl_->requests.clear(); }
std::vector<std::string> PrinterSim::http_requests() const { std::lock_guard<std::mutex> l(impl_->mu); return impl_->http_log; }

void PrinterSim::add_file(const std::string& path, const std::string& data) {
  std::lock_guard<std::mutex> l(impl_->mu);
  impl_->files[collapse_slashes(path)] = data;
  impl_->update_remaining();
  impl_->push_attributes();
}
bool PrinterSim::remove_file(const std::string& path) {
  std::lock_guard<std::mutex> l(impl_->mu);
  bool ok = impl_->files.erase(collapse_slashes(path)) > 0;
  impl_->update_remaining();
  return ok;
}
std::vector<std::pair<std::string, uint64_t>> PrinterSim::files() const {
  std::lock_guard<std::mutex> l(impl_->mu);
  std::vector<std::pair<std::string, uint64_t>> v;
  for (const auto& kv : impl_->files) v.emplace_back(kv.first, kv.second.size());
  return v;
}
bool PrinterSim::get_file(const std::string& path, std::string* data) const {
  std::lock_guard<std::mutex> l(impl_->mu);
  auto it = impl_->files.find(collapse_slashes(path));
  if (it == impl_->files.end()) return false;
  *data = it->second;
  return true;
}
void PrinterSim::set_download_enabled(bool on) { std::lock_guard<std::mutex> l(impl_->mu); impl_->download_enabled = on; }

std::string PrinterSim::add_history(const std::string& task_name, int task_status, int error_reason, bool timelapse,
                                    bool thumbnail, int layers) {
  std::lock_guard<std::mutex> l(impl_->mu);
  return impl_->add_history_locked(task_name, task_status, error_reason, timelapse, thumbnail, layers);
}

void PrinterSim::set_tick_ms(int ms) { std::lock_guard<std::mutex> l(impl_->mu); impl_->tick_ms = std::max(1, ms); }
void PrinterSim::set_print_layers(int n) { std::lock_guard<std::mutex> l(impl_->mu); impl_->print_layers = std::max(1, n); }
void PrinterSim::set_rtsp_port(int port) { std::lock_guard<std::mutex> l(impl_->mu); impl_->rtsp_port_fixed = port; }
int PrinterSim::rtsp_port() const { std::lock_guard<std::mutex> l(impl_->mu); return impl_->rtsp_port_now(); }

SimStats PrinterSim::stats() const {
  std::lock_guard<std::mutex> l(impl_->mu);
  SimStats s = impl_->st;
  s.ws_open = 0;
  for (const auto& c : impl_->conns) if (c->ws && !c->kill) ++s.ws_open;
  return s;
}

}  // namespace voxelmill::net
