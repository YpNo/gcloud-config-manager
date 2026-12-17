<p align="center">
  <img src="docs/assets/banner.png" alt="gcloud-config-manager banner" width="680" />
</p>

# gcloud-config-manager (`gcm`)

[![CI](https://github.com/YpNo/gcloud-config-manager/actions/workflows/ci.yml/badge.svg)](https://github.com/YpNo/gcloud-config-manager/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/downloads/)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-0%20runtime-brightgreen.svg)](#architecture)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)

**Stop clobbering your Google Cloud ADC tokens when switching organizations, accounts, and sovereign cloud universes.**

`gcm` is a fast, zero-dependency CLI and shell companion (`zsh`, `bash`, `fish`) for engineers juggling **multiple Google Cloud accounts, organizations, and sovereign universes** — including **Public GCP** (`googleapis.com`), **S3NS / Cloud de Confiance** (`s3nsapis.fr`), and custom sovereign universes.

<p align="center">
  <img src="docs/assets/demo.gif" alt="gcm terminal demo showing status, gsw, gauth --all, docker-auth, exec, and doctor --live" width="800" />
</p>

---

## Overview

### The Problem

Working across multiple Google Cloud organizations and sovereign universes with standard `gcloud` configurations quickly hits three painful walls:

1. **Global ADC clobbering across terminals**: `gcloud` CLI configurations (`CLOUDSDK_ACTIVE_CONFIG_NAME`) are per-shell, but Application Default Credentials (`~/.config/gcloud/application_default_credentials.json`) are **global to the entire machine**. Running `gcloud auth application-default login` or copying credential files in Terminal B silently breaks Terraform, Python, and Go SDKs running in Terminal A.
2. **Universe & billing leakage**: Switching from a sovereign cloud (`GOOGLE_CLOUD_UNIVERSE_DOMAIN=s3nsapis.fr`, `GOOGLE_BILLING_PROJECT=s3ns:...`, `USER_PROJECT_OVERRIDE=true`) back to public GCP with naive shell functions often leaves stale billing overrides or an empty `GOOGLE_CLOUD_UNIVERSE_DOMAIN=""` exported, breaking API calls.
3. **Workforce Identity Federation (WIF) friction**: Sovereign clouds do not use Google Accounts — they use WIF (`--login-config`), where `--update-adc` is unsupported by `gcloud auth login` and IdP session lifetimes are shorter. Expired WIF sessions and overwrites feel identical, leaving you re-authenticating blindly.

### How `gcm` Solves It

- **Onboarding wizard (`gcm create`)**: Guided setup for Public GCP, S3NS, or custom universes (`--universe-domain`, `--project-prefix`, `--web-domain`) — enforces WIF on sovereign clouds, validates or generates WIF `login-config` JSONs, configures `gcloud` named configs, and saves clean metadata to `~/.config/gcm/profiles.toml`.
- **One-command migration (`gcm import`)**: Imports your existing `~/.config/gcloud/configurations/config_*` and `*_default_credentials.json` files non-destructively.
- **Per-shell switching (`gsw <profile>`)**: Isolates `gcloud` (`CLOUDSDK_ACTIVE_CONFIG_NAME`), `GOOGLE_APPLICATION_CREDENTIALS` (fail-closed per profile), `GOOGLE_CLOUD_UNIVERSE_DOMAIN`, and billing overrides in your current shell — with an explicit `--global` flag when you also want to update IDE/GUI defaults.
- **Smart re-authentication (`gauth <profile>`, `gauth --all`)**: Probes CLI and ADC token liveness first (`DEVNULL`, zero token leakage) and only opens the browser for expired flows, supporting single-profile or filtered multi-profile batch refresh (`--universe`, `--exclude`, `--fail-fast`).
- **Multi-universe Artifact Registry auth (`gcm docker-auth`, `gauth --docker`)**: Authenticates Podman (isolated per-profile `REGISTRY_AUTH_FILE` via `--password-stdin`) and Docker (`gcloud auth configure-docker` with sovereign `allow_unrecognized_registry`) across Public GCP, S3NS, and custom universes without clobbering tokens across organizations sharing the same registry host.
- **Visibility & diagnostics (`gcm status`, `gcm doctor --live`)**: Live token status table, cached access-token expiry, live probes distinguishing `CLI_TOKEN_EXPIRED` / `ADC_TOKEN_EXPIRED` from `PROJECT_NOT_FOUND` / `QUOTA_PROJECT_NOT_FOUND` (zero tokens printed), split-brain detection, `CONFIG_DRIFT` / `PROJECT_PREFIX_MISMATCH` checks, `CLOUDSDK_CORE_*` shadowing alerts, and file permission audits.

---

## Architecture

### Key Design Choices

| Choice | Why `gcm` does this | Alternative rejected |
|---|---|---|
| **Hybrid isolation** (`CLOUDSDK_ACTIVE_CONFIG_NAME` + per-profile `CLOUDSDK_CONFIG` only for ADC) | Eliminates `application_default_credentials.json` collisions while preserving cross-config `gcloud` flags like `--configuration gcp-dev` (e.g., IAP tunnels). | Full per-profile `CLOUDSDK_CONFIG` directories (breaks `--configuration` across profiles). |
| **Fail-closed `GOOGLE_APPLICATION_CREDENTIALS`** | Always points to `~/.config/gcloud/adc-profiles/<profile>/application_default_credentials.json` so SDKs never silently fall back to another org's global ADC. | Unsetting `GOOGLE_APPLICATION_CREDENTIALS` when missing (causes silent cross-org fallback). |
| **Atomic copy (`0600`) for `--global`** | Keeps each profile's isolated ADC safe even if a tool runs `gcloud auth application-default login` outside `gcm`. | Symlinking global ADC to a profile (allows external overwrites). |
| **Explicit `(universe_domain, project_prefix)` pairs** | Never derives prefix from domain (e.g., `s3nsapis.fr` → `s3ns:`, custom universes via `--universe-domain`, `--project-prefix`, `--web-domain`). | String-stem heuristics (break on non-matching stems). |
| **Python 3.12+ stdlib only** | `<30ms` startup on every `gsw` switch and **0 third-party runtime CVEs**. | Heavy TUI/CLI frameworks (`rich`, `typer`, `questionary`). |

### Module Layout

- `models.py` / `universes.py` — Frozen domain dataclasses (`Profile`, `UniversePreset`) and built-in presets (`gcp`, `s3ns`).
- `validation.py` / `store.py` — Strict allowlist validation, `urlparse` WIF JSON checks, `O_NOFOLLOW` symlink refusal, `fcntl.flock` locking, and atomic `0600` TOML persistence (`~/.config/gcm/profiles.toml`).
- `ports.py` / `gcloud.py` / `registry.py` — `shell=False` subprocess runner with scrubbed `CLOUDSDK_*`/`GOOGLE_*`/`REGISTRY_AUTH_FILE` env, read-only SQLite metadata inspection, isolated ADC auth, and Podman/Docker Artifact Registry authentication.
- `shell.py` — Safe `zsh`, `bash`, and `fish` env emitters (`shlex.quote` / dedicated `fish` escaper) and shell hooks (`gsw`, `gauth`, `gcm_prompt_info`).
- `wizard.py` / `batch.py` / `diagnostics.py` / `cli.py` — Interactive `create`/`import`/`remove` flows, batch `--all` authentication orchestration, `status`/`doctor` diagnostics, and `argparse` entrypoint.

---

## Prerequisites

- **Python** `>= 3.12`
- **Google Cloud SDK (`gcloud`)** installed and available on `PATH`
- **uv** (`>= 0.13.0`) for installation and development

---

## Installation

Install `gcm` globally as an isolated CLI tool with `uv`:

```bash
uv tool install git+https://github.com/YpNo/gcloud-config-manager
```

Or from a local clone:

```bash
git clone https://github.com/YpNo/gcloud-config-manager.git
cd gcloud-config-manager
uv tool install .
```

Verify the installation:

```bash
gcm --version
```

### Shell Integration

Add one line **at the end** of your shell startup file (`~/.zshrc` after Oh My Zsh, or `~/.bashrc`):

```bash
# Uses `command gcm` to bypass Oh My Zsh's `alias gcm='git checkout ...'` on load,
# then automatically unaliases gcm/gsw/gauth in your interactive session.
eval "$(command gcm shell-init zsh)"   # or: bash
```

For **Fish** (`~/.config/fish/config.fish`):

```fish
gcm shell-init fish | source
```

Optional prompt integration (displays `[gcm:<profile>]`, or `[gcm:<profile>!]` when expired):

```bash
# bash
PS1='$(gcm_prompt_info) '"$PS1"

# zsh (requires PROMPT_SUBST)
setopt PROMPT_SUBST
PS1='$(gcm_prompt_info) '"$PS1"
```

---

## Configuration

`gcm` stores **zero secrets** in its own config — all tokens stay inside `gcloud`'s credential store and isolated ADC JSONs.

| Path / Variable | Type / Default | Purpose |
|---|---|---|
| `~/.config/gcm/profiles.toml` | TOML (`0600`) | Managed profile definitions (universe, auth mode, project, region/zone) |
| `~/.config/gcloud/adc-profiles/<profile>/application_default_credentials.json` | JSON (`0600`) | Isolated ADC credentials per profile |
| `~/.config/gcloud/registry-auth/<profile>.json` | JSON (`0600`) | Isolated Podman Artifact Registry auth file per profile (created on `gcm docker-auth`) |
| `CLOUDSDK_ACTIVE_CONFIG_NAME` | env (set by `gsw`) | Active `gcloud` named configuration for the current shell |
| `GOOGLE_APPLICATION_CREDENTIALS` | env (set by `gsw`) | Isolated ADC file path for the current shell |
| `GOOGLE_CLOUD_UNIVERSE_DOMAIN` | env (set/unset by `gsw`) | Sovereign universe domain; explicitly unset on `googleapis.com` |
| `CLOUDSDK_CORE_UNIVERSE_DOMAIN` | env (unset by `gsw`) | Cleared to prevent shadowing `CLOUDSDK_ACTIVE_CONFIG_NAME` |
| `GOOGLE_BILLING_PROJECT` / `USER_PROJECT_OVERRIDE` | env (optional) | Billing project override when configured for the profile |
| `CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT` | env (set/unset by `gsw`) | Service account impersonation email for the active profile |
| `KUBECONFIG` | env (opt-in via `kubeconfig_isolated`) | Isolated `~/.config/gcloud/kubeconfigs/<profile>.yaml` when enabled; unset otherwise |
| `REGISTRY_AUTH_FILE` | env (exported by `gsw` / `gcm exec`) | Points to `~/.config/gcloud/registry-auth/<profile>.json` when present; unset otherwise |
| `GCM_PROFILE` | env (set by `gsw`) | Active `gcm` profile name for prompt integration |

---

## Usage

### 1. Migrate Existing `gcloud` Configurations

```bash
# Non-destructively imports config_* and *_default_credentials.json
gcm import
```

### 2. Onboard a New Account or Sovereign Org

```bash
# Interactive wizard (guides you through universe, WIF/classic, project, region)
gcm create

# Or non-interactive flag mode
gcm create --name work --universe gcp --auth-mode classic --project my-gcp-project
gcm create --name s3ns-prod --universe s3ns \
  --wif-login-config ~/.config/gcloud/wif-login-s3ns.json \
  --project s3ns:my-project --quota-project s3ns:my-project

# Custom sovereign universe (explicit domain, prefix, and optional web console domain)
gcm create --name custom-env --universe-domain api.custom.example.org \
  --project-prefix cust --web-domain console.custom.example.org \
  --wif-login-config ~/.config/gcloud/wif-login-custom.json --project cust:my-project
```

### 3. Daily Switching, Execution & Smart Authentication

```bash
# Terminal A: work on S3NS
gauth s3ns-prod          # logs in only what's expired (CLI / ADC), then switches
gsw s3ns-prod            # instant per-shell switch
gsw                      # interactive picker (uses fzf if installed, else numbered menu)

# One-shot command in an isolated profile without changing your current shell
gcm exec s3ns-prod -- terraform plan

# Optional: SA impersonation & isolated KUBECONFIG (GKE)
gcm create --name gke-prod --universe s3ns --impersonate-sa tf@prod.s3ns.iam.gserviceaccount.com --kubeconfig-isolated

# Optional: enable shell completion & opt-in .gcm-profile directory auto-switch
eval "$(command gcm shell-init zsh --auto-switch)"
eval "$(command gcm completion zsh)"
```

### 4. Artifact Registry Authentication (Podman & Docker)

`gcm` supports both **Podman** (including macOS Podman's `docker` shim) and **Docker** across Public GCP (`<region>-docker.pkg.dev`), S3NS (`<region>-docker.s3nsregistry.fr`), and custom universes (`--registry <host>`).

```bash
# Authenticate CLI + ADC + Artifact Registry in one step and export REGISTRY_AUTH_FILE
gauth s3ns-prod --docker

# Or refresh container registry auth on demand (auto-detects Podman / Docker)
gcm docker-auth s3ns-prod
gsw s3ns-prod            # exports REGISTRY_AUTH_FILE=~/.config/gcloud/registry-auth/s3ns-prod.json

# Explicit engine, custom/extra registries, or global Podman auth file
gcm docker-auth s3ns-prod --engine podman --registry u-france-east1-docker.s3nsregistry.fr
gcm docker-auth work --engine docker --registry europe-west1-docker.pkg.dev
gcm docker-auth s3ns-prod --global   # writes ~/.config/containers/auth.json instead of isolated file

# Persist default registries on a profile (overrides region-derived default)
gcm set s3ns-prod --registry u-france-east1-docker.s3nsregistry.fr
gcm set s3ns-prod --clear-registries

# Batch-refresh all profiles (or filter by universe / exclusions)
gauth --all                                                         # refreshes CLI, ADC, and existing registry-auth/<profile>.json files
gauth --all --docker                                                # forces Artifact Registry refresh for every matched profile
gauth --all --no-docker                                             # skips Artifact Registry refresh
gauth --all --universe s3ns --exclude s3ns-sandbox --fail-fast      # filter by universe preset/domain, exclude profiles, stop on first error
gcm docker-auth --all                                               # refreshes Artifact Registry auth for all profiles
```

> **Note (Docker-only hosts):** By default, `gcm auth --all` (`gauth --all`) only refreshes Artifact Registry auth for profiles that already have an isolated `~/.config/gcloud/registry-auth/<profile>.json` file (created by Podman). On Docker-only hosts without `registry-auth/<profile>.json`, pass `--docker` (`gauth --all --docker`) or run `gcm docker-auth --all`.

### 5. Inspect, Update & Troubleshoot

```bash
gcm status               # aligned overview of all profiles (includes project & region)
gcm status --live        # probes live CLI and ADC token validity
gcm show s3ns-prod       # full profile details (zone, quota project, impersonation, etc.)
gcm set s3ns-prod --project s3ns:new-proj --quota-project s3ns:new-proj --region u-france-east1 --zone u-france-east1-b  # 100% offline atomic INI sync (works even on expired WIF tokens; pass '' to clear a field)
gcm doctor               # offline checks: split-brain, shadowing, perms, drift, prefixes, WIF
gcm doctor --live        # live checks: distinguishes CLI/ADC_TOKEN_EXPIRED vs PROJECT_NOT_FOUND
gcm doctor --live --profile s3ns-prod  # scope live checks to a single profile
gcm remove old-profile   # removes profile & isolated ADC (--delete-gcloud-config optional)
```

---

## Testing

Run formatting, linting, strict type-checking, and tests with the 85% coverage gate:

```bash
uv sync --locked
uv run ruff format --check .
uv run ruff check .
uv run mypy .
uv run pytest --cov=gcloud_config_manager --cov-report=term-missing --cov-fail-under=85
```

---

## CI/CD

- **CI (`.github/workflows/ci.yml`)**:
  - **PRs & pushes to `main`**: runs `uv lock --check`, `uv sync --locked`, `ruff format --check`, `ruff check`, `mypy` (strict), `pytest` (`>= 85%` coverage), `uv audit`, and `zizmor` supply-chain checks; `main` merges also build `dist/`.
  - **Weekly (`cron: "17 6 * * 1"`)**: runs the full OS/Python matrix (`ubuntu-24.04`, `macos-15` × Python `3.12`, `3.15`) and `uv audit`.
  - Required branch-protection status check: `ci-ok`.
- **Release (`.github/workflows/release.yml`)**: triggered on `v*.*.*` tags; verifies the tagged commit passed `ci.yml` on `main`, checks `pyproject.toml` version and `CHANGELOG.md`, builds `dist/` with no cache restore, generates SLSA v1.0 Build L2 provenance via `actions/attest`, and publishes a GitHub Release inside the `release` environment.
- **Dependabot (`.github/dependabot.yml`)**: weekly updates with a 7-day cooldown for `github-actions` and `uv`.

---

## Security

- **No secrets stored or logged**: refresh tokens and access tokens never enter `profiles.toml`, logs, or stdout (liveness probes use `subprocess.DEVNULL`).
- **Strict file hygiene**: `profiles.toml`, lockfiles, isolated ADC files, and per-profile `registry-auth/<profile>.json` files are written with `0600` permissions inside `0700` directories; symlinks are refused (`O_NOFOLLOW`), and Podman logins pass bearer tokens exclusively via `--password-stdin`.
- **Hardened execution & parsing**: `shell=False` with scrubbed subprocess environments, strict `shlex.quote` / `fish` escaping, `urlparse` HTTPS/domain verification on WIF JSONs (rejecting `credential_source.executable`), and read-only SQLite projections (`account_id`, `token_expiry` only).

---

## Contributing

1. Fork and branch from `main` using `feat/<name>` or `fix/<name>`.
2. Follow TDD: write a failing test first, implement the minimal change, and verify `ruff`, `mypy`, and `pytest --cov` pass.
3. Use Conventional Commits (`feat(cli): ...`, `fix(store): ...`).

---

## Changelog

See [CHANGELOG.md](CHANGELOG.md).

---

## License

Licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE).
