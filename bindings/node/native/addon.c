/*
 * Runs the ArteryDB C ABI on threads of its own. One JavaScript function, `run`, covers every
 * call: an operation, a handle and up to two byte arrays in, a number or bytes out.
 *
 * The library is loaded at run time, so this file needs no ArteryDB header and one build of it serves
 * any library with the same ABI version.
 */
#define NAPI_VERSION 8
#include <node_api.h>

#ifdef _WIN32
#include <windows.h>
#include <process.h>
#else
#include <dlfcn.h>
#include <pthread.h>
#endif
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* The numbers are shared with src/driver.ts. */
enum op {
  OP_CONNECT, OP_DISCONNECT, OP_TABLE_NAMES, OP_CREATE_TABLE, OP_OPEN_TABLE, OP_DROP_TABLE,
  OP_CLOSE_TABLE, OP_SCHEMA, OP_ADD, OP_DELETE, OP_COUNT, OP_OPTIMIZE, OP_CREATE_INDEX, OP_SEARCH,
  OP_SEARCH_VECTOR, OP_VERIFY, OP_REPLACE_TABLE, OP_UPDATE, OP_MERGE, OP_CHANGE_COLUMNS,
  OP_OPTIMIZE_ONLY, OP_CLEAN, OP_VERSION, OP_VERSIONS, OP_OPEN_VERSION, OP_RESTORE, OP_TAG,
  OP_SET_AUTO_OPTIMIZE, OP_INDEX_STATS,
  OP_CURRENT_BRANCH, OP_BRANCHES, OP_CREATE_BRANCH, OP_CHECKOUT_BRANCH, OP_DELETE_BRANCH,
  OP_BRANCH_DIFF, OP_BRANCH_CHERRY_PICK, OP_CONNECT_WITH, OP_SET_VERIFY_ON_OPEN,
  OP_COUNT_OF
};

static struct {
  uint32_t (*abi_version)(void);
  size_t (*last_error)(uint8_t *, size_t);
  int32_t (*connect)(const uint8_t *, size_t, uint64_t *);
  int32_t (*connect_with)(const uint8_t *, size_t, const uint8_t *, size_t, uint64_t *);
  int32_t (*disconnect)(uint64_t);
  int32_t (*set_auto_optimize)(uint64_t, uint32_t);
  int32_t (*set_verify_on_open)(uint64_t, uint32_t);
  int32_t (*table_names)(uint64_t, uint64_t *);
  int32_t (*create_table)(uint64_t, const uint8_t *, size_t, const uint8_t *, size_t, uint64_t *);
  int32_t (*replace_table)(uint64_t, const uint8_t *, size_t, const uint8_t *, size_t, uint64_t *);
  int32_t (*open_table)(uint64_t, const uint8_t *, size_t, uint64_t *);
  int32_t (*drop_table)(uint64_t, const uint8_t *, size_t);
  int32_t (*table_close)(uint64_t);
  int32_t (*table_schema)(uint64_t, uint64_t *);
  int32_t (*table_add)(uint64_t, const uint8_t *, size_t);
  int32_t (*table_delete)(uint64_t, const uint8_t *, size_t, uint64_t *);
  int32_t (*table_update)(uint64_t, const uint8_t *, size_t, const uint8_t *, size_t, uint64_t *);
  int32_t (*table_merge)(uint64_t, const uint8_t *, size_t, const uint8_t *, size_t, uint64_t *);
  int32_t (*table_change_columns)(uint64_t, const uint8_t *, size_t, const uint8_t *, size_t);
  int32_t (*table_count)(uint64_t, const uint8_t *, size_t, uint64_t *);
  int32_t (*table_optimize)(uint64_t);
  int32_t (*table_optimize_only)(uint64_t);
  int32_t (*table_clean)(uint64_t, uint64_t, uint64_t *);
  int32_t (*table_version)(uint64_t, uint64_t *);
  int32_t (*table_versions)(uint64_t, uint64_t *);
  int32_t (*table_open_version)(uint64_t, uint64_t, uint64_t *);
  int32_t (*table_restore)(uint64_t, uint64_t);
  int32_t (*table_tag)(uint64_t, const uint8_t *, size_t);
  int32_t (*table_current_branch)(uint64_t, uint64_t *);
  int32_t (*table_branches)(uint64_t, uint64_t *);
  int32_t (*table_create_branch)(uint64_t, const uint8_t *, size_t, uint64_t *);
  int32_t (*table_checkout_branch)(uint64_t, const uint8_t *, size_t, uint64_t *);
  int32_t (*table_delete_branch)(uint64_t, const uint8_t *, size_t);
  int32_t (*table_branch_diff)(uint64_t, const uint8_t *, size_t, uint64_t *);
  int32_t (*table_branch_cherry_pick)(uint64_t, const uint8_t *, size_t, uint64_t *);
  uint64_t (*last_version)(void);
  int32_t (*table_verify)(uint64_t);
  int32_t (*table_create_index)(uint64_t, const uint8_t *, size_t);
  int32_t (*table_index_stats)(uint64_t, const uint8_t *, size_t, uint64_t *);
  int32_t (*table_search)(uint64_t, const uint8_t *, size_t, uint64_t *);
  int32_t (*table_search_vector)(uint64_t, const uint8_t *, size_t, const float *, size_t, uint64_t *);
  const uint8_t *(*result_data)(uint64_t, uint64_t *);
  int32_t (*result_free)(uint64_t);
  int32_t (*last_trap_code)(void);
  const char *(*last_trap_msg)(void);
} lib;

