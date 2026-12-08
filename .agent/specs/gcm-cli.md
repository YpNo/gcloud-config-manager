# Spec — gcloud-config-manager (`gcm`) CLI

size: medium · profile: cli · owner: owner · date: 2026-12-07

## Goal

Deliver `gcm`, a zero-runtime-dependency Python CLI and lightweight shell hook (`zsh`/`bash`/`fish`) that onboards, creates, switches, authenticates, removes, and diagnoses multiple Google Cloud SDK (`gcloud`) and Application Default Credentials (ADC) profiles across public GCP and sovereign cloud universes (S3NS prod `s3nsapis.fr`, S3NS qual `qs3nsapis.fr` [observed locally], GCD Berlin `apis-berlin-build0.goog`, and custom). Switching isolates `gcloud` via `CLOUDSDK_ACTIVE_CONFIG_NAME` and ADC fail-closed via per-profile `GOOGLE_APPLICATION_CREDENTIALS` stored under `~/.config/gcloud/adc-profiles/<name>/` (written via isolated `CLOUDSDK_CONFIG`), eliminating global `application_default_credentials.json` clobbering while preserving existing `~/.config/gcloud` named configurations (`--configuration <name>`).

## Principles check

- Proportionality: `cli` profile, single coherent v1 delivery (onboarding + daily switch/auth/status/doctor/remove); no daemon, no web UI, no database server.
- Rules before autonomy: never invokes `gcloud` mutations without explicit user action (`create`/`auth`/`--global`/`remove --delete-gcloud-config`); never runs `gcloud` writes in unit tests; never commits or prints tokens.
- Knowledge is a skill: verified facts from `lang-python` (Python 3.15.2 / `requires-python >= 3.12`, uv 0.13.9, ruff 0.17.6, pytest 9.2.0, pytest-cov 7.1.0, mypy 2.4.1 — verified 2026-11-07/20), `expert-gcp` (gcloud 592.0.0+, local 594.0.1), `gcd`, and `gcd-universe`. Verified locally in gcloud 594.0.1 (`command_lib/auth/auth_util.py:266-275`) that `application-default set-quota-project` sets `auth/credential_file_override = config.ADCFilePath()` and does not require `credentials.db`.
- Proof not promises: every story maps to a focused `pytest` command; T01 records the verified `uv`/`ruff`/`mypy`/`pytest` commands into `CONTEXT.md`.
- Governance (none): global owner standards apply — TDD (>85% coverage), SOLID, functions ≤30 lines, explicit errors, OWASP/credential hygiene, Conventional Commits.
- Architecture: plain layering with `Protocol` ports (`CommandRunner`, `Prompter`, `Clock`) at process/IO boundaries — `cli` profile with testable subprocess/FS fakes (decision 19).
- New dependencies: runtime = none (stdlib `argparse`, `tomllib`, `sqlite3`, `subprocess`, `shlex`, `pathlib`, `urllib.parse`); dev group = `pytest`, `pytest-cov`, `ruff`, `mypy`.
- Experts: Python → `lang-python` · Google Cloud → `expert-gcp` · GCD/S3NS universes → `gcd`, `gcd-universe` · GitHub → `expert-gha`.
- Delivery: one branch `feat/gcm-cli`, one PR; tasks T01–T07 are the commits.

## Stories and acceptance

