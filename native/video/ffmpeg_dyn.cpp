// Run-time FFmpeg: see ffmpeg_dyn.hpp.
#ifdef _WIN32
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <dlfcn.h>
#endif

#include "ffmpeg_dyn.hpp"

#include <cerrno>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <stdexcept>
#include <vector>

namespace voxelmill::video {

namespace {

// ------------------------------------------------------------ prototypes
// Opaque FFmpeg types; only AVFrame's stable prefix is ever read.
struct AVCodec;
struct AVCodecContext;
struct AVPacket;
struct AVDictionary;
struct SwsContext;
struct SwsFilter;
struct AVFramePrefix {
  uint8_t* data[8];
  int linesize[8];
  uint8_t** extended_data;
  int width, height;
  int nb_samples;
  int format;
};

using fn_version = unsigned (*)();
using fn_frame_alloc = AVFramePrefix* (*)();
using fn_frame_free = void (*)(AVFramePrefix**);
using fn_frame_unref = void (*)(AVFramePrefix*);
using fn_malloc = void* (*)(size_t);
using fn_free = void (*)(void*);
using fn_get_pix_fmt = int (*)(const char*);
using fn_log_set_level = void (*)(int);
using fn_opt_set_int = int (*)(void*, const char*, int64_t, int);
using fn_opt_set = int (*)(void*, const char*, const char*, int);
using fn_strerror = int (*)(int, char*, size_t);
using fn_find_decoder_by_name = const AVCodec* (*)(const char*);
using fn_alloc_context3 = AVCodecContext* (*)(const AVCodec*);
using fn_open2 = int (*)(AVCodecContext*, const AVCodec*, AVDictionary**);
using fn_free_context = void (*)(AVCodecContext**);
using fn_packet_alloc = AVPacket* (*)();
using fn_packet_free = void (*)(AVPacket**);
using fn_packet_from_data = int (*)(AVPacket*, uint8_t*, int);
using fn_packet_unref = void (*)(AVPacket*);
using fn_send_packet = int (*)(AVCodecContext*, const AVPacket*);
using fn_receive_frame = int (*)(AVCodecContext*, AVFramePrefix*);
using fn_sws_get_cached = SwsContext* (*)(SwsContext*, int, int, int, int, int, int, int, SwsFilter*,
                                          SwsFilter*, const double*);
using fn_sws_scale = int (*)(SwsContext*, const uint8_t* const[], const int[], int, int, uint8_t* const[],
                             const int[]);
using fn_sws_free = void (*)(SwsContext*);

struct Api {
  fn_version avutil_version = nullptr, avcodec_version = nullptr, swscale_version = nullptr,
             swresample_version = nullptr;
  fn_frame_alloc av_frame_alloc = nullptr;
  fn_frame_free av_frame_free = nullptr;
  fn_frame_unref av_frame_unref = nullptr;
  fn_malloc av_malloc = nullptr;
  fn_free av_free = nullptr;
  fn_get_pix_fmt av_get_pix_fmt = nullptr;
  fn_log_set_level av_log_set_level = nullptr;
  fn_opt_set_int av_opt_set_int = nullptr;
  fn_opt_set av_opt_set = nullptr;
  fn_strerror av_strerror = nullptr;
  fn_find_decoder_by_name avcodec_find_decoder_by_name = nullptr;
  fn_alloc_context3 avcodec_alloc_context3 = nullptr;
  fn_open2 avcodec_open2 = nullptr;
  fn_free_context avcodec_free_context = nullptr;
  fn_packet_alloc av_packet_alloc = nullptr;
  fn_packet_free av_packet_free = nullptr;
  fn_packet_from_data av_packet_from_data = nullptr;
  fn_packet_unref av_packet_unref = nullptr;
  fn_send_packet avcodec_send_packet = nullptr;
  fn_receive_frame avcodec_receive_frame = nullptr;
  fn_sws_get_cached sws_getCachedContext = nullptr;
  fn_sws_scale sws_scale = nullptr;
  fn_sws_free sws_freeContext = nullptr;
  int pix_bgra = -1;
};

// Public FFmpeg constants that are part of the API contract.
const int kAvDiscardDefault = 0;
const int kAvDiscardNonRef = 8;
const int kAvLogQuiet = -8;
const int kSwsBilinear = 2;
const int kInputPadding = 64;   // AV_INPUT_BUFFER_PADDING_SIZE (FFmpeg 4+)
const int kAverrorEof = -static_cast<int>('E' | ('O' << 8) | ('F' << 16) | (' ' << 24));
const int kAverrorEagain = -EAGAIN;

std::mutex g_mu;
Api g_api;
FfmpegStatus g_status;

using Handle = void*;

std::string load_error() {
#ifdef _WIN32
  DWORD code = GetLastError();
  char buf[512] = {0};
  DWORD n = FormatMessageA(FORMAT_MESSAGE_FROM_SYSTEM | FORMAT_MESSAGE_IGNORE_INSERTS, nullptr, code, 0, buf,
                           sizeof(buf), nullptr);
  while (n > 0 && (buf[n - 1] == '\n' || buf[n - 1] == '\r' || buf[n - 1] == ' ')) buf[--n] = 0;
  return "error " + std::to_string(code) + (n ? ": " + std::string(buf) : "");
#else
  const char* e = dlerror();
  return e ? e : "unknown error";
#endif
}

Handle open_library(const std::string& path, std::string* why) {
#ifdef _WIN32
  // LOAD_WITH_ALTERED_SEARCH_PATH needs backslashes, not forward slashes.
  std::string native = path;
  for (char& ch : native)
    if (ch == '/') ch = '\\';
  int n = MultiByteToWideChar(CP_UTF8, 0, native.c_str(), -1, nullptr, 0);
  std::wstring w(n > 0 ? n : 0, L'\0');
  if (n > 0) MultiByteToWideChar(CP_UTF8, 0, native.c_str(), -1, &w[0], n);
  // The altered search path lets a DLL find its siblings in its own folder.
  HMODULE h = LoadLibraryExW(w.c_str(), nullptr, LOAD_WITH_ALTERED_SEARCH_PATH);
  if (!h) *why = load_error();
  return reinterpret_cast<Handle>(h);
#else
  // RTLD_LAZY, as Qt's own plugin loader does: PySide6's Linux libavutil
  // leaves RAND_bytes (OpenSSL) and the VA-API functions undefined behind
  // "libQt6FFmpegStub-*" libraries that define only the symbol versions.
  // RTLD_NOW fails with "undefined symbol: RAND_bytes"; lazily they are
  // never bound because software H.264 decoding never calls them.
  Handle h = dlopen(path.c_str(), RTLD_LAZY | RTLD_LOCAL);
  if (!h) *why = load_error();
  return h;
#endif
}

void* find_symbol(Handle h, const char* name) {
#ifdef _WIN32
  return reinterpret_cast<void*>(GetProcAddress(reinterpret_cast<HMODULE>(h), name));
#else
  return dlsym(h, name);
#endif
}

bool is_absolute(const std::string& p) {
#ifdef _WIN32
  return p.size() > 2 && ((p[1] == ':' && (p[2] == '\\' || p[2] == '/')) || (p[0] == '\\' && p[1] == '\\'));
#else
  return !p.empty() && p[0] == '/';
#endif
}

std::string version_text(unsigned v) {
  return std::to_string(v >> 16) + "." + std::to_string((v >> 8) & 0xFF) + "." + std::to_string(v & 0xFF);
}

template <class F>
bool bind(Handle h, const char* name, F* out, std::string* missing) {
  *out = reinterpret_cast<F>(find_symbol(h, name));
  if (!*out && missing->empty()) *missing = name;
  return *out != nullptr;
}

// Loads under g_mu. Fills g_api only when everything checks out.
FfmpegStatus try_load(const std::map<std::string, std::string>& paths) {
  FfmpegStatus st;
  st.attempted = true;
  auto path_of = [&](const char* key) -> std::string {
    auto it = paths.find(key);
    return it == paths.end() ? std::string() : it->second;
  };
  for (const char* key : {"avutil", "avcodec", "swscale"}) {
    std::string p = path_of(key);
    if (p.empty()) {
      st.reason = std::string("no path for ") + key;
      return st;
    }
    if (!is_absolute(p)) {
      st.reason = std::string("path for ") + key + " is not absolute: " + p;
      return st;
    }
  }
  std::map<std::string, Handle> handles;
  for (const char* key : {"avutil", "swresample", "avcodec", "swscale"}) {
    std::string p = path_of(key);
    if (p.empty()) continue;   // only swresample may be absent here
    if (!is_absolute(p)) {
      st.reason = std::string("path for ") + key + " is not absolute: " + p;
      return st;
    }
    std::string why;
    Handle h = open_library(p, &why);
    if (!h) {
      st.reason = std::string("cannot load ") + key + " (" + p + "): " + why;
      return st;
    }
    handles[key] = h;
    st.paths[key] = p;
  }
  Api a;
  std::string missing;
  Handle u = handles["avutil"], c = handles["avcodec"], s = handles["swscale"];
  bind(u, "avutil_version", &a.avutil_version, &missing);
  bind(c, "avcodec_version", &a.avcodec_version, &missing);
  bind(s, "swscale_version", &a.swscale_version, &missing);
  if (!missing.empty()) {
    st.reason = "symbol " + missing + " not found";
    return st;
  }
  if (handles.count("swresample")) {
    std::string ignore;
    bind(handles["swresample"], "swresample_version", &a.swresample_version, &ignore);
  }
  unsigned vu = a.avutil_version(), vc = a.avcodec_version(), vs = a.swscale_version();
  st.versions["avutil"] = version_text(vu);
  st.versions["avcodec"] = version_text(vc);
  st.versions["swscale"] = version_text(vs);
  if (a.swresample_version) st.versions["swresample"] = version_text(a.swresample_version());
  unsigned mu = vu >> 16, mc = vc >> 16, ms = vs >> 16;
  // FFmpeg 6.x to 9.x (PySide6 6.8-6.11 ship 7.1, 6.12 ships 9.0). Every
  // symbol bound below exists in all of them and AVFrame's prefix is unchanged.
  if (!(mc >= 60 && mc <= 63 && mu >= 58 && mu <= 61 && ms >= 7 && ms <= 10)) {
    st.reason = "unsupported FFmpeg version (avcodec " + st.versions["avcodec"] + ", avutil " +
                st.versions["avutil"] + ", swscale " + st.versions["swscale"] +
                "); supported: avcodec 60-63, avutil 58-61, swscale 7-10";
    return st;
  }
  bind(u, "av_frame_alloc", &a.av_frame_alloc, &missing);
  bind(u, "av_frame_free", &a.av_frame_free, &missing);
  bind(u, "av_frame_unref", &a.av_frame_unref, &missing);
  bind(u, "av_malloc", &a.av_malloc, &missing);
  bind(u, "av_free", &a.av_free, &missing);
  bind(u, "av_get_pix_fmt", &a.av_get_pix_fmt, &missing);
  bind(u, "av_log_set_level", &a.av_log_set_level, &missing);
  bind(u, "av_opt_set_int", &a.av_opt_set_int, &missing);
  bind(u, "av_opt_set", &a.av_opt_set, &missing);
  bind(u, "av_strerror", &a.av_strerror, &missing);
  bind(c, "avcodec_find_decoder_by_name", &a.avcodec_find_decoder_by_name, &missing);
  bind(c, "avcodec_alloc_context3", &a.avcodec_alloc_context3, &missing);
  bind(c, "avcodec_open2", &a.avcodec_open2, &missing);
  bind(c, "avcodec_free_context", &a.avcodec_free_context, &missing);
  bind(c, "av_packet_alloc", &a.av_packet_alloc, &missing);
  bind(c, "av_packet_free", &a.av_packet_free, &missing);
  bind(c, "av_packet_from_data", &a.av_packet_from_data, &missing);
  bind(c, "av_packet_unref", &a.av_packet_unref, &missing);
  bind(c, "avcodec_send_packet", &a.avcodec_send_packet, &missing);
  bind(c, "avcodec_receive_frame", &a.avcodec_receive_frame, &missing);
  bind(s, "sws_getCachedContext", &a.sws_getCachedContext, &missing);
  bind(s, "sws_scale", &a.sws_scale, &missing);
  bind(s, "sws_freeContext", &a.sws_freeContext, &missing);
  if (!missing.empty()) {
    st.reason = "symbol " + missing + " not found";
    return st;
  }
  a.pix_bgra = a.av_get_pix_fmt("bgra");
  if (a.pix_bgra < 0) {
    st.reason = "pixel format bgra unknown to this avutil";
    return st;
  }
  if (!a.avcodec_find_decoder_by_name("h264")) {
    st.reason = "this avcodec has no h264 decoder";
    return st;
  }
  // FFmpeg logs every concealed loss to stderr; keep it quiet unless asked.
  // (The level is process-wide; Qt Multimedia shares these libraries.)
  const char* env = std::getenv("VOXELMILL_FFMPEG_LOG");
  a.av_log_set_level(env && *env ? std::atoi(env) : kAvLogQuiet);
  g_api = a;
  st.available = true;
  return st;
}

}  // namespace

FfmpegStatus ffmpeg_load(const std::map<std::string, std::string>& paths) {
  std::lock_guard<std::mutex> lock(g_mu);
  if (g_status.available) return g_status;
  g_status = try_load(paths);
  return g_status;
}

FfmpegStatus ffmpeg_status() {
  std::lock_guard<std::mutex> lock(g_mu);
  FfmpegStatus st = g_status;
  if (!st.attempted) st.reason = "FFmpeg not loaded yet (call ffmpeg_load)";
  return st;
}

// --------------------------------------------------------------- decoder

struct H264Decoder::Impl {
  Api api;
  AVCodecContext* ctx = nullptr;
  AVPacket* pkt = nullptr;
  AVFramePrefix* frame = nullptr;
  SwsContext* sws = nullptr;
  bool have_frame = false;
};

H264Decoder::H264Decoder() : impl_(new Impl) {
  {
    std::lock_guard<std::mutex> lock(g_mu);
    if (!g_status.available)
      throw std::runtime_error("FFmpeg is not available: " +
                               (g_status.reason.empty() ? std::string("not loaded") : g_status.reason));
    impl_->api = g_api;
  }
  Api& a = impl_->api;
  const AVCodec* codec = a.avcodec_find_decoder_by_name("h264");
  impl_->ctx = a.avcodec_alloc_context3(codec);
  impl_->pkt = a.av_packet_alloc();
  impl_->frame = a.av_frame_alloc();
  if (!impl_->ctx || !impl_->pkt || !impl_->frame) throw std::runtime_error("FFmpeg allocation failed");
  // One thread and low delay: a camera view wants the newest picture now,
  // not frame-threaded throughput. output_corrupt: after a lost packet the
  // H.264 decoder otherwise withholds every picture until the next IDR
  // (seconds of frozen video); concealed pictures are the better view.
  // "+" adds to the default flags instead of replacing them.
  a.av_opt_set_int(impl_->ctx, "threads", 1, 0);
  a.av_opt_set(impl_->ctx, "flags", "+low_delay+output_corrupt", 0);
  int rc = a.avcodec_open2(impl_->ctx, codec, nullptr);
  if (rc < 0) throw std::runtime_error("avcodec_open2 failed: " + error_text(rc));
}

H264Decoder::~H264Decoder() {
  Api& a = impl_->api;
  if (impl_->sws) a.sws_freeContext(impl_->sws);
  if (impl_->frame) a.av_frame_free(&impl_->frame);
  if (impl_->pkt) a.av_packet_free(&impl_->pkt);
  if (impl_->ctx) a.avcodec_free_context(&impl_->ctx);
}

std::string H264Decoder::error_text(int code) {
  Api a;
  {
    std::lock_guard<std::mutex> lock(g_mu);
    a = g_api;
  }
  char buf[128] = {0};
  if (a.av_strerror && a.av_strerror(code, buf, sizeof(buf)) == 0) return buf;
  return "error " + std::to_string(code);
}

int H264Decoder::send(const uint8_t* data, size_t len) {
  Api& a = impl_->api;
  if (len == 0 || len > (1u << 28)) return 0;
  uint8_t* buf = static_cast<uint8_t*>(a.av_malloc(len + kInputPadding));
  if (!buf) return -ENOMEM;
  std::memcpy(buf, data, len);
  std::memset(buf + len, 0, kInputPadding);
  int rc = a.av_packet_from_data(impl_->pkt, buf, static_cast<int>(len));
  if (rc < 0) {
    a.av_free(buf);
    return rc;
  }
  rc = a.avcodec_send_packet(impl_->ctx, impl_->pkt);
  a.av_packet_unref(impl_->pkt);
  if (rc == kAverrorEagain) {
    // Output is pending; the caller drains receive() first. Dropping this
    // unit is the low-latency choice and the decoder conceals it.
    return rc;
  }
  return rc;
}

bool H264Decoder::receive() {
  Api& a = impl_->api;
  if (impl_->have_frame) {
    a.av_frame_unref(impl_->frame);
    impl_->have_frame = false;
  }
  int rc = a.avcodec_receive_frame(impl_->ctx, impl_->frame);
  if (rc < 0) return false;   // EAGAIN, EOF or a decode error
  (void)kAverrorEof;
  impl_->have_frame = impl_->frame->width > 0 && impl_->frame->height > 0;
  return impl_->have_frame;
}

int H264Decoder::width() const { return impl_->have_frame ? impl_->frame->width : 0; }
int H264Decoder::height() const { return impl_->have_frame ? impl_->frame->height : 0; }

bool H264Decoder::to_bgra(uint8_t* dst, int dst_stride) {
  if (!impl_->have_frame) return false;
  Api& a = impl_->api;
  AVFramePrefix* f = impl_->frame;
  impl_->sws = a.sws_getCachedContext(impl_->sws, f->width, f->height, f->format, f->width, f->height,
                                      a.pix_bgra, kSwsBilinear, nullptr, nullptr, nullptr);
  if (!impl_->sws) return false;
  uint8_t* dsts[4] = {dst, nullptr, nullptr, nullptr};
  int strides[4] = {dst_stride, 0, 0, 0};
  int rows = a.sws_scale(impl_->sws, f->data, f->linesize, 0, f->height, dsts, strides);
  return rows == f->height;
}

void H264Decoder::set_skip_nonref(bool on) {
  if (on == skip_nonref_) return;
  skip_nonref_ = on;
  impl_->api.av_opt_set_int(impl_->ctx, "skip_frame", on ? kAvDiscardNonRef : kAvDiscardDefault, 0);
}

}  // namespace voxelmill::video
