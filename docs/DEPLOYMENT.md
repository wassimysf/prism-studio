# Deployment

PRISM is one process: web interface, API and audit worker. All state is in the database, so replicas can be added and
replaced freely when you use PostgreSQL. One installation serves one team: everyone who can sign in can see every project.

## One server with Docker Compose

This sets up PRISM, PostgreSQL and Caddy, which obtains an HTTPS certificate by itself.

1. Point a DNS name at the server and open ports 80 and 443.
2. `cp .env.example .env` and fill in the first block. For the secret key:
   `docker build -t prism-studio:local . && docker run --rm prism-studio:local generate-key`
3. `docker compose up -d --build`
4. Open `https://your-name`, sign in as the first administrator, change the password under **Settings > Your account**,
   and remove `PRISM_BOOTSTRAP_ADMIN_PASSWORD` from `.env`.

## Kubernetes

`deploy/kubernetes` has a Kustomize base: two replicas with restricted security settings, a disruption budget, a service
and an ingress. You bring PostgreSQL and a TLS certificate.

1. Push a version tag (`git tag v6.0.0 && git push --tags`). The release workflow publishes
   `ghcr.io/<owner>/<repository>:6.0.0`.
2. Set your image in `kustomization.yaml` and your host name in `configmap.yaml` and `ingress.yaml`.
3. `cp secret.example.yaml secret.yaml`, fill it in, then apply: `kubectl apply -f namespace.yaml -f secret.yaml` and
   `kubectl apply -k .`

## Company sign-in (SSO)

Put a sign-in proxy such as oauth2-proxy, Pomerium or your cloud's identity-aware proxy in front of PRISM and set
`PRISM_AUTH_MODE=proxy`. The proxy must

- send the user's email in `X-Forwarded-Email`, replacing whatever the visitor sent, and
- add `X-Prism-Proxy-Secret` with the value of `PRISM_PROXY_SHARED_SECRET`.

Requests without the secret are refused, so nobody can bypass the proxy by naming a user. Roles are set in PRISM under
**Settings > People**.

## Running it

**Health.** `/healthz` says the process is alive. `/readyz` also checks the database.

**Backups.** Back up the database and `PRISM_SECRET_KEY`, separately. With SQLite, use `sqlite3 data/prism.db ".backup copy.db"`
instead of copying the file while PRISM runs.

**Upgrades.** Back up, then start the new version. Tables are updated on start, and replicas that start together wait for
each other. To go back, restore the backup.

**Crashes.** If a replica stops during an audit, another one picks the audit up when its lease expires (60 seconds by
default). An audit that fails twice this way is marked as failed.

**Scaling.** Add replicas, or run audits apart from the web: `PRISM_WORKER_THREADS=0` for the web replicas and
`prism-studio worker` for the others. An audit of one million rows took about 2 seconds and 500 MB in our test, so allow
that much memory per worker thread if you raise the limits.

**Logs and metrics.** With `PRISM_LOG_FORMAT=json` every line has a request ID, which is also in error messages and the
`X-Request-ID` header. Set `PRISM_METRICS_TOKEN` to let Prometheus read `/metrics`.

**Rate limits.** Failed sign-ins are limited per account and address, counted separately in each replica. For stricter
limits, configure them in your proxy.