1. As a developer onboarding a new GCP or sovereign (S3NS/GCD) account, I run `gcm create` (interactive wizard or flags) to pick a universe preset, auth mode (`classic` or `wif`), WIF login-config (import validated JSON or generate via `gcloud iam workforce-pools create-login-config`), project/quota project, and region/zone, creating the `gcloud` named configuration and saving the profile to `~/.config/gcm/profiles.toml`. Accept: `uv run pytest tests/test_wizard.py -k create -q`.
2. As an existing user with `~/.config/gcloud/configurations/config_*` and `*_default_credentials.json`, I run `gcm import [--force]` to bootstrap `profiles.toml` and migrate existing ADC files into `~/.config/gcloud/adc-profiles/<name>/application_default_credentials.json` (`0600`) without deleting originals and skipping already-imported profiles/ADCs unless `--force` is set. Accept: `uv run pytest tests/test_wizard.py -k import -q`.
3. As a multi-terminal developer, I run `gsw <profile>` (`eval "$(gcm env <profile> --shell zsh|bash)"` or `gcm env <profile> --shell fish | source`) to switch `CLOUDSDK_ACTIVE_CONFIG_NAME`, fail-closed `GOOGLE_APPLICATION_CREDENTIALS` (always emitted pointing to `adc-profiles/<name>/application_default_credentials.json`, with stderr hint if absent), `GOOGLE_CLOUD_UNIVERSE_DOMAIN` (unset on `googleapis.com`), `CLOUDSDK_CORE_UNIVERSE_DOMAIN` (unset), `GOOGLE_BILLING_PROJECT`, and `USER_PROJECT_OVERRIDE` (unset when unconfigured) without touching `~/.config/gcloud/application_default_credentials.json`; `--global` explicitly updates the global default. Accept: `uv run pytest tests/test_shell.py -q`.
4. As a user re-authenticating a profile, I run `gcm auth <profile> [--force|--cli-only|--adc-only]` so `gcm` scrubs inherited `CLOUDSDK_*`/`GOOGLE_*` env vars before every `gcloud` subprocess, checks CLI and ADC liveness with `stdout=DEVNULL`, triggers browser login only for expired flows, runs ADC login & `set-quota-project` with isolated `CLOUDSDK_CONFIG` + `CLOUDSDK_CORE_UNIVERSE_DOMAIN` (and `GOOGLE_APPLICATION_CREDENTIALS` unset), and aborts immediately on failure without corrupting saved credentials. Accept: `uv run pytest tests/test_gcloud.py -q`.
5. As an operator managing multiple orgs, I run `gcm status [--json|--live]` and `gcm doctor` to inspect CLI credential presence (`credentials.db` `account_id` only), cached access-token expiry (`access_tokens.db` `token_expiry` only, distinct from refresh validity), ADC state, active shell vs global config, `CLOUDSDK_CORE_*`/`CLOUDSDK_CONFIG` shadowing, empty `GOOGLE_CLOUD_UNIVERSE_DOMAIN=""`, universe mismatches, missing WIF files, and file permissions — never printing secrets. Accept: `uv run pytest tests/test_diagnostics.py -q`.
6. As a security-conscious user, any hostile profile/config name (`../evil`, `a;rm -rf`), flag-like field (`--impersonate-service-account=...`) in CLI args or `profiles.toml`, invalid universe/project/region/zone, control char/newline or quote-breakout payload in `zsh`/`bash`/`fish`, symlink on WIF/ADC/store paths, WIF JSON with off-universe URLs or `credential_source.executable`, or token leakage on error is refused fail-fast. Accept: `uv run pytest tests/test_validation.py tests/test_shell.py tests/test_gcloud.py -k hostile -q`.
7. As a user retiring an environment, I run `gcm remove <profile> [--delete-gcloud-config]` to delete the profile from `profiles.toml` and remove its isolated `adc-profiles/<name>/` directory, leaving the `gcloud` named configuration untouched unless `--delete-gcloud-config` is passed. Accept: `uv run pytest tests/test_wizard.py -k remove -q`.

## Trust boundaries

