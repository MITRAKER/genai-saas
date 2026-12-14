# Deployment

Two ways to run the production stack: [on Render](#deploy-on-render) from the
Blueprint in [`render.yaml`](../render.yaml), or [on a single host](#single-host-deployment)
with Docker Compose.

## Deploy on Render

`render.yaml` describes the same services as Compose: a public web service
for the gateway, private services for core, the agent and the GitHub
webhooks, a background worker, Postgres 16 (pgvector) and Key Value for the
rate limits. Render gives private services a bare `host:port` and Postgres a
`postgresql://` URL; the services add `http://` and the SQLAlchemy driver
themselves.

1. In the Render Dashboard, choose **New > Blueprint** and pick this
   repository, or create the Blueprint with Render's API or MCP server.
2. When asked, set `ANTHROPIC_API_KEY` on `genai-agent`. Leave
   `GITHUB_APP_ID` on `genai-github-worker` empty for now. `JWT_SECRET` and
   `GITHUB_WEBHOOK_SECRET` are generated.
3. Once the gateway is live, check `https://<gateway>.onrender.com/health`,
   then sign up and stream a review from the dashboard.
4. To review pull requests, create the GitHub App with the webhook URL
   `https://<gateway>.onrender.com/api/github/webhooks` and the generated
   `GITHUB_WEBHOOK_SECRET` from `genai-github`. Add the App's private key to
   `genai-github-worker` as the secret file `github-app.pem`, then set
   `GITHUB_APP_ID`. The worker reads the key from `/etc/secrets/github-app.pem`.
5. Billing stays off until the four Stripe settings are set on `genai-core`.

Pushes to `main` redeploy only the services whose folder changed.

## Single-host deployment

Run the base Compose stack with [`docker-compose.production.yml`](../docker-compose.production.yml) on a Linux host with Docker Engine and Docker Compose v2. Start with at least 4 GiB of RAM. The gateway binds to IPv4 loopback. A reverse proxy on the same host terminates HTTPS and forwards to the gateway. PostgreSQL and Redis use separate internal Docker networks. The worker, agent, and core retain outbound access for their configured providers.

Use a stable Compose project name so upgrades reuse the same PostgreSQL volume. The stack has one host and one PostgreSQL instance. Size the disk and review the CPU and memory limits against actual queue latency, index size, and concurrency.

### Configure the stack

Keep the environment file outside the checkout with mode `0600`. Use distinct random values for the JWT secret, GitHub App webhook secret, and PostgreSQL password. `openssl rand -hex 32` produces a URL-safe value for each. The services connect using URLs built from the PostgreSQL settings, so use letters, digits, underscores, or hyphens in these three PostgreSQL fields.

```dotenv
GATEWAY_PORT=8000
GATEWAY_ALLOWED_HOSTS=reviews.example.com,localhost,127.0.0.1
JWT_SECRET=<random JWT secret>
POSTGRES_USER=genai
POSTGRES_PASSWORD=<random URL-safe password>
POSTGRES_DB=genai_reviews

LLM_PROVIDER=anthropic
ANTHROPIC_API_KEY=<Anthropic API key>
GITHUB_APP_ID=<GitHub App ID>
GITHUB_WEBHOOK_SECRET=<random GitHub App webhook secret>
GITHUB_ALLOWED_ACCOUNTS=<comma-separated GitHub account names>
GITHUB_SECRETS_DIRECTORY=./secrets/github-app
```

Include the gateway’s public hostname and both loopback names in `GATEWAY_ALLOWED_HOSTS` so the built-in health check and host-local probes can reach it. The production override disables interactive API documentation and leaves Uvicorn proxy header trust disabled. Keep the reverse proxy as the only public ingress and allow only HTTPS, optional HTTP for redirects or certificate renewal, and restricted administration traffic through the host firewall.

To use Gemini, set `LLM_PROVIDER=gemini`, set `GEMINI_API_KEY`, and omit `ANTHROPIC_API_KEY`. The agent defaults to `gemini-3.5-flash-lite`. Google determines model access, quota and data terms for the key. [Gemini API keys](https://ai.google.dev/gemini-api/docs/api-key) · [Pricing](https://ai.google.dev/gemini-api/docs/pricing)

Configure the GitHub App as described in the [repository setup](../README.md#review-pull-requests-on-github). Use `https://reviews.example.com/api/github/webhooks`, allow only the intended GitHub accounts, and install the App on the repositories you want it to review. Give the worker read access to the PEM without granting access to other host users. With a rootful Docker daemon on Linux, install it with numeric group `10001` and verify the mount is readable by the worker before enabling deliveries.

```sh
sudo install -d -o root -g 10001 -m 0750 secrets/github-app
sudo install -o root -g 10001 -m 0440 /secure/path/github-app.pem secrets/github-app/github-app.pem
```

The worker mounts that dedicated directory read-only. Keep only `github-app.pem` in it. The environment file also contains application secrets that Docker passes to individual services. Keep Docker access restricted to operators. `docker compose config --quiet` validates the model without printing interpolated values. Store a separate protected copy of the credential configuration for recovery.

Set `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`, `STRIPE_PRO_PRICE_ID`, and `BILLING_RETURN_URL` together to enable billing. Use the public HTTPS dashboard URL for the return URL and register `https://reviews.example.com/api/billing/webhook` in Stripe. The core service stores plan and billing state in PostgreSQL and creates its billing tables during startup. Validate checkout, signed webhooks, and a subscription cancellation in Stripe’s test environment before configuring live credentials. Leave the four fields unset for a deployment without billing.

Subscribe the endpoint to `checkout.session.completed` and `customer.subscription.created`, `.updated`, `.deleted`, `.paused`, and `.resumed`. Configure the Stripe customer portal before enabling the dashboard’s Manage billing action.

### Start and verify

From the checkout, define a command that always points to the same environment file and Compose project.

```sh
dcp() {
  docker compose --project-name "${GENAI_PROJECT_NAME:-genai-production}" \
    --env-file "$HOME/.config/genai-saas/production.env" \
    -f docker-compose.yml -f docker-compose.production.yml "$@"
}
dcp config --quiet
```

For an image-based deployment, set `GENAI_GATEWAY_IMAGE`, `GENAI_CORE_IMAGE`, `GENAI_AGENT_IMAGE`, and `GENAI_GITHUB_IMAGE` to digest-qualified images from the [release workflow](../.github/workflows/release.yml). The webhook receiver and worker use the same GitHub image. Use the four digests from the same release. For example, the gateway image name is `ghcr.io/mitraker/genai-saas/gateway@sha256:<digest>`.

```sh
dcp pull
dcp up -d --no-build --wait
```

To build locally instead, check out a specific reviewed revision, leave the four image variables unset, and use `dcp up -d --build --wait`. Keep that revision available for rollback. Use isolated environments for production and staging, with a separate Compose project name and gateway port for each.

```sh
dcp ps
curl --fail http://127.0.0.1:8000/health
dcp logs --tail 30 github-worker
```

Check that only the gateway has a published port and that it is bound to `127.0.0.1`. Confirm the worker reports startup, then verify a sign-in and a review using a test account and a synthetic repository. Exercise the same flows through HTTPS and confirm a review streams before it finishes. Compose waits for dependency health checks before starting the gateway. Its `/health` endpoint reports that the gateway is running. Confirm webhook processing separately and monitor worker error and retry logs, queue age, database disk usage, and gateway error rates.

### Configure HTTPS and streaming

The following Nginx example assumes a certificate issued for the configured public hostname and an Nginx instance on the same host as Compose. Use the actual certificate paths and loopback port. Put `limit_req_zone` in the Nginx `http` context. Limit unauthenticated signup and login at the proxy by network source. If there is another proxy in front of Nginx, configure the real IP module only for the known proxy addresses before relying on per-IP limits.

```nginx
limit_req_zone $binary_remote_addr zone=genai_auth:10m rate=12r/m;

server {
    listen 443 ssl;
    server_name reviews.example.com;
    ssl_certificate     /etc/letsencrypt/live/reviews.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/reviews.example.com/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;

    client_max_body_size 1m;
    client_header_timeout 15s;
    client_body_timeout 30s;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header Connection "";
    proxy_set_header Forwarded "";
    proxy_set_header X-Forwarded-Host "";
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Forwarded-Proto https;
    proxy_buffering off;
    proxy_cache off;
    proxy_read_timeout 180s;

    location /api/auth/ {
        limit_req zone=genai_auth burst=8 nodelay;
        limit_req_status 429;
        proxy_pass http://127.0.0.1:8000;
    }

    location / {
        proxy_pass http://127.0.0.1:8000;
    }
}
```

Disabling response buffering allows review events to reach the browser as they arrive. Keep the proxy body limit aligned with `MAX_BODY_BYTES`. Forward the provider webhook bodies unchanged so the app can check their signatures. Validate your Nginx configuration with `nginx -t` before reloading. [Nginx proxy settings](https://nginx.org/en/docs/http/ngx_http_proxy_module.html)

### Back up, restore, and roll back

PostgreSQL’s named volume stores users, billing state, review jobs, and the code index. Redis holds transient rate-limit counters. Back up PostgreSQL on a schedule and before each deploy. Keep copies encrypted and off-host, and test how long a restore takes.

```sh
umask 077
dcp exec -T postgres sh -c 'exec pg_dump --format=custom -U "$POSTGRES_USER" -d "$POSTGRES_DB"' > genai-backup.dump
dcp exec -T postgres pg_restore --list < genai-backup.dump
```

For a restore rehearsal, use a new Compose project with a fresh database volume. Start PostgreSQL alone and restore before starting app services. Keep provider deliveries disabled during the rehearsal because an archive can contain jobs the worker could resume.

```sh
GENAI_PROJECT_NAME=genai-recovery dcp up -d --wait postgres
GENAI_PROJECT_NAME=genai-recovery dcp exec -T postgres sh -c 'exec pg_restore --single-transaction --no-owner --no-acl -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < genai-backup.dump
```

Retain the previous configuration and image digests with each release. If an update fails and the schema is compatible, redeploy those digests with `dcp up -d --no-build --wait` using the same project. For incompatible schema changes, pause traffic and the worker, restore the matching backup into a fresh database volume, and verify the restored release before rerouting traffic. Keep the prior volume until recovery is confirmed. Changing `POSTGRES_PASSWORD` in the environment file does not rotate the password on an initialized database. Rotate that role through PostgreSQL, then redeploy the services with the updated setting. [PostgreSQL dump and restore](https://www.postgresql.org/docs/16/app-pgdump.html) · [Restore options](https://www.postgresql.org/docs/16/app-pgrestore.html)
