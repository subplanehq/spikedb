#!/bin/sh
# Builds the C library, its header and the WebAssembly module into target/.
# The module is built for size, except its search loops: see tools/wasm-cc. bindings/wasm then runs
# Binaryen on it.
set -eu
cd "$(dirname "$0")/.."
mkdir -p target
case "$(uname -s)" in
  Darwin) lib=libarterydb.dylib ;;
  MINGW*|MSYS*) lib=arterydb.dll ;;
  *) lib=libarterydb.so ;;
esac
blood build artery.capi --emit cdylib --emit-header target/artery.h -o "target/$lib"
# The library looks for it next to itself. The licence has to go with it.
cp data/arterydb-icu-1.* target/
BLOOD_CC="$PWD/tools/wasm-cc" BLOOD_WASM_LD="$PWD/tools/wasm-ld" \
  blood build artery.capi --emit cdylib --opt s --symbols --target wasm32-unknown-unknown -o target/arterydb.wasm
