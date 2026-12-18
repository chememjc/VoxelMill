// Scalar kernels for the support bracing and clearance loops (0.7.1).
//
// Every function here is a line-for-line port of a Python/numpy loop in
// src/voxelmill/supports.py, and src/voxelmill/kernels.py keeps the Python
// reference beside it so tests can compare the two bit for bit. Exactness is
// the contract:
//
//   * The same IEEE-754 double operations in the same order as the Python
//     expression. No operation here may be contracted into a fused
//     multiply-add: CMakeLists.txt compiles this file with -ffp-contract=off
//     (GCC, Clang) or /fp:precise (MSVC).
//   * Python's `max(0., x)` and numpy's `np.maximum` are not `std::max`; the
//     small helpers below reproduce their NaN and tie behaviour.
//   * Vector norms are plain left-to-right sums of squares. numpy's
//     `np.linalg.norm` on a short vector calls a BLAS dot whose last bit
//     depends on the CPU kernel and the array's memory alignment, so no port
//     can reproduce it; the Python reference uses the same plain sum.
//   * Iteration and output orders match the Python loops.
//
// None of these touch Python objects while they compute, so the GIL is
// released and worker threads can overlap.
#include <pybind11/pybind11.h>
#include <pybind11/numpy.h>
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <limits>
#include <stdexcept>
#include <vector>

