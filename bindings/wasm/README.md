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

`arterydb.wasm` is fetched from beside the script, which bundlers that understand
`new URL("…", import.meta.url)` handle for you. Otherwise tell `init` where it is before connecting.
Edge runtimes that compile modules when you deploy pass the module itself:

```typescript
import module from "arterydb-wasm/arterydb.wasm";
await arterydb.init(module);
```

Everything runs on the calling thread, so use a worker if building an index would hold up the page.
A segment being searched is held in the module's memory, which cannot exceed 4 GB.

## Working on it

```sh
tools/build.sh                  # the engine, from the repository root
cd bindings/wasm
npm ci && npm run build && npm test
```

`npm run build` prints the gzipped size. The browser tests need Chromium, or `ARTERYDB_CHROMIUM` set to one.
`src/files.ts` is the other side of `pkg/webfs`.
