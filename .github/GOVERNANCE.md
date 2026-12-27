# Governance

How change enters ArteryDB: who decides, what a change needs before code lands,
and what local gates enforce. The practical how-to is in
[CONTRIBUTING.md](../CONTRIBUTING.md).

## Roles

ArteryDB has a single maintainer, who triages issues, accepts or declines
proposals, reviews and merges pull requests, and sets direction. Everyone
else is a contributor. There is no GitHub CI: the local gates are binding on
the maintainer too.

## One channel in

Issues are the only inbound channel: the bug form for broken behaviour, the
feature or design proposal form for new capabilities and changes to intended
behaviour, formats, the C ABI or architecture. Security reports go privately
through [SECURITY.md](SECURITY.md), never as a public issue.

## Change sizes

- **Trivial.** Typo, wording, doc fix, dependency bump, one-line gate or tool
  tweak. Open a pull request directly.
- **Substantive.** Anything else. Path: issue, then the maintainer accepts
  it, then a pull request that links it.
- **Format or ABI.** Anything that changes stored bytes or what they mean,
  the C ABI, or bumps a version in [docs/format.md](../docs/format.md) or
  [docs/abi.md](../docs/abi.md). Path: issue, acceptance, then one pull
  request carrying the code and any matching doc update. Format changes
  follow [Changing the format](../docs/format.md#changing-the-format).

If you cannot tell which size a change is, pick the larger one.

## Pull requests

A **draft** pull request is work shared for visibility: nobody is expected to
review it, gates need not be green, and no issue is required. A **ready**
pull request asks for review and must:

- link its accepted issue with `Closes #N`, or be trivial;
- have a title in the `type(scope)!: description` form;
- have a description that answers the four questions of the pull request
  template, including the gates run and their results;
- be green on `just check` locally, and pass any further gates listed in
  [CONTRIBUTING.md](../CONTRIBUTING.md#gates) for what it touches.

There is no GitHub CI, so a skipped local gate is not caught elsewhere.
Merges into `main` are squash merges with linear history. Review and merge
are maintainer decisions.

## Enforcement

A pull request that skips this process is closed with a link to this document.
That is about process, not the merit of the idea.

## Conduct

See [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

## Changing this document

Governance changes the same way code does: an issue, then a pull request
reviewed by the maintainer.
