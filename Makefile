.PHONY: install run check test e2e evaluate audit lock image

install:   ## Set up a development environment in .venv
	python3 -m venv .venv
	.venv/bin/pip install -U "pip>=25.1"
	.venv/bin/pip install -e ".[postgres]" --group dev

run:       ## Start PRISM on this computer and open it
	.venv/bin/prism-studio serve --open --find-port

check:     ## Formatting, lint and types
	.venv/bin/ruff format --check .
	.venv/bin/ruff check .
	.venv/bin/mypy

test:      ## Unit and API tests with coverage
	.venv/bin/pytest -m "not e2e" --cov --cov-report=term-missing:skip-covered

e2e:       ## Browser tests
	.venv/bin/playwright install chromium
	.venv/bin/pytest -m e2e

evaluate:  ## Measure accuracy on cases with a known answer
	.venv/bin/python -m evaluation.run

audit:     ## Look for known vulnerabilities in the locked dependencies
	.venv/bin/pip-audit -r requirements.lock --require-hashes --disable-pip \
	  --ignore-vuln CVE-2026-137940  # not reachable; see .github/workflows/ci.yml

lock:      ## Update requirements.lock
	uv pip compile pyproject.toml --extra postgres --universal --generate-hashes --upgrade \
	  --python-version 3.11 --custom-compile-command "make lock" -o requirements.lock

image:     ## Build the container image
	docker build -t prism-studio:local .
