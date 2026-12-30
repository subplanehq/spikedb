#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
mkdir -p target
case "$(uname -s)" in
  Darwin) lib=libspikedb.dylib ;;
  MINGW*|MSYS*) lib=spikedb.dll ;;
  *) lib=libspikedb.so ;;
esac
blood build spike.capi --emit cdylib --emit-header target/spike.h -o "target/$lib"
cp data/spikedb-icu-1.* target/
BLOOD_CC="$PWD/tools/wasm-cc" BLOOD_WASM_LD="$PWD/tools/wasm-ld" \
  blood build spike.capi --emit cdylib --opt s --symbols --target wasm32-unknown-unknown -o target/spikedb.wasm