| entry or crossing | guard | story |
|---|---|---|
| Profile & gcloud config names (CLI, `profiles.toml`, `import`) | Strict allowlist regex (`^[a-z0-9][a-z0-9_-]{0,31}$` / `^[a-z][a-z0-9-]{0,62}$`) + `Path.resolve().is_relative_to(base)` confinement | Story 6 |
| All `profiles.toml` fields (`project`, `quota_project`, `billing_project`, `region`, `zone`, `universe_domain`, `project_prefix`, `wif_login_config`) | Re-validated on every load: identifiers reject leading `-`, control chars, whitespace, and traversal; `wif_login_config` path rejects control chars/newlines, traversal, and symlinks | Story 6 |
| Shell output (`gcm env`, `gcm shell-init` for `zsh`, `bash`, `fish`) | Reject control chars/newlines (`\x00`–`\x1f`, `\x7f`); POSIX `shlex.quote` for `zsh`/`bash`; dedicated `fish` escaper (`\`→`\\`, `'`→`\'`, `set -gx` / `set -e`, `\| source`); strict env var allowlist | Story 3, Story 6 |
| Subprocess execution (`gcloud`) | Argv list (`shell=False`), explicit timeouts, scrubbed env (removes `CLOUDSDK_*`, `GOOGLE_CLOUD_UNIVERSE_DOMAIN`, `GOOGLE_APPLICATION_CREDENTIALS`, `GOOGLE_BILLING_PROJECT`, `USER_PROJECT_OVERRIDE`), `stdout=DEVNULL` on token liveness checks | Story 4, Story 6 |
| Credential, store & WIF files (`adc-profiles/`, `profiles.toml`, `wif-*.json`) | Dir `0700` / file `0600` (`os.open`/`os.chmod`), atomic `os.replace`, symlink refusal (`O_NOFOLLOW` + `is_symlink()`), SQLite read-only URI (`?mode=ro`, `timeout=1.0`) projecting only `account_id` / `(account_id, token_expiry)` with lock fallback | Story 2, Story 4, Story 5, Story 6 |
| Imported WIF login-config JSON | `json.loads` schema check (`type == "external_account_authorized_user_login_config"`); reject `credential_source.executable`; `urlparse` API/token URLs (`token_url`, `token_info_url`, `revoke_url`, `service_account_impersonation_url`) requiring `scheme == "https"`, no userinfo, `hostname == universe` or ending with `.<universe>`; `auth_url` requires `scheme == "https"`, no userinfo, valid non-empty hostname (matching `universe_cloud_web_domain` / preset web domain when known); allow omitted `universe_domain` only for `googleapis.com` | Story 1, Story 6 |
| Universe / project ID crossing (`s3ns:proj`, `eu0:proj`, `googleapis.com`) | Explicit `universe_domain` + `project_prefix` stored independently (never derived); `GOOGLE_CLOUD_UNIVERSE_DOMAIN` unset on `googleapis.com` (never `""`) | Story 1, Story 3 |

## Clarify

- Q1 Where builds/tests run (`cobot-env detect`: `host | devcontainer`) → a) `host` · b) `devcontainer` → recommended: a) → **answer:** `host` (recorded in `CONTEXT.md`).
- Q2 CLI framework & interactive UX → a) stdlib-only (`argparse`, `tomllib`, ANSI prompts, 0 runtime deps, <30ms start) · b) `rich` + `questionary` + `typer` → recommended: a) → **answer:** a) stdlib-only.
- Q3 WIF `login-config` onboarding → a) Both import existing JSON and generate via `gcloud iam workforce-pools create-login-config` with presets · b) import only → recommended: a) → **answer:** a) Both.
- Q4 Daily switch scope → a) Per-shell isolation by default + explicit `--global` flag · b) always update global `active_config` → recommended: a) → **answer:** a) Per-shell isolation + explicit `--global`.

## Plan