static bool loaded = false;

struct bytes {
  const uint8_t *data;
  size_t len;
  napi_ref ref; /* keeps the JavaScript array alive while a worker reads it */
};

struct call {
  struct call *next; /* while it waits for a thread */
  napi_deferred deferred;
  enum op op;
  uint64_t handle;
  struct bytes a, b;
  /* Filled in by the worker. */
  int32_t status;
  uint64_t number, version;
  uint8_t *result;
  size_t result_len;
  char *error;
};

/* Status for a library trap: outside the ABI's codes, and kind "Trap" in src/api/errors.ts. */
#define STATUS_TRAP 1000

static bool returns_bytes(enum op op) {
  return op == OP_TABLE_NAMES || op == OP_SCHEMA || op == OP_SEARCH || op == OP_SEARCH_VECTOR ||
         op == OP_UPDATE || op == OP_MERGE || op == OP_CLEAN || op == OP_VERSIONS || op == OP_INDEX_STATS ||
         op == OP_CURRENT_BRANCH || op == OP_BRANCHES || op == OP_BRANCH_DIFF || op == OP_BRANCH_CHERRY_PICK;
}

/* Whether the promise is for [answer, version] rather than the answer alone. */
static bool returns_version(enum op op) {
  return op == OP_ADD || op == OP_DELETE || op == OP_UPDATE || op == OP_MERGE || op == OP_CHANGE_COLUMNS;
}

/* The number that src/driver.ts wrote as eight bytes. */
static uint64_t eight(const uint8_t *from, size_t len) {
  uint64_t n = 0;
  if (len == sizeof n) memcpy(&n, from, sizeof n);
  return n;
}

