#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <map>
#include <mutex>
#include <string>
#include "sysmem.hpp"
#if defined(_WIN32)
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <psapi.h>
#elif defined(__APPLE__)
#include <mach/mach.h>
#include <mach/mach_host.h>
#include <sys/sysctl.h>
#include <libproc.h>
#include <unistd.h>
#else
#include <sys/resource.h>
#include <sys/types.h>
#include <unistd.h>
#endif
namespace py = pybind11;

namespace voxelmill {
namespace {

#if !defined(_WIN32) && !defined(__APPLE__)
// A cgroup file holds one number or the word "max".
bool read_u64(const std::string& path, uint64_t& out) {
 std::ifstream f(path);
 std::string s;
 if (!f || !(f >> s) || s == "max") return false;
 char* end = nullptr;
 unsigned long long v = std::strtoull(s.c_str(), &end, 10);
 if (end == s.c_str()) return false;
 out = v;
 return true;
}

// Path of this process's cgroup for a controller ("" is the v2 unified entry).
std::string cgroup_path(const char* controller) {
 std::ifstream f("/proc/self/cgroup");
 std::string line;
 while (std::getline(f, line)) {
  size_t a = line.find(':');
  size_t b = line.find(':', a == std::string::npos ? 0 : a + 1);
  if (a == std::string::npos || b == std::string::npos) continue;
  std::string ctrls = line.substr(a + 1, b - a - 1);
  bool match = controller[0] == '\0' ? ctrls.empty()
   : (ctrls == controller || ctrls.find(std::string(controller) + ",") == 0
      || ctrls.find(std::string(",") + controller) != std::string::npos);
  if (match) return line.substr(b + 1);
 }
 return "";
}

void cgroup_limits(uint64_t& limit, uint64_t& usage) {
 limit = 0; usage = 0;
 std::string p2 = cgroup_path("");
 uint64_t lim = 0, use = 0;
 if (!p2.empty()) {
  std::string base = "/sys/fs/cgroup" + p2;
  // Walk up so a limit on a parent slice is honored.
  uint64_t best = 0, best_use = 0;
  while (true) {
   if (read_u64(base + "/memory.max", lim) && read_u64(base + "/memory.current", use)) {
    if (best == 0 || lim - std::min(lim, use) < best - std::min(best, best_use)) { best = lim; best_use = use; }
   }
   size_t slash = base.rfind('/');
   if (slash == std::string::npos || base.size() <= std::string("/sys/fs/cgroup").size()) break;
   base = base.substr(0, slash);
  }
  if (best) { limit = best; usage = best_use; return; }
 }
 std::string p1 = cgroup_path("memory");
 if (!p1.empty()) {
  std::string base = "/sys/fs/cgroup/memory" + p1;
  if (read_u64(base + "/memory.limit_in_bytes", lim) && read_u64(base + "/memory.usage_in_bytes", use)) {
   // v1 reports a huge page-aligned number for "no limit".
   if (lim < (uint64_t(1) << 60)) { limit = lim; usage = use; }
  }
 }
}
#endif

#if defined(_WIN32)
std::mutex jobs_lock;
std::map<int64_t, HANDLE> jobs;
#endif

}  // namespace

MemInfo memory_info() {
 MemInfo info;
#if defined(_WIN32)
 MEMORYSTATUSEX st;
 st.dwLength = sizeof(st);
 if (GlobalMemoryStatusEx(&st)) { info.total = st.ullTotalPhys; info.available = st.ullAvailPhys; }
 BOOL in_job = FALSE;
 if (IsProcessInJob(GetCurrentProcess(), NULL, &in_job) && in_job) {
  JOBOBJECT_EXTENDED_LIMIT_INFORMATION ji;
  std::memset(&ji, 0, sizeof(ji));
  if (QueryInformationJobObject(NULL, JobObjectExtendedLimitInformation, &ji, sizeof(ji), NULL)
      && (ji.BasicLimitInformation.LimitFlags & JOB_OBJECT_LIMIT_JOB_MEMORY) && ji.JobMemoryLimit) {
   info.cgroup_limit = ji.JobMemoryLimit;
   info.cgroup_usage = ji.PeakJobMemoryUsed;
  }
 }
#elif defined(__APPLE__)
 uint64_t memsize = 0;
 size_t len = sizeof(memsize);
 if (sysctlbyname("hw.memsize", &memsize, &len, nullptr, 0) == 0) info.total = memsize;
 vm_statistics64_data_t vm;
 mach_msg_type_number_t count = HOST_VM_INFO64_COUNT;
 if (host_statistics64(mach_host_self(), HOST_VM_INFO64, (host_info64_t)&vm, &count) == KERN_SUCCESS) {
  uint64_t pages = uint64_t(vm.free_count) + vm.inactive_count + vm.purgeable_count + vm.speculative_count;
  info.available = pages * uint64_t(vm_page_size);
 }
#else
 std::ifstream f("/proc/meminfo");
 std::string key;
 unsigned long long v;
 std::string unit;
 uint64_t free_kb = 0; bool have_avail = false;
 while (f >> key >> v) {
  std::getline(f, unit);
  if (key == "MemTotal:") info.total = v * 1024;
  else if (key == "MemAvailable:") { info.available = v * 1024; have_avail = true; }
  else if (key == "MemFree:") free_kb = v;
 }
 if (!have_avail) info.available = free_kb * 1024;
 cgroup_limits(info.cgroup_limit, info.cgroup_usage);
#endif
 return info;
}

uint64_t available_memory() {
 MemInfo i = memory_info();
 uint64_t a = i.available;
 if (i.cgroup_limit) {
  uint64_t room = i.cgroup_limit > i.cgroup_usage ? i.cgroup_limit - i.cgroup_usage : 0;
  a = a ? std::min(a, room) : room;
 }
 return a;
}

uint64_t process_rss(int64_t pid) {
#if defined(_WIN32)
 HANDLE h = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, (DWORD)pid);
 if (!h) return 0;
 PROCESS_MEMORY_COUNTERS pmc;
 uint64_t r = 0;
 if (GetProcessMemoryInfo(h, &pmc, sizeof(pmc))) r = pmc.WorkingSetSize;
 CloseHandle(h);
 return r;
#elif defined(__APPLE__)
 struct proc_taskinfo ti;
 int n = proc_pidinfo((int)pid, PROC_PIDTASKINFO, 0, &ti, sizeof(ti));
 return n == (int)sizeof(ti) ? uint64_t(ti.pti_resident_size) : 0;
#else
 std::ifstream f("/proc/" + std::to_string(pid) + "/statm");
 unsigned long long size = 0, resident = 0;
 if (!(f >> size >> resident)) return 0;
 return uint64_t(resident) * uint64_t(sysconf(_SC_PAGESIZE));
#endif
}

