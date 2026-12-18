// Per-layer support-into-model intrusion runs for the intrusion audit
// (src/voxelmill/intrusion.py).
//
// A support may touch the model only inside the zone of its own contact or
// model anchor (tip_zone.py). On one layer the audit therefore wants the
// pixels where the model AND the supports are both material, minus every
// zone's disk at that height. Zones are spheres, so the disk of a zone of
// radius r centred dz below or above the layer has radius sqrt(r^2 - dz^2).
//
// The result is a row run set (half-open [start, end) column intervals,
// `row_offsets` with height + 1 entries), the format of native/runs.cpp, so
// the caller labels components with the existing `run_ccl` and merges them
// across layers with `run_pairs`.
//
// A zone excuses only its own support. Each zone may carry the capsules of
// its own support elements (its tip or connector and the edges one joint
// away, as (a, b, radius)); inside the zone's disk a pixel is excused only
// when its centre, at the layer's z, lies within one of them. So a pillar
// of another support that passes through a contact zone is still an
// intrusion. A zone given no capsules excuses everything in its disk.
//
// Pixels are judged at their centres, like the rasterizer: a pixel is
// excused when its centre lies inside (or on) a disk. Masks are read as
// `value != 0` so antialiased coverage counts as material wherever any of it
// is set. Both masks may be row-strided views (a crop of a larger raster) as
// long as their columns are contiguous.
#include <pybind11/pybind11.h>
#include <pybind11/numpy.h>
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <limits>
#include <stdexcept>
#include <string>
#include <vector>

namespace py = pybind11;
namespace {

using I32 = py::array_t<int32_t, py::array::c_style>;

struct Sphere {
 double x, y, z, r;
 int64_t first, last;  // own capsules [first, last)
};

struct Capsule {
 double ax, ay, az, bx, by, bz, r;
};

struct Excluded {
 int32_t row, lo, hi;  // columns [lo, hi) of one row
 int32_t zone;         // index into spheres_
 bool operator<(const Excluded &o) const {
  return row != o.row ? row < o.row : (lo != o.lo ? lo < o.lo : zone < o.zone);
 }
};

inline bool inside_capsule(const Capsule &c, double x, double y, double z) {
 const double dx = c.bx - c.ax, dy = c.by - c.ay, dz = c.bz - c.az;
 const double px = x - c.ax, py = y - c.ay, pz = z - c.az;
 const double length2 = dx * dx + dy * dy + dz * dz;
 double t = 0.0;
 if (length2 > 1e-18) t = std::min(1.0, std::max(0.0, (px * dx + py * dy + pz * dz) / length2));
 const double qx = px - dx * t, qy = py - dy * t, qz = pz - dz * t;
 return qx * qx + qy * qy + qz * qz <= c.r * c.r;
}

struct Mask {
 const uint8_t *base;
 int64_t h, w, stride;
};

Mask open_mask(const py::array &mask, const char *name) {
 auto info = mask.request();
 if (info.ndim != 2) throw std::invalid_argument(std::string(name) + " must be two dimensional");
 const char kind = mask.dtype().kind();
 if (info.itemsize != 1 || (kind != 'b' && kind != 'u' && kind != 'i'))
  throw std::invalid_argument(std::string(name) + " must be a one-byte boolean or integer dtype");
 const int64_t h = info.shape[0], w = info.shape[1];
 if (h && w && (info.strides[1] != 1 || info.strides[0] < w))
  throw std::invalid_argument(std::string(name) + " must have contiguous columns and nonoverlapping rows");
 if (w > std::numeric_limits<int32_t>::max() || h > std::numeric_limits<int32_t>::max())
  throw std::invalid_argument(std::string(name) + " is too large");
 return Mask{static_cast<const uint8_t *>(info.ptr), h, w, h && w ? int64_t(info.strides[0]) : w};
}

// High bit of every byte of `v` that is nonzero (exact, branch free).
inline uint64_t nonzero_bytes(uint64_t v) {
 const uint64_t low7 = 0x7f7f7f7f7f7f7f7full;
 return (((v & low7) + low7) | v) & 0x8080808080808080ull;
}

inline uint64_t load8(const uint8_t *p) {
 uint64_t v;
 std::memcpy(&v, p, 8);
 return v;
}

I32 to_array(const std::vector<int32_t> &v) {
 I32 out(py::ssize_t(v.size()));
 if (!v.empty()) std::memcpy(out.mutable_data(), v.data(), v.size() * sizeof(int32_t));
 return out;
}

class IntrusionZones {
 std::vector<Sphere> spheres_;  // sorted by z
 std::vector<Capsule> capsules_;
 double max_r_ = 0.0;