namespace py = pybind11;
namespace {

using i64 = std::int64_t;
using f64 = double;
using F64Array = py::array_t<f64, py::array::c_style | py::array::forcecast>;
using I64Array = py::array_t<i64, py::array::c_style | py::array::forcecast>;
using I32Array = py::array_t<std::int32_t, py::array::c_style | py::array::forcecast>;

constexpr f64 kNaN = std::numeric_limits<f64>::quiet_NaN();

// np.maximum / np.minimum: NaN propagates.
inline f64 np_max(f64 a, f64 b) {
 if (a != a || b != b) return kNaN;
 return a >= b ? a : b;
}
inline f64 np_min(f64 a, f64 b) {
 if (a != a || b != b) return kNaN;
 return a <= b ? a : b;
}
// Python's max(a, b) and min(a, b) return the first argument unless the
// second compares strictly greater (or smaller).
inline f64 py_max(f64 a, f64 b) { return b > a ? b : a; }
inline f64 py_min(f64 a, f64 b) { return b < a ? b : a; }

// What numpy's float64 -> int64 cast gives on x86-64 for values out of range.
inline i64 to_i64(f64 v) {
 if (!(v >= -9.2233720368547758e18 && v < 9.2233720368547758e18)) return std::numeric_limits<i64>::min();
 return static_cast<i64>(v);
}
// int(math.floor(v)) clamped to a range wide enough that later min/max with
// grid bounds behaves as Python's arbitrary-precision integers would.
inline i64 floor_clamped(f64 v) {
 f64 f = std::floor(v);
 if (f != f) throw std::invalid_argument("non-finite grid coordinate");
 if (f > 4.0e18) return static_cast<i64>(4.0e18);
 if (f < -4.0e18) return static_cast<i64>(-4.0e18);
 return static_cast<i64>(f);
}
inline i64 ceil_clamped(f64 v) {
 f64 f = std::ceil(v);
 if (f != f) throw std::invalid_argument("non-finite grid coordinate");
 if (f > 4.0e18) return static_cast<i64>(4.0e18);
 if (f < -4.0e18) return static_cast<i64>(-4.0e18);
 return static_cast<i64>(f);
}

inline f64 norm2(f64 x, f64 y) { return std::sqrt(x * x + y * y); }
inline f64 norm3(f64 x, f64 y, f64 z) { return std::sqrt((x * x + y * y) + z * z); }

// ---------------------------------------------------------------------------
// brace_clear_scan: the array part of supports._brace_clear.
//
// Returns (status, columns, px, py, z_lo, z_hi). status 0: no hit (clear);
// status 1: hit and `want_hits` false (blocked; the arrays are empty); status
// 2: hit with `want_hits`, the arrays hold every hit cell in row-major order
// for the caller's exclusion pass.
py::tuple brace_clear_scan(const I64Array &ptr_a, const I32Array &lo_a, const I32Array &hi_a,
                           f64 gx0, f64 gy0, f64 gdx, f64 gdy, i64 width, i64 height,
                           f64 z0, f64 dz, const F64Array &start_a, const F64Array &end_a,
                           f64 reach, f64 reach2, f64 allowance, f64 allowance2, f64 hdiag,
                           f64 length2, bool want_hits) {
 if (start_a.size() != 3 || end_a.size() != 3) throw std::invalid_argument("start and end need 3 values");
 if (width < 0 || height < 0) throw std::invalid_argument("bad grid size");
 const i64 columns_total = width * height;
 if (ptr_a.size() < columns_total + 1) throw std::invalid_argument("ptr is shorter than the grid");
 const i64 *ptr = ptr_a.data();
 const std::int32_t *lo = lo_a.data();
 const std::int32_t *hi = hi_a.data();
 const f64 *s = start_a.data();
 const f64 *e = end_a.data();
 const f64 s0 = s[0], s1 = s[1], s2 = s[2], e0 = e[0], e1 = e[1], e2 = e[2];
 i64 status = 0;
 std::vector<i64> out_col;
 std::vector<f64> out_px, out_py, out_zlo, out_zhi;
 {
  py::gil_scoped_release release;
  const f64 x0 = np_min(s0, e0) - reach, x1 = np_max(s0, e0) + reach;
  const f64 y0 = np_min(s1, e1) - reach, y1 = np_max(s1, e1) + reach;
  const i64 c0 = std::max<i64>(0, floor_clamped((x0 - gx0) / gdx));
  const i64 c1 = std::min<i64>(width, ceil_clamped((x1 - gx0) / gdx));
  const i64 r0 = std::max<i64>(0, floor_clamped((y0 - gy0) / gdy));
  const i64 r1 = std::min<i64>(height, ceil_clamped((y1 - gy0) / gdy));
  if (c1 > c0 && r1 > r0) {
   const f64 d0 = e0 - s0, d1 = e1 - s1;
   const bool vertical = length2 <= 1e-20;
   // A slanted strut: the heights at which the vertical line through a
   // cell centre comes within `allowance` (reach plus the half cell
   // diagonal) of the strut. The capsule is convex, so that is one
   // interval: its cylinder part and its two end spheres.
   const f64 d2 = e2 - s2;
   const f64 dd = (d0 * d0 + d1 * d1) + d2 * d2;
   for (i64 row = r0; row < r1 && status != 1; ++row) {
    for (i64 col = c0; col < c1; ++col) {
     const f64 px = gx0 + (static_cast<f64>(col) + .5) * gdx;
     const f64 py_ = gy0 + (static_cast<f64>(row) + .5) * gdy;
     f64 t0, t1, pad;
     if (vertical) {
      const f64 lateral = std::hypot(px - s0, py_ - s1);
      if (!(lateral <= allowance)) continue;
      t0 = 0.0;
      t1 = 1.0;
      const f64 nearest = np_max(0.0, lateral - hdiag);
      const f64 clipped = np_min(nearest, reach);
      pad = std::sqrt(np_max(0.0, reach2 - clipped * clipped));
     } else {
      const f64 t = ((px - s0) * d0 + (py_ - s1) * d1) / length2;
      const f64 qx = px - (s0 + t * d0), qy = py_ - (s1 + t * d1);
      const f64 distance2 = qx * qx + qy * qy;
      if (!(distance2 <= allowance2)) continue;
      const f64 span = std::sqrt(np_max(0.0, allowance2 - distance2) / length2);
      t0 = np_max(0.0, t - span);
      t1 = np_min(1.0, t + span);
      if (!(t0 <= t1)) continue;
      pad = reach;
     }
     const f64 z_a = s2 + t0 * (e2 - s2);
     const f64 z_b = s2 + t1 * (e2 - s2);
     f64 z_lo = np_min(z_a, z_b) - pad;
     f64 z_hi = np_max(z_a, z_b) + pad;
     if (!vertical) {
      const f64 wx = px - s0, wy = py_ - s1;
      const f64 k = wx * d0 + wy * d1;
      f64 c_lo = INFINITY, c_hi = -INFINITY;
      // Cylinder: |W|^2 - (W.D)^2 / |D|^2 <= allowance^2 with W = (wx, wy, u).
      const f64 qa = length2 / dd;
      const f64 qb = -2.0 * k * d2 / dd;
      const f64 qc = ((wx * wx + wy * wy) - k * k / dd) - allowance2;
      const f64 disc = qb * qb - 4.0 * qa * qc;
      if (disc >= 0.0) {
       const f64 root = std::sqrt(disc);
       f64 u_lo = (-qb - root) / (2.0 * qa), u_hi = (-qb + root) / (2.0 * qa);
       bool inside = true;
       if (d2 > 0.0) {
        u_lo = np_max(u_lo, -k / d2);
        u_hi = np_min(u_hi, (dd - k) / d2);
       } else if (d2 < 0.0) {
        u_lo = np_max(u_lo, (dd - k) / d2);
        u_hi = np_min(u_hi, -k / d2);
       } else {
        inside = k >= 0.0 && k <= dd;
       }
       if (inside && u_lo <= u_hi) {
        c_lo = s2 + u_lo;
        c_hi = s2 + u_hi;
       }
      }
      const f64 hs = wx * wx + wy * wy;
      if (hs <= allowance2) {
       const f64 half = std::sqrt(allowance2 - hs);
       c_lo = np_min(c_lo, s2 - half);
       c_hi = np_max(c_hi, s2 + half);
      }
      const f64 ex = px - e0, ey = py_ - e1;
      const f64 he = ex * ex + ey * ey;
      if (he <= allowance2) {
       const f64 half = std::sqrt(allowance2 - he);
       c_lo = np_min(c_lo, e2 - half);
       c_hi = np_max(c_hi, e2 + half);
      }
      z_lo = np_max(z_lo, c_lo);
      z_hi = np_min(z_hi, c_hi);
      if (!(z_lo <= z_hi)) continue;
     }
     const i64 lo_q = std::max<i64>(0, to_i64(std::floor((z_lo - z0) / dz)));
     const i64 hi_q = to_i64(std::floor((z_hi - z0) / dz)) + 1;
     if (!(hi_q > lo_q)) continue;
     const i64 column = row * width + col;
     const i64 first = ptr[column], stop = ptr[column + 1];
     bool hit = false;
     for (i64 k = first; k < stop; ++k) {
      if (static_cast<i64>(lo[k]) < hi_q && static_cast<i64>(hi[k]) > lo_q) {
       hit = true;
       break;
      }
     }
     if (!hit) continue;
     if (!want_hits) {
      status = 1;
      break;
     }
     status = 2;
     out_col.push_back(column);
     out_px.push_back(px);
     out_py.push_back(py_);
     out_zlo.push_back(z_lo);
     out_zhi.push_back(z_hi);
    }
   }
  }
 }
 auto wrap = [](const auto &v, auto tag) {
  using T = decltype(tag);
  py::array_t<T> arr(static_cast<py::ssize_t>(v.size()));
  if (!v.empty()) std::copy(v.begin(), v.end(), arr.mutable_data());
  return arr;
 };
 return py::make_tuple(status, wrap(out_col, i64{}), wrap(out_px, f64{}), wrap(out_py, f64{}),
                       wrap(out_zlo, f64{}), wrap(out_zhi, f64{}));
}

// ---------------------------------------------------------------------------
// Cone roots, a port of supports._cone_intersections for one segment. Calls
// `emit(px, py, pz)` for every point in the Python function's order.
template <class Emit>
inline void cone_points(const f64 *origin, const f64 *a, const f64 *b, f64 tangent, Emit &&emit) {
 const f64 ox = a[0] - origin[0], oy = a[1] - origin[1], oz = a[2] - origin[2];
 const f64 dx = b[0] - a[0], dy = b[1] - a[1], dz = b[2] - a[2];
 const f64 t2 = tangent * tangent;
 const f64 qa = t2 * dx * dx + t2 * dy * dy - dz * dz;
 const f64 qb = 2 * (t2 * ox * dx + t2 * oy * dy - oz * dz);
 const f64 qc = t2 * ox * ox + t2 * oy * oy - oz * oz;
 f64 roots[2];
 int count = 0;
 if (std::fabs(qa) < 1e-12) {
  if (std::fabs(qb) > 1e-12) {
   roots[count++] = -qc / qb;
  } else if (std::fabs(qc) < 1e-10) {
   roots[count++] = 0.;
   roots[count++] = 1.;
  }
 } else {
  const f64 discriminant = qb * qb - 4 * qa * qc;
  if (discriminant < -1e-10) return;
  const f64 root = std::sqrt(py_max(0., discriminant));
  roots[count++] = (-qb - root) / (2 * qa);
  roots[count++] = (-qb + root) / (2 * qa);
 }
 for (int i = 0; i < count; ++i) {
  const f64 t = roots[i];
  if (-1e-9 <= t && t <= 1 + 1e-9) {
   const f64 m = py_min(1., py_max(0., t));
   const f64 px = a[0] + m * dx, py_ = a[1] + m * dy, pz = a[2] + m * dz;
   if (origin[2] - pz > 1e-6) emit(px, py_, pz);
  }
 }
}

inline bool owns(const i64 *ptr, const i64 *flat, i64 index, i64 owner) {
 for (i64 k = ptr[index]; k < ptr[index + 1]; ++k)
  if (flat[k] == owner) return true;
 return false;
}

struct Rows {
 const f64 *start;
 const f64 *end;
 const i64 *ptr;
 const i64 *flat;
 i64 n;
};

Rows rows_of(const F64Array &start, const F64Array &end, const I64Array &ptr, const I64Array &flat, i64 n) {
 if (n < 0 || start.size() < 3 * n || end.size() < 3 * n || ptr.size() < n + 1) throw std::invalid_argument("segment arrays are shorter than n");
 if (flat.size() < ptr.data()[n]) throw std::invalid_argument("owner list is shorter than its offsets");
 return Rows{start.data(), end.data(), ptr.data(), flat.data(), n};
}

// ---------------------------------------------------------------------------
// cone_candidates: the segment loop of `drain` (supports.py). For every
// segment the owner does not own and whose XY box lies within `max_distance`
// of the origin, the cone points that pass the XY reach test, as
// (distance, segment index, point) in the Python loop's order.
py::tuple cone_candidates(const F64Array &start_a, const F64Array &end_a, const I64Array &ptr_a,
                          const I64Array &flat_a, i64 n, i64 owner, const F64Array &origin_a,
                          f64 tangent, f64 max_distance) {
 if (origin_a.size() != 3) throw std::invalid_argument("origin needs 3 values");
 const Rows rows = rows_of(start_a, end_a, ptr_a, flat_a, n);
 const f64 *origin = origin_a.data();
 std::vector<f64> dist;
 std::vector<i64> index;
 std::vector<f64> points;
 {
  py::gil_scoped_release release;
  const f64 reach_limit = max_distance + 1e-8;
  for (i64 i = 0; i < n; ++i) {
   if (owns(rows.ptr, rows.flat, i, owner)) continue;
   const f64 *a = rows.start + 3 * i, *b = rows.end + 3 * i;
   const f64 gx = np_max(np_max(np_min(a[0], b[0]) - origin[0], origin[0] - np_max(a[0], b[0])), 0.0);
   const f64 gy = np_max(np_max(np_min(a[1], b[1]) - origin[1], origin[1] - np_max(a[1], b[1])), 0.0);
   if (norm2(gx, gy) > max_distance) continue;
   cone_points(origin, a, b, tangent, [&](f64 px, f64 py_, f64 pz) {
    const f64 d = norm3(px - origin[0], py_ - origin[1], pz - origin[2]);
    if (norm2(px - origin[0], py_ - origin[1]) <= reach_limit) {
     dist.push_back(d);
     index.push_back(i);
     points.push_back(px);
     points.push_back(py_);
     points.push_back(pz);
    }
   });
  }
 }
 py::array_t<f64> d_out(static_cast<py::ssize_t>(dist.size()));
 py::array_t<i64> i_out(static_cast<py::ssize_t>(index.size()));
 py::array_t<f64> p_out({static_cast<py::ssize_t>(dist.size()), static_cast<py::ssize_t>(3)});
 if (!dist.empty()) {
  std::copy(dist.begin(), dist.end(), d_out.mutable_data());
  std::copy(index.begin(), index.end(), i_out.mutable_data());
  std::copy(points.begin(), points.end(), p_out.mutable_data());
 }
 return py::make_tuple(d_out, i_out, p_out);
}

// ---------------------------------------------------------------------------
// cone_crossing: whether any segment whose owners miss `skip` has a cone point
// that lies nearer than `limit` from the apex along `direction` (the loops in
// `reciprocal` and in the landing-foot search of `drain`).
bool cone_crossing(const F64Array &start_a, const F64Array &end_a, const I64Array &ptr_a,
                   const I64Array &flat_a, i64 n, const I64Array &skip_a, const F64Array &apex_a,
                   f64 tangent, f64 limit, const F64Array &direction_a) {
 if (apex_a.size() != 3 || direction_a.size() != 3) throw std::invalid_argument("apex and direction need 3 values");
 const Rows rows = rows_of(start_a, end_a, ptr_a, flat_a, n);
 const f64 *apex = apex_a.data();
 const f64 *dir = direction_a.data();
 const i64 *skip = skip_a.data();
 const i64 skip_n = static_cast<i64>(skip_a.size());
 bool found = false;
 {
  py::gil_scoped_release release;
  for (i64 i = 0; i < n && !found; ++i) {
   bool skipped = false;
   for (i64 k = rows.ptr[i]; k < rows.ptr[i + 1] && !skipped; ++k)
    for (i64 j = 0; j < skip_n; ++j)
     if (rows.flat[k] == skip[j]) {
      skipped = true;
      break;
     }
   if (skipped) continue;
   cone_points(apex, rows.start + 3 * i, rows.end + 3 * i, tangent, [&](f64 px, f64 py_, f64 pz) {
    if (found) return;
    const f64 dx = px - apex[0], dy = py_ - apex[1], dz = pz - apex[2];
    const f64 length = norm3(dx, dy, dz);
    if (length < limit - 1e-7) {
     const f64 n_len = norm3(dx, dy, dz);
     const f64 ux = dx / n_len - dir[0], uy = dy / n_len - dir[1], uz = dz / n_len - dir[2];
     if (norm3(ux, uy, uz) < 1e-7) found = true;
    }
   });
  }
 }
 return found;
}

// ---------------------------------------------------------------------------
// owners_disjoint: indices of the segments whose owner sets share nothing with
// `skip` (the filter of `near_other`), ascending.
py::array_t<i64> owners_disjoint(const I64Array &ptr_a, const I64Array &flat_a, i64 n,
                                 const I64Array &skip_a) {
 if (n < 0 || ptr_a.size() < n + 1) throw std::invalid_argument("ptr is shorter than n");
 if (flat_a.size() < ptr_a.data()[n]) throw std::invalid_argument("owner list is shorter than its offsets");
 const i64 *ptr = ptr_a.data(), *flat = flat_a.data(), *skip = skip_a.data();
 const i64 skip_n = static_cast<i64>(skip_a.size());
 std::vector<i64> keep;
 {
  py::gil_scoped_release release;
  keep.reserve(static_cast<size_t>(n));
  for (i64 i = 0; i < n; ++i) {
   bool shared = false;
   for (i64 k = ptr[i]; k < ptr[i + 1] && !shared; ++k)
    for (i64 j = 0; j < skip_n; ++j)
     if (flat[k] == skip[j]) {
      shared = true;
      break;
     }
   if (!shared) keep.push_back(i);
  }
 }
 py::array_t<i64> out(static_cast<py::ssize_t>(keep.size()));
 if (!keep.empty()) std::copy(keep.begin(), keep.end(), out.mutable_data());
 return out;
}

}  // namespace

