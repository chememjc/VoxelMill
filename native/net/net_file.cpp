// Memory-mapped file reading and download file helpers; see net_file.hpp.
#include "net_socket.hpp"  // first: Winsock before <windows.h>; NetError

#include "net_file.hpp"
#include "net_hash.hpp"

#include <cerrno>
#include <cstdio>
#include <stdexcept>

#ifdef _WIN32
#include <windows.h>
#else
#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace voxelmill::net {

#ifdef _WIN32
// UTF-8 -> UTF-16 for the W file APIs.
static std::wstring wide(const std::string& s) {
  if (s.empty()) return std::wstring();
  int n = MultiByteToWideChar(CP_UTF8, 0, s.data(), static_cast<int>(s.size()), nullptr, 0);
  if (n <= 0) throw std::invalid_argument("path is not valid UTF-8");
  std::wstring w(static_cast<size_t>(n), L'\0');
  MultiByteToWideChar(CP_UTF8, 0, s.data(), static_cast<int>(s.size()), &w[0], n);
  return w;
}

[[noreturn]] static void throw_win(const std::string& what) {
  DWORD code = GetLastError();
  throw NetError(static_cast<int>(code), what + ": " + error_text(static_cast<int>(code)));
}

FileStamp file_stamp(const std::string& utf8_path) {
  WIN32_FILE_ATTRIBUTE_DATA a;
  if (!GetFileAttributesExW(wide(utf8_path).c_str(), GetFileExInfoStandard, &a)) throw_win(utf8_path);
  FileStamp st;
  st.size = (uint64_t(a.nFileSizeHigh) << 32) | a.nFileSizeLow;
  // FILETIME counts 100 ns ticks.
  st.mtime_ns = static_cast<int64_t>(((uint64_t(a.ftLastWriteTime.dwHighDateTime) << 32) |
                                      a.ftLastWriteTime.dwLowDateTime) * 100);
  return st;
}

int64_t file_size_or_missing(const std::string& utf8_path) {
  WIN32_FILE_ATTRIBUTE_DATA a;
  if (!GetFileAttributesExW(wide(utf8_path).c_str(), GetFileExInfoStandard, &a)) {
    DWORD code = GetLastError();
    if (code == ERROR_FILE_NOT_FOUND || code == ERROR_PATH_NOT_FOUND) return -1;
    throw_win(utf8_path);
  }
  return static_cast<int64_t>((uint64_t(a.nFileSizeHigh) << 32) | a.nFileSizeLow);
}

void remove_file(const std::string& utf8_path) {
  if (!DeleteFileW(wide(utf8_path).c_str())) {
    DWORD code = GetLastError();
    if (code != ERROR_FILE_NOT_FOUND && code != ERROR_PATH_NOT_FOUND) throw_win("delete " + utf8_path);
  }
}

void make_parent_dirs(const std::string& utf8_path) {
  size_t cut = utf8_path.find_last_of("/\\");
  if (cut == std::string::npos || cut == 0) return;
  std::string dir = utf8_path.substr(0, cut);
  for (size_t i = 1; i <= dir.size(); ++i) {
    if (i != dir.size() && dir[i] != '/' && dir[i] != '\\') continue;
    std::string part = dir.substr(0, i);
    if (part.size() == 2 && part[1] == ':') continue;  // drive letter
    if (!CreateDirectoryW(wide(part).c_str(), nullptr) && GetLastError() != ERROR_ALREADY_EXISTS)
      throw_win("mkdir " + part);
  }
}

void replace_file(const std::string& from, const std::string& to) {
  if (!MoveFileExW(wide(from).c_str(), wide(to).c_str(), MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH))
    throw_win("rename " + from + " -> " + to);
}

void OutFile::open(const std::string& utf8_path, bool append) {
  close();
  path_ = utf8_path;
  FILE* f = _wfopen(wide(utf8_path).c_str(), append ? L"ab" : L"wb");
  if (!f) throw NetError(errno, "cannot open " + utf8_path);
  f_ = f;
}

MappedFile::MappedFile(const std::string& utf8_path) {
  HANDLE f = CreateFileW(wide(utf8_path).c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_DELETE, nullptr,
                         OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL | FILE_FLAG_SEQUENTIAL_SCAN, nullptr);
  if (f == INVALID_HANDLE_VALUE) throw_win(utf8_path);
  file_ = f;
  LARGE_INTEGER size;
  if (!GetFileSizeEx(f, &size)) throw_win(utf8_path);  // destructor closes file_
  size_ = static_cast<uint64_t>(size.QuadPart);
  if (size_ == 0) return;  // an empty file cannot be mapped
  HANDLE m = CreateFileMappingW(f, nullptr, PAGE_READONLY, 0, 0, nullptr);
  if (!m) throw_win(utf8_path + ": map");
  mapping_ = m;
  void* view = MapViewOfFile(m, FILE_MAP_READ, 0, 0, 0);
  if (!view) throw_win(utf8_path + ": map view");
  data_ = static_cast<const char*>(view);
}

