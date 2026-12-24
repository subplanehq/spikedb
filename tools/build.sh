#!/bin/sh
# Builds the C library, its header and the WebAssembly module into target/.
# The module is built for size (--opt s), which makes graph search about a fifth slower.
set -eu
cd "$(dirname "$0")/.."
mkdir -p target
case "$(uname -s)" in Darwin) lib=libarterydb.dylib ;; *) lib=libarterydb.so ;; esac
blood build artery.capi --emit cdylib --emit-header target/artery.h -o "target/$lib"
BLOOD_WASM_LD="$PWD/tools/wasm-ld" \
  blood build artery.capi --emit cdylib --opt s --target wasm32-unknown-unknown -o target/arterydb.wasm
