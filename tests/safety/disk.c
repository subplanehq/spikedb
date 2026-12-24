/*
 * Preloaded into a process, this stands between it and the files under $DISK_ROOT. It can write down
 * every change in order, so that disk.py can work out what a power loss would leave; kill the process
 * in the middle of any change; or make changes fail.
 *
 *   DISK_TRACE    where to write the changes down
 *   DISK_KILL_AT  the change to die in, counted from 1; half of a write is done first
 *   DISK_FAIL_AT  the first change to fail, half done if it is a write
 *   DISK_FAIL_FOR how many changes fail from there on, 1 if not set
 *   DISK_ERRNO    what they fail with, EIO if not set. With ENOSPC only what needs space counts.
 *
 * A program writes notes for the trace to $DISK_ROOT/notes. They are not changes and never fail, and
 * the note "heal\n" ends all failures.
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <pthread.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/uio.h>
#include <unistd.h>

#define FILES 4096
#define REAL(name) ((__typeof__(&name))dlsym(RTLD_NEXT, #name))

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static char *paths[FILES]; /* of the open files under the root */
static char root[PATH_MAX];
static int trace = -1;
static long count, kill_at, fail_at, fail_for = 1;
static int fail_with = EIO;

static long number(const char *name, long otherwise) {
  const char *text = getenv(name);
  return text ? atol(text) : otherwise;
}

