#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
blood pkg fetch
blood check
blood lint pkg/
BLOOD_TEST_TIMEOUT_MS=60000 blood test
blood test --release
tools/build.sh
node --test tools/wasm-small.test.mjs
python3 -m pytest -q tools bindings/python benchmarks smoke
for package in node wasm; do
  (cd "bindings/$package" && npm ci --silent && npm run --silent build && npm test --silent)
done
python3 -m pytest -q tests/safety