bool limit_child_memory(int64_t pid, uint64_t bytes) {
#if defined(_WIN32)
 HANDLE proc = OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, FALSE, (DWORD)pid);
 if (!proc) return false;
 HANDLE job = CreateJobObjectW(NULL, NULL);
 if (!job) { CloseHandle(proc); return false; }
 JOBOBJECT_EXTENDED_LIMIT_INFORMATION ji;
 std::memset(&ji, 0, sizeof(ji));
 ji.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_PROCESS_MEMORY | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
 ji.ProcessMemoryLimit = (SIZE_T)bytes;
 bool ok = SetInformationJobObject(job, JobObjectExtendedLimitInformation, &ji, sizeof(ji))
        && AssignProcessToJobObject(job, proc);
 CloseHandle(proc);
 if (!ok) { CloseHandle(job); return false; }
 std::lock_guard<std::mutex> g(jobs_lock);
 auto it = jobs.find(pid);
 if (it != jobs.end()) CloseHandle(it->second);
 jobs[pid] = job;  // kept open so KILL_ON_JOB_CLOSE does not fire early
 return true;
#elif defined(__APPLE__)
 (void)pid; (void)bytes;
 return false;
#else
 struct rlimit rl;
 rl.rlim_cur = rl.rlim_max = (rlim_t)bytes;
 return prlimit((pid_t)pid, RLIMIT_AS, &rl, nullptr) == 0;
#endif
}

void release_child_limit(int64_t pid) {
#if defined(_WIN32)
 std::lock_guard<std::mutex> g(jobs_lock);
 auto it = jobs.find(pid);
 if (it != jobs.end()) { CloseHandle(it->second); jobs.erase(it); }
#else
 (void)pid;
#endif
}
}  // namespace voxelmill

void bind_sysmem(py::module_& m) {
 using namespace voxelmill;
 m.def("available_memory", [] { return (uint64_t)available_memory(); },
       py::call_guard<py::gil_scoped_release>());
 m.def("memory_info", [] {
  MemInfo i;
  { py::gil_scoped_release rel; i = memory_info(); }
  py::dict d;
  d["total"] = i.total; d["available"] = i.available;
  d["cgroup_limit"] = i.cgroup_limit; d["cgroup_usage"] = i.cgroup_usage;
  return d;
 });
 m.def("process_rss", [](int64_t pid) { return (uint64_t)process_rss(pid); }, py::arg("pid"),
       py::call_guard<py::gil_scoped_release>());
 m.def("limit_child_memory", [](int64_t pid, uint64_t bytes) { return limit_child_memory(pid, bytes); },
       py::arg("pid"), py::arg("bytes"), py::call_guard<py::gil_scoped_release>());
 m.def("release_child_limit", [](int64_t pid) { release_child_limit(pid); }, py::arg("pid"),
       py::call_guard<py::gil_scoped_release>());
}
