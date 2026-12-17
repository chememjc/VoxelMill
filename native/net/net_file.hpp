// Read-only memory-mapped file (mmap / MapViewOfFile) so uploads and MD5
// read the file without a user-space copy, plus the few file operations a
// resumable download needs. Paths are UTF-8. std::filesystem is avoided on
// purpose: AppleClang refuses it below a macOS 10.15 deployment target.
#pragma once

#include <cstddef>
#include <cstdint>
#include <string>

namespace voxelmill::net {

struct FileStamp {
  uint64_t size = 0;
  int64_t mtime_ns = 0;
  bool operator==(const FileStamp& o) const { return size == o.size && mtime_ns == o.mtime_ns; }
  bool operator!=(const FileStamp& o) const { return !(*this == o); }
};

// Size and modification time; throws NetError (errno) if the file is missing.
FileStamp file_stamp(const std::string& utf8_path);

class MappedFile {
 public:
  explicit MappedFile(const std::string& utf8_path);  // throws NetError
  MappedFile(const MappedFile&) = delete;
  MappedFile& operator=(const MappedFile&) = delete;
  ~MappedFile();
  const char* data() const { return data_; }
  uint64_t size() const { return size_; }
 private:
  const char* data_ = nullptr;
  uint64_t size_ = 0;
#ifdef _WIN32
  void* file_ = nullptr;
  void* mapping_ = nullptr;
#endif
};

// Size of a file, or -1 when it does not exist (other errors throw).
int64_t file_size_or_missing(const std::string& utf8_path);
void remove_file(const std::string& utf8_path);  // missing is fine
// Creates the parent directories of utf8_path (like mkdir -p of dirname).
void make_parent_dirs(const std::string& utf8_path);
// Atomically renames `from` over `to` (MoveFileExW REPLACE_EXISTING).
void replace_file(const std::string& from, const std::string& to);

// Binary output file for downloads; throws NetError on failure.
class OutFile {
 public:
  OutFile() = default;
  OutFile(const OutFile&) = delete;
  OutFile& operator=(const OutFile&) = delete;
  ~OutFile() { close(); }
  void open(const std::string& utf8_path, bool append);
  void write(const char* p, size_t n);
  void close();   // silent (destructor path)
  void commit();  // close and report a failed final flush
  bool is_open() const { return f_ != nullptr; }
 private:
  void* f_ = nullptr;  // FILE*
  std::string path_;
};

// MD5 of [offset, offset+length) of a file (length < 0: to the end).
std::string md5_file(const std::string& utf8_path, uint64_t offset, int64_t length);

}  // namespace voxelmill::net
