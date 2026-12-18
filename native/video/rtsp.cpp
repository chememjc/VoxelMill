// RTSP text handling: see rtsp.hpp.
#include "rtsp.hpp"

#include "../net/net_hash.hpp"

#include <algorithm>
#include <cstdlib>
#include <stdexcept>

namespace voxelmill::video {

namespace {

const size_t kMaxHeaderBytes = 64 * 1024;
const size_t kMaxBodyBytes = 1 << 20;

bool starts_with_ci(const std::string& s, const std::string& prefix) {
  if (s.size() < prefix.size()) return false;
  return ascii_lower(s.substr(0, prefix.size())) == ascii_lower(prefix);
}

std::vector<std::string> split(const std::string& s, char sep) {
  std::vector<std::string> out;
  size_t start = 0;
  for (;;) {
    size_t p = s.find(sep, start);
    out.push_back(s.substr(start, p == std::string::npos ? std::string::npos : p - start));
    if (p == std::string::npos) break;
    start = p + 1;
  }
  return out;
}

int to_int(const std::string& s, int fallback) {
  std::string t = trim(s);
  if (t.empty()) return fallback;
  char* end = nullptr;
  long v = std::strtol(t.c_str(), &end, 10);
  if (end == t.c_str()) return fallback;
  return static_cast<int>(v);
}

// "a-b" -> (a, b); "a" -> (a, a + 1).
void port_pair(const std::string& v, int* a, int* b) {
  size_t dash = v.find('-');
  *a = to_int(v.substr(0, dash), 0);
  *b = dash == std::string::npos ? (*a ? *a + 1 : 0) : to_int(v.substr(dash + 1), 0);
}

}  // namespace

std::string ascii_lower(std::string s) {
  for (char& c : s)
    if (c >= 'A' && c <= 'Z') c = static_cast<char>(c - 'A' + 'a');
  return s;
}

std::string trim(const std::string& s) {
  size_t a = s.find_first_not_of(" \t\r\n");
  if (a == std::string::npos) return "";
  size_t b = s.find_last_not_of(" \t\r\n");
  return s.substr(a, b - a + 1);
}

// ------------------------------------------------------------------ URL

bool parse_rtsp_url(const std::string& text, RtspUrl* out, std::string* error) {
  std::string t = trim(text);
  if (!starts_with_ci(t, "rtsp://")) {
    *error = "not an rtsp:// URL";
    return false;
  }
  std::string rest = t.substr(7);
  size_t slash = rest.find('/');
  std::string authority = rest.substr(0, slash);
  out->path = slash == std::string::npos ? "/" : rest.substr(slash);
  size_t at = authority.rfind('@');
  out->user.clear();
  out->password.clear();
  if (at != std::string::npos) {
    std::string cred = authority.substr(0, at);
    authority = authority.substr(at + 1);
    size_t colon = cred.find(':');
    out->user = cred.substr(0, colon);
    if (colon != std::string::npos) out->password = cred.substr(colon + 1);
  }
  std::string port_text;
  if (!authority.empty() && authority[0] == '[') {
    size_t close = authority.find(']');
    if (close == std::string::npos) {
      *error = "unterminated IPv6 host";
      return false;
    }
    out->host = authority.substr(1, close - 1);
    if (close + 1 < authority.size() && authority[close + 1] == ':') port_text = authority.substr(close + 2);
  } else {
    size_t colon = authority.rfind(':');
    out->host = authority.substr(0, colon);
    if (colon != std::string::npos) port_text = authority.substr(colon + 1);
  }
  if (out->host.empty()) {
    *error = "no host in URL";
    return false;
  }
  out->port = 554;
  if (!port_text.empty()) {
    int p = to_int(port_text, -1);
    if (p <= 0 || p > 65535 || port_text.find_first_not_of("0123456789") != std::string::npos) {
      *error = "bad port in URL";
      return false;
    }
    out->port = p;
  }
  bool v6 = out->host.find(':') != std::string::npos;
  std::string host = v6 ? "[" + out->host + "]" : out->host;
  out->url = "rtsp://" + host + (port_text.empty() ? "" : ":" + std::to_string(out->port)) + out->path;
  return true;
}

// ------------------------------------------------------------------ SDP

std::string resolve_control(const std::string& base, const std::string& control) {
  std::string c = trim(control);
  if (c.empty() || c == "*") return base;
  if (starts_with_ci(c, "rtsp://") || starts_with_ci(c, "rtsps://")) return c;
  std::string b = base;
  // A query on the base would end up in the middle of the result.
  size_t q = b.find('?');
  if (q != std::string::npos) b = b.substr(0, q);
  if (!b.empty() && b.back() == '/') b.pop_back();
  if (c[0] == '/') c = c.substr(1);
  return b + "/" + c;
}

SdpInfo parse_sdp(const std::string& text, const std::string& base_url) {
  SdpInfo first_video;   // fallback when no H264 section exists
  SdpInfo cur;
  SdpInfo chosen;
  bool have_chosen = false, have_first = false;
  bool in_media = false, media_is_video = false;
  std::string session_control;
  auto close_media = [&]() {
    if (!in_media || !media_is_video) return;
    if (!have_first) {
      first_video = cur;
      have_first = true;
    }
    if (!have_chosen && ascii_lower(cur.encoding) == "h264") {
      chosen = cur;
      have_chosen = true;
    }
  };
  for (std::string line : split(text, '\n')) {
    if (!line.empty() && line.back() == '\r') line.pop_back();
    if (line.size() < 2 || line[1] != '=') continue;
    char type = line[0];
    std::string v = line.substr(2);
    if (type == 'm') {
      close_media();
      in_media = true;
      cur = SdpInfo();
      std::vector<std::string> f = split(v, ' ');
      media_is_video = !f.empty() && f[0] == "video";
      cur.has_video = media_is_video;
      if (f.size() >= 4) cur.payload_type = to_int(f[3], -1);
      continue;
    }
    if (type != 'a') continue;
    size_t colon = v.find(':');
    std::string name = ascii_lower(v.substr(0, colon));
    std::string value = colon == std::string::npos ? "" : v.substr(colon + 1);
    if (!in_media) {
      if (name == "control") session_control = trim(value);
      continue;
    }
    if (name == "control") {
      cur.control = trim(value);
    } else if (name == "rtpmap") {
      // "96 H264/90000"
      size_t sp = value.find(' ');
      int pt = to_int(value.substr(0, sp), -1);
      if (pt == cur.payload_type && sp != std::string::npos) {
        std::vector<std::string> enc = split(trim(value.substr(sp + 1)), '/');
        cur.encoding = enc[0];
        if (enc.size() > 1) cur.clock_rate = to_int(enc[1], 90000);
      }
    } else if (name == "fmtp") {
      size_t sp = value.find(' ');
      int pt = to_int(value.substr(0, sp), -1);
      if (pt != cur.payload_type || sp == std::string::npos) continue;
      for (const std::string& param : split(value.substr(sp + 1), ';')) {
        size_t eq = param.find('=');
        std::string k = ascii_lower(trim(param.substr(0, eq)));
        std::string pv = eq == std::string::npos ? "" : trim(param.substr(eq + 1));
        if (k == "packetization-mode") {
          cur.packetization_mode = to_int(pv, 0);
        } else if (k == "profile-level-id") {
          cur.profile_level_id = pv;
        } else if (k == "sprop-parameter-sets") {
          cur.sprop_text = pv;
          cur.sprop.clear();
          for (const std::string& b64 : split(pv, ',')) {
            std::string nal;
            if (!trim(b64).empty() && voxelmill::net::base64_decode(trim(b64), &nal) && !nal.empty())
              cur.sprop.push_back(nal);
          }
        }
      }
    } else if (name == "framerate") {
      cur.framerate = std::atof(trim(value).c_str());
    } else if (name == "x-dimensions") {
      std::vector<std::string> wh = split(value, ',');
      if (wh.size() == 2) {
        cur.width = to_int(wh[0], 0);
        cur.height = to_int(wh[1], 0);
      }
    } else if (name == "cliprect") {
      std::vector<std::string> r = split(value, ',');
      if (r.size() == 4) {
        cur.height = to_int(r[2], 0) - to_int(r[0], 0);
        cur.width = to_int(r[3], 0) - to_int(r[1], 0);
      }
    }
  }
  close_media();
  SdpInfo out = have_chosen ? chosen : (have_first ? first_video : SdpInfo());
  out.session_control = session_control;
  std::string base = base_url;
  // A session-level absolute control replaces the base (RFC 2326 C.1.1).
  if (starts_with_ci(session_control, "rtsp://")) base = session_control;
  if (out.has_video) out.control_url = resolve_control(base, out.control);
  return out;
}

// ------------------------------------------------------- header values

TransportInfo parse_transport(const std::string& value) {
  TransportInfo t;
  // Several alternatives may be listed; the first one is the answer.
  std::string first = split(value, ',')[0];
  std::vector<std::string> parts = split(first, ';');
  for (size_t i = 0; i < parts.size(); ++i) {
    std::string p = trim(parts[i]);
    std::string lower = ascii_lower(p);
    if (i == 0) {
      if (lower.find("/tcp") != std::string::npos) t.tcp = true;
      continue;
    }
    size_t eq = p.find('=');
    std::string k = ascii_lower(trim(p.substr(0, eq)));
    std::string v = eq == std::string::npos ? "" : trim(p.substr(eq + 1));
    if (k == "multicast") t.multicast = true;
    else if (k == "interleaved") t.tcp = true;
    else if (k == "client_port") port_pair(v, &t.client_rtp, &t.client_rtcp);
    else if (k == "server_port") port_pair(v, &t.server_rtp, &t.server_rtcp);
    else if (k == "source") t.source = v;
    else if (k == "ssrc" && !v.empty()) {
      t.has_ssrc = true;
      t.ssrc = static_cast<uint32_t>(std::strtoul(v.c_str(), nullptr, 16));
    }
  }
  return t;
}

SessionInfo parse_session(const std::string& value) {
  SessionInfo s;
  std::vector<std::string> parts = split(value, ';');
  s.id = trim(parts[0]);
  for (size_t i = 1; i < parts.size(); ++i) {
    std::string p = trim(parts[i]);
    if (starts_with_ci(p, "timeout=")) {
      int t = to_int(p.substr(8), 60);
      if (t > 0) s.timeout = t;
    }
  }
  return s;
}

// -------------------------------------------------------------- parser

std::string RtspMessage::header(const std::string& lower_name) const {
  for (const auto& kv : headers)
    if (kv.first == lower_name) return kv.second;
  return "";
}

bool RtspMessage::has_header(const std::string& lower_name) const {
  for (const auto& kv : headers)
    if (kv.first == lower_name) return true;
  return false;
}

bool RtspParser::next(RtspMessage* out) {
  for (;;) {
    // Skip interleaved binary frames and stray blank lines between messages.
    while (!buf_.empty() && (buf_[0] == '\r' || buf_[0] == '\n')) buf_.erase(0, 1);
    if (buf_.empty()) return false;
    if (buf_[0] == '$') {
      if (buf_.size() < 4) return false;
      size_t len = (static_cast<uint8_t>(buf_[2]) << 8) | static_cast<uint8_t>(buf_[3]);
      if (buf_.size() < 4 + len) return false;
      buf_.erase(0, 4 + len);
      ++interleaved_;
      continue;
    }
    break;
  }
  size_t end = buf_.find("\r\n\r\n");
  size_t sep = 4;
  if (end == std::string::npos) {
    end = buf_.find("\n\n");
    sep = 2;
  }
  if (end == std::string::npos) {
    if (buf_.size() > kMaxHeaderBytes) throw std::runtime_error("RTSP header too large");
    return false;
  }
  std::string head = buf_.substr(0, end);
  RtspMessage m;
  std::vector<std::string> lines = split(head, '\n');
  for (std::string& l : lines)
    if (!l.empty() && l.back() == '\r') l.pop_back();
  const std::string& first = lines[0];
  if (starts_with_ci(first, "RTSP/")) {
    m.response = true;
    size_t a = first.find(' ');
    if (a == std::string::npos) throw std::runtime_error("bad RTSP status line: " + first);
    size_t b = first.find(' ', a + 1);
    m.status = to_int(first.substr(a + 1, b == std::string::npos ? std::string::npos : b - a - 1), 0);
    m.reason = b == std::string::npos ? "" : first.substr(b + 1);
    if (m.status < 100 || m.status > 999) throw std::runtime_error("bad RTSP status line: " + first);
  } else {
    std::vector<std::string> f = split(first, ' ');
    if (f.size() < 3 || !starts_with_ci(f[2], "RTSP/")) throw std::runtime_error("bad RTSP request line: " + first);
    m.method = f[0];
    m.uri = f[1];
  }
  for (size_t i = 1; i < lines.size(); ++i) {
    const std::string& l = lines[i];
    size_t colon = l.find(':');
    if (colon == std::string::npos) continue;
    m.headers.emplace_back(ascii_lower(trim(l.substr(0, colon))), trim(l.substr(colon + 1)));
  }
  size_t body_len = 0;
  std::string cl = m.header("content-length");
  if (!cl.empty()) {
    long v = std::strtol(cl.c_str(), nullptr, 10);
    if (v < 0 || static_cast<size_t>(v) > kMaxBodyBytes) throw std::runtime_error("bad RTSP Content-Length");
    body_len = static_cast<size_t>(v);
  }
  size_t total = end + sep + body_len;
  if (buf_.size() < total) return false;
  m.body = buf_.substr(end + sep, body_len);
  buf_.erase(0, total);
  *out = std::move(m);
  return true;
}

}  // namespace voxelmill::video
