#!/bin/sh
# Installs the Blood compiler pinned in workspace.blood into ~/.blood, checked against the SHA-256
# below. To upgrade, change the version in workspace.blood and the version and sums here together.
set -eu
version=0.0.22
case "$(uname -sm)" in
  "Linux x86_64") host=linux-x86_64 sum=f2189452575967f00d754e8a9c67dc6a915f9d8e8110b65514dcf52547e20b7b ;;
  "Linux aarch64") host=linux-arm64 sum=2a40114ff137097ea3910351f8859762712af567d5d4387ccf92ed15071da468 ;;
  "Darwin arm64") host=macos-arm64 sum=c25990eff1787df0a1be04a66173f5f46c32d0c9c90766ec3b28a70d6f17d5c4 ;;
  *) echo "no prebuilt Blood for $(uname -sm)" >&2; exit 1 ;;
esac
dir="$HOME/.blood/toolchains/v$version"
if [ ! -x "$dir/blood" ]; then
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  curl -fsSL --retry 3 -o "$tmp/blood.tar.gz" \
    "https://github.com/anomalyco/blood/releases/download/v$version/blood-$version-$host.tar.gz"
  if command -v sha256sum >/dev/null; then got=$(sha256sum "$tmp/blood.tar.gz"); else got=$(shasum -a 256 "$tmp/blood.tar.gz"); fi
  [ "${got%% *}" = "$sum" ] || { echo "checksum mismatch: got ${got%% *}, expected $sum" >&2; exit 1; }
  mkdir "$tmp/blood"
  tar -xzf "$tmp/blood.tar.gz" -C "$tmp/blood"
  mkdir -p "$HOME/.blood/toolchains"
  mv "$tmp/blood" "$dir"
fi
mkdir -p "$HOME/.blood/bin"
ln -sfn "$dir" "$HOME/.blood/default"
ln -sf ../default/blood "$HOME/.blood/bin/blood"
"$HOME/.blood/bin/blood" --version
echo 'Add it to your PATH: export PATH="$HOME/.blood/bin:$PATH"'
