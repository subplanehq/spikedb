#!/bin/sh
# Every check there is: run it before you push, because there is no CI. Needs blood, clang 16+,
# wasm-ld, node 22.18+ and python3 with pytest.
set -eu
cd "$(dirname "$0")/.."
blood pkg fetch
blood check
blood lint pkg/
blood test
blood test --release
tools/build.sh
python3 -m pytest -q bindings/python
for package in node wasm; do
  (cd "bindings/$package" && npm ci --silent && npm run --silent build && npm test --silent)
done
