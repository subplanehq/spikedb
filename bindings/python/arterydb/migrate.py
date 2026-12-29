"""Copies LanceDB tables into ArteryDB: `arterydb-migrate ./my_local_db`.

Each `<name>.lance` becomes `<name>.artery` in the same directory, or in `--to`, so afterwards only the
import line changes. The LanceDB files are read and never written. A table is built under a hidden
staging directory, checked, and renamed into place, so an interrupted run leaves no partial table.
"""

import argparse
import contextlib
import shutil
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pyarrow as pa

from . import _arrow
from .db import connect
from .exceptions import ArteryError, InvalidInputError

_SUFFIX = ".lance"
_TEXT_SETTINGS = {
    name: name
    for name in (
        "base_tokenizer", "language", "max_token_length", "lower_case", "stem", "remove_stop_words",
        "custom_stop_words", "with_position", "ascii_folding", "prefix_only", "split_identifiers", "split_on_numerics", "preserve_original", "index_operators",
    )
} | {"min_ngram_length": "ngram_min_length", "max_ngram_length": "ngram_max_length"}
_ENCODINGS = ("f32", "f16", "i8", "bit")


class MigrationError(Exception):
    pass


@dataclass
class Migrated:
    name: str
    rows: int
    path: Path | str
    skipped: list[str] = field(default_factory=list)


def find_tables(source: Path) -> list[Path]:
    """`source` itself if it is a table, else the tables in it."""
    if source.suffix == _SUFFIX and source.is_dir():
        return [source]
    if not source.is_dir():
        raise MigrationError(f"{source} is not a directory")
    tables = sorted(p for p in source.iterdir() if p.suffix == _SUFFIX and p.is_dir())
    if not tables:
        raise MigrationError(f"no {_SUFFIX} tables in {source}")
    return tables


def _open_lance(path: Path):
    try:
        import lance
    except ImportError as error:
        raise MigrationError("reading .lance files needs pylance: pip install 'arterydb[migrate]'") from error
    return lance.dataset(str(path))


def _metrics(dataset) -> dict[str, str]:
    """The metric of each indexed vector column, so searches keep ranking as they did."""
    metrics = {}
    for index in dataset.list_indices():
        details = dataset.stats.index_stats(index["name"])
        for part in details.get("indices", []):
            if metric := part.get("metric_type"):
                metrics[index["fields"][0]] = metric.lower()
    return metrics


def _text_settings(dataset) -> dict[str, dict]:
    """How each column indexed for text is split into words, as arguments of `Table.create_fts_index`."""
    settings = {}
    for index in dataset.list_indices():
        for part in dataset.stats.index_stats(index["name"]).get("indices", []):
            params = part.get("params", {})
            if "base_tokenizer" in params:
                chosen = {ours: params[name] for name, ours in _TEXT_SETTINGS.items() if name in params}
                settings[index["fields"][0]] = chosen
    return settings


def _plan(dataset, encoding: str, skip_unsupported: bool) -> tuple[pa.Schema, list[str]]:
    metrics = _metrics(dataset)
    fields, skipped, reasons = [], [], []
    for source in dataset.schema:
        try:
            [target] = _arrow.stored_schema(pa.schema([source]))
        except InvalidInputError as error:
            skipped.append(source.name)
            reasons.append(str(error))
            continue
        if _arrow.is_vector(target.type):
            bytes_ = pa.types.is_uint8(target.type.value_type)
            metric = metrics.get(source.name, "hamming" if bytes_ else "l2")
            if metric not in (("hamming",) if bytes_ else ("l2", "cosine", "dot")):
                raise MigrationError(f"column '{source.name}' is indexed by {metric}, which ArteryDB does not have")
            target = target.with_metadata({"artery.encoding": "u8" if bytes_ else encoding, "artery.metric": metric})
        fields.append(target)
    if skipped and not skip_unsupported:
        raise MigrationError("; ".join(reasons) + ". Pass --skip-unsupported to leave such columns out")
    if not fields:
        raise MigrationError("no column has a type ArteryDB stores")
    return pa.schema(fields), skipped


def _convert(batch: pa.RecordBatch, schema: pa.Schema) -> pa.Table:
    return _arrow.to_table(pa.Table.from_batches([batch]).select(schema.names), schema)


def _verify(dataset, table, rows: int) -> None:
    """Compares every stored value that is stored exactly. Vectors in a smaller encoding are not."""
    if (found := table.count_rows()) != rows:
        raise MigrationError(f"{found} rows arrived out of {rows}")
    exact = [
        f.name
        for f in table.schema
        if not _arrow.is_vector(f.type) or (f.metadata or {}).get(b"artery.encoding", b"f32") in (b"f32", b"u8")
    ]
    if not exact or rows == 0:
        return
    schema = pa.schema([table.schema.field(name) for name in exact])
    copied = table.search().select(exact).to_arrow().select(exact)
    at = 0
    for batch in dataset.to_batches(columns=exact, scan_in_order=True):
        expected = _convert(batch, schema)
        actual = copied.slice(at, expected.num_rows)
        for name in exact:
            if not actual.column(name).equals(expected.column(name)):
                raise MigrationError(f"column '{name}' differs within rows {at} to {at + expected.num_rows}")
        at += expected.num_rows