static int32_t dispatch(struct call *c, uint64_t *out) {
  const uint8_t *a = c->a.data, *b = c->b.data;
  size_t an = c->a.len, bn = c->b.len;
  switch (c->op) {
    case OP_CONNECT: return lib.connect(a, an, out);
    case OP_CONNECT_WITH: return lib.connect_with(a, an, b, bn, out);
    case OP_DISCONNECT: return lib.disconnect(c->handle);
    case OP_TABLE_NAMES: return lib.table_names(c->handle, out);
    case OP_CREATE_TABLE: return lib.create_table(c->handle, a, an, b, bn, out);
    case OP_OPEN_TABLE: return lib.open_table(c->handle, a, an, out);
    case OP_DROP_TABLE: return lib.drop_table(c->handle, a, an);
    case OP_CLOSE_TABLE: return lib.table_close(c->handle);
    case OP_SCHEMA: return lib.table_schema(c->handle, out);
    case OP_ADD: return lib.table_add(c->handle, a, an);
    case OP_DELETE: return lib.table_delete(c->handle, a, an, out);
    case OP_COUNT: return lib.table_count(c->handle, a, an, out);
    case OP_OPTIMIZE: return lib.table_optimize(c->handle);
    case OP_CREATE_INDEX: return lib.table_create_index(c->handle, a, an);
    case OP_INDEX_STATS: return lib.table_index_stats(c->handle, a, an, out);
    case OP_SEARCH: return lib.table_search(c->handle, a, an, out);
    case OP_SEARCH_VECTOR:
      return lib.table_search_vector(c->handle, a, an, (const float *)b, bn / sizeof(float), out);
    case OP_VERIFY: return lib.table_verify(c->handle);
    case OP_REPLACE_TABLE: return lib.replace_table(c->handle, a, an, b, bn, out);
    case OP_UPDATE: return lib.table_update(c->handle, a, an, b, bn, out);
    case OP_MERGE: return lib.table_merge(c->handle, a, an, b, bn, out);
    case OP_CHANGE_COLUMNS: return lib.table_change_columns(c->handle, a, an, b, bn);
    case OP_OPTIMIZE_ONLY: return lib.table_optimize_only(c->handle);
    case OP_CLEAN: return lib.table_clean(c->handle, eight(a, an), out);
    case OP_VERSION: return lib.table_version(c->handle, out);
    case OP_VERSIONS: return lib.table_versions(c->handle, out);
    case OP_OPEN_VERSION: return lib.table_open_version(c->handle, eight(a, an), out);
    case OP_RESTORE: return lib.table_restore(c->handle, eight(a, an));
    case OP_TAG: return lib.table_tag(c->handle, a, an);
    case OP_CURRENT_BRANCH: return lib.table_current_branch(c->handle, out);
    case OP_BRANCHES: return lib.table_branches(c->handle, out);
    case OP_CREATE_BRANCH: return lib.table_create_branch(c->handle, a, an, out);
    case OP_CHECKOUT_BRANCH: return lib.table_checkout_branch(c->handle, a, an, out);
    case OP_DELETE_BRANCH: return lib.table_delete_branch(c->handle, a, an);
    case OP_BRANCH_DIFF: return lib.table_branch_diff(c->handle, a, an, out);
    case OP_BRANCH_CHERRY_PICK: return lib.table_branch_cherry_pick(c->handle, a, an, out);
    case OP_SET_AUTO_OPTIMIZE: return lib.set_auto_optimize(c->handle, eight(a, an) != 0);
    case OP_SET_VERIFY_ON_OPEN: return lib.set_verify_on_open(c->handle, eight(a, an) != 0);
    case OP_COUNT_OF: break;
  }
  return 1;
}

/* Copies out the message for the call that just failed on this thread. */
static char *last_error(void) {
  size_t len = lib.last_error(NULL, 0);
  char *text = malloc(len + 1);
  if (!text) return NULL;
  size_t now = lib.last_error((uint8_t *)text, len);
  text[now < len ? now : len] = 0;
  return text;
}

/* A trap makes any library call return zero, so success is only success once this says so. */
static bool trapped(struct call *c) {
  int32_t code = lib.last_trap_code();
  if (code == 0) return false;
  const char *why = lib.last_trap_msg();
  char text[512];
  snprintf(text, sizeof text, "the engine stopped on an internal error (%d): %s", code, why ? why : "");
  c->status = STATUS_TRAP;
  c->error = strdup(text);
  return true;
}

static void execute(struct call *c) {
  uint64_t out = 0;
  c->status = dispatch(c, &out);
  if (c->status != 0) {
    c->error = last_error();
    return;
  }
  if (trapped(c)) return;
  if (returns_version(c->op)) c->version = lib.last_version();
  if (!returns_bytes(c->op)) {
    c->number = out;
    return;
  }
  uint64_t len = 0;
  const uint8_t *from = lib.result_data(out, &len);
  if (trapped(c)) return;
  c->result = malloc(len ? len : 1);
  if (c->result) {
    if (len) memcpy(c->result, from, len);
    c->result_len = len;
  } else {
    c->status = STATUS_TRAP;
    c->error = strdup("out of memory");
  }
  lib.result_free(out);
}

