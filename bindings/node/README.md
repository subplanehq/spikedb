# arterydb

Vector, text and hybrid search inside your Node process, with the LanceDB API.

```typescript
import * as arterydb from "arterydb";

const db = await arterydb.connect("./my_local_db");
const table = await db.createTable("documents", [
  { id: 1, text: "Zero-copy memory mapped HNSW", vector: [0.12, 0.84], tag: "systems" },
  { id: 2, text: "Deterministic crash recovery", vector: [0.45, 0.21], tag: "storage" },
]);

await table.search([0.1, 0.8]).where("tag = 'systems'").limit(10).toArray(); // by vector
await table.search("crash recovery").toArray(); // by text
await table.query().nearestTo([0.1, 0.8]).fullTextSearch("crash recovery").toArray(); // both
```

Calls run on threads of the package's own, up to one for each processor and at least four, so
`UV_THREADPOOL_SIZE` does not matter. Searches run side by side, and keep running during `optimize`. A call sees every change made before it, by this process or another: any number of
processes and `Worker`s can read and write one table.

A write is on the disk when its promise resolves. Searches do not check stored rows for damage by the
disk, so they can return damaged ones: `await table.verify()` reads the whole table and rejects with kind
`Corrupt` if there is any, and `optimize` refuses to copy it. Keep a copy of data you cannot make again.

## Coming from LanceDB

Change the import. What is here behaves as in `@lancedb/lancedb`, except:

- A list in a result is an array that also has an Arrow vector's `get` and `toArray`, and a struct is a
  plain object.
- A `Date` in a new table makes a timestamp column, and a `Uint8Array` a column of bytes. As in LanceDB,
  moments come back as milliseconds since 1970.
- A decimal is a string, such as `"12.34"`, both ways.
- A `Uint8Array` in a column whose name has `vector` or `embedding` in it is a vector of bytes, compared by
  `hamming` distance. In any other column it is bytes.
- A vector in a result is a `Float32Array` that also has an Arrow vector's `get` and `toArray`.
- A vector of the wrong length is an error, not a null.
- Old versions stay for 7 days, as in LanceDB, and take space until `optimize()` finds them older than that. To
  keep them longer, tag them or use `autoOptimize: false`. Opening and reading a table removes none. To free the space of deleted rows now, call `optimize({ cleanupOlderThan: new Date() })`. Tagged versions stay. In a
  browser only the newest version is kept, so `checkout`, `restore`, `listVersions` and `tags` fail there.
- Tables run `optimize()` by themselves, in the background on one core, once 10,000 new or deleted rows wait for
  it. `connect(path, { autoOptimize: false })` leaves it to you. Until it is done new rows are found by scanning, so
  call `optimize()` after a large `add` if you want fast searches right away: it uses every core. It makes a new
  version and can change `_rowid`s, so do not keep those. On Windows and in browsers it does not run by itself.
- `restore` also takes a version or a tag, and `optimize` returns nothing.
- Text search works without an index. `Index.fts` has LanceDB's 18 languages (in a browser only
  English) and its tokenizers `simple`, `whitespace`, `raw`, `ngram`, `code`, and outside browsers `icu` and
  `icu/split`, and refuses others. For `code` it also
  takes `splitIdentifiers`, `splitOnNumerics`, `preserveOriginal` and `indexOperators`. `withPosition` lets you
  search for phrases, in double quotes or with `PhraseQuery`. `MatchQuery` with `fuzziness`, `BoostQuery`,
  `MultiMatchQuery` and `BooleanQuery` give LanceDB's results. In English accents go
  before stems, so "resume" also finds "résumé".
- `apache-arrow` is needed only for `toArrow`, `schema` and `for await`.

Not here: branches, embedding functions, reranking
with your own code, `distanceRange`, `orderBy`, remote databases, and columns of unsigned 64-bit
integers, maps and unions. Filters can only ask `IS NULL` of bytes, decimals and vectors. `nprobes` and `refineFactor` are accepted
and do nothing; use `ef` to trade speed for recall.

## Working on it

```sh
tools/build.sh                  # the engine, from the repository root
cd bindings/node
npm ci && npm run build && npm test
```

`src/api` is the API, shared with `bindings/wasm`. It calls the engine through `src/api/driver.ts`, which
`src/driver.ts` implements with the addon in `native/addon.c`. `ARTERYDB_LIBRARY` names another build of
the engine to load.
