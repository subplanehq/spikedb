<!--
  See CONTRIBUTING.md and .github/GOVERNANCE.md. A substantive pull request
  needs an accepted issue. Title: `type(scope)!: description`; the local
  `pr-title` gate refuses anything else. There is no GitHub CI: every required
  check is a local gate.

  Write prose, one short paragraph per question, for the reviewer now and for
  whoever follows the commit back here in a year. No headings or checkboxes.

  1. What was wrong or missing, and what it cost. Open with `Closes #N`. A
     trivial change (typo, docs, dependency bump, local script) deletes the
     `Closes #` line. A feature: what could not be done. A fix: what failed,
     on which input. A refactor: what made the next change hard.
  2. What changes, where, and the one guard that keeps it correct.
  3. How you know: the failing test that passes with the change, the power-loss
     sweep, the oracle check against `artery.kernel.scalar` or
     `artery.core.flat_search`, or a measurement with its protocol.
  4. "For review:" the decision to challenge and the input that would expose
     it. Say whether `docs/format.md` or `docs/abi.md` changed and which version
     was bumped. If Wasm is affected, give the gzipped bundle size printed by
     `npm run build` in `bindings/wasm` and whether it stays under 150 KB. Note
     the local gates you ran (`just check`, `smoke/`, `soak.py`) or why one
     could not run. Skip only when there is nothing.
-->

Closes #
