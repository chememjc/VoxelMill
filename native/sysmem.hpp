// System memory probes shared by the budget checks and the child watchdogs.
#pragma once
#include <cstdint>

namespace voxelmill {
// Bytes a new allocation can realistically use: the OS's available estimate,
// capped by a cgroup or job-object limit when the process lives under one.
// Returns 0 when the platform gives no answer.
struct MemInfo {
 uint64_t total = 0;
 uint64_t available = 0;
 uint64_t cgroup_limit = 0;   // 0 means no limit found
 uint64_t cgroup_usage = 0;
};
MemInfo memory_info();
uint64_t available_memory();
// Resident set size of a process, 0 when unknown or not permitted.
uint64_t process_rss(int64_t pid);
// Cap a child's address space. False when the platform cannot do it.
bool limit_child_memory(int64_t pid, uint64_t bytes);
// Close a job handle kept by limit_child_memory (Windows); no-op elsewhere.
void release_child_limit(int64_t pid);
}
