<h1 align="center">SpikeDB</h1>

<p align="center">
  <strong>Embedded vector, BM25 and metadata hybrid search in Blood.</strong><br>
  <sub>LanceDB-compatible API · Zero-copy mmap · Local, S3 and browser Wasm</sub>
</p>

<p align="center">
  <a href="#quickstart">Quickstart</a> &nbsp;·&nbsp;
  <a href="#benchmarks">Benchmarks</a> &nbsp;·&nbsp;
  <a href="bindings/python/README.md">Python</a> &nbsp;·&nbsp;
  <a href="bindings/node/README.md">Node</a> &nbsp;·&nbsp;
  <a href="bindings/wasm/README.md">Wasm</a> &nbsp;·&nbsp;
  <a href="ARCHITECTURE.md">Architecture</a> &nbsp;·&nbsp;
  <a href="docs/format.md">Format</a> &nbsp;·&nbsp;
  <a href="docs/abi.md">C ABI</a>
</p>

![SpikeDB, Qdrant Edge and LanceDB compared on search time, start, memory and disk. SpikeDB is best in all of them.](benchmarks/chart.svg)

SpikeDB is an embedded vector, BM25 and metadata hybrid search engine written
in [Blood](https://blood-lang.org). It queries zero-copy `mmap` segments inside
your application process on local disk or S3, and the same core runs in the
browser through WebAssembly.

SpikeDB has the LanceDB API in Python and TypeScript: migrate your tables with
`tools/migrate`, which writes a `.artery` table beside each `.lance` one, then
change one import. Each binding's README lists the differences.

**SpikeDB is a preview.** It is version 0.0.1 and not on PyPI or npm yet. Its
tests run on x86-64 Linux; builds for macOS, Windows and ARM exist but are not
fully tested. The format of tables on local disk is
[frozen](docs/format.md#changing-the-format): later versions will open them.

## Capabilities

| Capability | What it gives you |
|---|---|
| **Vector + BM25 hybrid** | HNSW graph search fused with a compressed BM25 index, by RRF or weighted scores. |
| **Metadata pre-filtering** | Roaring-bitmap filters are applied inside graph search, before candidates are scored. |
| **Zero-copy mmap & cold start** | Segments map directly from disk; a small header opens a table without reading the index. |
| **Crash-safe storage & S3** | WAL commits, atomic manifests and deterministic crash recovery, with native S3 storage and a local mmap cache. |
| **Versioning & copy-on-write branches** | Branches, versions, tags and cleanup share immutable segments. |
| **LanceDB-compatible bindings** | Python and TypeScript clients mirror the LanceDB API; Wasm keeps the query and table API in memory or OPFS. |
| **Tiny Wasm build** | The browser package starts with under 150 KB gzipped, and loads text search and rarer features when first used. |

## Quickstart

Build the engine first. It needs Clang 16 or later and `wasm-ld`; see
[CONTRIBUTING.md](CONTRIBUTING.md#prerequisites).

```sh
git clone https://github.com/subplanehq/spikedb && cd spikedb
tools/install-blood.sh
export PATH="$HOME/.blood/bin:$PATH"
tools/build.sh
```

### Python

```sh
python3 -m pip install -e bindings/python
```

```python
import spikedb as lancedb

db = lancedb.connect("./my_local_db")

table = db.create_table("documents", data=[
    {"id": 1, "text": "Zero-copy memory mapped HNSW", "vector": [0.12, 0.84], "tag": "systems"},
    {"id": 2, "text": "Deterministic crash recovery in Blood", "vector": [0.45, 0.21], "tag": "storage"},
])

# Vector, text and filter in one in-process pass
results = (
    table.search(query_type="hybrid")
    .vector([0.10, 0.80])
    .text("memory mapped vector engine")
    .where("tag = 'systems'")
    .limit(10)
    .to_list()
)
```

Local paths, `file://` URIs and `s3://` stores are supported, with branches,
embedding functions, rerankers and `verify()`.
[bindings/python](bindings/python/README.md) lists what differs from LanceDB.

### TypeScript

```sh
(cd bindings/node && npm ci && npm run build)
npm install ./bindings/node
```

```typescript
import * as spikedb from "spikedb";

const db = await spikedb.connect("./my_local_db");
const table = await db.openTable("documents");

const results = await table
  .search([0.1, 0.8])
  .where("tag = 'systems'")
  .limit(10)
  .toArray();
```

The native Node client covers the same storage, branch, reranker and
verification surface. The WebAssembly build in
[bindings/wasm](bindings/wasm/README.md) keeps the query and table API in memory
or OPFS, without S3, branches or embedding functions. See
[bindings/node](bindings/node/README.md) for exact differences from LanceDB.

## Benchmarks

Measured on 2026-12-30 with 998,999 passages of Wikipedia, 768 dimensions
stored as int8, on one shared 4-core cloud machine. Each engine runs inside the
Python process at its cheapest setting that finds 95% of the true nearest 10,
one search at a time. The filter keeps 1 row in 10, and hybrid search uses it
too. Medians of three rounds; the default index of LanceDB ran in one.

<details>
<summary>All results, with LanceDB's default index</summary>

| | SpikeDB | Qdrant Edge 0.10.0 | LanceDB 0.42.1, HNSW | LanceDB, default index |
|---|---|---|---|---|
| Vector search, typical | **0.15 ms** | 0.40 ms | 2.6 ms | 8.8 ms |
| Vector search, slowest 1% | **0.23 ms** | 0.54 ms | 3.1 ms | 10 ms |
| Filtered search, typical | **0.48 ms** | 0.79 ms | 16 ms | 19 ms |
| Filtered search, slowest 1% | **0.66 ms** | 0.93 ms | 26 ms | 21 ms |
| Hybrid search, typical | **1.21 ms** | 1.83 ms | 21 ms | 24 ms |
| Hybrid search, slowest 1% | **1.73 ms** | 4.5 ms | 44 ms | 43 ms |
| First result after opening | **9.5 ms** | 4.5 s | 1.3 s | 25 ms |
| Memory while searching | 1.0 GB | 5.8 GB | 1.3 GB | **0.3 GB** |
| Disk after clean-up | **1.7 GB** | 5.9 GB | 4.6 GB | 3.8 GB |

Bold marks the best. The chart shows LanceDB's HNSW index, its fastest here.

</details>

The machine's speed drifts, so we also let SpikeDB and Qdrant Edge's fastest
setup take turns in one process. At equal recall, from 95 to 99%, SpikeDB was
1.9 to 2.4 times as fast at vector search, and 1.3 to 9.6 times with the five
filters measured.

Where SpikeDB is behind: building an index of a million rows takes 7.5 GB of
memory, and 3.4 GB in Qdrant Edge. LanceDB's default index uses less memory
while searching. On 3 million harder vectors, int8 search stops short of 99%
recall, and Qdrant Edge is faster with a filter that keeps 1 row in 100.
[The rematch](benchmarks/results/rematch.md) has every win and loss.

### Design targets

For a million rows of 768 dimensions, stored as int8:

| Metric | Target | Measured | |
| :--- | :--- | :--- | :--- |
| **Vector search p50 / p99** | `< 0.5 ms` / `< 1 ms` | 0.15 ms / 0.23 ms | met |
| **Hybrid search p99** (vector, BM25, filter) | `< 1 ms` | 1.7 ms | not yet |
| **Opening a table, cold** | `< 2 ms` | 1.9 ms | met |
| **First result after opening, cold** | `< 2 ms` | 9.5 ms | not yet |
| **Memory while searching** | `< 1.2x` the int8 vectors | 1.36x | not yet |
| **Wasm bundle at the start, gzipped** | `< 150 KB` | 149.8 KB | met |

To measure it yourself, after `tools/build.sh`:

```sh
python3 -m pip install -r benchmarks/requirements.txt
python3 benchmarks/run.py --data wiki-1m   # downloads 3 GB, needs 20 GB of disk, takes hours
```

## Development

There is no CI, so run every check yourself before a pull request.
[CONTRIBUTING.md](CONTRIBUTING.md) has the setup.

```sh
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
| [Rematch](benchmarks/results/rematch.md) | SpikeDB and Qdrant Edge side by side, wins and losses |
| [Smoke tests](smoke/README.md) | Real use cases on LanceDB and SpikeDB |
| [.github/SECURITY.md](.github/SECURITY.md) | Reporting a vulnerability privately |

## License

Dual-licensed under [LICENSE-APACHE](LICENSE-APACHE) and [LICENSE-MIT](LICENSE-MIT).
The stemmers and stop words in `pkg/text` come from the
[Snowball project](https://snowballstem.org), whose BSD licence is in
`pkg/text/languages.blood`. The dictionaries in `data` come from
[ICU](https://icu.unicode.org), and their licences, which go with every copy,
are beside them.