def migrate_table(
    source: Path,
    destination: Path | str,
    *,
    encoding: str = "f32",
    skip_unsupported: bool = False,
    batch_rows: int = 10_000,
    progress: Callable[[int, int], None] = lambda done, total: None,
    storage_options: dict[str, str] | None = None,
) -> Migrated:
    name = source.name.removesuffix(_SUFFIX)
    remote = isinstance(destination, str) and ("://" in destination)
    if remote:
        db = None
        try:
            db = connect(destination, storage_options=storage_options)
            if name in db.table_names():
                raise MigrationError(f"{destination}/{name}.artery exists already")
        finally:
            if db is not None:
                with contextlib.suppress(Exception):
                    db.close()
    else:
        destination = Path(destination)
        target = destination / f"{name}.artery"
        if target.exists():
            raise MigrationError(f"{target} exists already")
    dataset = _open_lance(source)
    schema, skipped = _plan(dataset, encoding, skip_unsupported)
    total = dataset.count_rows()
    if remote:
        db = table = None
        try:
            db = connect(destination, storage_options=storage_options)
            table = db.create_table(name, schema=schema)
            for column, settings in _text_settings(dataset).items():
                if column in schema.names:
                    table.create_fts_index(column, **settings)
            done = 0
            for batch in dataset.to_batches(columns=schema.names, batch_size=batch_rows, scan_in_order=True):
                if batch.num_rows:
                    table.add(_convert(batch, schema))
                    done += batch.num_rows
                    progress(done, total)
            if done:
                table.optimize()
            _verify(dataset, table, total)
            return Migrated(name, total, destination, skipped)
        except BaseException:
            if table is not None and db is not None:
                with contextlib.suppress(Exception):
                    db.drop_table(name)
            raise
        finally:
            if table is not None:
                with contextlib.suppress(Exception):
                    table.close()
            if db is not None:
                with contextlib.suppress(Exception):
                    db.close()
    destination.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".arterydb-migrate-", dir=destination))
    db = table = None
    try:
        db = connect(staging)
        table = db.create_table(name, schema=schema)
        for column, settings in _text_settings(dataset).items():
            if column in schema.names:
                table.create_fts_index(column, **settings)
        done = 0
        for batch in dataset.to_batches(columns=schema.names, batch_size=batch_rows, scan_in_order=True):
            if batch.num_rows:
                table.add(_convert(batch, schema))
                done += batch.num_rows
                progress(done, total)
        if done:
            table.optimize()
        _verify(dataset, table, total)
        table.close()
        table = None
        db.close()
        db = None
        (staging / target.name).rename(target)
    finally:
        if table is not None:
            with contextlib.suppress(Exception):
                table.close()
        if db is not None:
            with contextlib.suppress(Exception):
                db.close()
        shutil.rmtree(staging, ignore_errors=True)
    return Migrated(name, total, target, skipped)


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="arterydb-migrate", description="Copy LanceDB tables into ArteryDB.")
    parser.add_argument("source", type=Path, help="a LanceDB directory, or one .lance table")
    parser.add_argument(
        "--to", type=str, metavar="DIR", help="database directory or s3://bucket/prefix to write (default: next to the .lance tables)"
    )
    parser.add_argument("--table", action="append", metavar="NAME", help="migrate only this table; repeatable")
    parser.add_argument(
        "--storage-option", action="append", default=[], metavar="KEY=VALUE",
        help="storage option for s3:// (endpoint, region, keys, cache_dir); repeatable; AWS_* env vars also work",
    )
    parser.add_argument("--encoding", choices=_ENCODINGS, default="f32", help="how to store vectors (default: f32, exact)")
    parser.add_argument("--skip-unsupported", action="store_true", help="leave out columns of types ArteryDB does not store")
    options = parser.parse_args(arguments)
    storage_options: dict[str, str] = {}
    for item in options.storage_option:
        if "=" not in item:
            parser.error(f"--storage-option must be KEY=VALUE, not {item!r}")
        key, value = item.split("=", 1)
        storage_options[key] = value
    destination = options.to
    if destination is not None and "://" not in destination:
        destination = Path(destination)
    try:
        sources = find_tables(options.source)
        if options.table:
            by_name = {path.name.removesuffix(_SUFFIX): path for path in sources}
            if missing := [name for name in options.table if name not in by_name]:
                raise MigrationError(f"no such table: {', '.join(missing)}")
            sources = [by_name[name] for name in options.table]
    except MigrationError as error:
        print(f"arterydb-migrate: {error}", file=sys.stderr)
        return 1

    failures = 0
    for source in sources:
        def progress(done: int, total: int) -> None:
            if sys.stderr.isatty():
                print(f"\r{source.name}: {done:,} of {total:,} rows", end="", file=sys.stderr, flush=True)

        try:
            result = migrate_table(
                source,
                destination or source.parent,
                encoding=options.encoding,
                skip_unsupported=options.skip_unsupported,
                progress=progress,
                storage_options=storage_options or None,
            )
        except (MigrationError, ArteryError, OSError, ValueError) as error:
            failures += 1
            print(f"{source.name}: failed: {error}", file=sys.stderr)
            continue
        note = f", without {', '.join(result.skipped)}" if result.skipped else ""
        print(f"{source.name}: {result.rows:,} rows -> {result.path}{note}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