/* `env` is NULL once JavaScript has ended, and its references with it. */
static void release(napi_env env, struct call *c) {
  if (env && c->a.ref) napi_delete_reference(env, c->a.ref);
  if (env && c->b.ref) napi_delete_reference(env, c->b.ref);
  free(c->result);
  free(c->error);
  free(c);
}

/* Settles the call's promise. */
static void complete(napi_env env, struct call *c) {
  napi_value value = NULL;
  if (c->status != 0) {
    napi_value code, message;
    napi_create_int32(env, c->status, &code);
    napi_create_string_utf8(env, c->error ? c->error : "", NAPI_AUTO_LENGTH, &message);
    /* [status, message]: src/driver.ts makes the error, which keeps its class in one place. */
    napi_create_array_with_length(env, 2, &value);
    napi_set_element(env, value, 0, code);
    napi_set_element(env, value, 1, message);
    napi_reject_deferred(env, c->deferred, value);
  } else {
    if (returns_bytes(c->op)) {
      void *into = NULL;
      napi_value buffer;
      if (napi_create_arraybuffer(env, c->result_len, &into, &buffer) == napi_ok) {
        if (c->result_len) memcpy(into, c->result, c->result_len);
        napi_create_typedarray(env, napi_uint8_array, c->result_len, buffer, 0, &value);
      }
    } else {
      napi_create_bigint_uint64(env, c->number, &value);
    }
    if (value && returns_version(c->op)) {
      napi_value answer = value, version;
      napi_create_bigint_uint64(env, c->version, &version);
      napi_create_array_with_length(env, 2, &value);
      napi_set_element(env, value, 0, answer);
      napi_set_element(env, value, 1, version);
    }
    if (value) {
      napi_resolve_deferred(env, c->deferred, value);
    } else {
      napi_value error;
      napi_get_and_clear_last_exception(env, &error);
      napi_reject_deferred(env, c->deferred, error);
    }
  }
  release(env, c);
}

/*
 * The threads. Node's own take turns, so a search would find what the last one left in memory in the
 * cache of another processor, which doubles its time. Here the thread that worked last works next,
 * and another one only starts or wakes when calls overlap.
 */
#ifdef _WIN32
typedef SRWLOCK lock_t;
typedef CONDITION_VARIABLE signal_t;
typedef HANDLE thread_t;
#define THREAD_RESULT unsigned __stdcall
static void lock_init(lock_t *l) { InitializeSRWLock(l); }
static void lock_free(lock_t *l) { (void)l; }
static void lock(lock_t *l) { AcquireSRWLockExclusive(l); }
static void unlock(lock_t *l) { ReleaseSRWLockExclusive(l); }
static void signal_init(signal_t *s) { InitializeConditionVariable(s); }
static void signal_free(signal_t *s) { (void)s; }
static void signal_wait(signal_t *s, lock_t *l) { SleepConditionVariableSRW(s, l, INFINITE, 0); }
static void signal_send(signal_t *s) { WakeConditionVariable(s); }
static void thread_join(thread_t t) {
  WaitForSingleObject(t, INFINITE);
  CloseHandle(t);
}
#else
typedef pthread_mutex_t lock_t;
typedef pthread_cond_t signal_t;
typedef pthread_t thread_t;
#define THREAD_RESULT void *
static void lock_init(lock_t *l) { pthread_mutex_init(l, NULL); }
static void lock_free(lock_t *l) { pthread_mutex_destroy(l); }
static void lock(lock_t *l) { pthread_mutex_lock(l); }
static void unlock(lock_t *l) { pthread_mutex_unlock(l); }
static void signal_init(signal_t *s) { pthread_cond_init(s, NULL); }
static void signal_free(signal_t *s) { pthread_cond_destroy(s); }
static void signal_wait(signal_t *s, lock_t *l) { pthread_cond_wait(s, l); }
static void signal_send(signal_t *s) { pthread_cond_signal(s); }
static void thread_join(thread_t t) { pthread_join(t, NULL); }
#endif

/* As much as Node's threads have. macOS would give half a megabyte. */
#define STACK_SIZE (8u << 20)

struct worker {
  struct pool *pool;
  thread_t thread;
  signal_t wake;
  struct call *job;
  struct worker *next_idle, *next;
};

