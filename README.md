# ArteryDB

**The fastest embedded vector & hybrid search engine on Earth. Written in [Blood](https://blood-lang.org). Drop-in compatible with LanceDB.**

ArteryDB is a zero-bloat, local-first retrieval engine built from first principles for one job: **sub-millisecond hybrid search (dense vectors + BM25 + metadata filtering) directly inside your application process.**

No Docker containers. No network hops. No lakehouse overhead. Just bare-metal SIMD throughput with the API ergonomics you already use.

---

## Why ArteryDB?

Modern local AI—agents, desktop apps, CLI tools, and edge RAG pipelines—should not have to choose between **convenience** and **raw speed**.

* **LanceDB** pioneered embedded vector search, but has evolved into a heavyweight multimodal data lakehouse. Its columnar disk-first architecture optimizes for terabyte-scale ML training pipelines at the expense of query latency. In our measurements its vector search p99 was 12.9 ms with the default IVF-PQ index and 4.1 ms with HNSW, and its filtered hybrid search p99 was 59 ms and 69 ms.
* **Qdrant & Milvus** deliver great HNSW speed. Run as servers, they add a service to operate and a network round trip to every lookup. Both also have embedded versions: Milvus Lite, which its authors aim at local development and small workloads, and **Qdrant Edge**, the fastest embedded engine we measured apart from ArteryDB, and the one to beat. Its p99 was 0.4 ms for vector search and 4.5 ms for filtered hybrid search, but it took 4.5 seconds to open the table.

*(Measured on [999,000 passages of Wikipedia](benchmarks/results/wiki-1m.md), 768 dimensions, top 10, one query at a time, on a 4-core 2.1 GHz Xeon. Each engine ran at its cheapest setting that reached 95% recall@10. LanceDB 0.42.1, Qdrant Edge 0.10.0; Milvus Lite was not measured.)*

On the same rows, ArteryDB's p99 is 0.2 ms for vector search and 2.1 ms for filtered hybrid search, and the table opens in 2.4 ms. At equal recall it is about twice as fast as Qdrant Edge at vector search, from 95 to 99%. It does not win everywhere: on 3,000,000 harder rows Qdrant Edge is faster with a filter that keeps 1 row in 100, and only it reached 99% recall with int8 vectors. It also needs less memory to build an index. [The rematch](benchmarks/results/rematch.md) lists both sides.

**ArteryDB eliminates the trade-off.** It strips away the lakehouse bloat and server tax to give you **SQLite-like embedded simplicity with hardware-limit HNSW/Vamana speed.**

---

## The Goal

ArteryDB is built around four non-negotiable engineering targets:

1. **Sub-Millisecond p99 Latency:** `< 1 ms` p99 on 1M+ quantized vectors with pre-filtered metadata and BM25 fusion on consumer NVMe/CPU.
2. **5x–10x Faster Than LanceDB:** Beat embedded columnar engines on both cold-start and warm hybrid retrieval while maintaining `> 95%` recall@10.
3. **Zero-Friction Drop-In Migration:** Swap a single import line in Python or TypeScript to migrate existing LanceDB workloads—no schema rewrites, no infrastructure changes.
4. **Mathematically Verified Storage:** Zero silent index corruption, zero leaked file descriptors, and deterministic crash recovery proven before a single byte hits production.

---

## Drop-In Replacement for LanceDB

ArteryDB exposes a C-ABI (`ffi`) core wrapped in idiomatic Python and TypeScript bindings that mirror the LanceDB client API.

### Python

```python
# Before:
# import lancedb

# After:
import arterydb as lancedb

db = lancedb.connect("./my_local_db")

table = db.create_table("documents", data=[
    {"id": 1, "text": "Zero-copy memory mapped HNSW", "vector": [0.12, 0.84, ...], "tag": "systems"},
    {"id": 2, "text": "Deterministic crash recovery in Blood", "vector": [0.45, 0.21, ...], "tag": "storage"},
])

# Hybrid search (Dense Vector + BM25 + Pre-filter) in a single in-process pass
results = (
    table.search(query_type="hybrid")
    .vector([0.10, 0.80, ...])
    .text("memory mapped vector engine")
    .where("tag = 'systems'")
    .limit(10)
    .to_list()
)
```

Bring your existing tables along first with `tools/migrate ./my_local_db`, which writes a `.artery` table beside each `.lance` one. [bindings/python](bindings/python/README.md) lists what matches LanceDB and what does not.

### TypeScript / Edge / Browser

```typescript
import * as arterydb from "arterydb";

const db = await arterydb.connect("./my_local_db");
const table = await db.openTable("documents");

const results = await table
  .search(queryVector)
  .where("tag = 'systems'")
  .limit(10)
  .toArray();
```

---

## Architecture: Why Blood?

Writing ArteryDB in **Blood** instead of Rust or C++ isn't a novelty—it unlocks structural advantages directly on the search hot path:

* **Native Structure-of-Arrays (`@derive(std.SoA)`):** Vector search is memory-bandwidth bound. Blood's compile-time `@derive(std.SoA)` lays out quantized vector blocks (`int8`, `float16`, 1-bit binary), graph adjacency lists, and filter bitmaps in contiguous, SIMD-aligned columns with zero manual boilerplate.
* **Single-Pass Hybrid Engine:** Combines an in-graph filtered **HNSW / Vamana (DiskANN)** vector index with a **compressed BM25 inverted index** (using Blood's built-in `lz4` and `zstd`) and Reciprocal Rank Fusion (RRF)—all executing over zero-copy `mmap` segments.
* **Predictable Tail Latencies (Zero GC + Linear Types):** No garbage collector pauses. Linear resource types (`std.os.Fd`, background compaction handles) enforce at compile time that file descriptors and memory mappings are never leaked on error paths.
* **Deterministic Crash & Invariant Verification:** Using Blood's typed effects (`needs` / `provide`), the entire storage layer (WAL, `mmap` page commits, graph mutations) runs against a deterministic simulated filesystem and clock. Combined with Blood's built-in finite model checker (`verify`), we fuzz and prove crash consistency and graph invariants under arbitrary power-loss scenarios.
* **Tiny WebAssembly Footprint:** Because Blood compiles to WebAssembly binaries ~25% smaller than Rust, the exact same ArteryDB core runs natively in the browser for local-first AI apps.

---

## Design Targets

| Metric | Target | Strategy |
| :--- | :--- | :--- |
| **1M Vectors (768d, int8) p50 / p99** | `< 0.5 ms` / `< 1 ms` | `@derive(std.SoA)` + AVX-512 / NEON SIMD kernels |
| **Hybrid (Vector + BM25 + Filter) p99** | `< 1 ms` | In-graph bitmap pre-filtering + SIMD block-max WAND |
| **Cold Start Time** | `< 2 ms` | Zero-copy `mmap` header + lazy page hydration |
| **Memory Overhead** | `< 1.2x` raw quantized data | Compact Vamana/HNSW neighbor lists + binary quantization |
| **Wasm Bundle Size (gzipped)** | `< 150 KB` | Zero-bloat Blood core, no heavy runtime dependencies |

*(Note: ArteryDB is in active early development. [benchmarks](benchmarks/README.md) measures it against LanceDB, Qdrant Edge and USearch, reproducibly.)*

---

## Roadmap

### Phase 1: The Bare-Metal Core (Pure Blood)
* [x] SoA-backed vector storage with `float32`, `float16`, `int8`, and 1-bit binary quantization
* [x] SIMD distance kernels (Cosine, L2, Dot Product)
* [ ] Zero-copy `mmap` HNSW & Vamana graph index with deterministic crash-safe WAL
* [ ] Formal invariant & power-loss simulation suite via Blood `verify` + typed effects

### Phase 2: Hybrid Retrieval Engine
* [ ] Compressed BM25 inverted index (`lz4` / `zstd`) with Block-Max WAND
* [ ] Roaring-bitmap metadata pre-filtering integrated directly into graph traversal
* [ ] Native RRF & weighted linear score fusion

### Phase 3: Drop-In LanceDB Compatibility
* [ ] C-ABI (`ffi`) layer for zero-copy Arrow / buffer exchange
* [ ] Python package (`pip install arterydb`) with LanceDB API parity (`connect`, `create_table`, `search`, `where`, `limit`)
* [ ] Node.js / TypeScript bindings (`npm install arterydb`)
* [ ] Automated `.lance` to `.artery` one-command migration tool

### Phase 4: Everywhere Else
* [ ] Browser & Edge WebAssembly build (`arterydb-wasm`)
* [ ] Optional thin HTTP/gRPC single-node server wrapper once Blood's TLS/networking reaches 1.0

---

## Building

```sh
tools/install-blood.sh                 # the pinned Blood compiler, into ~/.blood
export PATH="$HOME/.blood/bin:$PATH"
tools/check.sh                         # check, lint, test, and build the C library and Wasm module
```

You also need Clang 16+, `wasm-ld`, Python 3.10+ with pytest, numpy and pyarrow, and Node 22.18+. The TypeScript packages are in [bindings/node](bindings/node/README.md) and [bindings/wasm](bindings/wasm/README.md). [docs/architecture.md](docs/architecture.md) maps the code, [docs/format.md](docs/format.md) defines the files on disk, and [docs/abi.md](docs/abi.md) the C ABI.

---

## Project Status

ArteryDB is currently **pre-alpha**, tracking the Blood compiler's evolution. The on-disk format is [frozen](docs/format.md): every later version opens the local tables written since 25 December 2026. The immediate focus is locking down the SIMD distance kernels, and deterministic storage engine before opening the Python/TS bindings.

## License

Apache-2.0 / MIT dual-licensed. The stemmers and stop words in `pkg/text` come from the
[Snowball project](https://snowballstem.org), whose BSD licence is in `pkg/text/languages.blood`. The dictionaries
in `data` come from [ICU](https://icu.unicode.org), and their licences, which go with every copy, are beside them.
