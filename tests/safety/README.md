# tests/safety

`tests/safety` exercises the packaged Python and Node bindings on real files to verify crash recovery
from power loss, killed processes, disk errors, full disks, and file damage, plus cross-process
concurrency and table locking. It is Linux-only because `disk.c` is injected with `LD_PRELOAD`, and it
needs `cc`, the Python package, and the built Node binding.

## Entry points

- `test_safety.py` — pytest suite for power-loss, kill, disk-error, ENOSPC, damage, and verify checks.
- `disk.c` — `LD_PRELOAD` shim that records file changes and can kill or fail at a chosen change.
- `disk.py` — disk model that reconstructs sector and directory states a power loss may leave.
- `session.py` — drives a scripted session through the Python binding and records notes.
- `session.mjs` — drives the same scripted session through the Node binding.
- `check.py` — computes allowed post-session table states and validates rows and reads.
- `__pycache__/` — generated Python bytecode; ignore.

## Tests

- Run from the repository root after building the packages; skipped automatically off Linux.

```sh
python3 -m pytest -q tests/safety
```

## Gates

```sh
just check
```

Overview: [ARCHITECTURE.md](../../ARCHITECTURE.md#3-package-map--dependency-boundaries)
