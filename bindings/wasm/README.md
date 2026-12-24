# arterydb-wasm

ArteryDB in a browser or at the edge. The API is that of [`arterydb`](../node/README.md); this page is
about what differs.

```typescript
import * as arterydb from "arterydb-wasm";

const db = await arterydb.connect("my_db"); // in memory
```

## Keeping a database

Browsers let only a dedicated worker, and one at a time, keep files that a synchronous engine can use:

```typescript
// worker.js
const storage = await arterydb.BrowserStorage.open();
const db = await arterydb.connect("my_db", { storage });
```

If another tab has the storage open this fails with `error.kind === "Locked"`. `storage.close()` lets go
of it.

To send a ready-made database to a page, put its files in memory first:

```typescript
const storage = new arterydb.MemoryStorage();
storage.write("my_db/documents.artery/…", bytes); // each file of the table's directory
const db = await arterydb.connect("my_db", { storage });
```

`storage.entries()` gives the files back.

## Loading the module

The engine comes in four files. `connect` fetches `arterydb.wasm`, which stores, filters and deletes rows
and searches vectors. `arterydb-text.wasm` is fetched by the first text or hybrid search, and
`arterydb-extras.wasm`, along with the text file, the first time a call needs it: `optimize`,
`createIndex`, `update`, `mergeInsert`, replacing or dropping a table, changing its columns, deletes once
they add up to 1,024 rows that were not optimized yet, computed columns, text searches for phrases, near misses, all words or combinations, columns with the positions of
words, lists, storing columns of dates and other less common types, and filters with functions,
arithmetic, casts, dates, `ILIKE` or `IS TRUE`. The first regular expression in a filter or a computed
column fetches `arterydb-regex.wasm` and the rest. That call takes longer once, and calls made after it wait
their turn. If a file cannot be loaded, the call fails with `error.kind === "Io"`, having changed nothing,
and the next one tries again.

A page that has to work offline gets all four at the start, or adds them to what its service worker keeps:

```typescript
await arterydb.preload();
```

They are fetched from beside the script, which bundlers that understand `new URL("…", import.meta.url)`
handle for you. Otherwise tell `init` where they are before connecting. Edge runtimes that compile modules
when you deploy pass the modules themselves:

```typescript
import module from "arterydb-wasm/arterydb.wasm";
import text from "arterydb-wasm/arterydb-text.wasm";
import extras from "arterydb-wasm/arterydb-extras.wasm";
import regex from "arterydb-wasm/arterydb-regex.wasm";
await arterydb.init(module, { text, extras, regex });
```

They have to be from the same version of the package, which is checked.

Everything runs on the calling thread, so use a worker if building an index would hold up the page.
A segment being searched is held in the module's memory, which cannot exceed 4 GB.

## Working on it

```sh
tools/build.sh                  # the engine, from the repository root
cd bindings/wasm
npm ci && npm run build && npm test
```

`npm run build` prints the gzipped sizes. The browser tests need Chromium, or `ARTERYDB_CHROMIUM` set to one.
`src/files.ts` is the other side of `pkg/webfs`.
