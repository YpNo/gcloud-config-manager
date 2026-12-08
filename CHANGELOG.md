# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.0] - 2026-12-08

### Added
- Domain models (`Profile`, `AuthMode`, `ShellKind`, `UniversePreset`, `TokenStatus`, `ProfileStatus`) and exception hierarchy (`GcmError`, `ValidationError`, `StoreError`, `GcloudError`, `WifConfigError`, `AuthError`).
- Universe presets for public GCP (`gcp`), Cloud de Confiance (`s3ns`, `s3ns-qualif`), and Google Cloud Dedicated / TPC (`tpc`).
- Fail-fast input, path-confinement, symlink, and WIF login-config validation.
- Atomic `0600`/`0700` TOML `ProfileStore` and isolated `adc-profiles/<name>/` management.
- Scrubbed-environment `GcloudAdapter` for isolated CLI and ADC authentication without clobbering global ADC.
- Fail-closed shell export generator (`zsh`, `bash`, `fish`) and shell helper templates (`gsw`, `gauth`, `gcm_prompt_info`).
- Interactive and flag-driven profile creation (`create_profile`), legacy config/ADC importer (`import_existing`), and profile removal (`remove_profile`).
- Status reporting (`collect_status`, table/JSON, live token probe) and `doctor` diagnostics (split-brain, shadowing, permissions, WIF).
- `gcm` CLI entrypoint (`cli.py`) covering `env`, `shell-init`, `auth`, `create`, `import`, `remove`, `status`, and `doctor`.
