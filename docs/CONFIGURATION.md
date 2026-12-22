# Configuration

PRISM reads environment variables that start with `PRISM_`, and a `.env` file in the folder it starts from. Unsafe
combinations stop the server with an explanation; for example, it will not listen on a network without sign-in.

## Server

| Variable | Default | Meaning |
|---|---|---|
| `PRISM_ENVIRONMENT` | `development` | `production` requires sign-in and a secret key, and blocks private outbound addresses |
| `PRISM_HOST` | `127.0.0.1` | Address to listen on. The container uses `0.0.0.0` |
| `PRISM_PORT` | `8765` | Port to listen on |
| `PRISM_PUBLIC_URL` | | The address people use, such as `https://prism.example.org`. With `https`, cookies are marked secure |
| `PRISM_ALLOWED_HOSTS` | `localhost,127.0.0.1` | Other host names the server answers to. The public URL's host is always included |
| `PRISM_FORWARDED_ALLOW_IPS` | `127.0.0.1` | Reverse proxies whose `X-Forwarded-*` headers are trusted |
| `PRISM_API_DOCS_ENABLED` | `true` | Serve the API description to anyone who can reach the server |

## Storage

| Variable | Default | Meaning |
|---|---|---|
| `PRISM_DATABASE_URL` | SQLite in the data folder | `postgresql://user:password@host:5432/name` for more than one replica |
| `PRISM_DATA_DIR` | `data` | Folder for the SQLite database and the development key |
| `PRISM_AUTO_MIGRATE` | `true` | Update the tables on start. With `false`, run `prism-studio migrate` yourself |

## Sign-in and secrets

| Variable | Default | Meaning |
|---|---|---|
| `PRISM_SECRET_KEY` | created in development | Encrypts stored credentials. At least 32 characters; `prism-studio generate-key` makes one. **Back it up**: without it, saved API keys must be entered again |
| `PRISM_AUTH_MODE` | `none` | `password`, `proxy` or `none`. `none` only works on your own computer |
| `PRISM_SESSION_HOURS` | `12` | How long a sign-in lasts |
| `PRISM_BOOTSTRAP_ADMIN_EMAIL`, `PRISM_BOOTSTRAP_ADMIN_PASSWORD` | | First administrator, created once while there are no users |
| `PRISM_PROXY_SHARED_SECRET` | | `proxy` mode: a secret of 24+ characters that your sign-in proxy adds to each request |
| `PRISM_PROXY_SECRET_HEADER` | `X-Prism-Proxy-Secret` | Header that carries that secret |
| `PRISM_PROXY_USER_HEADER` | `X-Forwarded-Email` | Header that carries the signed-in user's email |
| `PRISM_PROXY_DEFAULT_ROLE` | `viewer` | Role on a person's first visit |
| `PRISM_PROXY_ADMINS` | | Emails that become administrators on their first visit |

## Limits

| Variable | Default | Meaning |
|---|---|---|
| `PRISM_MAX_UPLOAD_MB` | `25` | Largest file, also for API imports |
| `PRISM_MAX_PROJECT_FILES` | `200` | Files per project |
| `PRISM_MAX_TABLE_ROWS` | `1000000` | Rows per table. A longer table is reported as not checked, never cut |
| `PRISM_WORKER_THREADS` | `2` | Audits run at the same time per process. `0` turns the built-in worker off |
| `PRISM_MAX_QUEUED_AUDITS` | `100` | Waiting audits before new ones are refused |
| `PRISM_JOB_LEASE_SECONDS` | `60` | How soon another worker takes over an audit after a crash |

## Outbound requests

These apply to model connections and data sources. Cloud metadata addresses are blocked whatever you set.

| Variable | Default | Meaning |
|---|---|---|
| `PRISM_OUTBOUND_ALLOW_PRIVATE` | on in development, off in production | Allow private network addresses, for example a local model server |
| `PRISM_OUTBOUND_ALLOWED_HOSTS` | | If set, only these hosts can be reached. `*.example.org` covers subdomains. Listed hosts may be private |
| `PRISM_OUTBOUND_PROXY` | | Company web proxy. It then resolves names and enforces its own rules |
| `PRISM_OUTBOUND_CA_BUNDLE` | | Extra certificate authorities, as a PEM file |
| `PRISM_OUTBOUND_TIMEOUT_SECONDS` | `90` | Longest wait for a reply |
| `PRISM_MODEL_FEATURES_ENABLED` | `true` | `false` removes every use of models |

## Operations

| Variable | Default | Meaning |
|---|---|---|
| `PRISM_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |
| `PRISM_LOG_FORMAT` | `text` | `json` for log collectors |
| `PRISM_METRICS_TOKEN` | | Turns on Prometheus metrics at `/metrics`, read with this bearer token |
