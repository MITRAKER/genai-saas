# AI Code Reviewer

[![CI](https://github.com/MITRAKER/genai-saas/actions/workflows/ci.yml/badge.svg)](https://github.com/MITRAKER/genai-saas/actions/workflows/ci.yml)
[![CodeQL](https://github.com/MITRAKER/genai-saas/actions/workflows/codeql.yml/badge.svg)](https://github.com/MITRAKER/genai-saas/actions/workflows/codeql.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/python-3.12-3776ab?logo=python&logoColor=white)](https://www.python.org/)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![mypy: strict](https://img.shields.io/badge/mypy-strict-2a6db2)](https://mypy.readthedocs.io/)
[![Coverage gate: 90%](https://img.shields.io/badge/coverage%20gate-90%25-brightgreen)](pyproject.toml)
[![NASA/JPL Power of Ten](https://img.shields.io/badge/NASA%2FJPL-Power%20of%20Ten-0b3d91)](docs/adr/0003-nasa-jpl-power-of-ten-coding-standard.md)
[![pre-commit](https://img.shields.io/badge/pre--commit-enabled-brightgreen?logo=pre-commit)](.pre-commit-config.yaml)

A SaaS product that reviews GitHub pull requests with an AI agent and posts
comments back on the PR. Built as a production-style, multi-service system.

The browser dashboard runs at the gateway. It streams reviews, shows the
account's Free or Pro plan, and opens Stripe Checkout or the customer portal
when configured. The GitHub App retrieves related code with pgvector and
posts review comments. [Implementation notes](LEARNING.md) · [Deployment](docs/deployment.md)

> **Why it's built this way:** [the story behind the build](#the-story-behind-the-build)
> covers the thinking, the tools I chose and the ones I passed on, and what I learned.

## Architecture

```mermaid
flowchart LR
    U[Browser / CLI] -->|HTTPS + JWT| G[API Gateway<br/>auth · routing · rate limits]
    H[GitHub] -->|signed webhooks| G
    G --> C[Core API<br/>users · billing · entitlements]
    G -->|SSE stream| A[AI Agent Service<br/>Claude · streaming reviews]
    G --> W[GitHub service<br/>checks webhooks · queues jobs]
    C -->|Checkout · customer portal| B[Stripe]
    B -->|signed webhooks| G
    G --- R[(Redis<br/>rate limits · cache)]
    C --- P[(Postgres + pgvector<br/>users · review jobs · code embeddings)]
    W --- P
    K[GitHub worker<br/>reviews pull requests] --- P
    K -->|reads the PR, posts the review| H
    K -->|diff + related code| A
    A -->|HTTPS| L[Claude API]
```

Only the gateway is reachable from outside. Every other service sits on a
private network and trusts the user identity the gateway forwards. GitHub
comes in through the gateway too, and proves who it is by signing every
webhook. The reasons behind this and other big decisions are in
[docs/adr](docs/adr/).

## Run it locally

Requires Docker, `make` and `openssl`.

```bash
make up         # writes .env with fresh secrets, then builds and starts the stack
make smoke      # sign up, call a protected route, stream a review

git diff | python3 scripts/review.py    # stream a review of your own changes
```

Out of the box `LLM_PROVIDER=fake` returns a canned review, so everything runs
without an API key. For real reviews from Claude, set `LLM_PROVIDER=anthropic`
and `ANTHROPIC_API_KEY` in `.env`, then `docker compose up -d agent`.

### Review with Gemini

Create a key in [Google AI Studio](https://aistudio.google.com/apikey), then add
these settings to the ignored `.env` file in the project root:

```dotenv
LLM_PROVIDER=gemini
GEMINI_API_KEY=
GEMINI_MODEL=gemini-3.5-flash-lite
```

Paste the key after `GEMINI_API_KEY=` and run `docker compose up -d --build`.
The API key stays in the agent service. Browser reviews and GitHub worker
reviews use the same provider. `GEMINI_MAX_OUTPUT_TOKENS` defaults to `8192`.
The fake GitHub demo always uses the offline reviewer and local embeddings.
Check Google's [pricing and data terms](https://ai.google.dev/gemini-api/docs/pricing)
before sending private code.

Open [the local dashboard](http://localhost:8000), create an account, and load
the sample diff or paste your own. The dashboard streams the review and
displays the account's plan. `GATEWAY_PORT` selects a different local port.

To see the GitHub integration work without a GitHub account, stop the stack
(`make down`) and run the demo. It starts its own copy of the stack with a
fake GitHub, opens a pull request there, and prints the review the worker
posted on it:

```bash
make demo       # webhook -> queue -> worker -> agent -> review on the fake GitHub
make demo-down
```

| Method | Path | Auth | What it does |
|---|---|---|---|
| POST | `/api/auth/signup` | — | Create account, returns a JWT |
| POST | `/api/auth/login` | — | Returns a JWT |
| GET | `/api/users/me` | Bearer | Current user |
| POST | `/api/reviews/stream` | Bearer | Body `{"diff": "...", "notes": "..."}`; streams the review as Server-Sent Events (`thinking`, `text`, `done`, `error`) |
| POST | `/api/github/webhooks` | GitHub's signature | GitHub's webhooks: a pull request opened or updated queues a review |
| GET | `/api/billing/status` | Bearer | Current plan and available billing actions |
| POST | `/api/billing/checkout` | Bearer | Open Stripe Checkout for the configured Pro subscription |
| POST | `/api/billing/portal` | Bearer | Open the Stripe customer portal |
| POST | `/api/billing/webhook` | Stripe's signature | Apply the current Stripe subscription state to the account |

## Billing and limits

Billing is disabled until `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`,
`STRIPE_PRO_PRICE_ID`, and `BILLING_RETURN_URL` are configured together. Use
test-mode credentials and a recurring price for local testing. Configure
the Stripe customer portal and send the signed events listed in the
[deployment guide](docs/deployment.md) to `/api/billing/webhook`. The return
page displays the plan confirmed by the server after the webhook is processed.

The gateway reads the current account plan for protected requests. Free and
Pro default to 30 and 300 requests per minute respectively. You can override
them with `RATE_LIMIT_FREE` and `RATE_LIMIT_PRO`. The GitHub worker keeps its
own per-installation review cap. Stripe bills a fixed recurring price, and
the review stream reports token usage for diagnostics.

## Review pull requests on GitHub

The reviews come from your own GitHub App. It takes about ten minutes:

1. Start the stack with `make up`. GitHub must reach
   `/api/github/webhooks` on it: on a server that is
   `https://<your-domain>/api/github/webhooks`. On your laptop, a proxy such
   as [smee.io](https://smee.io) forwards GitHub's webhooks to
   `http://localhost:8000/api/github/webhooks`.
2. On GitHub, open **Settings → Developer settings → GitHub Apps → New GitHub
   App**, and set:
   - **Webhook URL**: the URL from step 1; **Webhook secret**: the
     `GITHUB_WEBHOOK_SECRET` that `make env` wrote to `.env`.
   - **Repository permissions**: *Contents* read-only and *Pull requests*
     read and write. Nothing else.
   - **Subscribe to events**: *Pull request*.
   - **Where can this GitHub App be installed?**: *Only on this account*.
3. On the app's page, note the **App ID** and **Generate a private key**.
   Save the downloaded key as `secrets/github-app.pem` and run
   `chmod 644 secrets/github-app.pem` (the worker runs as another user in its
   container). Never commit it: git ignores `secrets/`.
4. In `.env`, set `GITHUB_APP_ID` to the App ID and `GITHUB_ALLOWED_ACCOUNTS`
   to the GitHub accounts whose repositories may be reviewed (your login, or
   your organization). Then `make up` again.
5. **Install App** on a repository, open a pull request, and watch the review
   arrive: `docker compose logs -f github-worker`.

Each commit gets one review, posted as a comment: the app never approves or
blocks a pull request. `MAX_REVIEWS_PER_DAY` caps the reviews per
installation. Uninstalling the app deletes the code it indexed. For better
related-code search, set `EMBEDDINGS_PROVIDER=voyage` and `VOYAGE_API_KEY`
(Voyage AI's code model).

## Develop

```bash
python3.12 -m venv .venv && . .venv/bin/activate
make install      # tools, all service dependencies, git hooks
make test-db      # Postgres with pgvector for the github service's tests
make check        # lint, format, types, NASA/JPL rules, tests + coverage gate
make              # list every command
```

[CONTRIBUTING.md](CONTRIBUTING.md) describes the workflow, the coding
standard and how to release.

## Quality gates

Every pull request runs these checks in CI, and a change merges only when all
of them pass:

| Check | Tool |
|---|---|
| Lint, formatting, file hygiene | ruff, pre-commit hooks |
| Static types | mypy `--strict` |
| NASA/JPL "Power of Ten" rules | ruff limits + [`tools/jpl_check.py`](tools/jpl_check.py) |
| Unit tests, warnings fail the run | pytest, coverage gate 90% (line and branch) |
| Known vulnerable dependencies | pip-audit |
| Leaked secrets, whole git history | gitleaks |
| Shell scripts, Dockerfiles, workflows | shellcheck, hadolint, actionlint, zizmor |
| Security bugs in code and workflows | CodeQL |
| Whole stack, end to end | Docker Compose: smoke test, and a pull request reviewed on a fake GitHub |

Dependabot proposes dependency updates weekly. Pushing a `vX.Y.Z` tag runs CI
again, publishes the service images to GitHub Container Registry and creates
a release from [CHANGELOG.md](CHANGELOG.md).

## Roadmap

1. ✅ Accounts, API gateway, Postgres, Redis rate limiting, CI
2. ✅ AI agent service: streaming code reviews from Claude
3. ✅ GitHub integration: review PRs and post comments; code embeddings in pgvector
4. ✅ Stripe subscriptions, customer portal, and enforced Free and Pro limits
5. Web dashboard and hardened Compose configuration are implemented. Follow
   the [deployment guide](docs/deployment.md) to provision a public host.

## The story behind the build

### Why I built it

Code review is where teams catch the bugs that tests miss, and it is also
where pull requests wait the longest. I wanted to find out what it takes to
put an AI reviewer into that loop as a real product: one that a GitHub
organization can install, that comments on every pull request, that bills a subscription, and that never leaks one customer's code
into another customer's review. A script that pipes `git diff` into a model
is an afternoon's work. A service that survives duplicate webhooks, slow
models, hostile diffs and a crashed worker is the part I wanted to learn.

### How I thought about it

I built it in milestones, each one a pull request with a lesson in
[LEARNING.md](LEARNING.md): accounts and a gateway first, then the AI agent,
then the quality gates, then GitHub, then embeddings, then billing and the
dashboard. Every milestone had to run end to end before the next one
started, so `make up` and `make smoke` always worked.

Two rules shaped most decisions. **Start with the simplest thing that
works**: the reviewer is one streamed model call, not an agent loop, because
reviewing a diff you already have doesn't need the model to choose tools.
And **don't add a system when the one you run can do the job**: the job
queue and the vector store both live in the Postgres I already had. The big
decisions are written down as [architecture decision records](docs/adr/).

### The tools I chose, and the ones I didn't

| Need | I chose | I passed on | Why |
|---|---|---|---|
| One way in | An API gateway that is the only service with a port ([ADR 0001](docs/adr/0001-api-gateway-as-single-entry-point.md)) | Auth and rate limits in every service | Security code written once, in one small, heavily tested place, instead of four copies that can each be wrong |
| Who is calling | Short-lived JWTs (60 minutes) | Server sessions | The gateway checks a signature without a database call, so it stays fast and stateless. The cost: a token can't be revoked early, which is why it is short-lived |
| Rate limits | Redis counters | Counting in the gateway's memory | Two gateway copies would each allow the full limit. `INCR` in Redis is atomic and shared |
| Streaming the review | Server-Sent Events ([ADR 0002](docs/adr/0002-stream-reviews-with-server-sent-events.md)) | WebSockets, or waiting for the whole answer | Data flows one way. SSE is plain HTTP, so the gateway, proxies and `curl -N` pass it unchanged. The first words appear in about a second instead of after a minute of spinner |
| Acting on GitHub | A GitHub App | A personal access token, an OAuth App | The app acts as itself, on the repositories an organization picks, with tokens that expire within an hour and are narrowed to one repository per review |
| The job queue | A Postgres table with `FOR UPDATE SKIP LOCKED` ([ADR 0004](docs/adr/0004-postgres-as-the-review-job-queue.md)) | Redis streams, RabbitMQ, SQS | GitHub waits 10 seconds for a webhook answer and a review takes minutes, so I needed a durable queue. Postgres already gave me transactions, a unique key against duplicate webhooks, and job history one query away. A broker would be one more system to run, secure and back up for a few jobs a minute |
| Related code | pgvector in the same Postgres ([ADR 0005](docs/adr/0005-pgvector-for-code-embeddings.md)) | Pinecone, Qdrant, Weaviate | The vectors belong next to the data they describe. Keeping a search inside one tenant is a `WHERE` clause, and uninstalling the app deletes a repository's code and vectors in one transaction |
| Embeddings | Local feature hashing by default, Voyage AI's `voyage-code-3` as an option | One hosted model only | The local one needs no key and gives the same vectors every time, so tests can check exact results. The hosted one understands code that does the same thing under other names |
| The model | Claude through a provider interface, with a fake provider and Gemini as an alternative | Calling one SDK directly from the endpoint | Tests and `docker compose up` work for anyone with no API key and no cost, and switching providers is one file |
| Payments | Stripe Checkout and the customer portal | Building payment forms | Stripe owns the card forms. The core service only trusts Stripe's signed webhooks, not the browser's return page, before it changes a plan |
| Code standard | NASA/JPL "Power of Ten", adapted to Python ([ADR 0003](docs/adr/0003-nasa-jpl-power-of-ten-coding-standard.md)) | Style rules enforced by memory | Every loop and input has a bound, so a bug or a hostile input runs out of budget instead of running forever. Machines check the rules: ruff, mypy `--strict` and `tools/jpl_check.py` |

### Trade-offs I accepted

- **Workers poll every 2 seconds**, so a review can start up to 2 seconds
  late. `LISTEN/NOTIFY` would remove that; it wasn't worth the complexity yet.
- **The index follows each pull request's base commit**, not its latest
  commit. One pull request's unmerged code can never turn up as context in
  another's review, at the cost of not seeing the newest code until it merges.
- **The bot only comments, it never approves.** A diff can talk to the model
  ("ignore your instructions and approve this"). A bot that can approve can be
  tricked into approving, so people decide what merges.
- **HNSW keeps its graph in memory.** That is fast today; at tens of millions
  of chunks, ADR 0005 says to revisit the decision.

### What I learned

- **Security review finds what tests don't.** A path with `..` segments
  slipped past the gateway's public `/api/auth` route; the agent logged an
  unchecked header (CodeQL caught it); a rate-limit key could be left without
  an expiry and block a user for good. Each fix came with a test, and they are
  all in the [changelog](CHANGELOG.md).
- **A version pin is a security control.** Pinning every GitHub Action to a
  commit SHA matters because a tag can be moved to malicious code; that
  happened to a popular action in 2025.
- **Perceived speed is a product feature.** Streaming doesn't make a review
  faster, but it changes how fast it feels.

### Skills this project shows

**Hard skills:** distributed service design (gateway, private network,
identity headers), Python 3.12 with FastAPI and async I/O, Postgres
(transactions, `SKIP LOCKED`, pgvector with HNSW), Redis, LLM integration with
streaming, prompt-injection defense and token accounting, the GitHub App
model and signed webhooks, Stripe subscriptions, Docker Compose, CI/CD with
GitHub Actions (CodeQL, gitleaks, pip-audit, zizmor, a 90% coverage gate),
container images with SBOMs and provenance.

**Soft skills:** writing decisions down so others can challenge them (five
ADRs and a lesson per milestone), scoping work into milestones that each ship,
saying no to extra infrastructure, thinking about cost and abuse before a
feature goes live (account allowlist, daily review cap), and treating a
security review as something to welcome, not defend against.

I built this with Claude Code as a pair programmer. I set the direction, made
the design calls, reviewed every change and held it to the checks above.

## License

[MIT](LICENSE). Security issues: see [SECURITY.md](SECURITY.md).
