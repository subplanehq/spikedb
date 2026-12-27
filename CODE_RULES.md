# CODE_RULES.md — ArteryDB Implementation Laws

Binding design rules for writing and changing implementation code in ArteryDB,
written in Blood. Enforced via [AGENTS.md](AGENTS.md). Every contributor and AI
agent must apply these laws before editing code and before declaring a change
done.

## The First Law

### 1. Fix the model, not the test.

When a change feels awkward, stop adding branches to make the test pass. Step
back, rethink how the entities connect, and let the simple path emerge. If a
fix adds `if`s instead of removing them, you patched a symptom instead of
fixing the model.

- **Avoid:** bolting special cases onto a broken abstraction just to turn the
  tests green.

## Supporting Laws

### 2. Delete before you add.

The best change shrinks the codebase. Before introducing a new field, helper,
or struct, ask what existing code disappears if the logic lives in the right
place.

- **Avoid:** additive-only changes that pile new layers on top of old ones.

### 3. One path for 0, 1, and N.

Unify edge cases into the normal case instead of branching around them. One
clean loop or one shared pipeline beats separate empty, single, and bulk paths.

- **Avoid:** `if empty { ... } else if single { ... }` clutter and duplicated
  bulk vs. interactive logic.

### 4. Make illegal states unrepresentable.

Encode invariants once in types at the boundary, and trust them inside. Use
Blood `enum`s for mutually exclusive states, newtypes for validated values,
and linear types so a resource cannot be copied or silently dropped. Parse
once; never pass raw bytes, integers, or flags everywhere and re-validate
defensively in every function. Failures are values of `artery.core.Error`,
never traps.

- **Avoid:** scattered guard clauses, half-valid structs, and ad-hoc status
  integers that can disagree with each other.

### 5. One source of truth; derive the rest.

Never store two fields that must stay in sync (such as a state enum plus a
ready flag, or cached metadata beside raw data) unless profiling proves it is
hot. Stored bytes follow `docs/format.md`; everything else is derived from the
one definition.

- **Avoid:** convenience flags or shadow fields that silently drift out of
  sync.

### 6. Deep modules, zero pass-through wrappers.

Every module, trait, or helper must hide real complexity behind a small
interface. Never add a wrapper struct or function that merely forwards calls to
one callee. A function that fails `Unsupported` gets a real body, not another
layer in front of it.

- **Avoid:** shallow `Manager -> Service -> Helper` indirection that adds
  layers without reducing complexity.

### 7. Pure core, I/O at the edges.

Validation, planning, ranking, and state transitions take values and return
values — no disk, network, or wall clock inside them. Only `artery.storage`
does I/O, through `std.sys.Fs`, with its `needs` effects declared on the
signature and every durable operation covered by a power-loss sweep.

- **Avoid:** tangling I/O into core logic so every unit test needs a mock
  filesystem, or hiding effects that the signature does not name.

### 8. Concrete today, never "just in case".

Write the simplest concrete code for the callers that exist right now. Do not
add single-implementation traits, unused generics, or speculative configuration
knobs.

- **Avoid:** mini-frameworks built for one call site.

### 9. Read both sides of the seam.

Never edit a function in isolation to satisfy a single error message. Read the
caller, the callee, and the shared data types first; fix the interface instead
of working around it. If the seam belongs to another package, make that a small
change of its own.

- **Avoid:** tunnel-vision hacks around an awkward signature.

## Mandatory Self-Check

Before finishing any change, verify all three:

1. Did I add a branch, flag, or field to work around two entities that should
   connect more cleanly?
2. What can I delete to make this change shorter and flatter?
3. If someone reads this code without knowing the bug report or ticket, does
   the structure feel obvious?
