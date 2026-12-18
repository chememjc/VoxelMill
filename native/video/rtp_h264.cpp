// RTP receive side for H.264: see rtp_h264.hpp.
#include "rtp_h264.hpp"

#include <algorithm>
#include <cmath>
#include <limits>

namespace voxelmill::video {

namespace {

uint16_t be16(const uint8_t* p) { return static_cast<uint16_t>((p[0] << 8) | p[1]); }
uint32_t be32(const uint8_t* p) {
  return (static_cast<uint32_t>(p[0]) << 24) | (static_cast<uint32_t>(p[1]) << 16) |
         (static_cast<uint32_t>(p[2]) << 8) | p[3];
}
void put16(std::string* s, uint32_t v) {
  s->push_back(static_cast<char>((v >> 8) & 0xFF));
  s->push_back(static_cast<char>(v & 0xFF));
}
void put32(std::string* s, uint32_t v) {
  put16(s, v >> 16);
  put16(s, v & 0xFFFF);
}

const char kStartCode[4] = {0, 0, 0, 1};

// A sequence jump this large is a new stream (server restart, loop reset),
// not loss or reordering; RFC 3550 A.1 uses the same order of magnitude.
const int kResyncGap = 3000;

}  // namespace

// ------------------------------------------------------------------ RTP

bool parse_rtp(const uint8_t* d, size_t len, RtpPacket* out) {
  if (len < 12) return false;
  out->version = d[0] >> 6;
  if (out->version != 2) return false;
  bool padding = (d[0] & 0x20) != 0;
  bool extension = (d[0] & 0x10) != 0;
  size_t cc = d[0] & 0x0F;
  out->marker = (d[1] & 0x80) != 0;
  out->payload_type = d[1] & 0x7F;
  out->seq = be16(d + 2);
  out->timestamp = be32(d + 4);
  out->ssrc = be32(d + 8);
  size_t off = 12 + 4 * cc;
  if (off > len) return false;
  if (extension) {
    if (off + 4 > len) return false;
    size_t words = be16(d + off + 2);
    off += 4 + 4 * words;
    if (off > len) return false;
  }
  size_t end = len;
  if (padding) {
    size_t pad = d[len - 1];
    if (pad == 0 || off + pad > end) return false;
    end -= pad;
  }
  out->payload.assign(reinterpret_cast<const char*>(d + off), end - off);
  return true;
}

std::string build_rtp(uint8_t pt, uint16_t seq, uint32_t ts, uint32_t ssrc, bool marker,
                      const std::string& payload) {
  std::string s;
  s.reserve(12 + payload.size());
  s.push_back(static_cast<char>(0x80));
  s.push_back(static_cast<char>((marker ? 0x80 : 0) | (pt & 0x7F)));
  put16(&s, seq);
  put32(&s, ts);
  put32(&s, ssrc);
  s += payload;
  return s;
}

// --------------------------------------------------------- jitter buffer

void JitterBuffer::reset() {
  started_ = false;
  held_.clear();
  base_ext_ = 0;
}

void JitterBuffer::push(RtpPacket p, double now_ms, std::vector<RtpPacket>* out) {
  ++stats_.received;
  if (!started_) {
    started_ = true;
    next_ = p.seq;
    base_ext_ = 1 << 20;
  }
  int d = seq_diff(p.seq, next_);
  if (d < -kResyncGap || d > kResyncGap) {
    // New stream: hand over what is queued, then restart at this packet.
    ++stats_.resyncs;
    release_ready(now_ms, true, out);
    held_.clear();
    next_ = p.seq;
    d = 0;
  } else if (d < 0) {
    ++stats_.late;
    return;
  }
  int64_t key = base_ext_ + d;
  if (held_.count(key)) {
    ++stats_.duplicates;
    return;
  }
  if (d == 0 && !held_.empty()) ++stats_.reordered;
  held_.emplace(key, Held{std::move(p), now_ms});
  release_ready(now_ms, false, out);
}

void JitterBuffer::poll(double now_ms, std::vector<RtpPacket>* out) { release_ready(now_ms, false, out); }

void JitterBuffer::flush(std::vector<RtpPacket>* out) { release_ready(0.0, true, out); }

double JitterBuffer::next_deadline_ms(double now_ms) const {
  if (held_.empty()) return -1.0;
  double oldest = std::numeric_limits<double>::infinity();
  for (const auto& kv : held_) oldest = std::min(oldest, kv.second.arrival_ms);
  return std::max(0.0, oldest + max_delay_ms_ - now_ms);
}

void JitterBuffer::release_ready(double now_ms, bool force, std::vector<RtpPacket>* out) {
  for (;;) {
    while (!held_.empty() && held_.begin()->first == base_ext_) {
      out->push_back(std::move(held_.begin()->second.pkt));
      held_.erase(held_.begin());
      ++stats_.released;
      ++base_ext_;
      ++next_;
    }
    if (held_.empty()) return;
    bool give_up = force || held_.size() >= depth_;
    if (!give_up) {
      double oldest = std::numeric_limits<double>::infinity();
      for (const auto& kv : held_) oldest = std::min(oldest, kv.second.arrival_ms);
      give_up = now_ms - oldest >= max_delay_ms_;
    }
    if (!give_up) return;
    int64_t first = held_.begin()->first;
    stats_.lost += static_cast<uint64_t>(first - base_ext_);
    next_ = static_cast<uint16_t>(next_ + (first - base_ext_));
    base_ext_ = first;
  }
}

// ------------------------------------------------------- depacketizer

static bool starts_with_start_code(const uint8_t* d, size_t n) {
  return (n >= 3 && d[0] == 0 && d[1] == 0 && d[2] == 1) ||
         (n >= 4 && d[0] == 0 && d[1] == 0 && d[2] == 0 && d[3] == 1);
}

// The Mars 5 Ultra's camera (firmware V1.4.3) does not follow RFC 6184: a
// single-NAL packet carries an Annex-B start code before the NAL, and an
// FU-A says NAL type 0 in its FU header while its payload is an Annex-B
// chunk with its own start code and real NAL header (65 IDR, 41 P). Such a
// payload is split on its start codes; the bogus rebuilt FU-A header (type 0)
// in front of it is dropped.
void H264Depacketizer::add_nal(const uint8_t* nal, size_t len) {
  if (len == 0) return;
  if (len > 1 && (nal[0] & 0x1F) == 0 && starts_with_start_code(nal + 1, len - 1)) {
    ++nal;
    --len;
  }
  if (starts_with_start_code(nal, len)) {
    ++stats_.annexb_payloads;
    for (const std::string& part : split_annexb(nal, len))
      add_one_nal(reinterpret_cast<const uint8_t*>(part.data()), part.size());
    return;
  }
  add_one_nal(nal, len);
}

void H264Depacketizer::add_one_nal(const uint8_t* nal, size_t len) {
  if (len == 0) return;
  uint8_t type = nal[0] & 0x1F;
  if (type == 7) {
    inband_sps_ = true;
    cur_.has_sps = true;
  } else if (type == 5) {
    cur_.keyframe = true;
  }
  cur_.data.append(kStartCode, 4);
  cur_.data.append(reinterpret_cast<const char*>(nal), len);
  ++stats_.nals;
}

// Keeps the received head of a fragmented NAL whose later fragments were
// lost: the decoder decodes the macroblocks it has and conceals the rest.
// Dropping the NAL instead would lose a whole IDR to one missing packet and
// leave the picture frozen until the next one (FFmpeg's own RTSP demuxer
// concatenates around the hole, which is worse: the bytes after the gap
// land at the wrong bit position).
void H264Depacketizer::salvage_fu() {
  if (!fu_active_) return;
  fu_active_ = false;
  cur_.damaged = true;
  if (fu_.size() > 1) {
    add_nal(reinterpret_cast<const uint8_t*>(fu_.data()), fu_.size());
    ++stats_.truncated_nals;
  }
  fu_.clear();
}

void H264Depacketizer::finish_unit(std::vector<AccessUnit>* out) {
  salvage_fu();   // the unit ended inside a fragmented NAL: its tail was lost
  in_unit_ = false;
  AccessUnit unit = std::move(cur_);
  cur_ = AccessUnit();
  if (unit.data.empty()) {
    // Every NAL of the unit was lost or dropped as an incomplete fragment.
    if (unit.damaged) ++stats_.lost_units;
    return;
  }
  if (!seen_idr_ && !unit.keyframe) {
    ++stats_.waiting_for_idr;
    return;
  }
  if (unit.keyframe && !unit.has_sps && !inband_sps_ && !sprop_.empty()) {
    std::string pre;
    for (const std::string& n : sprop_) {
      pre.append(kStartCode, 4);
      pre += n;
    }
    unit.data.insert(0, pre);
    ++stats_.sprop_inserted;
  }
  seen_idr_ = seen_idr_ || unit.keyframe;
  unit.timestamp = unit_ts_;
  ++stats_.access_units;
  out->push_back(std::move(unit));
}

void H264Depacketizer::flush(std::vector<AccessUnit>* out) {
  if (in_unit_) finish_unit(out);
}

void H264Depacketizer::push(const RtpPacket& p, std::vector<AccessUnit>* out) {
  ++stats_.packets;
  bool gap = have_last_seq_ && p.seq != static_cast<uint16_t>(last_seq_ + 1);
  have_last_seq_ = true;
  last_seq_ = p.seq;
  if (in_unit_ && p.timestamp != unit_ts_) finish_unit(out);
  if (gap) {
    // Lost packets belong to this unit or the one before; both are suspect.
    salvage_fu();
    cur_.damaged = true;
  }
  if (!in_unit_) {
    in_unit_ = true;
    unit_ts_ = p.timestamp;
  }
  const uint8_t* d = reinterpret_cast<const uint8_t*>(p.payload.data());
  size_t n = p.payload.size();
  if (n > 0) {
    uint8_t type = d[0] & 0x1F;
    if ((type >= 1 && type <= 23) || (type == 0 && starts_with_start_code(d, n))) {
      add_nal(d, n);
    } else if (type == 24) {
      ++stats_.stap_a;
      size_t off = 1;
      while (off + 2 <= n) {
        size_t sz = be16(d + off);
        off += 2;
        if (sz == 0 || off + sz > n) {
          cur_.damaged = true;
          break;
        }
        add_nal(d + off, sz);
        off += sz;
      }
    } else if (type == 28) {
      ++stats_.fu_a;
      if (n >= 2) {
        bool start = (d[1] & 0x80) != 0;
        bool end = (d[1] & 0x40) != 0;
        if (start) {
          salvage_fu();   // a start before the previous end: that end was lost
          fu_.push_back(static_cast<char>((d[0] & 0xE0) | (d[1] & 0x1F)));
          fu_.append(reinterpret_cast<const char*>(d + 2), n - 2);
          fu_active_ = true;
        } else if (fu_active_) {
          fu_.append(reinterpret_cast<const char*>(d + 2), n - 2);
        } else {
          ++stats_.dropped_fragments;
          cur_.damaged = true;
        }
        if (end && fu_active_) {
          fu_active_ = false;
          add_nal(reinterpret_cast<const uint8_t*>(fu_.data()), fu_.size());
          fu_.clear();
        }
      } else {
        cur_.damaged = true;
      }
    } else {
      ++stats_.unsupported;
    }
  }
  if (p.marker) finish_unit(out);
}

// ----------------------------------------------------------------- RTCP

void RtcpReceiver::on_rtp(const RtpPacket& p, double arrival_s) {
  if (!have_source_ || p.ssrc != source_ssrc_) {
    have_source_ = true;
    source_ssrc_ = p.ssrc;
    base_seq_ = p.seq;
    max_seq_ = p.seq;
    cycles_ = 0;
    received_ = 0;
    expected_prior_ = 0;
    received_prior_ = 0;
    have_transit_ = false;
    jitter_ = 0.0;
  } else {
    uint16_t udelta = static_cast<uint16_t>(p.seq - max_seq_);
    if (udelta < kResyncGap) {
      if (p.seq < max_seq_) cycles_ += 65536;
      max_seq_ = p.seq;
    } else if (udelta <= 65536 - 100) {
      // A jump: restart the counts at the new sequence.
      base_seq_ = p.seq;
      max_seq_ = p.seq;
      cycles_ = 0;
      received_ = 0;
      expected_prior_ = 0;
      received_prior_ = 0;
    }
  }
  ++received_;
  double arrival_ts = arrival_s * clock_rate_;
  double transit = arrival_ts - static_cast<double>(p.timestamp);
  if (have_transit_) {
    double dd = std::fabs(transit - transit_);
    // Timestamps wrap at 2^32 units (13 h at 90 kHz); ignore that step.
    if (dd < 4294967296.0 / 2) jitter_ += (dd - jitter_) / 16.0;
  }
  transit_ = transit;
  have_transit_ = true;
}

uint64_t RtcpReceiver::expected() const {
  if (!have_source_) return 0;
  return static_cast<uint64_t>(cycles_) + max_seq_ - base_seq_ + 1;
}

int64_t RtcpReceiver::cumulative_lost() const {
  return static_cast<int64_t>(expected()) - static_cast<int64_t>(received_);
}

bool RtcpReceiver::on_rtcp(const uint8_t* d, size_t len, double arrival_s) {
  bool bye = false;
  size_t off = 0;
  while (off + 4 <= len) {
    if ((d[off] >> 6) != 2) break;
    uint8_t pt = d[off + 1];
    size_t plen = (static_cast<size_t>(be16(d + off + 2)) + 1) * 4;
    if (off + plen > len) break;
    if (pt == 200 && plen >= 20) {
      uint32_t msw = be32(d + off + 8);
      uint32_t lsw = be32(d + off + 12);
      lsr_ = (msw << 16) | (lsw >> 16);
      lsr_arrival_s_ = arrival_s;
      ++sender_reports_;
    } else if (pt == 203) {
      bye = true;
    }
    off += plen;
  }
  return bye;
}

std::string RtcpReceiver::build_report(double now_s, const std::string& cname) {
  std::string s;
  int rc = have_source_ ? 1 : 0;
  s.push_back(static_cast<char>(0x80 | rc));
  s.push_back(static_cast<char>(201));
  put16(&s, rc ? 7 : 1);
  put32(&s, own_ssrc_);
  if (rc) {
    uint64_t exp = expected();
    uint64_t exp_int = exp - expected_prior_;
    uint64_t rec_int = received_ - received_prior_;
    expected_prior_ = exp;
    received_prior_ = received_;
    int64_t lost_int = static_cast<int64_t>(exp_int) - static_cast<int64_t>(rec_int);
    uint32_t fraction = (exp_int == 0 || lost_int <= 0)
                            ? 0
                            : static_cast<uint32_t>((static_cast<uint64_t>(lost_int) << 8) / exp_int);
    if (fraction > 255) fraction = 255;
    int64_t lost = cumulative_lost();
    if (lost > 0x7FFFFF) lost = 0x7FFFFF;
    if (lost < -0x800000) lost = -0x800000;
    put32(&s, source_ssrc_);
    put32(&s, (fraction << 24) | (static_cast<uint32_t>(lost) & 0xFFFFFF));
    put32(&s, cycles_ + max_seq_);
    put32(&s, static_cast<uint32_t>(jitter_));
    put32(&s, lsr_arrival_s_ >= 0 ? lsr_ : 0);
    uint32_t dlsr = 0;
    if (lsr_arrival_s_ >= 0 && now_s >= lsr_arrival_s_)
      dlsr = static_cast<uint32_t>((now_s - lsr_arrival_s_) * 65536.0);
    put32(&s, dlsr);
  }
  // SDES with one CNAME item; RFC 3550 6.1 requires it in every compound.
  std::string name = cname.substr(0, 255);
  std::string chunk;
  put32(&chunk, own_ssrc_);
  chunk.push_back(1);
  chunk.push_back(static_cast<char>(name.size()));
  chunk += name;
  chunk.push_back(0);
  while (chunk.size() % 4) chunk.push_back(0);
  s.push_back(static_cast<char>(0x81));
  s.push_back(static_cast<char>(202));
  put16(&s, static_cast<uint32_t>(chunk.size() / 4));
  s += chunk;
  return s;
}

// ------------------------------------------------------------- helpers

std::vector<std::string> split_annexb(const uint8_t* d, size_t len) {
  std::vector<std::string> nals;
  size_t i = 0;
  size_t start = std::string::npos;
  auto close = [&](size_t end) {
    if (start == std::string::npos) return;
    while (end > start && d[end - 1] == 0) --end;   // trailing_zero_8bits
    if (end > start) nals.emplace_back(reinterpret_cast<const char*>(d + start), end - start);
  };
  while (i + 3 <= len) {
    if (d[i] == 0 && d[i + 1] == 0 && d[i + 2] == 1) {
      close(i);
      i += 3;
      start = i;
    } else {
      ++i;
    }
  }
  close(len);
  return nals;
}

std::vector<std::vector<std::string>> group_access_units(const std::vector<std::string>& nals) {
  std::vector<std::vector<std::string>> units;
  std::vector<std::string> cur;
  bool has_slice = false;
  for (const std::string& n : nals) {
    if (n.empty()) continue;
    uint8_t type = static_cast<uint8_t>(n[0]) & 0x1F;
    bool slice = type >= 1 && type <= 5;
    bool boundary = false;
    if (has_slice) {
      if (type == 6 || type == 7 || type == 8 || type == 9) boundary = true;
      // first_mb_in_slice is ue(v); a leading 1 bit encodes 0.
      if (slice && n.size() > 1 && (static_cast<uint8_t>(n[1]) & 0x80)) boundary = true;
    }
    if (boundary) {
      units.push_back(std::move(cur));
      cur.clear();
      has_slice = false;
    }
    cur.push_back(n);
    has_slice = has_slice || slice;
  }
  if (!cur.empty()) units.push_back(std::move(cur));
  return units;
}

std::vector<std::string> packetize_nal(const std::string& nal, size_t max_payload) {
  std::vector<std::string> out;
  if (nal.empty()) return out;
  if (max_payload < 3) max_payload = 3;
  if (nal.size() <= max_payload) {
    out.push_back(nal);
    return out;
  }
  uint8_t hdr = static_cast<uint8_t>(nal[0]);
  char indicator = static_cast<char>((hdr & 0xE0) | 28);
  size_t chunk = max_payload - 2;
  size_t off = 1;
  while (off < nal.size()) {
    size_t n = std::min(chunk, nal.size() - off);
    uint8_t fu = hdr & 0x1F;
    if (off == 1) fu |= 0x80;
    if (off + n == nal.size()) fu |= 0x40;
    std::string p;
    p.reserve(n + 2);
    p.push_back(indicator);
    p.push_back(static_cast<char>(fu));
    p.append(nal, off, n);
    out.push_back(std::move(p));
    off += n;
  }
  return out;
}

std::string build_stap_a(const std::vector<std::string>& nals) {
  uint8_t f_nri = 0;
  for (const std::string& n : nals)
    if (!n.empty()) f_nri = static_cast<uint8_t>(std::max<int>(f_nri & 0x60, n[0] & 0x60) | (f_nri & 0x80) | (n[0] & 0x80));
  std::string s;
  s.push_back(static_cast<char>(f_nri | 24));
  for (const std::string& n : nals) {
    put16(&s, static_cast<uint32_t>(n.size()));
    s += n;
  }
  return s;
}

}  // namespace voxelmill::video
