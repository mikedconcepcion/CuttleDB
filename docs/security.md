# Security Policy

> Version 1.1.0, described here, is not released yet: `pip install cuttledb` and `npm install cuttledb` still give 0.9.0. [Build it from source](https://mikedconcepcion.github.io/CuttleDB/index.md#install) until then.

## Supported Versions

| Version | Supported | Notes |
|---|---|---|
| 1.1.x | :white_check_mark: | Current. Security fixes come as patch releases. |
| 0.9.x and older | :x: | Upgrade to 1.1: [Upgrading from 0.9.0](https://mikedconcepcion.github.io/CuttleDB/docs/upgrading.md). |

CuttleDB follows [Semantic Versioning](https://semver.org/).

## Reporting a Vulnerability

**Please do not report security vulnerabilities through public GitHub
issues, discussions, or pull requests.**

Use **GitHub's private vulnerability reporting** for this repository:

> https://github.com/mikedconcepcion/CuttleDB/security/advisories/new

That form opens a private channel visible only to repository
maintainers. It supports threaded conversation, embargoed fix
coordination, and the eventual public advisory in one place. No
email handling required on either side.

Include in your report:

- A clear description of the issue and its impact.
- Reproduction steps or a proof-of-concept (PoC).
- The CuttleDB version (`cuttledb-server --version` or contents of
  `VERSION`) and build flags (e.g. `CDB_WITH_TLS`, `--auth`,
  `--rate-limit`).
- Your assessment of severity (CVSS v3.1 score welcome, not required).
- Whether you'd like public credit when the fix lands.

We will acknowledge receipt within **3 business days** and aim to
give a substantive response within **10 business days**. We
coordinate on embargo + disclosure timeline through the same private
advisory thread.

## Scope

In scope:

- The `cuttledb-server` binary and its source (`trine/`).
- The wire protocol (line-based + WebSocket transport).
- The Python adapter (`cuttledb` on PyPI).
- The JavaScript adapter.
- The HNSW, BM25, DSL, and WAL implementations.
- Authentication (`AUTH`, `TOKEN ADD/LIST/REVOKE`) and the audit log.

Out of scope:

- Vulnerabilities in third-party software you connect to CuttleDB.
- Self-DoS via misconfiguration (rate-limit, audit-dir filesystem
  space).
- Issues that require physical access to the host or root-level
  access to the CuttleDB process.
- Plain-TCP transport — TLS is delivered via `CDB_WITH_TLS=1`
  builds or via a TLS sidecar (stunnel/nginx). Operating without TLS
  on untrusted networks is a configuration choice, not a vulnerability.

## Hardening Defaults

Since 1.1.0 the server is closed until you open it. By default it
listens on this machine only (`--bind` changes that), refuses web pages
(`--allow-origin`), keeps `SAVE` and `LOAD` inside its data folder
(`--data-dir`, `--file-paths`), slows down and cuts off wrong passwords
(`--auth-tries`) and takes at most 1,024 connections (`--max-conn`).

These are **opt-in**:

- `--auth <token>` — require AUTH before any non-PING/HELLO verb.
- `--rate-limit N` — per-connection commands-per-second sliding window.
- `--slow-log-ms N` — log queries slower than N ms to stderr.
- `--idle-timeout-ms N` — close idle connections (default 300 000 ms).
- `--audit-dir <path>` — NDJSON-per-UTC-day dispatched-command log.
- `--tls-cert / --tls-key` — TLS handshake (requires
  `CDB_WITH_TLS=1`).
- `--wal-dir <path>` — durability (replay on restart).

A production-grade deployment SHOULD set, at minimum:

```bash
cuttledb-server --port 7780 \
  --auth $CUTTLEDB_TOKEN \
  --rate-limit 1000 \
  --max-conn 512 \
  --slow-log-ms 5 \
  --idle-timeout-ms 60000 \
  --audit-dir /var/log/cuttledb/audit \
  --wal-dir /var/lib/cuttledb/wal
```

See [More than one machine](https://mikedconcepcion.github.io/CuttleDB/docs/deployment.md) for the full hardening
guide and reference deployment topologies.

## Verifying a Release Binary

CuttleDB release binaries are signed via
[sigstore](https://www.sigstore.dev/) (`cosign sign-blob` keyless
flow). Every binary in a GitHub Release ships with a matching
`.cosign.bundle` file containing the signature, the short-lived
signing certificate, and the Rekor transparency-log inclusion proof.

To verify a download (requires
[cosign v2.0+](https://docs.sigstore.dev/cosign/system_config/installation/)):

```bash
# 1. Checksum
sha256sum -c SHA256SUMS.txt

# 2. Signature
cosign verify-blob \
  --bundle cuttledb-server-linux-x64.cosign.bundle \
  --certificate-identity-regexp "^https://github.com/mikedconcepcion/CuttleDB/" \
  --certificate-oidc-issuer "https://token.actions.githubusercontent.com" \
  cuttledb-server-linux-x64
```

From 1.1.0 on, the binaries are built and signed by this repository's
own release workflow, and the two certificate flags accept nothing else.
Releases up to 0.9.0 were signed by hand; their signer is in the bundle
(`cat *.cosign.bundle | jq`). Cross-reference
the Rekor entry against the
[Rekor transparency log](https://search.sigstore.dev/) for an
independent audit trail.

## Disclosure

Once a fix is ready and an embargo period (typically 30–90 days) has
elapsed, we publish the advisory in the GitHub Security Advisories tab and link
to it from `CHANGELOG.md` at the patched version.