/* One for each JavaScript environment, of which every `Worker` is one. */
struct pool {
  lock_t lock;
  /* The worker idle for the shortest time comes first. */
  struct worker *idle;
  struct worker *all;
  uint32_t count, most;
  /* Calls that wait because all `most` threads are busy. */
  struct call *first, *last;
  bool stopping;
  napi_threadsafe_function done;
  /* Calls not settled yet. Used by JavaScript's thread only. */
  uint32_t open;
};

static THREAD_RESULT work(void *data) {
  struct worker *me = data;
  struct pool *pool = me->pool;
  lock(&pool->lock);
  while (true) {
    while (!me->job && !pool->stopping) signal_wait(&me->wake, &pool->lock);
    struct call *c = me->job;
    if (!c) break;
    unlock(&pool->lock);
    execute(c);
    lock(&pool->lock);
    /* Being ready again before the answer is out makes sure that the next call comes here. */
    me->job = pool->first;
    if (me->job) {
      pool->first = me->job->next;
    } else {
      me->next_idle = pool->idle;
      pool->idle = me;
    }
    unlock(&pool->lock);
    if (napi_call_threadsafe_function(pool->done, c, napi_tsfn_nonblocking) != napi_ok) release(NULL, c);
    lock(&pool->lock);
  }
  unlock(&pool->lock);
  return 0;
}

static bool start(struct worker *w) {
#ifdef _WIN32
  w->thread = (HANDLE)_beginthreadex(NULL, STACK_SIZE, work, w, STACK_SIZE_PARAM_IS_A_RESERVATION, NULL);
  return w->thread != NULL;
#else
  pthread_attr_t how;
  pthread_attr_init(&how);
  pthread_attr_setstacksize(&how, STACK_SIZE);
  bool started = pthread_create(&w->thread, &how, work, w) == 0;
  pthread_attr_destroy(&how);
  return started;
#endif
}

/* Gives `c` to a thread. False if there is none and none can be started. */
static bool submit(struct pool *pool, struct call *c) {
  lock(&pool->lock);
  struct worker *w = pool->idle;
  if (w) {
    pool->idle = w->next_idle;
    w->job = c;
    signal_send(&w->wake);
  } else if (pool->count < pool->most && (w = calloc(1, sizeof *w))) {
    w->pool = pool;
    w->job = c;
    signal_init(&w->wake);
    if (start(w)) {
      w->next = pool->all;
      pool->all = w;
      pool->count++;
    } else {
      signal_free(&w->wake);
      free(w);
      w = NULL;
    }
  }
  bool taken = w || pool->count > 0;
  if (!w && taken) {
    if (pool->first) pool->last->next = c;
    else pool->first = c;
    pool->last = c;
  }
  unlock(&pool->lock);
  return taken;
}

/* On JavaScript's thread, for each call that ended. */
static void settle(napi_env env, napi_value unused, void *context, void *data) {
  (void)unused;
  struct pool *pool = context;
  if (!env) {
    release(NULL, data);
    return;
  }
  complete(env, data);
  /* Only calls under way keep the process running. */
  if (--pool->open == 0) napi_unref_threadsafe_function(env, pool->done);
}

/* JavaScript ends: waits for the calls under way, which read its memory, and drops the others. */
static void stop(void *data) {
  struct pool *pool = data;
  lock(&pool->lock);
  pool->stopping = true;
  while (pool->first) {
    struct call *c = pool->first;
    pool->first = c->next;
    release(NULL, c);
  }
  for (struct worker *w = pool->all; w; w = w->next) signal_send(&w->wake);
  unlock(&pool->lock);
  while (pool->all) {
    struct worker *w = pool->all;
    pool->all = w->next;
    thread_join(w->thread);
    signal_free(&w->wake);
    free(w);
  }
  napi_release_threadsafe_function(pool->done, napi_tsfn_abort);
}

static void free_pool(napi_env env, void *data, void *hint) {
  (void)env;
  (void)hint;
  struct pool *pool = data;
  lock_free(&pool->lock);
  free(pool);
}

