// FFmpeg loaded at run time (no FFmpeg headers or import libraries at build
// time).
//
// The libraries come from PySide6's own Qt Multimedia FFmpeg (7.1 in
// PySide6 6.8+; avcodec 61, avutil 59, swscale 8). Python finds their
// absolute paths (voxelmill.ffmpeg_locate) and passes them to ffmpeg_load;
// they are opened by absolute path only (dlopen / LoadLibraryExW), avutil
// first, then swresample (avcodec links it), avcodec and swscale. Nothing
// is ever unloaded: decoder threads may still hold function pointers.
//
// ABI: every call goes through a declared prototype that has been stable
// for many majors; structures are opaque except the AVFrame prefix (data,
// linesize, extended_data, width, height, nb_samples, format), unchanged
// since FFmpeg 1.x. Codec options are set through av_opt_set_int, never by
// field offset. The version gate (avcodec 60/61, avutil 58/59, swscale 7/8,
// i.e. FFmpeg 6.x and 7.x) disables video cleanly with a reason for
// anything else, so a future PySide6 cannot crash us.
//
// Platform-free header, safe to include next to pybind11.
#pragma once

#include <cstddef>
#include <cstdint>
#include <map>
#include <memory>
#include <string>

namespace voxelmill::video {

struct FfmpegStatus {
  bool available = false;
  bool attempted = false;
  std::string reason;                              // why it is unavailable
  std::map<std::string, std::string> versions;     // "avcodec" -> "61.19.101"
  std::map<std::string, std::string> paths;        // libraries actually opened
};

// Opens the libraries. `paths` keys: "avutil", "avcodec", "swscale"
// (required) and "swresample" (optional; loaded first when present so the
// platform loader finds it next to avcodec). Idempotent once it succeeded:
// later calls return the current status without reloading. A failed attempt
// can be retried with other paths.
FfmpegStatus ffmpeg_load(const std::map<std::string, std::string>& paths);
FfmpegStatus ffmpeg_status();

// One H.264 decoder plus a BGRA converter. Construct only after a
// successful ffmpeg_load (throws std::runtime_error otherwise). Not thread
// safe; one thread owns it.
class H264Decoder {
 public:
  H264Decoder();
  ~H264Decoder();
  H264Decoder(const H264Decoder&) = delete;
  H264Decoder& operator=(const H264Decoder&) = delete;

  // Feeds one Annex-B access unit. Returns 0 or a negative AVERROR (the
  // decoder recovers on its own; errors are counted by the caller).
  int send(const uint8_t* data, size_t len);
  // Fetches the next decoded picture; false when none is ready.
  bool receive();
  int width() const;
  int height() const;
  // Converts the picture from receive() to BGRA (B, G, R, A byte order, the
  // memory layout of QImage::Format_ARGB32 on little-endian machines).
  bool to_bgra(uint8_t* dst, int dst_stride);
  // AVDISCARD_NONREF while true: non-reference pictures are not decoded.
  void set_skip_nonref(bool on);
  bool skip_nonref() const { return skip_nonref_; }
  static std::string error_text(int code);

 private:
  struct Impl;
  std::unique_ptr<Impl> impl_;
  bool skip_nonref_ = false;
};

}  // namespace voxelmill::video