1. **Scaffold & Domain Models (T01)**: Initialize `pyproject.toml` (`uv_build`, `requires-python = ">=3.12"`, dev group `pytest`, `pytest-cov`, `ruff`, `mypy`), `src/gcloud_config_manager/` (`errors.py`, `models.py`, `universes.py`), and baseline tests; record verified check commands in `CONTEXT.md`.
2. **Validation & Atomic TOML Store (T02)**: Implement allowlist validators for all fields (profile/config names, universe domains, universe-prefixed project IDs, region/zone, no leading `-`, no control chars), path confinement & `O_NOFOLLOW` symlink checks, strict `urlparse` WIF JSON verification, and atomic `0600` `profiles.toml` reader (`tomllib`) / writer (escaped TOML serializer + round-trip validation on load & save).
3. **Ports & `gcloud` / Isolated ADC Adapter (T03)**: Define `CommandRunner`, `Prompter`, `Clock` protocols; implement scrubbed-env `gcloud` subprocess adapter (`--configuration` mutations, `activate` for `--global`, `create-login-config`), read-only SQLite metadata reader (`account_id` and `(account_id, token_expiry)` only, timeout + lock fallback), `stdout=DEVNULL` token liveness check, and isolated ADC login + `set-quota-project` (`CLOUDSDK_CONFIG=adc-profiles/<name>`, `CLOUDSDK_CORE_UNIVERSE_DOMAIN`, `GOOGLE_APPLICATION_CREDENTIALS` unset).
4. **Shell Switcher & Hooks (T04)**: Implement `gcm env` (`zsh`/`bash` with `shlex.quote`, dedicated `fish` escaper with `set -gx`/`set -e`, fail-closed `GOOGLE_APPLICATION_CREDENTIALS` with missing-file stderr warning, explicit `unset` of `GOOGLE_CLOUD_UNIVERSE_DOMAIN` on public GCP, `CLOUDSDK_CORE_UNIVERSE_DOMAIN`, and unconfigured billing overrides), `gcm shell-init` (`gsw`, `gauth`, `gcm_prompt_info`), and opt-in `--global` activation via `gcloud.py` (atomic `0600` ADC copy + `configurations activate`).
5. **Interactive Onboarding Wizard, Importer & Remover (T05)**: Implement `gcm create` (guided menu + flags for GCP/S3NS/S3NS-Qual/GCD-Berlin/custom, WIF enforcement on sovereign universes, WIF import or `create-login-config`, `gcloud` config setup, optional auth), `gcm import [--force]` (skip existing unless `--force`, migrate `*_default_credentials.json` with `0600`), and `gcm remove [--delete-gcloud-config]`.
6. **Status & Doctor Diagnostics (T06)**: Implement `gcm status [--json|--live]` (distinguishing cached access-token expiry vs live refresh check) and `gcm doctor` (split-brain, `CLOUDSDK_CORE_*`/`CLOUDSDK_CONFIG` shadowing, empty `GOOGLE_CLOUD_UNIVERSE_DOMAIN=""`, universe mismatch, missing WIF/config, weak perms).
7. **CLI Entrypoint & Documentation (T07)**: Wire `argparse` subcommands in `cli.py`, add end-to-end CLI tests (`>85%` coverage on `src/`), `README.md`, `CHANGELOG.md`, `LICENSE` (Apache-2.0).

## Tasks

| id | task | lane | risk | deps | status |
|---|---|---|---|---|---|
| T01 | Scaffold `pyproject.toml`, `uv.lock`, `src/gcloud_config_manager/{__init__.py,py.typed,errors.py,models.py,universes.py}`, `tests/{conftest.py,test_models.py}`; verify `uv run ruff check .`, `uv run mypy .`, `uv run pytest -q` | a | — | — | [x] |
| T02 | Add `validation.py` + `store.py` (all-field allowlists, `O_NOFOLLOW` confinement, `urlparse` WIF JSON schema check, atomic `0600` TOML store) + unit/negative tests `tests/{test_validation.py,test_store.py}` | a | paths/deserialisation | T01 | [x] |
| T03 | Add `ports.py` + `gcloud.py` (scrubbed-env subprocess runner, read-only SQLite metadata reader, `DEVNULL` liveness check, isolated `CLOUDSDK_CONFIG` ADC login & `set-quota-project`, `--global` activation helper) + `tests/test_gcloud.py` | a | auth/secrets/subprocess | T02 | [x] |
| T04 | Add `shell.py` (`gcm env`, `gcm shell-init` for `zsh`/`bash`/`fish`, dedicated `fish` escaper, fail-closed ADC env, explicit `unset`, `--global` wiring) + `tests/test_shell.py` | b | auth/shell-injection | T03 | [x] |
| T05 | Add `wizard.py` (`gcm create` interactive + flags, `gcm import [--force]`, `gcm remove [--delete-gcloud-config]`) + `tests/test_wizard.py` | a | auth | T03 | [x] |
| T06 | Add `diagnostics.py` (`gcm status [--json|--live]`, `gcm doctor` split-brain/shadowing/perms/universe checks) + `tests/test_diagnostics.py` | b | secrets | T03, T04 | [x] |
| T07 | Add `cli.py` + `tests/test_cli.py`, `README.md`, `CHANGELOG.md`, `LICENSE`; run full `ruff`, `mypy`, `pytest --cov=gcloud_config_manager --cov-fail-under=85` | a | — | T04, T05, T06 | [x] |

## Trade-offs