void bind_supports_kernels(py::module_ &m) {
 m.def("brace_clear_scan", &brace_clear_scan, py::arg("ptr"), py::arg("lo"), py::arg("hi"),
       py::arg("x0"), py::arg("y0"), py::arg("dx"), py::arg("dy"), py::arg("width"), py::arg("height"),
       py::arg("z0"), py::arg("dz"), py::arg("start"), py::arg("end"), py::arg("reach"),
       py::arg("reach2"), py::arg("allowance"), py::arg("allowance2"), py::arg("hdiag"),
       py::arg("length2"), py::arg("want_hits"));
 m.def("cone_candidates", &cone_candidates, py::arg("start"), py::arg("end"), py::arg("owner_ptr"),
       py::arg("owner_flat"), py::arg("n"), py::arg("owner"), py::arg("origin"), py::arg("tangent"),
       py::arg("max_distance"));
 m.def("cone_crossing", &cone_crossing, py::arg("start"), py::arg("end"), py::arg("owner_ptr"),
       py::arg("owner_flat"), py::arg("n"), py::arg("skip"), py::arg("apex"), py::arg("tangent"),
       py::arg("limit"), py::arg("direction"));
 m.def("owners_disjoint", &owners_disjoint, py::arg("owner_ptr"), py::arg("owner_flat"), py::arg("n"),
       py::arg("skip"));
}
