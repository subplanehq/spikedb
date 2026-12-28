<h1 align="center">ArteryDB</h1>

<p align="center">
  <strong>Embedded vector, BM25 and metadata hybrid search in Blood.</strong><br>
  <sub>Drop-in LanceDB compatibility · Zero-copy mmap · Local, S3 and browser Wasm</sub>
</p>

<p align="center">
  <a href="#quickstart">Quickstart</a> &nbsp;·&nbsp;
  <a href="bindings/python/README.md">Python</a> &nbsp;·&nbsp;
  <a href="bindings/node/README.md">Node</a> &nbsp;·&nbsp;
  <a href="bindings/wasm/README.md">Wasm</a> &nbsp;·&nbsp;
  <a href="ARCHITECTURE.md">Architecture</a> &nbsp;·&nbsp;
  <a href="docs/format.md">Format</a> &nbsp;·&nbsp;
  <a href="docs/abi.md">C ABI</a>
</p>

<hr>

ArteryDB is an embedded vector, BM25 and metadata hybrid search engine written
in [Blood](https://blood-lang.org). It queries zero-copy `mmap` segments inside
your application process on local disk or S3, and the same core runs in the
browser through WebAssembly.

ArteryDB is drop-in compatible with LanceDB in Python and TypeScript: change
one import and keep your existing tables. Migrate existing data with
`tools/migrate`, which writes a `.artery` table beside each `.lance` one.

## Capabilities

| Capability | What it gives you |
|---|---|
| **Vector + BM25 hybrid** | In-graph HNSW and Vamana search fused with an LZ4-compressed BM25 index using RRF or weighted scoring. |
| **Metadata pre-filtering** | Roaring-bitmap filters are applied inside graph search, before candidates are scored. |
| **Zero-copy mmap & cold start** | Segments map directly from disk; a small header opens a table without reading the index. |
| **Crash-safe storage & S3** | WAL commits, atomic manifests and deterministic crash recovery, with native S3 storage and a local mmap cache. |
| **Versioning & copy-on-write branches** | Branches, versions, tags and cleanup share immutable segments. |
| **Drop-in LanceDB bindings** | Python and TypeScript clients mirror the LanceDB API; Wasm keeps the query and table API in memory or OPFS. |
| **Tiny Wasm build** | The browser package stays under 150 KB gzipped by shipping only the Blood core and lazily loaded features. |

## Quickstart

Migrate existing LanceDB tables with `tools/migrate ./my_local_db`, which
writes a `.artery` table beside each `.lance` one. Each binding README lists
the exact differences from LanceDB.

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

Install with `pip install arterydb`. Local paths, `file://` URIs and `s3://`
stores are supported, with branches, embedding functions, rerankers and
`verify()`. [bindings/python](bindings/python/README.md) lists LanceDB parity.

### TypeScript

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

Install with `npm install arterydb`. The native Node client covers the same
storage, branch, reranker and verification surface. The WebAssembly build in
[bindings/wasm](bindings/wasm/README.md) keeps the query and table API in memory
or OPFS, without S3, branches or embedding functions. See
[bindings/node](bindings/node/README.md) for exact differences from LanceDB.

## Design targets

| Metric | Target | Strategy |
| :--- | :--- | :--- |
| **1M Vectors (768d, int8) p50 / p99** | `< 0.5 ms` / `< 1 ms` | `@derive(std.SoA)` + AVX-512 / NEON SIMD kernels |
| **Hybrid (Vector + BM25 + Filter) p99** | `< 1 ms` | In-graph bitmap pre-filtering + SIMD block-max WAND |
| **Cold Start Time** | `< 2 ms` | Zero-copy `mmap` header + lazy page hydration |
| **Memory Overhead** | `< 1.2x` raw quantized data | Compact Vamana/HNSW neighbor lists + binary quantization |
| **Wasm Bundle Size (gzipped)** | `< 150 KB` | Zero-bloat Blood core, no heavy runtime dependencies |

[benchmarks/README.md](benchmarks/README.md) measures ArteryDB against LanceDB,
Qdrant Edge and USearch, reproducibly.

## Building

```sh
tools/install-blood.sh
export PATH="$HOME/.blood/bin:$PATH"
just check
```

## Documentation

| Where | For |
|---|---|
| [Architecture](ARCHITECTURE.md) | Package map, data flow and system design |
| [On-disk format](docs/format.md) | Manifest, segments and format change rules; frozen for local tables |
| [C ABI](docs/abi.md) | FFI boundary, types and status codes |
| [Design laws](docs/laws.md) | Whole-system laws and verification gates |
| [CODE_RULES.md](CODE_RULES.md) | Implementation design laws |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Setup, checks and pull request rules |
| [AGENTS.md](AGENTS.md) | Contributor and agent workflow |
| [Python bindings](bindings/python/README.md) | Python API and LanceDB differences |
| [Node bindings](bindings/node/README.md) | TypeScript API and LanceDB differences |
| [Wasm bindings](bindings/wasm/README.md) | Browser and edge build |
| [Benchmarks](benchmarks/README.md) | Reproducible performance measurements |
| [Rematch](benchmarks/results/rematch.md) | ArteryDB and Qdrant Edge side by side, wins and losses |
| [Smoke tests](smoke/README.md) | Real use cases on LanceDB and ArteryDB |
| [.github/SECURITY.md](.github/SECURITY.md) | Reporting a vulnerability privately |

## License

Dual-licensed under [LICENSE-APACHE](LICENSE-APACHE) and [LICENSE-MIT](LICENSE-MIT).
The stemmers and stop words in `pkg/text` come from the
[Snowball project](https://snowballstem.org), whose BSD licence is in
`pkg/text/languages.blood`. The dictionaries in `data` come from
[ICU](https://icu.unicode.org), and their licences, which go with every copy,
are beside them.
