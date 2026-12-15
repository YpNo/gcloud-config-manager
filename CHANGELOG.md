# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.6.0] - 2026-12-14

### Added
- `-V` / `--version` CLI flag on `gcm` reporting the installed package version.

### Fixed
- `gcm doctor` now catches `configparser.Error` on malformed `config_<gcloud_config>` files and reports `MALFORMED_GCLOUD_CONFIG` instead of crashing.
- Polished `README.md` onboarding instructions (`gcm --version` verification, `setopt PROMPT_SUBST` for zsh prompt, custom sovereign universe example).

## [0.5.2] - 2026-12-10

### Removed
- Removed non-public sovereign universe preset; custom sovereign universes remain supported via `--universe-domain`, `--project-prefix`, `--web-domain`, and `--registry`.

## [0.5.1] - 2026-12-10

### Changed
- Bump release version to `0.5.1` on the cleaned public baseline.

## [0.5.0] - 2026-12-09

### Added
- `gcm doctor --live [--profile <name>]` to probe live CLI/ADC token validity (`DEVNULL`, zero token exposure) and default/quota project accessibility (`gcloud projects describe`), cleanly distinguishing `CLI_TOKEN_EXPIRED` / `ADC_TOKEN_EXPIRED` from `PROJECT_NOT_FOUND` / `PROJECT_INACCESSIBLE` / `QUOTA_PROJECT_NOT_FOUND`.
- Offline `gcm doctor` checks for `CONFIG_DRIFT` (`profiles.toml` vs `config_<gcloud_config>`) and `PROJECT_PREFIX_MISMATCH` on sovereign universes.
- `billing/quota_project` synchronization and automatic removal of cleared optional properties in `ensure_named_config`.

### Fixed
- Updated `ensure_named_config` to persist `config_<gcloud_config>` atomically (`0600`, preserving unmanaged INI sections), preventing `gcloud config set core/project` and `compute/region` from failing with `Refresh token has expired` or `No active account` when modifying profiles offline.
- Removed private/non-public universe presets and added optional `--web-domain` support for custom sovereign universes.

## [0.4.0] - 2026-12-09

### Added
- Batch token refresh via `gcm auth --all` (`gauth --all`) and `gcm docker-auth --all`, supporting `--universe <preset|domain>`, repeatable `--exclude <profile>`, `--fail-fast`, and `--docker` / `--no-docker` overrides.
- Default `EXISTING` registry refresh policy on `gcm auth --all`: refreshes Artifact Registry auth for profiles that already have `~/.config/gcloud/registry-auth/<profile>.json`, runs upfront container engine detection, prints a per-profile step-by-step summary table (`OK`, `CACHED`, `SKIPPED`, `FAILED`), and exits `1` if any profile fails.
- Scoped `gauth` shell hook refresh of the active `$GCM_PROFILE` via `-- "$GCM_PROFILE"` strictly when `--all` is passed without `-h`/`--help`.

### Changed
- Package `__version__` is now resolved dynamically from installed metadata via `importlib.metadata` (falling back to `"0.0.0+unknown"` when distribution metadata is unavailable).

## [0.3.0] - 2026-12-08

### Added
- Multi-universe Artifact Registry authentication (`gcm docker-auth <profile>` and `gauth <profile> --docker`) supporting both **Podman** and **Docker** across Public GCP (`pkg.dev`), S3NS (`s3nsregistry.fr`), and custom universes.
- Per-profile isolated Podman `REGISTRY_AUTH_FILE` (`~/.config/gcloud/registry-auth/<profile>.json`, `0600`) exported by `gsw` and `gcm exec` when present (and explicitly `unset` otherwise), preventing cross-org collisions when multiple profiles share the same sovereign registry host; `--global` opt-in writes to global `~/.config/containers/auth.json`.
- Automatic `artifacts/allow_unrecognized_registry = true` configuration on sovereign universes for `gcloud auth configure-docker`.
- Repeatable `--registry <host>` on `gcm create` and `gcm set`, `--clear-registries` on `gcm set`, registry display in `gcm show`, `docker-auth` shell completion, and automatic `registry-auth/<profile>.json` cleanup (refusing symlinks) in `gcm remove`.
- `gcm doctor` security checks for `REGISTRY_AUTH_FILE` split-brain, `0600` permissions, and symlinked credential files (`SYMLINK_CREDENTIAL`).