 // Whether zone `i` excuses support material at (x, y, z) inside its disk.
 bool excuses(int32_t i, double x, double y, double z) const {
  const Sphere &s = spheres_[size_t(i)];
  if (s.first == s.last) return true;
  for (int64_t k = s.first; k < s.last; ++k)
   if (inside_capsule(capsules_[size_t(k)], x, y, z)) return true;
  return false;
 }

 // Indices of spheres whose centre lies within max_r_ of z, in z order.
 std::pair<size_t, size_t> candidates(double z) const {
  auto lower = std::lower_bound(spheres_.begin(), spheres_.end(), z - max_r_,
                                [](const Sphere &s, double v) { return s.z < v; });
  auto upper = std::upper_bound(spheres_.begin(), spheres_.end(), z + max_r_,
                                [](double v, const Sphere &s) { return v < s.z; });
  return {size_t(lower - spheres_.begin()), size_t(upper - spheres_.begin())};
 }

 // Excluded column intervals of every row of a window, sorted by row then column.
 std::vector<Excluded> excluded(double z, int64_t h, int64_t w, double x0, double y0,
                                double dx, double dy) const {
  std::vector<Excluded> out;
  auto [first, last] = candidates(z);
  for (size_t i = first; i < last; ++i) {
   const Sphere &s = spheres_[i];
   const double dz = z - s.z;
   const double rr = s.r * s.r - dz * dz;
   if (rr < 0.0) continue;
   const double rd = std::sqrt(rr);
   // Rows whose centre lies within the disk: |y0 + (r + .5) dy - cy| <= rd.
   const double row_lo_f = std::ceil((s.y - rd - y0) / dy - 0.5);
   const double row_hi_f = std::floor((s.y + rd - y0) / dy - 0.5);
   if (row_hi_f < 0.0 || row_lo_f > double(h - 1) || row_hi_f < row_lo_f) continue;
   const int64_t r0 = std::max<int64_t>(0, int64_t(row_lo_f));
   const int64_t r1 = std::min<int64_t>(h - 1, int64_t(row_hi_f));
   for (int64_t r = r0; r <= r1; ++r) {
    const double cy = y0 + (double(r) + 0.5) * dy - s.y;
    const double hh = rd * rd - cy * cy;
    if (hh < 0.0) continue;
    const double half = std::sqrt(hh);
    const double c_lo_f = std::ceil((s.x - half - x0) / dx - 0.5);
    const double c_hi_f = std::floor((s.x + half - x0) / dx - 0.5);
    if (c_hi_f < 0.0 || c_lo_f > double(w - 1) || c_hi_f < c_lo_f) continue;
    const int32_t lo = int32_t(std::max<double>(0.0, c_lo_f));
    const int32_t hi = int32_t(std::min<double>(double(w - 1), c_hi_f)) + 1;
    out.push_back(Excluded{int32_t(r), lo, hi, int32_t(i)});
   }
  }
  std::sort(out.begin(), out.end());
  return out;
 }

public:
 IntrusionZones(py::array_t<double, py::array::c_style | py::array::forcecast> zones,
                py::object capsules, py::object offsets) {
  if (zones.size() == 0) return;
  if (zones.ndim() != 2 || zones.shape(1) != 4)
   throw std::invalid_argument("zones must be an (n, 4) array of centre x, y, z and radius");
  const double *p = zones.data();
  const int64_t n = zones.shape(0);
  std::vector<int64_t> off(size_t(n) + 1, 0);
  if (!capsules.is_none()) {
   auto caps = py::array_t<double, py::array::c_style | py::array::forcecast>::ensure(capsules);
   auto offs = py::array_t<int64_t, py::array::c_style | py::array::forcecast>::ensure(offsets);
   if (!caps || !offs) throw std::invalid_argument("capsules and offsets must be arrays");
   if (caps.size() && (caps.ndim() != 2 || caps.shape(1) != 7))
    throw std::invalid_argument("capsules must be an (m, 7) array of a, b and radius");
   if (offs.ndim() != 1 || offs.shape(0) != n + 1)
    throw std::invalid_argument("offsets must hold one entry per zone plus one");
   const int64_t m = caps.size() ? caps.shape(0) : 0;
   const double *c = caps.data();
   for (int64_t i = 0; i < m; ++i) {
    const Capsule cap{c[7 * i], c[7 * i + 1], c[7 * i + 2], c[7 * i + 3], c[7 * i + 4],
                      c[7 * i + 5], c[7 * i + 6]};
    for (int k = 0; k < 7; ++k)
     if (!std::isfinite(c[7 * i + k])) throw std::invalid_argument("capsules must be finite");
    capsules_.push_back(cap);
   }
   const int64_t *o = offs.data();
   if (o[0] != 0 || o[n] != m) throw std::invalid_argument("offsets must run from zero to the capsule count");
   for (int64_t i = 0; i < n; ++i)
    if (o[i + 1] < o[i]) throw std::invalid_argument("offsets must be nondecreasing");
   std::copy(o, o + n + 1, off.begin());
  } else if (!offsets.is_none()) {
   throw std::invalid_argument("offsets need capsules");
  }
  spheres_.reserve(size_t(n));
  for (int64_t i = 0; i < n; ++i) {
   const Sphere s{p[4 * i], p[4 * i + 1], p[4 * i + 2], p[4 * i + 3], off[size_t(i)], off[size_t(i) + 1]};
   if (!std::isfinite(s.x) || !std::isfinite(s.y) || !std::isfinite(s.z) || !std::isfinite(s.r))
    throw std::invalid_argument("zones must be finite");
   if (s.r <= 0.0) continue;  // excuses nothing
   spheres_.push_back(s);
   max_r_ = std::max(max_r_, s.r);
  }
  std::stable_sort(spheres_.begin(), spheres_.end(),
                   [](const Sphere &a, const Sphere &b) { return a.z < b.z; });
 }

