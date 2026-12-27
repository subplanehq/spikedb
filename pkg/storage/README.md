# artery.storage

Defines durable table persistence—manifests, WAL frames, segments, versions, branches, S3, and recovery—as the only ArteryDB package doing I/O through `std.sys.Fs` and a native-only S3 client. Callers consume mapped bytes and replayable operations rather than file handles.

## Entry points

- `package.blood` — declares `artery.storage`, its capabilities, and its `artery.core`, `artery.format`, `xml`, and `http` dependencies.
- `storage.blood` — `Table` open/create/publish/append/refresh/replay, `Mapped` segment reads and verification, and shared-writer locks.
- `tables.blood` — database-level table listing, drop/replace, and remote S3 table entry points.
- `files.blood`, `replace.blood` — `std.sys.Fs` wrappers, error mapping, durable directory/lock helpers, and atomic file replacement.
- `manifest.blood` — manifest encode/decode, live-file sweeping, and crash-cleanup rules.
- `log.blood` — WAL framing, `Op` encode/decode, torn-tail recovery, notes, and `LogReader`.
- `codec.blood`, `columns.blood` — schema/row/column codecs and segment column/validity encoding and in-place `SegmentColumns` reads.
- `versions.blood` — version history, tags, `open_version`, `restore`, and `forget`.
- `branches.blood` — copy-on-write branches (`BRANCH-*`), shared `COUNTERS`, and branch lifecycles.
- `object_store.blood` — S3 protocol: cache mirror, conditional head CAS, remote lock lease, counters, and orphan sweep.
- `s3.blood` — native pure-Blood S3 client: URI/options, SigV4, XML, retries, conditional/multipart requests.

## Tests

```sh
blood test pkg/storage/
```

Power-loss sweeps over `std.sys.SimFs` live in `pkg/storage/storage_tests.blood`; other suites
cover crash sessions, protocol models, WAL damage, shared writers, tables, replacement, object-store faults, and S3.

## Gates

```sh
just check
```

Overview: [ARCHITECTURE.md](../../ARCHITECTURE.md#3-package-map--dependency-boundaries) and [docs/format.md](../../docs/format.md)
