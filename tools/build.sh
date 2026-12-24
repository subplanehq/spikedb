#!/bin/sh
# Builds the C library, its header and the WebAssembly module into target/.
set -eu
cd "$(dirname "$0")/.."
mkdir -p target
case "$(uname -s)" in Darwin) lib=libarterydb.dylib ;; *) lib=libarterydb.so ;; esac
blood build artery.capi --emit cdylib --emit-header target/artery.h -o "target/$lib"
BLOOD_WASM_LD="$PWD/tools/wasm-ld" \
  blood build artery.capi --emit cdylib --target wasm32-unknown-unknown -o target/arterydb.wasm
