set shell := ["bash", "-euo", "pipefail", "-c"]

[doc("List available recipes")]
default:
    @just --list

[doc("Mandatory local gate: checks, tests, build, bindings and lint")]
check: blood-check blood-lint blood-test build bindings-test safety lint

[doc("Release tests and smoke use cases on top of check")]
full: check blood-test-release smoke

[doc("Repository lint checks")]
lint: lint-comments boundaries file-sizes pr-title docs typos

[doc("Fetch Blood packages")]
blood-fetch:
    blood pkg fetch

[doc("Blood type check")]
blood-check:
    blood check

[doc("Blood lint over pkg/")]
blood-lint:
    blood lint pkg/

[doc("Blood tests in a debug build")]
blood-test:
    BLOOD_TEST_TIMEOUT_MS=60000 blood test

[doc("Blood tests in a release build")]
blood-test-release:
    blood test --release

[doc("Build native libraries and artifacts")]
build:
    tools/build.sh

[doc("Node test of the small Wasm build")]
wasm-small-test:
    node --test tools/wasm-small.test.mjs

[doc("Python tests for tools, bindings and benchmarks")]
python-test:
    python3 -m pytest -q tools bindings/python benchmarks

[doc("Node package build and tests")]
node-test:
    cd bindings/node && npm ci --silent && npm run --silent build && npm test --silent

[doc("Wasm package build and tests")]
wasm-test:
    cd bindings/wasm && npm ci --silent && npm run --silent build && npm test --silent

[doc("All binding tests")]
bindings-test: wasm-small-test python-test node-test wasm-test

[doc("Safety tests")]
safety:
    python3 -m pytest -q tests/safety

[doc("Smoke use cases")]
smoke:
    python3 -m pytest -q smoke

[doc("No comments outside the allowed set")]
lint-comments:
    scripts/check-no-comments.sh --self-test
    scripts/check-no-comments.sh

[doc("Architectural dependency boundaries")]
boundaries:
    python3 scripts/check-boundaries.py --self-test
    python3 scripts/check-boundaries.py

[doc("Production source file size ceiling")]
file-sizes:
    python3 scripts/check-file-sizes.py --self-test
    python3 scripts/check-file-sizes.py

[doc("Self-test the PR title checker")]
pr-title:
    python3 scripts/check-pr-title.py --self-test

[doc("Documentation checks")]
docs:
    scripts/check-docs.sh

[doc("Spell check (typos-cli)")]
typos:
    if command -v typos >/dev/null 2>&1; then typos; else echo "typos not installed; install typos-cli to run spell check" >&2; fi