static struct pool *new_pool(napi_env env, uint32_t most) {
  struct pool *pool = calloc(1, sizeof *pool);
  if (!pool) return NULL;
  lock_init(&pool->lock);
  pool->most = most;
  napi_value name;
  if (napi_create_string_utf8(env, "arterydb", NAPI_AUTO_LENGTH, &name) != napi_ok ||
      napi_create_threadsafe_function(env, NULL, NULL, name, 0, 1, pool, free_pool, pool, settle, &pool->done) != napi_ok) {
    free_pool(env, pool, NULL);
    return NULL;
  }
  napi_unref_threadsafe_function(env, pool->done);
  /* Runs before Node ends the function above, as the last hook added is the first to run. */
  napi_add_env_cleanup_hook(env, stop, pool);
  napi_set_instance_data(env, pool, NULL, NULL);
  return pool;
}

static napi_value fail(napi_env env, const char *message) {
  napi_throw_error(env, NULL, message);
  return NULL;
}

/* Reads a Uint8Array, or leaves `out` empty for null. */
static bool take_bytes(napi_env env, napi_value value, struct bytes *out) {
  napi_valuetype type;
  if (napi_typeof(env, value, &type) != napi_ok) return false;
  if (type == napi_null || type == napi_undefined) return true;
  napi_typedarray_type kind;
  void *data = NULL;
  size_t len = 0;
  if (napi_get_typedarray_info(env, value, &kind, &len, &data, NULL, NULL) != napi_ok) return false;
  if (kind != napi_uint8_array) return false;
  if (len == 0) return true;
  out->data = data;
  out->len = len;
  return napi_create_reference(env, value, 1, &out->ref) == napi_ok;
}

/* run(op: number, handle: bigint, a: Uint8Array | null, b: Uint8Array | null): Promise */
static napi_value run(napi_env env, napi_callback_info info) {
  size_t argc = 4;
  napi_value argv[4];
  napi_get_cb_info(env, info, &argc, argv, NULL, NULL);
  struct pool *pool = NULL;
  napi_get_instance_data(env, (void **)&pool);
  if (!loaded || !pool) return fail(env, "the ArteryDB library is not loaded");
  if (argc != 4) return fail(env, "run takes four arguments");

  struct call *c = calloc(1, sizeof *c);
  if (!c) return fail(env, "out of memory");
  uint32_t op = 0;
  bool lossless = false;
  napi_value promise;
  if (napi_get_value_uint32(env, argv[0], &op) != napi_ok || op >= OP_COUNT_OF ||
      napi_get_value_bigint_uint64(env, argv[1], &c->handle, &lossless) != napi_ok || !lossless ||
      !take_bytes(env, argv[2], &c->a) || !take_bytes(env, argv[3], &c->b)) {
    release(env, c);
    return fail(env, "run was given the wrong arguments");
  }
  c->op = (enum op)op;
  if (napi_create_promise(env, &c->deferred, &promise) != napi_ok) {
    release(env, c);
    return fail(env, "could not start the call");
  }
  if (!submit(pool, c)) {
    c->status = STATUS_TRAP;
    c->error = strdup("could not start a thread");
    complete(env, c);
    return promise;
  }
  if (pool->open++ == 0) napi_ref_threadsafe_function(env, pool->done);
  return promise;
}

/* Opens the library at a UTF-8 path. */
static void *open_library(const char *path) {
#ifdef _WIN32
  int len = MultiByteToWideChar(CP_UTF8, 0, path, -1, NULL, 0);
  wchar_t *wide = malloc((size_t)len * sizeof *wide);
  if (!wide) return NULL;
  MultiByteToWideChar(CP_UTF8, 0, path, -1, wide, len);
  void *so = (void *)LoadLibraryW(wide);
  free(wide);
  return so;
#else
  return dlopen(path, RTLD_NOW | RTLD_LOCAL);
#endif
}

static void *symbol_in(void *so, const char *name) {
#ifdef _WIN32
  return (void *)GetProcAddress((HMODULE)so, name);
#else
  return dlsym(so, name);
#endif
}

static const char *open_error(void) {
#ifdef _WIN32
  static char text[64];
  snprintf(text, sizeof text, "Windows could not load the ArteryDB library: error %lu", GetLastError());
  return text;
#else
  return dlerror();
#endif
}

