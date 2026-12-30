# Contributing

Practical setup and local workflows for SpikeDB. Process and change policy live
in [.github/GOVERNANCE.md](.github/GOVERNANCE.md), implementation design laws
in [CODE_RULES.md](CODE_RULES.md), and binding technical rules in
[AGENTS.md](AGENTS.md). When this page disagrees with `AGENTS.md`, `AGENTS.md`
wins.

SpikeDB has **no GitHub CI**. Every required check is a local gate: run it
yourself before you push or mark a pull request ready.

## Start in the right place

| I want to… | Go to |
|---|---|
| Report broken behaviour, a wrong result or a regression | The **Bug report** issue form |
| Propose a new capability or a change to behaviour, a format or architecture | The **Feature or design proposal** issue form |
| Fix something or implement an accepted change | A pull request linking its issue |
| Report a security vulnerability | [.github/SECURITY.md](.github/SECURITY.md) (never a public issue) |

See [.github/GOVERNANCE.md](.github/GOVERNANCE.md) for which changes require an
accepted issue before opening a pull request.

## Prerequisites

| Tool | Source of truth / why | Install |
|---|---|---|
| Blood | Pinned in [`workspace.blood`](workspace.blood); `tools/install-blood.sh` downloads the pinned compiler and checks its SHA-256 | `tools/install-blood.sh`, then `export PATH="$HOME/.blood/bin:$PATH"` |
| Clang 16+ | Compiles the C shim and links the C library and native bindings | LLVM 16+ from your package manager, or Xcode Command Line Tools on macOS |
| `wasm-ld` | Links the WebAssembly module built by `tools/build.sh` | LLVM 16+ from your package manager |
| `just` | Task runner; all gate recipes live in [`justfile`](justfile) | `cargo install just` |
| `typos-cli` | Spell check run by the gates | `cargo install typos-cli --locked` |
| Python 3.10+ with `pytest`, `numpy`, `pyarrow`, `mypy` | Python binding tests, helper scripts, smoke tests and type checks | `python3 -m pip install pytest numpy pyarrow mypy` (add `lancedb`, `pandas`, `pydantic`, `polars` and `pylance` for the LanceDB parity and smoke comparisons, and `boto3` with an [s0](https://github.com/subplanehq/s0) server at `~/.local/bin/s0` for the S3 tests, which are skipped without them) |
| Node 22.18+ | Node and WebAssembly binding builds and tests | [nodejs.org](https://nodejs.org) |

## First build

```sh
tools/install-blood.sh
export PATH="$HOME/.blood/bin:$PATH"
blood pkg fetch
just check
```

The first check compiles the C library and WebAssembly module and runs the
mandatory local suite. For a short edit loop, check or test only the Blood
package you changed:

```sh
blood check
blood test pkg/<name>/
```

`blood check` and `blood lint pkg/` are fast. Fix lint warnings; `unused_needs`
advice on a function that still fails `Unsupported` goes away when you build it.

## Gates

There is no remote CI, so the local gates are the only enforcement:

- `just lint` runs the repository lint checks: no comments outside the allowed
  set, package boundaries, the 800-line file-size ceiling, the PR-title checker
  self-test, documentation links and anchors, and `typos`. Run it while editing.
  `blood check` and `blood lint pkg/` are the fast Blood checks inside
  `just check`; fix their warnings too.
- `just check` is the mandatory local gate for every change: `blood check`,
  `blood lint pkg/`, debug Blood tests, the C library and Wasm build, all
  Python/Node/Wasm binding tests (including `tools/wasm-small.test.mjs`), the
  safety suite under `tests/safety`, and `just lint`. Run it before you push or
  declare work done. Supporting tools include [`tools/check.sh`](tools/check.sh),
  `python3 -m pytest smoke/`, `python3 tools/soak.py --dir /tmp/soak`, and
  `python3 tools/platform_check.py`.
- `just full` runs `just check` plus release Blood tests and the smoke use cases
  (`python3 -m pytest smoke/`). Run it before a release.

Never weaken a gate: no skipped checks, no suppressed lint warnings, no
unreasoned allowances, and no ignored failing tests. Gate integrity, comment,
file-size, boundary, and format rules live in [AGENTS.md](AGENTS.md) and
[CODE_RULES.md](CODE_RULES.md).

Run additional recipes based on what changed:

| You changed | Also run |
|---|---|
| A Blood package | `blood test pkg/<name>/`; `blood test --release` for hot paths and kernels |
| C ABI or bindings | `tools/build.sh`, `python3 -m pytest -q bindings/python`, and `npm ci && npm run build && npm test` in `bindings/node`; then `python3 -m pytest -q tests/safety` |
| Wasm or a `DOORS` function | `blood build` (it finds link errors that `blood check` and native tests do not), `node --test tools/wasm-small.test.mjs`, and `npm run build && npm test` in `bindings/wasm` (the build prints the size; the package must stay under 150 KB). Add any new `need_text`, `need_extras` or `need_regex` call to `bindings/wasm/test/extras.test.ts` |
| On-disk format or what stored bytes mean | Follow [Changing the format](docs/format.md#changing-the-format), bump the affected versions, keep reading every older version, save a new sample table in `pkg/engine/samples` (never edit or delete an existing one), add the version-table line, and run `blood test pkg/engine/` |
| Storage or durability | Add a power-loss sweep in the style of `pkg/storage/storage_tests.blood`, run `blood test pkg/storage/`, and run `python3 tools/soak.py --dir /tmp/soak` for longer mixed work |
| Performance or kernels | Test tuned kernels against `spike.kernel.scalar` and graph search against `spike.core.flat_search`; run `blood test pkg/kernel/` and `blood test --release`, plus the benchmarks under `benchmarks/` when results are meant to change |

`blood build` is what finds link errors like missing Wasm doors. Design laws for
every change live in [CODE_RULES.md](CODE_RULES.md) and
[AGENTS.md](AGENTS.md); package boundaries are mapped in
[ARCHITECTURE.md](ARCHITECTURE.md), stored bytes in
[docs/format.md](docs/format.md), and the C ABI in [docs/abi.md](docs/abi.md).

## Pull requests

- **Title:** `type(scope)!: lowercase description` (at most 100 characters, no
  trailing period), enforced by `scripts/check-pr-title.py` (run
  `python3 scripts/check-pr-title.py --list-scopes` for the current list).
  Examples: `fix(engine): keep deleted rows out of beam search`,
  `feat(capi)!: rename the replace-table entry point`,
  `docs: fix a broken format link`.
- **Description:** Follow
  [`.github/PULL_REQUEST_TEMPLATE.md`](.github/PULL_REQUEST_TEMPLATE.md).
- **Local gate:** `just check` passes locally before the pull request is marked
  ready. There is no CI to catch a skipped gate.
- **Process and design:** See [.github/GOVERNANCE.md](.github/GOVERNANCE.md) and
  [AGENTS.md](AGENTS.md) for change sizes, package boundaries, permanent tags
  and status codes, and format changes.

New to the code? Start with [ARCHITECTURE.md](ARCHITECTURE.md),
[CODE_RULES.md](CODE_RULES.md), and [AGENTS.md](AGENTS.md).
