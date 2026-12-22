# PRISM Studio

PRISM checks whether the claims in a study or report agree with the records behind them. Import the write-up, the
predictions, the split assignments and the run list. PRISM recomputes what it can, shows every contradiction with the file
it comes from, and exports the evidence as PDF or JSON.

![An audit result: a coloured strip shows eight checks, and each claim is marked as contradicted or in agreement](docs/images/audit.png)

*An audit of a classifier trained on the public Wisconsin breast cancer dataset. Two mistakes were put into its report on
purpose: one run was left out, and an F1 score was given as the accuracy.*

- **Eight checks** for data leakage, time order, wrong metrics, unreported runs, copied targets, unsound settings and
  growth rates. See [Checks and record formats](docs/CHECKS.md).
- **Any API.** Import records from any HTTP API, and optionally let any language model explain a result: OpenAI, Azure,
  Anthropic, Gemini, a local model or your own service. See [Connecting APIs](docs/CONNECTING_APIS.md).
- **Checks decide, models explain.** A model never sees rows of data and cannot change a result.
- **Ready for a team.** Sign-in with roles, company sign-in through a proxy, activity log, API tokens, PostgreSQL, several
  replicas, health checks and metrics.

PRISM starts empty and works without any model or outside service.

## Try it on your computer

You need [Python 3.11 or newer](https://www.python.org/downloads/).

```bash
git clone https://github.com/wassimysf/prism-studio.git
cd prism-studio
./start.command
```

It installs itself into this folder and opens your browser. Sign-in is off, and the server only accepts connections from
your own computer. On Windows, use WSL or Docker.

## Deploy it for a team

```bash
cp .env.example .env    # then fill in the first block
docker compose up -d --build
```

This runs PRISM with PostgreSQL and automatic HTTPS. The [deployment guide](docs/DEPLOYMENT.md) also covers Kubernetes,
company sign-in, backups and upgrades.

## How to use it

1. Create a project and import its files.
2. Add the claims to test, or let PRISM find them in your documents.
3. Run the audit.

"No contradiction found" means that the checks that could run found nothing. It does not certify a study, and PRISM cannot
tell whether records are complete or genuine.

## Documentation

| | |
|---|---|
| [Checks and record formats](docs/CHECKS.md) | What each check needs, and how numbers are compared |
| [Connecting APIs](docs/CONNECTING_APIS.md) | Models, data sources, and PRISM's own API |
| [Deployment](docs/DEPLOYMENT.md) | Docker, Kubernetes, sign-in, backups, scaling |
| [Configuration](docs/CONFIGURATION.md) | Every setting |
| [Architecture](docs/ARCHITECTURE.md) | How it is built, and how to add a check |
| [Evaluation](docs/EVALUATION.md) | What was measured, and what was not |
| [Security](SECURITY.md) | Protections, known limits, reporting a problem |
| [Contributing](CONTRIBUTING.md) | Development setup and tests |

## License

No license has been chosen yet, so all rights are reserved. The bundled fonts keep their own licenses, which are next to
the font files.