/* load(path: string, threads: number): number, the library's ABI version. */
static napi_value load(napi_env env, napi_callback_info info) {
  size_t argc = 2, len = 0;
  uint32_t threads = 0;
  napi_value argv[2], version;
  napi_get_cb_info(env, info, &argc, argv, NULL, NULL);
  if (argc != 2 || napi_get_value_string_utf8(env, argv[0], NULL, 0, &len) != napi_ok ||
      napi_get_value_uint32(env, argv[1], &threads) != napi_ok || threads == 0) {
    return fail(env, "load takes a path and a number of threads");
  }
  if (!loaded) {
    char *path = malloc(len + 1);
    if (!path) return fail(env, "out of memory");
    napi_get_value_string_utf8(env, argv[0], path, len + 1, &len);
    void *so = open_library(path);
    if (!so) {
      napi_value failed = fail(env, open_error());
      free(path);
      return failed;
    }
    free(path);

    *(void **)&lib.abi_version = symbol_in(so, "artery_abi_version");
    if (!lib.abi_version) return fail(env, "this is not an ArteryDB library");
#define NEED(field, symbol) \
  if (!(*(void **)&lib.field = symbol_in(so, symbol))) return fail(env, "the ArteryDB library lacks " symbol)
    NEED(last_error, "artery_last_error");
    NEED(connect, "artery_connect");
    NEED(connect_with, "artery_connect_with");
    NEED(disconnect, "artery_disconnect");
    NEED(set_auto_optimize, "artery_set_auto_optimize");
    NEED(set_verify_on_open, "artery_set_verify_on_open");
    NEED(table_names, "artery_table_names");
    NEED(create_table, "artery_create_table");
    NEED(replace_table, "artery_replace_table");
    NEED(open_table, "artery_open_table");
    NEED(drop_table, "artery_drop_table");
    NEED(table_close, "artery_table_close");
    NEED(table_schema, "artery_table_schema");
    NEED(table_add, "artery_table_add");
    NEED(table_delete, "artery_table_delete");
    NEED(table_update, "artery_table_update");
    NEED(table_merge, "artery_table_merge");
    NEED(table_change_columns, "artery_table_change_columns");
    NEED(table_count, "artery_table_count");
    NEED(table_optimize, "artery_table_optimize");
    NEED(table_optimize_only, "artery_table_optimize_only");
    NEED(table_clean, "artery_table_clean");
    NEED(table_version, "artery_table_version");
    NEED(table_versions, "artery_table_versions");
    NEED(table_open_version, "artery_table_open_version");
    NEED(table_restore, "artery_table_restore");
    NEED(table_tag, "artery_table_tag");
    NEED(table_current_branch, "artery_table_current_branch");
    NEED(table_branches, "artery_table_branches");
    NEED(table_create_branch, "artery_table_create_branch");
    NEED(table_checkout_branch, "artery_table_checkout_branch");
    NEED(table_delete_branch, "artery_table_delete_branch");
    NEED(table_branch_diff, "artery_table_branch_diff");
    NEED(table_branch_cherry_pick, "artery_table_branch_cherry_pick");
    NEED(last_version, "artery_last_version");
    NEED(table_verify, "artery_table_verify");
    NEED(table_create_index, "artery_table_create_index");
    NEED(table_index_stats, "artery_table_index_stats");
    NEED(table_search, "artery_table_search");
    NEED(table_search_vector, "artery_table_search_vector");
    NEED(result_data, "artery_result_data");
    NEED(result_free, "artery_result_free");
    NEED(last_trap_code, "blood_last_trap_code");
    NEED(last_trap_msg, "blood_last_trap_msg");
#undef NEED
    loaded = true;
  }
  struct pool *pool = NULL;
  napi_get_instance_data(env, (void **)&pool);
  if (!pool && !new_pool(env, threads)) return fail(env, "could not get ready for calls");
  napi_create_uint32(env, lib.abi_version(), &version);
  return version;
}

NAPI_MODULE_INIT() {
  napi_property_descriptor all[] = {
    {"load", NULL, load, NULL, NULL, NULL, napi_enumerable, NULL},
    {"run", NULL, run, NULL, NULL, NULL, napi_enumerable, NULL},
  };
  napi_define_properties(env, exports, 2, all);
  return exports;
}
