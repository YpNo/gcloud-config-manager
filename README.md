# gcloud-config-manager (`gcm`)

Multi-account, multi-organization, and multi-universe Google Cloud SDK (`gcloud`) configuration and Application Default Credentials (ADC) manager.

## Overview

`gcloud-config-manager` (`gcm`) lets engineers switch cleanly between multiple Google Cloud accounts, organizations, and sovereign universes (public GCP, S3NS / Cloud de Confiance, S3NS Qualif, and Google Cloud Dedicated / TPC) without:

- Overwriting the global `~/.config/gcloud/application_default_credentials.json` across open terminals.
- Leaking `GOOGLE_CLOUD_UNIVERSE_DOMAIN` or `CLOUDSDK_CORE_UNIVERSE_DOMAIN` between sovereign and public GCP sessions.
- Storing secrets, refresh tokens, or credentials in `gcm` metadata.

`gcm` has **zero third-party runtime dependencies** (Python 3.12+ standard library only).

## Architecture

- **Profile Store (`store.py`)**: Atomic, `0600`-protected TOML metadata in `~/.config/gcm/profiles.toml` and confined per-profile ADC directories under `~/.config/gcloud/adc-profiles/<profile>/`.
- **Validation (`validation.py`, `universes.py`)**: Strict regex/control-char/symlink/path-traversal checks and explicit universe presets (`gcp`, `s3ns`, `s3ns-qualif`, `tpc`).
- **gcloud & ADC Adapter (`gcloud.py`)**: Invokes `gcloud` via `argv` lists (`shell=False`) with scrubbed environment variables so `CLOUDSDK_CONFIG` isolation never mutates global ADC unless `--global` is explicitly passed.
- **Shell Switcher (`shell.py`)**: Emits fail-closed `zsh`, `bash`, and `fish` environment exports (`gsw`, `gauth`, `gcm_prompt_info`).
- **Wizard & Importer (`wizard.py`)**: Interactive or flag-driven profile creation, legacy `~/.config/gcloud` import, and profile removal.
- **Diagnostics (`diagnostics.py`)**: `gcm status` (table/JSON/live token probe) and `gcm doctor` (split-brain, shadowing, permission, and WIF checks).

## Prerequisites

- Python `>= 3.12`
- `uv` (`>= 0.13.0`) for development and locked installation
- Google Cloud SDK (`gcloud`) installed and on `PATH`

## Installation

Install in editable or tool mode with `uv`:

```bash
uv sync --locked
uv tool install .
```

Enable shell helpers (`gsw`, `gauth`, `gcm_prompt_info`) in `~/.zshrc` or `~/.bashrc`:

```bash
eval "$(command gcm shell-init zsh)"
```

For `fish` (`~/.config/fish/config.fish`):

```fish
gcm shell-init fish | source
```

## Configuration

| Path / Variable | Type / Default | Purpose |
|---|---|---|
| `~/.config/gcm/profiles.toml` | TOML (`0600`) | Managed profile definitions (no secrets stored) |
| `~/.config/gcloud/adc-profiles/<profile>/application_default_credentials.json` | JSON (`0600`) | Isolated ADC credentials per profile |
| `CLOUDSDK_ACTIVE_CONFIG_NAME` | env (set by `gsw`) | Active `gcloud` named configuration for current shell |
| `GOOGLE_APPLICATION_CREDENTIALS` | env (set by `gsw`) | Isolated ADC file path for current shell |
| `GOOGLE_CLOUD_UNIVERSE_DOMAIN` | env (set/unset by `gsw`) | Sovereign universe domain; unset on `googleapis.com` |
| `GOOGLE_BILLING_PROJECT` / `USER_PROJECT_OVERRIDE` | env (optional) | Billing project override for ADC/client libraries |
| `GCM_PROFILE` | env (set by `gsw`) | Active `gcm` profile name for shell prompt integration |

## Usage

```bash
# Import existing gcloud configurations and legacy ADC files
gcm import

# Create a profile interactively or via flags
gcm create --name work --universe gcp --auth-mode classic --project my-gcp-project
gcm create --name s3ns-prod --universe s3ns --wif-login-config ~/.config/gcm/wif-s3ns.json --project s3ns:my-project

# Authenticate CLI and isolated ADC
gcm auth work

# Switch active profile in the current shell only
gsw work

# Emit shell exports directly (optionally updating global gcloud/ADC state)
gcm env work --shell zsh
gcm env work --global

# Inspect profile status and run diagnostics
gcm status
gcm status --json --live
gcm doctor

# Remove a managed profile
gcm remove work
```

## Testing

Run formatting, linting, strict type-checking, and the test suite with coverage gate (`>= 85%`):

```bash
uv run ruff format --check .
uv run ruff check .
uv run mypy .
uv run pytest --cov=gcloud_config_manager --cov-report=term-missing --cov-fail-under=85
```

## CI/CD

- **CI (`.github/workflows/ci.yml`)**:
  - **PRs & pushes to `main`**: runs `uv lock --check`, `uv sync --locked`, `ruff format --check`, `ruff check`, `mypy` (strict), `pytest` (`>= 85%` coverage), `uv audit`, and `zizmor` supply-chain checks; `main` merges also build `dist/`.
  - **Weekly (`cron: "17 6 * * 1"`)**: runs the full OS/Python matrix (`ubuntu-24.04`, `macos-15` × Python `3.12`, `3.15`) and `uv audit`.
  - Required branch-protection status check: `ci-ok`.
- **Release (`.github/workflows/release.yml`)**: triggered on `v*.*.*` tags; verifies the tagged commit passed `ci.yml` on `main`, checks `pyproject.toml` version and `CHANGELOG.md`, builds `dist/` with no cache restore, generates SLSA v1.0 Build L2 provenance via `actions/attest`, and publishes a GitHub Release inside the `release` environment.
- **Dependabot (`.github/dependabot.yml`)**: weekly updates with a 7-day cooldown for `github-actions` and `uv`.

## Security

- Credentials and refresh tokens are never logged, printed, or stored in `profiles.toml`.
- `profiles.toml` and isolated ADC files are written atomically with `0600` permissions inside `0700` directories; symlinks are rejected.
- All `gcloud` subprocesses execute with `shell=False`, `argv` lists, and explicit timeouts.
- WIF login configs are validated for HTTPS endpoints and matching universe/web domains.

## Contributing

1. Fork/branch from `main` using `feat/<name>` or `fix/<name>`.
2. Follow TDD: write a failing test first, implement the minimal change, and ensure `ruff`, `mypy`, and `pytest --cov` pass.
3. Use Conventional Commits (`feat(cli): ...`, `fix(store): ...`).

## Changelog

See [CHANGELOG.md](CHANGELOG.md).

## License

Licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE).
