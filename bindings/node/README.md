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

Calls run on Node's worker threads. Searches run side by side, and keep running during `optimize`. A
call sees every change made before it, by this process or another: any number of processes and worker
threads can read and write one table. Node has four such threads unless `UV_THREADPOOL_SIZE` says
otherwise.

A write is on the disk when its promise resolves. Searches do not check stored rows for damage by the
disk, so they can return damaged ones: `await table.verify()` reads the whole table and rejects with kind
`Corrupt` if there is any, and `optimize` refuses to copy it. Keep a copy of data you cannot make again.

## Coming from LanceDB

Change the import. What is here behaves as in `@lancedb/lancedb`, except:

- Every integer column comes back as `bigint`, not only `Int64`.
- A vector in a result is a `Float32Array` that also has an Arrow vector's `get` and `toArray`.
- A vector of the wrong length is an error, not a null.
- `add` and `delete` do not return a version, because tables have no versions.
- Text search works without an index, and the index has no options.
- `apache-arrow` is needed only for `toArrow`, `schema` and `for await`.

Not here: versions and tags, `update`, `mergeInsert`, changing columns, embedding functions, reranking
with your own code, `distanceRange`, `orderBy`, remote databases, and columns of other types than
booleans, integers, doubles, strings and `Float32` vectors. `nprobes` and `refineFactor` are accepted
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
