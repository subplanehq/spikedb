# Security Policy

Do not report security issues through public issues or pull requests.

## Reporting a vulnerability

Report privately through GitHub: open the repository's **Security** tab and
choose **Report a vulnerability**. Only the reporter and the maintainer can
see the report.

Include:

- the affected commit or release;
- the component: a Blood package under `pkg/`, the C ABI, or the Python, Node
  or Wasm binding under `bindings/`;
- the storage backend: local disk, `file://`, `s3://`, or OPFS in the browser;
- the impact: for example a bounds or memory-safety issue reachable through
  the C ABI, a malicious table or filter that yields wrong rows or escapes
  its directory, a crash or data loss, or exposed S3 or host credentials;
- reproduction steps, ideally a small script, table, filter or C call;
- any proposed mitigation.

Leave real tokens, credentials and personal data out of the report, and
redact them from logs or table files you attach.

## What to expect

- Acknowledgement within 3 business days.
- An initial assessment, saying whether the report is accepted and how
  severe it is, within 10 business days.
- Public disclosure through a GitHub security advisory once a fix is on
  `main`, or 90 days after the report, whichever comes first. A different
  date can be agreed with the reporter when a fix needs longer.

The advisory credits the reporter unless they ask not to be named.

## Supported versions

ArteryDB is pre-1.0. Security fixes land on `main` and ship in the next
release. Older releases do not receive backports.

## Scope

In scope: the Blood packages under `pkg/` (including the C ABI in `pkg/capi`),
the storage backends and the Python, Node and Wasm bindings under `bindings/`.

Out of scope: configuration of the services a deployment relies on, such as
S3 bucket policies, IAM permissions and encryption; the application or page
that embeds ArteryDB; and the credentials or models it supplies.