 size_t size() const { return spheres_.size(); }

 // Number of zones whose sphere cuts the plane at z.
 size_t active(double z) const {
  auto [first, last] = candidates(z);
  size_t count = 0;
  for (size_t i = first; i < last; ++i)
   if (std::fabs(z - spheres_[i].z) <= spheres_[i].r) ++count;
  return count;
 }

 // Runs of (model != 0) & (support != 0) minus every zone disk at z, on the
 // window whose pixel (0, 0) has its lower-left corner at (x0, y0).
 py::tuple runs(const py::array &model, const py::array &support, double z, double x0,
                double y0, double dx, double dy) const {
  const Mask m = open_mask(model, "model mask");
  const Mask s = open_mask(support, "support mask");
  if (m.h != s.h || m.w != s.w) throw std::invalid_argument("model and support masks differ in shape");
  if (!(dx > 0.0) || !(dy > 0.0) || !std::isfinite(x0) || !std::isfinite(y0) || !std::isfinite(z))
   throw std::invalid_argument("pitch must be positive and the origin finite");
  std::vector<int32_t> starts, ends, row(size_t(m.h) + 1, 0);
  {
   py::gil_scoped_release release;
   const std::vector<Excluded> cut = excluded(z, m.h, m.w, x0, y0, dx, dy);
   size_t k = 0;
   const int64_t w = m.w;
   // Emit [a, b) as a run, joining it to the previous run when they touch.
   auto emit = [&](int32_t a, int32_t b, int64_t r) {
    if (b <= a) return;
    if (int64_t(starts.size()) > int64_t(row[size_t(r)]) && ends.back() == a) ends.back() = b;
    else { starts.push_back(a); ends.push_back(b); }
   };
   for (int64_t r = 0; r < m.h; ++r) {
    row[size_t(r)] = int32_t(starts.size());
    // This row's disk intervals, sorted by first column.
    while (k < cut.size() && cut[k].row < r) ++k;
    const size_t row_first = k;
    int32_t span_lo = std::numeric_limits<int32_t>::max(), span_hi = -1;
    while (k < cut.size() && cut[k].row == r) {
     span_lo = std::min(span_lo, cut[k].lo);
     span_hi = std::max(span_hi, cut[k].hi);
     ++k;
    }
    const size_t row_last = k;
    const double y = y0 + (double(r) + 0.5) * dy;
    const uint8_t *pm = m.base + size_t(r) * size_t(m.stride);
    const uint8_t *ps = s.base + size_t(r) * size_t(s.stride);
    int64_t c = 0;
    while (c < w) {
     // Skip eight pixels at a time while no pixel is material in both.
     while (c < w) {
      if (c + 8 <= w && (nonzero_bytes(load8(pm + c)) & nonzero_bytes(load8(ps + c))) == 0) {
       c += 8;
       continue;
      }
      if (pm[c] && ps[c]) break;
      ++c;
     }
     if (c >= w) break;
     const int32_t begin = int32_t(c);
     while (c < w && pm[c] && ps[c]) ++c;
     const int32_t stop = int32_t(c);
     // Outside every disk of the row nothing is excused.
     const int32_t a = std::max(begin, span_lo), b = std::min(stop, span_hi);
     if (b <= a) { emit(begin, stop, r); continue; }
     emit(begin, a, r);
     int32_t open = -1;  // first column of the run being built, or -1
     for (int32_t col = a; col < b; ++col) {
      const double x = x0 + (double(col) + 0.5) * dx;
      bool excused = false;
      for (size_t q = row_first; q < row_last && cut[q].lo <= col; ++q)
       if (col < cut[q].hi && excuses(cut[q].zone, x, y, z)) { excused = true; break; }
      if (excused) {
       if (open >= 0) { emit(open, col, r); open = -1; }
      } else if (open < 0) {
       open = col;
      }
     }
     if (open >= 0) emit(open, b, r);
     emit(b, stop, r);
    }
   }
   row[size_t(m.h)] = int32_t(starts.size());
  }
  return py::make_tuple(to_array(starts), to_array(ends), to_array(row));
 }
};

}  // namespace

void bind_intrusion(py::module_ &m) {
 py::class_<IntrusionZones>(m, "IntrusionZones",
                            "Contact and anchor zones as spheres, for the per-layer intrusion audit")
     .def(py::init<py::array_t<double, py::array::c_style | py::array::forcecast>, py::object,
                   py::object>(),
          py::arg("zones"), py::arg("capsules") = py::none(), py::arg("offsets") = py::none(),
          "zones: (n, 4) float array of centre x, y, z and radius in mm; capsules: (m, 7) own "
          "support capsules (a, b, radius) of the zones, zone i owning capsules[offsets[i]:offsets[i + 1]]")
     .def("__len__", &IntrusionZones::size)
     .def("active", &IntrusionZones::active, py::arg("z"),
          "Number of zones whose sphere cuts the plane at z")
     .def("runs", &IntrusionZones::runs, py::arg("model"), py::arg("support"), py::arg("z"),
          py::arg("x0"), py::arg("y0"), py::arg("dx"), py::arg("dy"),
          "Runs of model & support minus what the zone disks at z excuse; returns (starts, ends, row_offsets)");
}
