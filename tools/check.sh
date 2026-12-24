#!/bin/sh
# Every check there is: run it before you push, because there is no CI. Needs blood, clang 16+,
# wasm-ld and python3 with pytest, numpy and pyarrow. With lancedb, pandas and pylance too, it also
# compares the Python package to LanceDB.
set -eu
cd "$(dirname "$0")/.."
blood pkg fetch
blood check
blood lint pkg/
blood test
blood test --release
tools/build.sh
python3 -m pytest -q bindings/python benchmarks
