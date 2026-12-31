# Contributing to CuttleDB

Thanks for your interest. CuttleDB is a small project — the contribution
surface is correspondingly focused, and this doc is short on purpose.

## What this repo contains

CuttleDB ships as one self-contained binary plus clients for Python
and JavaScript. This repository holds the clients with their tests,
the wire-protocol reference (`PROTOCOL.md`), the docs and examples,
and, since 1.1.0, the server's whole source in
[`trine/`](trine): the engine, written in the assembly language of
[Trine](https://github.com/mikedconcepcion/Trine), and the C program
around it. [`trine/README.md`](trine/README.md) says how to build and
check it. Up to 0.9.0 the server's source was not published.

Each GitHub Release ships pre-built, sigstore-signed binaries for
Linux and Windows — see the README's install section, or
`SECURITY.md` for the verification recipe.

## How to ask a question

- **Usage / "how do I…"** — open a GitHub Discussion (we'd rather it
  be public so the next person searching finds the answer).
- **Suspected bug** — file an issue using the bug template.
- **Security disclosure** — DO NOT open a public issue. See
  [`SECURITY.md`](./SECURITY.md). The channel is GitHub's private
  vulnerability reporting at
  `github.com/mikedconcepcion/CuttleDB/security/advisories/new`.
- **Feature request** — issue with the feature template. Be specific
  about the use case; we deflect generic "support X" asks.

## How to develop the adapters

```bash
git clone https://github.com/mikedconcepcion/CuttleDB.git
cd CuttleDB

# 1. Install the Python adapter into a fresh venv (recommended).
python -m venv .venv
.venv/bin/activate                      # POSIX
# .venv\Scripts\activate                # Windows PowerShell
pip install -e 'adapters/python[test]'  # adapter + pytest

# 2. Get a cuttledb-server binary: download from the latest GitHub
#    Release (see README), put on PATH or set:
#        export CUTTLEDB_SERVER_BIN=/path/to/cuttledb-server

# 3. Start the server in another shell:
cuttledb-server --port 7780

# 4. Run the test suite (from the repo root):
pytest adapters/python/tests/ -v
```

The command in step 4 works from any directory; using the full path
keeps the doc copy-paste-safe regardless of where you start.

JS adapter tests live at `adapters/tests/smoke.mjs` and run against
the same server with `node adapters/tests/smoke.mjs`.

## Coding conventions

These are loose but real:

- **Python**: PEP 8 in spirit; `ruff check` should pass (run from
  `adapters/python/`). Black-compatible formatting; line length 88.
- **JavaScript / TypeScript**: 2-space indent, ESM modules, no
  build step in the adapter (`adapters/cuttledb.js` ships as-is).
- **Tests are mandatory** for any new public-API surface. Add a
  test to `adapters/python/tests/` for Python changes; the test
  file naming follows `test_<verb>.py` (e.g. `test_max_conn.py`).
- **Commit messages**: imperative present tense, ~70 char subject,
  body explains why not what. We don't enforce a template but the
  existing log (`git log`) shows the style.

## How to submit a pull request

1. Fork + branch from `main`.
2. Make your change. Add tests.
3. Run `pytest adapters/python/tests/ -v` against a live
   `cuttledb-server` — it must pass on your machine before you push.
4. Open the PR. Use the PR template's checklist.
5. CI builds the server from source on Linux and Windows and runs
   the adapters' tests against it (see `.github/workflows/ci.yml`).
   It needs to pass before review.
6. If your change is user-facing, add an entry to `CHANGELOG.md`
   under `[Unreleased]`.
7. Reviewers may ask for scope reduction; CuttleDB stays small on
   purpose. Don't take pruning personally.

## What we say no to (so you don't waste a PR)

- **Large engine changes without a discussion first.** Fixes with a
  test are welcome; for a new verb or a rewrite, open a discussion
  describing what you'd want before you write it.
- **All of SQL.** CuttleDB's SQL is small on purpose
  ([`docs/SQL.md`](docs/SQL.md) is the exact list). A statement that
  many programs need is worth a discussion; full compatibility with
  another database is not the aim.
- **Built-in inference / LLM hosting**. CuttleDB keeps and searches
  the vectors you give it. It does not make them.
- **Adapters in new languages**: open a discussion first. Maintaining
  an adapter long-term is a real commitment.
- **Optimization without a number.** Say what you measured, before
  and after, and how.

## License of contributions

CuttleDB is licensed under [Apache License 2.0](./LICENSE). By
submitting a contribution (issue comment, pull request, or
otherwise), you agree that your contribution is provided under the
same Apache 2.0 license, with the patent grant that license
includes. We don't currently require a separate Contributor License
Agreement (CLA); the inbound = outbound Apache-2.0 model covers
this project. If that changes, we'd ask for explicit consent before applying any
different terms to past contributions.

## Code of Conduct

[`CODE_OF_CONDUCT.md`](./CODE_OF_CONDUCT.md) — Contributor Covenant
2.1. Enforcement reports go through GitHub's private channel at
`github.com/mikedconcepcion/CuttleDB/security/advisories/new` (the
same private path used for security disclosures; it's the cleanest
private contact route GitHub provides until a dedicated alias is
configured).

Thanks for reading this far. Now go ship something.