MappedFile::~MappedFile() {
  if (data_) UnmapViewOfFile(data_);
  if (mapping_) CloseHandle(static_cast<HANDLE>(mapping_));
  if (file_) CloseHandle(static_cast<HANDLE>(file_));
}
#else
[[noreturn]] static void throw_errno(const std::string& what) {
  int code = errno;
  throw NetError(code, what + ": " + error_text(code));
}

FileStamp file_stamp(const std::string& utf8_path) {
  struct stat sb;
  if (::stat(utf8_path.c_str(), &sb) != 0) throw_errno(utf8_path);
  FileStamp st;
  st.size = static_cast<uint64_t>(sb.st_size);
#ifdef __APPLE__
  st.mtime_ns = int64_t(sb.st_mtimespec.tv_sec) * 1000000000 + sb.st_mtimespec.tv_nsec;
#else
  st.mtime_ns = int64_t(sb.st_mtim.tv_sec) * 1000000000 + sb.st_mtim.tv_nsec;
#endif
  return st;
}

int64_t file_size_or_missing(const std::string& utf8_path) {
  struct stat sb;
  if (::stat(utf8_path.c_str(), &sb) != 0) {
    if (errno == ENOENT) return -1;
    throw_errno(utf8_path);
  }
  return static_cast<int64_t>(sb.st_size);
}

void remove_file(const std::string& utf8_path) {
  if (::unlink(utf8_path.c_str()) != 0 && errno != ENOENT) throw_errno("unlink " + utf8_path);
}

void make_parent_dirs(const std::string& utf8_path) {
  size_t cut = utf8_path.rfind('/');
  if (cut == std::string::npos || cut == 0) return;
  std::string dir = utf8_path.substr(0, cut);
  for (size_t i = 1; i <= dir.size(); ++i) {
    if (i != dir.size() && dir[i] != '/') continue;
    std::string part = dir.substr(0, i);
    if (::mkdir(part.c_str(), 0777) != 0 && errno != EEXIST) throw_errno("mkdir " + part);
  }
}

void replace_file(const std::string& from, const std::string& to) {
  if (::rename(from.c_str(), to.c_str()) != 0) throw_errno("rename " + from + " -> " + to);
}

void OutFile::open(const std::string& utf8_path, bool append) {
  close();
  path_ = utf8_path;
  FILE* f = std::fopen(utf8_path.c_str(), append ? "ab" : "wb");
  if (!f) throw_errno("cannot open " + utf8_path);
  f_ = f;
}

MappedFile::MappedFile(const std::string& utf8_path) {
#ifdef O_CLOEXEC
  int fd = ::open(utf8_path.c_str(), O_RDONLY | O_CLOEXEC);
#else
  int fd = ::open(utf8_path.c_str(), O_RDONLY);
#endif
  if (fd < 0) throw_errno(utf8_path);
  struct stat st;
  if (::fstat(fd, &st) != 0) {
    int code = errno;
    ::close(fd);
    throw NetError(code, utf8_path + ": " + error_text(code));
  }
  size_ = static_cast<uint64_t>(st.st_size);
  if (size_ > 0) {
    void* p = ::mmap(nullptr, static_cast<size_t>(size_), PROT_READ, MAP_SHARED, fd, 0);
    if (p == MAP_FAILED) {
      int code = errno;
      ::close(fd);
      throw NetError(code, utf8_path + ": mmap: " + error_text(code));
    }
#ifdef MADV_SEQUENTIAL
    ::madvise(p, static_cast<size_t>(size_), MADV_SEQUENTIAL);
#endif
    data_ = static_cast<const char*>(p);
  }
  ::close(fd);  // the mapping keeps the file alive
}

MappedFile::~MappedFile() {
  if (data_) ::munmap(const_cast<char*>(data_), static_cast<size_t>(size_));
}
#endif

void OutFile::write(const char* p, size_t n) {
  if (!f_) throw std::logic_error("OutFile is not open");
  if (n && std::fwrite(p, 1, n, static_cast<FILE*>(f_)) != n)
    throw NetError(errno, "write failed: " + path_);
}

void OutFile::close() {
  if (!f_) return;
  FILE* f = static_cast<FILE*>(f_);
  f_ = nullptr;
  std::fclose(f);
}

void OutFile::commit() {
  if (!f_) return;
  FILE* f = static_cast<FILE*>(f_);
  f_ = nullptr;
  if (std::fclose(f) != 0) throw NetError(errno, "write failed: " + path_);
}

std::string md5_file(const std::string& utf8_path, uint64_t offset, int64_t length) {
  MappedFile f(utf8_path);
  if (offset > f.size()) throw std::invalid_argument("offset is beyond the end of the file");
  uint64_t n = length < 0 ? f.size() - offset : static_cast<uint64_t>(length);
  if (offset + n > f.size()) throw std::invalid_argument("range is beyond the end of the file");
  Md5 h;
  if (n) h.update(f.data() + offset, static_cast<size_t>(n));
  return h.hex();
}

}  // namespace voxelmill::net
