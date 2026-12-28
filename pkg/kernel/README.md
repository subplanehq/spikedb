# artery.kernel

Pure distance kernels and row packing over raw little-endian bytes, reading stored rows as `[u8]` with SIMD where available. It does no I/O, has zero `artery.*` dependencies, and keeps `artery.kernel.scalar` as the reference every tuned kernel must match.

## Entry points

- `kernel.blood`: tuned distance kernels (`dot`/`l2` for `f32` and `f16` queries and stored rows, `dot_i8`, `dot_i8_wide`, `dot_bits`, `dot_nibbles`, `hamming`), `norm2`, `f16` conversions, and `warm` row prefetch.
- `pack.blood`: float-to-row packing and measurement (`store_f32`, `store_f16`, `store_i8`, `store_signs`, `add_f32`, `eight_of`, `cut`, `largest`).
- `scalar.blood`: plain scalar reference loops in `artery.kernel.scalar`.
- `kernel_tests.blood`: hand-checked cases, scalar agreement at every length and SIMD tail, and edge tests.
- `kernel_bench.blood`: benchmarks comparing tuned and scalar kernels.
- `package.blood`: manifest, no capabilities or dependencies.

## Tests

`blood test pkg/kernel/`

Tuned kernels are tested against `artery.kernel.scalar`: exactly for integer kernels, and within rounding for float kernels. Benchmarks run with `blood bench pkg/kernel/`.

## Gates

`just check`

Overview: [ARCHITECTURE.md](../../ARCHITECTURE.md#3-package-map--dependency-boundaries)