## [0.2.1] - 2026-12-08

### Fixed
- Scope `is_adc_token_valid` (`gcm status --live` / `gcm auth`) to the target profile's `CLOUDSDK_ACTIVE_CONFIG_NAME` and `CLOUDSDK_CORE_UNIVERSE_DOMAIN`, preventing false `expired` ADC status on public GCP (`googleapis.com`) when the global `active_config` points to a sovereign universe.

## [0.2.0] - 2026-12-08

### Added
- `gcm exec <profile> -- <cmd...>` for one-shot isolated command execution without mutating the parent shell.
- Per-profile service account impersonation (`--impersonate-sa` / `impersonate_service_account`) across `gcloud` config, isolated ADC login, `gsw`, and `gcm exec`.
- Opt-in `KUBECONFIG` isolation (`--kubeconfig-isolated` / `kubeconfig_isolated = true`) under `~/.config/gcloud/kubeconfigs/<profile>.yaml`, with explicit `unset KUBECONFIG` on non-isolated profiles.
- Dynamic shell completion (`gcm completion zsh|bash|fish`) and interactive `gsw` profile picker (`gcm pick` via `fzf` with stdlib menu fallback).
- Opt-in `.gcm-profile` directory auto-switch (`gcm shell-init <shell> --auto-switch` + `gcm auto-switch`) with `S_ISREG` / `O_NOFOLLOW` / 64-byte guard.
- Offline prompt expiry indicator (`gcm prompt`) reading `access_tokens.db` (`[gcm:<profile>]` / `[gcm:<profile>!]`).
- `gcm set <profile>` to update profile parameters (`--project`, `--region`, `--zone`, `--quota-project`, `--billing-project`, `--impersonate-sa`, `--kubeconfig-isolated`) and sync `gcloud` configuration.
- `gcm show <profile> [--json]` to inspect full profile details, plus `REGION` column in `gcm status`.

### Fixed
- `gauth` now evaluates `gcm env` directly without calling `gsw`, preventing Oh My Zsh's `alias gsw='git switch'` from intercepting re-authentication.

## [0.1.0] - 2026-12-08

### Added
- Domain models (`Profile`, `AuthMode`, `ShellKind`, `UniversePreset`, `TokenStatus`, `ProfileStatus`) and exception hierarchy (`GcmError`, `ValidationError`, `StoreError`, `GcloudError`, `WifConfigError`, `AuthError`).
- Universe presets for public GCP (`gcp`), Cloud de Confiance (`s3ns`), and custom sovereign universes.
- Fail-fast input, path-confinement, symlink, and WIF login-config validation.
- Atomic `0600`/`0700` TOML `ProfileStore` and isolated `adc-profiles/<name>/` management.
- Scrubbed-environment `GcloudAdapter` for isolated CLI and ADC authentication without clobbering global ADC.
- Fail-closed shell export generator (`zsh`, `bash`, `fish`) and shell helper templates (`gsw`, `gauth`, `gcm_prompt_info`).
- Interactive and flag-driven profile creation (`create_profile`), legacy config/ADC importer (`import_existing`), and profile removal (`remove_profile`).
- Status reporting (`collect_status`, table/JSON, live token probe) and `doctor` diagnostics (split-brain, shadowing, permissions, WIF).
- `gcm` CLI entrypoint (`cli.py`) covering `env`, `shell-init`, `auth`, `create`, `import`, `remove`, `status`, and `doctor`.
