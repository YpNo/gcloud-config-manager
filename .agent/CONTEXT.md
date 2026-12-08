# gcloud-config-manager — context

profile: cli
forge: github
goal: Créer un manager de configuration Google Cloud SDK (gcloud) pour gérer le multi compte et multi organisation.
owner: owner · local (no remote yet) · Apache-2.0
governance: none
runs: host

## Stack

- Python >= 3.12 (local 3.15.2) · stdlib-only runtime (0 third-party runtime deps) · uv 0.13.9 (`uv_build`, `src/` layout)
- pytest + pytest-cov (floor 85%) · ruff (lint + format) · mypy (strict)
- domains: Google Cloud → expert-gcp · GCD / S3NS sovereign universes → gcd, gcd-universe · GitHub → expert-gha

## Environment

- macOS (brew) · Python 3.15.2 · uv 0.13.9 · Google Cloud SDK 594.0.1 · engines: podman (docker is podman) · isolation: devcontainer · container: none
- free disk: 144 GiB (above 10 GiB guard)
- helpers: rtk, ripgrep, fd, jq, gh present; none absent

## Verified commands

| purpose | command | result | verified |
|---|---|---|---|
| lock check | `uv lock --check && uv sync --locked` | exit 0 | 2026-12-08 |
| format | `uv run ruff format --check .` | exit 0 | 2026-12-08 |
| lint | `uv run ruff check .` | exit 0 | 2026-12-08 |
| type check | `uv run mypy .` | exit 0 | 2026-12-08 |
| test (all) | `uv run pytest -q` | exit 0 (157 passed) | 2026-12-08 |
| coverage | `uv run pytest --cov=gcloud_config_manager --cov-report=term-missing --cov-fail-under=85` | exit 0 (93.12%) | 2026-12-08 |

## Constraints

- Never log, print, or commit secrets, tokens, refresh tokens, credentials, or PII
- Never overwrite global ADC (`application_default_credentials.json`) silently across terminals; keep `--configuration <name>` workflows intact
- Explicit error handling, fail-fast input validation, strict file permissions (`0600`/`0700`) on credential files
- Minimal dependencies (prefer stdlib), coverage > 85%, TDD workflow, Conventional Commits, SemVer

## Applies / does not apply

- applies: design before code (`/cobot:spec` + `challenger`), TDD (> 85% coverage), OWASP & credential hygiene, Conventional Commits, GitHub Actions CI/CD (SHA-pinned, least-privilege) when shipped
- does not apply: HTTP security headers, rate limiting, SQL parameterization (local CLI, no web server or database backend — revisit if a daemon/API is ever added)

## Shape

- nothing built yet