__attribute__((constructor)) static void start(void) {
  const char *at = getenv("DISK_ROOT");
  if (!at) return;
  snprintf(root, sizeof root, "%s/", at);
  kill_at = number("DISK_KILL_AT", 0);
  fail_at = number("DISK_FAIL_AT", 0);
  fail_for = number("DISK_FAIL_FOR", 1);
  fail_with = (int)number("DISK_ERRNO", EIO);
  const char *to = getenv("DISK_TRACE");
  if (to) trace = REAL(open)(to, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
}

/* The path under the root that `path` names, or NULL. */
static char *inside(int dir, const char *path) {
  char full[2 * PATH_MAX];
  if (!root[0] || !path) return NULL;
  if (path[0] == '/' || dir == AT_FDCWD) {
    snprintf(full, sizeof full, "%s", path);
  } else {
    if (dir < 0 || dir >= FILES || !paths[dir]) return NULL;
    snprintf(full, sizeof full, "%s%s/%s", root, paths[dir], path);
  }
  size_t skip = strlen(root);
  if (!strncmp(full, root, skip)) return strdup(full + skip);
  if (!strncmp(full, root, skip - 1) && !full[skip - 1]) return strdup("");
  return NULL;
}

static int is_notes(const char *path) { return !strcmp(path, "notes"); }

/* op, path length, second length, offset, data length, then the three. */
static void record(char op, const char *path, const char *second, uint64_t at, const void *data, uint32_t len) {
  if (trace < 0) return;
  uint32_t a = (uint32_t)strlen(path), b = second ? (uint32_t)strlen(second) : 0;
  char head[21];
  head[0] = op;
  memcpy(head + 1, &a, 4);
  memcpy(head + 5, &b, 4);
  memcpy(head + 9, &at, 8);
  memcpy(head + 17, &len, 4);
  struct iovec parts[4] = {{head, 21}, {(void *)path, a}, {(void *)second, b}, {(void *)data, len}};
  size_t whole = 21 + (size_t)a + b + len;
  if (writev(trace, parts, 4) != (ssize_t)whole) abort();
}

enum fate { DO, DIE, FAIL };

/* Counts one change. */
static enum fate next(int needs_space) {
  if (fail_with == ENOSPC && fail_at && !needs_space) return DO;
  count++;
  if (kill_at && count == kill_at) return DIE;
  if (fail_at && count >= fail_at && count - fail_at < fail_for) return FAIL;
  return DO;
}

static void die(void) {
  kill(getpid(), SIGKILL);
  for (;;) pause();
}

/* Runs `call` as one change that is not a write: it happens or it does not. */
#define CHANGE(needs_space, call, write_down)       \
  ({                                                \
    pthread_mutex_lock(&lock);                      \
    enum fate fate = next(needs_space);             \
    if (fate == DIE) die();                         \
    __typeof__(call) made = -1;                     \
    if (fate == FAIL) errno = fail_with;            \
    else if ((made = call) >= 0) { write_down; }    \
    int why = errno;                                \
    pthread_mutex_unlock(&lock);                    \
    errno = why;                                    \
    made;                                           \
  })

static int open_as(int dir, const char *path, int flags, mode_t mode) {
  __typeof__(&openat) really = REAL(openat);
  char *name = inside(dir, path);
  int changes = 0, fresh = 0, fd;
  if (name && !is_notes(name) && (flags & (O_CREAT | O_TRUNC))) {
    struct stat there;
    fresh = fstatat(dir, path, &there, AT_SYMLINK_NOFOLLOW) != 0;
    changes = (fresh && (flags & O_CREAT)) || (!fresh && (flags & O_TRUNC) && there.st_size > 0);
  }
  if (changes) {
    fd = CHANGE(fresh, really(dir, path, flags, mode), record(fresh ? 'C' : 'T', name, NULL, 0, NULL, 0));
  } else {
    fd = really(dir, path, flags, mode);
  }
  if (fd >= 0 && fd < FILES) {
    char *old = paths[fd];
    paths[fd] = name;
    free(old);
  } else {
    free(name);
  }
  return fd;
}

#define MODE                                        \
  mode_t mode = 0;                                  \
  if (flags & (O_CREAT | __O_TMPFILE)) {            \
    va_list more;                                   \
    va_start(more, flags);                          \
    mode = va_arg(more, mode_t);                    \
    va_end(more);                                   \
  }

int open(const char *path, int flags, ...) { MODE return open_as(AT_FDCWD, path, flags, mode); }
int open64(const char *path, int flags, ...) { MODE return open_as(AT_FDCWD, path, flags, mode); }
int openat(int dir, const char *path, int flags, ...) { MODE return open_as(dir, path, flags, mode); }
int openat64(int dir, const char *path, int flags, ...) { MODE return open_as(dir, path, flags, mode); }

static const char *tracked(int fd) { return fd >= 0 && fd < FILES ? paths[fd] : NULL; }

int close(int fd) {
  if (tracked(fd)) {
    free(paths[fd]);
    paths[fd] = NULL;
  }
  return REAL(close)(fd);
}

/* `at` is -1 to write where the file stands. */
static ssize_t write_as(int fd, const void *data, size_t len, off_t at) {
  __typeof__(&write) plain = REAL(write);
  __typeof__(&pwrite) placed = REAL(pwrite);
  const char *name = tracked(fd);
#define WRITE(n) (at < 0 ? plain(fd, data, n) : placed(fd, data, n, at))
  if (!name) return WRITE(len);
  pthread_mutex_lock(&lock);
  ssize_t made;
  int why;
  if (is_notes(name)) {
    if (len == 5 && !memcmp(data, "heal\n", 5)) fail_at = 0;
    record('N', name, NULL, 0, data, (uint32_t)len);
    made = WRITE(len);
    why = errno;
  } else {
    uint64_t from = at < 0 ? (uint64_t)lseek(fd, 0, SEEK_CUR) : (uint64_t)at;
    enum fate fate = next(1);
    size_t some = fate == DO ? len : len / 2;
    made = WRITE(some);
    why = errno;
    if (made > 0) record('W', name, NULL, from, data, (uint32_t)made);
    if (fate == DIE) die();
    if (fate == FAIL) {
      made = -1;
      why = fail_with;
    }
  }
  pthread_mutex_unlock(&lock);
  errno = why;
  return made;
}

ssize_t write(int fd, const void *data, size_t len) { return write_as(fd, data, len, -1); }
ssize_t pwrite(int fd, const void *data, size_t len, off_t at) { return write_as(fd, data, len, at); }
ssize_t pwrite64(int fd, const void *data, size_t len, off_t at) { return write_as(fd, data, len, at); }

static int truncate_as(int fd, off_t len) {
  __typeof__(&ftruncate) really = REAL(ftruncate);
  const char *name = tracked(fd);
  if (!name) return really(fd, len);
  return CHANGE(0, really(fd, len), record('T', name, NULL, (uint64_t)len, NULL, 0));
}

int ftruncate(int fd, off_t len) { return truncate_as(fd, len); }
int ftruncate64(int fd, off_t len) { return truncate_as(fd, len); }

static int sync_as(int fd, __typeof__(&fsync) really) {
  const char *name = tracked(fd);
  if (!name) return really(fd);
  return CHANGE(0, really(fd), record('S', name, NULL, 0, NULL, 0));
}

int fsync(int fd) { return sync_as(fd, REAL(fsync)); }
int fdatasync(int fd) { return sync_as(fd, REAL(fdatasync)); }

int renameat(int from_dir, const char *from, int to_dir, const char *to) {
  __typeof__(&renameat) really = REAL(renameat);
  char *a = inside(from_dir, from), *b = inside(to_dir, to);
  int made = a && b ? CHANGE(0, really(from_dir, from, to_dir, to), record('R', a, b, 0, NULL, 0))
                    : really(from_dir, from, to_dir, to);
  free(a);
  free(b);
  return made;
}
int rename(const char *from, const char *to) { return renameat(AT_FDCWD, from, AT_FDCWD, to); }

int unlinkat(int dir, const char *path, int flags) {
  __typeof__(&unlinkat) really = REAL(unlinkat);
  char *name = inside(dir, path);
  int made = name ? CHANGE(0, really(dir, path, flags), record('U', name, NULL, 0, NULL, 0)) : really(dir, path, flags);
  free(name);
  return made;
}
int unlink(const char *path) { return unlinkat(AT_FDCWD, path, 0); }
int rmdir(const char *path) { return unlinkat(AT_FDCWD, path, AT_REMOVEDIR); }

int mkdirat(int dir, const char *path, mode_t mode) {
  __typeof__(&mkdirat) really = REAL(mkdirat);
  char *name = inside(dir, path);
  int made = name ? CHANGE(1, really(dir, path, mode), record('M', name, NULL, 0, NULL, 0)) : really(dir, path, mode);
  free(name);
  return made;
}
int mkdir(const char *path, mode_t mode) { return mkdirat(AT_FDCWD, path, mode); }
