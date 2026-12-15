# Changelog

All notable changes to this project are written down here, newest first.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and versions follow [Semantic Versioning](https://semver.org/): while the
version starts with `0.`, any release may change the API.

Add your change under **Unreleased** in the same pull request. Releasing moves
those notes under a new version heading (see CONTRIBUTING.md, "Releasing").

## [Unreleased]

### Added

- Render Blueprint (`render.yaml`) and a "Deploy on Render" section in
  docs/deployment.md.

### Changed

- The services accept a bare `host:port` for upstream URLs (as `http://`) and
  `postgres://` or `postgresql://` database URLs (with the right SQLAlchemy
  driver added), as Render hands them out.

## [0.3.0] - 2026-12-14

### The story of this release

This is the release where the code reviewer stopped being a demo and became a
product. Until 0.2.0 you pasted a diff and watched a review stream back. In
0.3.0 a GitHub organization installs the app, opens a pull request, and a
review appears on it as a comment, with the related code the reviewer needed
to see.

**The hard part wasn't the model. It was everything around it.** GitHub waits
10 seconds for a webhook answer and a review takes minutes, so the webhook now
only writes the job down, and a worker does the slow part. I could have added
RabbitMQ or SQS for that. I chose a table in the Postgres I already ran, with
`FOR UPDATE SKIP LOCKED`, because it gave me durability, no double-billing on
duplicate webhooks (a unique key per commit) and the history of every job,
with no new system to secure and back up ([ADR 0004](docs/adr/0004-postgres-as-the-review-job-queue.md)).

**A diff shows what changed, not what depends on it.** So the worker indexes
each repository's code and hands the reviewer the most related pieces, such as
the callers of a changed function. I put the vectors in Postgres with pgvector
instead of a vector database like Pinecone or Qdrant: keeping one customer's
code out of another customer's review is a `WHERE` clause that every query has
and the tests check, and uninstalling the app deletes the code in one
transaction ([ADR 0005](docs/adr/0005-pgvector-for-code-embeddings.md)).

**I also raised the bar on how it is built.** Every pull request now passes
lint, strict types, a 90% coverage gate, dependency and secret scanning,
CodeQL, workflow linting, the NASA/JPL "Power of Ten" rules adapted to Python,
and a full end-to-end run in which a fake GitHub receives a real review. Those
checks earned their place before this release shipped: they found a path
trick that slipped past the gateway's public route, a header written into logs
unchecked, a rate-limit key that could lock a user out for good, and tokens
accepted without an expiry. All are fixed, with tests, and listed below.

**What it shows:** distributed design with a single gateway, durable job
processing, vector search with tenant isolation, secure GitHub App
integration, and a CI/CD pipeline that ships images with SBOMs, build
provenance and release notes. Just as much, it shows the habits behind them:
write each decision down with its alternatives, keep the infrastructure as
small as the problem allows, and welcome the review that finds your bugs.

### Added

- GitHub integration (`services/github`): a GitHub App reviews pull requests
  and posts each review as a comment. Webhooks are accepted only with a valid
  signature and only for the accounts in `GITHUB_ALLOWED_ACCOUNTS`, and are
  queued in Postgres. A worker fetches the diff, finds related code, asks the
  agent for a review and posts it: one review per commit, at most
  `MAX_REVIEWS_PER_DAY` per installation, retried with backoff when GitHub
  or the agent fails. Uninstalling the app deletes the code it indexed.
- Code embeddings in pgvector: the worker indexes each repository's code and
  gives the reviewer the code most related to the change, such as the
  callers of a changed function. Embeddings come from a local model (feature
  hashing, no API key) or from Voyage AI's `voyage-code-3`. Only files whose
  content changed are fetched and embedded again.
- The agent takes related code as context (`context` in
  `POST /reviews/stream`) and reviews for a GitHub App installation
  (`X-Installation-Id`) as well as for a user.
- `make demo`: the whole GitHub flow against a fake GitHub
  (`scripts/fake_github.py`), with no GitHub account. CI runs it too
  (`scripts/github_e2e.sh`).
- `make env` writes `.env` with fresh secrets, and `make test-db` starts the
  database the github service's tests need.
- Lessons 4 and 5 in LEARNING.md, and ADRs 0004 (Postgres as the job queue)
  and 0005 (pgvector for code embeddings).
- CI/CD quality gates on every pull request: pre-commit (ruff lint and
  format, shellcheck, hadolint, actionlint, zizmor), mypy `--strict`, tests
  with a 90% line and branch coverage gate, pip-audit, a gitleaks scan of the
  full git history, and the Docker Compose end-to-end test.
- NASA/JPL "Power of Ten" rules adapted to Python: `tools/jpl_check.py`
  checks the rules ruff and mypy don't cover; LEARNING.md lesson 3 maps
  every rule to the tool that enforces it.
- CodeQL code scanning for the Python code and the workflows.
- Release workflow: a `vX.Y.Z` tag publishes the three service images to
  GitHub Container Registry, with an SBOM and build provenance, and creates a
  GitHub release from this file.
- Dependabot for Python packages, Docker base images and GitHub Actions.
- `Makefile`, pre-commit hooks, `CONTRIBUTING.md`, `SECURITY.md`, code of
  conduct, issue and pull request templates, `CODEOWNERS`, architecture
  decision records in `docs/adr/`.
- Tests for the `scripts/review.py` command-line client.

### Changed

- Every service setting has bounds, so a bad `.env` value stops the service
  at startup with a clear message.
- Docker images use a pinned Python patch release and run as a numeric,
  unprivileged user; `.dockerignore` keeps tests and local files out.
- `scripts/review.py` reports errors in one line instead of a traceback.
- Upgraded every dependency to its current release; the gateway, the agent
  and the tests now use `httpx2`.
- Docker Compose pins the Postgres (pgvector 0.8.7) and Redis (7.4.12)
  images, and Dependabot keeps them current.
- `tools/jpl_check.py` no longer reports `re.compile()` as dynamic code; it
  still reports the built-in `compile()`.

### Fixed

- The gateway read request bodies of any size into memory. It now rejects
  bodies over `MAX_BODY_BYTES` (1 MiB) with `413`, with or without a
  `Content-Length` header.
- A rate-limit counter could be left without an expiry, blocking a user for
  good. The count and its expiry are now set in one transaction.
- Tokens without an expiry time were accepted. `exp` and `sub` are now
  required, and the claims' types are checked.
- Passwords longer than 72 bytes now get a clear `422` instead of a server
  error (bcrypt only reads 72 bytes).
- A review stream had no time limit. It now ends with a `timeout` error
  after `REVIEW_TIMEOUT_SECONDS` (600 by default).

### Security

- The gateway forwarded paths with `..` segments, so `/api/auth/../users/me`
  passed the public `/api/auth` route without a token or a rate limit and
  reached a protected route (core still refused it, for lack of a user id).
  The gateway now answers such paths with `400`.
- The agent wrote the `X-User-Id` header into its logs without checking it
  (log injection, found by CodeQL). It now accepts only a positive number
  (`422` otherwise) and logs the parsed number.
- Upgraded Starlette (through FastAPI) and PyJWT past published
  vulnerabilities that pip-audit found.
- The services refuse to start without a `JWT_SECRET` of at least 32
  characters; there is no built-in default secret anymore.
- Each container gets only the settings it uses instead of the whole `.env`:
  the gateway no longer sees the Anthropic API key, and the agent no longer
  sees the JWT secret.
- Clients can't pose as a GitHub installation: the gateway strips
  `X-Installation-Id` from incoming requests, like the other identity headers.

## [0.2.0] - 2026-11-17

### Added

- Agent service: streaming AI code reviews from Claude over Server-Sent
  Events (`POST /api/reviews/stream`), with keepalives, cancellation when the
  client disconnects, refusal fallbacks, and a fake provider for tests.
- `scripts/review.py`: `git diff | python3 scripts/review.py`.

## [0.1.0] - 2026-11-17

### Added

- Core service: sign up, log in, `GET /users/me`, with bcrypt and JWTs.
- API gateway: JWT authentication, per-plan rate limits in Redis, streaming
  reverse proxy.
- Docker Compose stack with Postgres (pgvector) and Redis, and CI.

[Unreleased]: https://github.com/MITRAKER/genai-saas/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/MITRAKER/genai-saas/releases/tag/v0.3.0
[0.2.0]: https://github.com/MITRAKER/genai-saas/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/MITRAKER/genai-saas/releases/tag/v0.1.0
