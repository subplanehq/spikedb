#!/bin/sh
# Every check there is: run it before you push, because there is no CI. Needs blood, clang 16+,
# wasm-ld, node 22.18+ and python3 with pytest, numpy and pyarrow. With lancedb, pandas and pylance
# too, it also compares the Python package to LanceDB, and runs the use cases in smoke/ on both.
set -eu
cd "$(dirname "$0")/.."
blood pkg fetch
blood check
blood lint pkg/
# Two tests that build many graphs come near the usual 30 seconds in a debug build.
BLOOD_TEST_TIMEOUT_MS=60000 blood test
blood test --release
tools/build.sh
node --test tools/wasm-small.test.mjs
python3 -m pytest -q tools bindings/python benchmarks smoke
for package in node wasm; do
  (cd "bindings/$package" && npm ci --silent && npm run --silent build && npm test --silent)
done
# Needs the Node package built.
python3 -m pytest -q tests/safety