- **Hybrid isolation (`CLOUDSDK_ACTIVE_CONFIG_NAME` + per-profile `CLOUDSDK_CONFIG` only for ADC) vs full per-profile `CLOUDSDK_CONFIG`**: preserves cross-config commands (`--configuration s3ns-io`) while eliminating the actual collision (`application_default_credentials.json`); env scrubbing prevents inherited vars from leaking into isolated ADC subprocesses.
- **Fail-closed `GOOGLE_APPLICATION_CREDENTIALS` vs unsetting when ADC missing**: always pointing to the profile's isolated path prevents silent fallback to another org's global `application_default_credentials.json`; a stderr warning tells the user to run `gauth <profile>`.
- **Stdlib-only vs `typer`/`rich`/`questionary`**: trades arrow-key widgets for zero runtime CVEs and <30ms switch startup.
- **Atomic `0600` copy vs symlink for `--global`**: prevents manual `gcloud auth application-default login` outside `gcm` from overwriting an isolated profile's ADC.
- **Explicit `universe_domain` + `project_prefix` pairs**: never derived from each other (e.g., `qs3nsapis.fr` uses `s3ns:`, `apis-berlin-build0.goog` uses `eu0:`).

## Challenger verdict

`SOUND WITH CHANGES` (2026-12-07; round 1 `UNSOUND` → 7 items folded; round 2 `SOUND WITH CHANGES` → 2 items folded; consultants: none applicable — no Terraform, Cloud Build, CI workflows, or container files in this spec).

Folded objections:
- Round 1 BLOCKERs: dedicated `fish` shell escaper/syntax (`set -gx`/`set -e`, `| source`) + control-char rejection; scrubbed `CLOUDSDK_*`/`GOOGLE_*` env in every `gcloud` subprocess + verified `set-quota-project` uses `ADCFilePath()` without `credentials.db`.
- Round 1 MAJORs: `urlparse` validation on WIF URLs + reject `credential_source.executable` + optional `universe_domain` on `googleapis.com`; re-validate all `profiles.toml` fields on load + `O_NOFOLLOW` symlink checks + `stdout=DEVNULL` liveness checks; `T04` depends on `T03`; fail-closed `GOOGLE_APPLICATION_CREDENTIALS`, idempotent `gcm import [--force]`, and Story 7 (`gcm remove`).
- Round 1 MINOR: SQLite projection limited to `account_id` / `(account_id, token_expiry)` with timeout + fallback; `CLOUDSDK_CORE_*`/`CLOUDSDK_CONFIG` shadowing checked in `gcm doctor` and `CLOUDSDK_CORE_UNIVERSE_DOMAIN` unset in `gcm env`.
- Round 2 MAJOR & MINOR: restrict `.<universe_domain>` hostname suffix check to API/token URLs (allowing console/auth web domains like `auth.cloud.google` / `*.s3nscloud.fr` on `auth_url`); allow spaces in `wif_login_config` file paths while keeping whitespace forbidden on identifiers.

## Converge

All 7 stories verified on 2026-12-08 (`111 passed`, `90.93%` coverage):
- Story 1 (`gcm create`): `uv run pytest tests/test_wizard.py -k create -q` — passed (2026-12-08)
- Story 2 (`gcm import`): `uv run pytest tests/test_wizard.py -k import -q` — passed (2026-12-08)
- Story 3 (`gsw` / `gcm env`): `uv run pytest tests/test_shell.py -q` — passed (2026-12-08)
- Story 4 (`gcm auth`): `uv run pytest tests/test_gcloud.py -q` — passed (2026-12-08)
- Story 5 (`gcm status` / `gcm doctor`): `uv run pytest tests/test_diagnostics.py -q` — passed (2026-12-08)
- Story 6 (hostile inputs & trust boundaries): `uv run pytest tests/test_validation.py tests/test_shell.py tests/test_gcloud.py -k hostile -q` — passed (2026-12-08)
- Story 7 (`gcm remove`): `uv run pytest tests/test_wizard.py -k remove -q` — passed (2026-12-08)

Missing: none.
Review fan-out: `challenger` (code review) and `auditor` (security review) both ran on 2026-12-08; all findings folded (`validate_wif_audience`, custom-universe `auth_url` domain check, `ConfigParser(interpolation=None)`, strict bool TOML check, dead-code removal, function decomposition, and new negative tests). Domain consultants: `not run` (no Terraform, Cloud Build, CI workflows, containers, or k8s files in diff).
