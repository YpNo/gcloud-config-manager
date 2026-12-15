# Journal

Append-only, newest at the bottom. One entry per working session or task group.

## 2026-12-07 — Onboard new cli repository
- Changed: initialized git repo (`main`, root commit `0cde193`), created `.agent/CONTEXT.md`, `.agent/JOURNAL.md`, and `.agent/FINDINGS.md` with profile `cli`, forge `github`, license `Apache-2.0`, `runs: host`, and owner constraints.
- Why: bootstrap cobot memory for a new gcloud multi-account / multi-organization configuration manager before writing the first spec.
- Proof: `git init -b main && git commit --allow-empty -m "chore: initial commit"` (exit 0, root-commit `0cde193`); `cobot-env detect && df -h .` (exit 0, macOS brew, podman, 144 GiB free, all helpers present); `cobot-memory init --profile cli --trust-root` (exit 1 only on sandboxed `~/.config/cobot/trusted` write — memory files written); `cobot-deps check` (exit 0, `deps: no supported lockfile`).
- Open: trust root commit from owner terminal (`cobot-memory init --trust-root`); add a GitHub remote and push `main` before the first PR; language/stack and build environment to be decided in the first spec.
- Next: run `/cobot:spec Créer un manager de configuration Google Cloud SDK (gcloud) pour gérer le multi compte et multi organisation.`

## 2026-12-08 — Build T01–T03: scaffold, validation/store, and gcloud/ADC adapter
- Changed: implemented `pyproject.toml`, `uv.lock`, `errors.py`, `models.py`, `universes.py` (T01), `validation.py`, `store.py` (T02), and `ports.py`, `gcloud.py` (T03) with full unit and negative tests (`tests/test_models.py`, `test_validation.py`, `test_store.py`, `test_gcloud.py`).
- Why: establish the zero-dependency Python package, strict input/WIF/path validation, atomic `0600` TOML store, scrubbed-env `gcloud` adapter, and isolated `CLOUDSDK_CONFIG` ADC authentication without clobbering global ADC.
- Proof: `uv run ruff format --check .` (exit 0), `uv run ruff check .` (exit 0), `uv run mypy .` (exit 0, 13 source files), `uv run pytest -q` (exit 0, 83 passed).
- Open: T04–T07 remaining (`shell.py`, `wizard.py`, `diagnostics.py`, `cli.py`, docs).
- Next: implement T04 (`shell.py`) and T05 (`wizard.py`).

## 2026-12-08 — Build T04–T06: shell switcher, onboarding wizard/importer, and diagnostics
- Changed: implemented `shell.py` (T04), `wizard.py` (T05), and `diagnostics.py` (T06) with unit and negative tests (`test_shell.py`, `test_wizard.py`, `test_diagnostics.py`).
- Why: deliver fail-closed per-shell env switching (`zsh`/`bash`/`fish`), interactive and flag-driven profile creation/import/removal, and split-brain/shadowing/permission diagnostics.
- Proof: `uv run ruff format --check .` (exit 0), `uv run ruff check .` (exit 0), `uv run mypy .` (exit 0, 19 source files), `uv run pytest -q` (exit 0, 98 passed).
- Open: T07 remaining (`cli.py`, `test_cli.py`, `README.md`, `CHANGELOG.md`, `LICENSE`, >=85% coverage gate).
- Next: implement T07 via `python-builder`.

## 2026-12-08 — Build T07: CLI entrypoint, end-to-end tests, and documentation
- Changed: added `src/gcloud_config_manager/cli.py`, `tests/test_cli.py`, `README.md`, `CHANGELOG.md`, and `LICENSE` (Apache-2.0); ticked all tasks `T01`–`T07` in `.agent/specs/gcm-cli.md`.
- Why: complete the v1 `gcm` CLI delivery and verify all stories against the >85% coverage gate.
- Proof: `uv run ruff format --check .` (exit 0, 27 files), `uv run ruff check .` (exit 0), `uv run mypy .` (exit 0, 21 source files), `uv run pytest --cov=gcloud_config_manager --cov-report=term-missing --cov-fail-under=85` (exit 0, 109 passed, 89.52% coverage).
- Open: none.
- Next: run `/cobot:wrap` to converge, run final reviews, and prepare the PR.

## 2026-12-08 — Wrap gcm-cli: converge, review fan-out, and final verification
- Changed: folded all `challenger` (code review) and `auditor` (security audit) findings — added `validate_wif_audience`, constrained `auth_url` on custom universes, switched `ConfigParser` to `interpolation=None`, enforced strict bool in TOML loader, removed unused `TokenStatus`/`ProfileStatus`/`Clock`/`SystemClock`, decomposed oversized functions in `wizard.py` and `diagnostics.py`, updated `--universe` CLI help, and added negative tests.
- Why: close the `gcm-cli` spec with full story convergence, clean security/code reviews, and >90% test coverage.
- Proof: `uv lock --check && uv sync --locked --offline` (exit 0), `uv run ruff format --check .` (exit 0, 27 files), `uv run ruff check .` (exit 0), `uv run mypy .` (exit 0, 21 source files), `uv run pytest --cov=gcloud_config_manager --cov-report=term-missing --cov-fail-under=85` (exit 0, 111 passed, 90.93% coverage); `cobot-deps check --fresh` (`0 of 0 behind`, `pip-audit not installed`); `challenger` + `auditor` clean after fold; domain consultants `not run` (none applicable).
- Open: trust root commit from owner terminal (`cobot-memory init --trust-root`); install `pip-audit` if offline advisory scanning is desired; add GitHub remote, push `main` and `feat/gcm-cli`, and open PR.
- Next: push `main` and `feat/gcm-cli`, then open the PR; optionally run `/cobot:ship` for GitHub Actions CI.
verified: tree 6984eb7d7153958a77188392952b410053c0901a · uv lock --check && uv sync --locked --offline && uv run ruff format --check . && uv run ruff check . && uv run mypy . && uv run pytest --cov=gcloud_config_manager --cov-report=term-missing --cov-fail-under=85

## 2026-12-08 — Harden sweep hazards & verify dependency currency
- Changed: wrapped `OSError`/`subprocess.TimeoutExpired` in `GcloudError` (`ports.py`), guarded `import_existing` against non-files and `configparser.Error` (`wizard.py`), added `fcntl.flock` locking around `ProfileStore.upsert`/`delete` (`store.py`), and added tests in `test_gcloud.py`, `test_wizard.py`, and `test_store.py`.
- Why: resolve all 3 robustness hazards from `/cobot:security-sweep` and verify all dev dependencies are at latest stable with 0 known CVEs.
- Proof: `uv lock --upgrade && uv sync --locked` (exit 0, `mypy 2.4.1`, `pytest 9.2.0`, `pytest-cov 7.1.0`, `ruff 0.17.6`, 0 outdated); `uv audit` (exit 0, 0 vulnerabilities in 15 packages); `uv run ruff format --check .` (exit 0); `uv run ruff check .` (exit 0); `uv run mypy .` (exit 0, 21 source files); `uv run pytest --cov=gcloud_config_manager --cov-report=term-missing --cov-fail-under=85` (exit 0, 113 passed, 91.54% coverage).
- Open: push `feat/gcm-cli` to update PR #1.
- Next: `git push` on `feat/gcm-cli`.
verified: tree 2f28b7b60b19443e0cc5deaadec23611f3c3c46385363306b6f9428c6d908866 · uv lock --check && uv sync --locked --offline && uv run ruff format --check . && uv run ruff check . && uv run mypy . && uv run pytest --cov=gcloud_config_manager --cov-report=term-missing --cov-fail-under=85

## 2026-12-08 — Ship CI/CD: GitHub Actions CI, Release, and Dependabot
- Changed: added `.github/workflows/ci.yml`, `.github/workflows/release.yml`, `.github/dependabot.yml`, and updated `README.md` CI/CD section; resolved all action SHAs live via `gh api` (`actions/checkout@v7.0.1`, `astral-sh/setup-uv@v10.4.2`, `zizmorcore/zizmor-action@v0.9.2`, `actions/upload-artifact@v7.0.2`, `actions/download-artifact@v8.0.2`, `actions/attest@v4.2.2`).
- Why: enforce PR quality gates, weekly multi-OS/Python matrix + dependency audit, and attested tag releases under `expert-gha`.
- Proof: `uv lock --check && uv sync --locked --offline` (exit 0), `uv run ruff format --check .` (exit 0), `uv run ruff check .` (exit 0), `uv run mypy .` (exit 0), `uv run pytest --cov=gcloud_config_manager --cov-report=term-missing --cov-fail-under=85` (exit 0, 113 passed, 91.54%), `uv audit` (exit 0), `uv build --offline` (exit 0); `challenger` verdict folded (6 items); `consult gha` ran (its 1 SHA-length claim verified false at 40 chars via `gh api`); `zizmor` and `actionlint` CLI not installed locally.
- Open: install `zizmor` and `actionlint` locally if desired (`brew install zizmor actionlint`); configure GitHub branch protection (`ci-ok`) and `release` environment reviewers; commit and push `.github/` + `README.md` + `.agent/JOURNAL.md`.
- Next: review, commit (`ci(gha): add CI, attested release, and Dependabot workflows`), and push to `feat/gcm-cli`.

## 2026-12-08 — Build & Converge v0.2.0: daily UX, impersonation, and KUBECONFIG isolation
- Changed: implemented `gcm exec`, `impersonate_service_account`, opt-in `kubeconfig_isolated` (with explicit `unset KUBECONFIG`), `gcm completion` (`zsh`/`bash`/`fish`), `gcm pick` (`fzf`/stdlib), opt-in `.gcm-profile` `--auto-switch` (`S_ISREG` + `O_NOFOLLOW` + 64-byte guard), and offline `gcm prompt` expiry indicator; bumped to `0.2.0` in `pyproject.toml`, `uv.lock`, `CHANGELOG.md`, and `README.md`.
- Why: deliver all daily multi-org/multi-universe productivity and Kubernetes/SA-impersonation features on `feat/v0.2-daily-ux`.
- Proof: `uv lock --check && uv sync --locked --offline` (exit 0), `uv run ruff format --check .` (exit 0, 33 files), `uv run ruff check .` (exit 0), `uv run mypy .` (exit 0, 25 source files), `uv run pytest --cov=gcloud_config_manager --cov-report=term-missing --cov-fail-under=85` (exit 0, 137 passed, 92.19% coverage).
- Open: push `feat/v0.2-daily-ux` and open PR for `v0.2.0` (then tag `v0.2.0` once merged and green on `main`).
- Next: `git push -u origin feat/v0.2-daily-ux` and open PR.
verified: tree 9a03ae0d05c13c3271f3aaa21df9385564e9a2520fd7bab7c9c28852137cffa2 · uv lock --check && uv sync --locked --offline && uv run ruff format --check . && uv run ruff check . && uv run mypy . && uv run pytest --cov=gcloud_config_manager --cov-report=term-missing --cov-fail-under=85

## 2026-12-08 — Build & Converge v0.3.0: Artifact Registry auth for Podman & Docker (GCP & Sovereign)
- Changed: added multi-universe Artifact Registry auth (`registry.py`, `gcm docker-auth`, `gauth --docker`), explicit `allowed_registry_domains` on all presets (`pkg.dev`, `s3nsregistry.fr`), `Profile.registries` + `--registry`/`--clear-registries`, isolated per-profile `REGISTRY_AUTH_FILE` (`~/.config/gcloud/registry-auth/<profile>.json`, `0600`) in `shell.py`/`exec_runner.py` (with `--global` opt-in), `artifacts/allow_unrecognized_registry = true` on sovereign configs, `remove_profile` cleanup (symlink-refusing), `doctor` checks (`REGISTRY_AUTH_SPLIT_BRAIN`, `SYMLINK_CREDENTIAL`), and `0.3.0` bump (`pyproject.toml`, `uv.lock`, `CHANGELOG.md`, `README.md`).
- Why: enable isolated, sovereign-compatible Docker and Podman Artifact Registry logins without cross-org token clobbering across multiple profiles sharing a registry host or public GCP.
- Proof: `uv lock --check && uv sync --locked --offline` (exit 0, `gcloud-config-manager==0.3.0`), `uv run ruff format --check .` (exit 0, 36 files), `uv run ruff check .` (exit 0), `uv run mypy .` (exit 0, 27 source files), `uv run pytest --cov=gcloud_config_manager --cov-report=term-missing --cov-fail-under=85` (exit 0, 157 passed, 93.12% coverage); spec Stories 1–5 acceptance commands all exited 0.
- Open: test locally (`uv tool install --force --editable .`, `gcm docker-auth <profile>`), push `feat/v0.3-registry-auth`, open PR, merge to `main`, and tag `v0.3.0` once `ci.yml` is green.
- Next: `git push -u origin feat/v0.3-registry-auth` and open PR.
verified: tree 0654c7d2ddb7fffbb55de3c4125e1810d5292c1fd617ec03ae6ad1b323863919 · uv lock --check && uv sync --locked --offline && uv run ruff format --check . && uv run ruff check . && uv run mypy . && uv run pytest --cov=gcloud_config_manager --cov-report=term-missing --cov-fail-under=85

## 2026-12-09 — Build T01–T03: v0.4.0 batch token refresh (`--all`)
- Changed: added `has_resolvable_registry` (`registry.py`), `batch.py` (`DockerRefreshPolicy`, `select_profiles`, step-by-step `refresh_all_auth`, `refresh_all_registries`, upfront engine detection, `format_batch_report`), CLI `--all`/`--universe`/`--exclude`/`--fail-fast`/`--docker`/`--no-docker` flags and pre-loop guards (`cli.py`), scoped `gauth --all` active `$GCM_PROFILE` refresh (`shell.py`), dynamic `__version__` (`__init__.py`), `0.4.0` bump (`pyproject.toml`, `uv.lock`, `CHANGELOG.md`, `README.md`), and tests (`test_batch.py`, `test_cli.py`, `test_shell.py`, `test_models.py`).
- Why: enable refreshing all managed profiles' CLI, isolated ADC, and Artifact Registry tokens in one command across Public GCP and sovereign universes without cross-org clobbering.
- Proof: `uv lock --check && uv sync --locked --offline` (exit 0, `gcloud-config-manager==0.4.0`), `uv run ruff format --check .` (exit 0, 39 files), `uv run ruff check .` (exit 0), `uv run mypy .` (exit 0, 29 source files), `uv run pytest --cov=gcloud_config_manager --cov-report=term-missing --cov-fail-under=85` (exit 0, 188 passed, 93.69% coverage); spec Stories 1–5 acceptance commands all exited 0 (`5`, `2`, `22`, `1`, `20 passed`).
- Open: run `/cobot:wrap` to converge spec, run final code/security reviews, stamp tree, and prepare the PR for `v0.4.0`.
- Next: `/cobot:wrap`.

## 2026-12-09 — Wrap v0.4.0: converge, review fan-out, hardening, and tree stamp
- Changed: folded all `challenger` (3 MAJOR, 2 MINOR) and `auditor` (4 MINOR, 0 BLOCKER/MAJOR) findings — checked `-h`/`--help` before `$1` and guaranteed exit `0` on stale/rejected `$GCM_PROFILE` in `shell.py` (`gauth` for zsh/bash/fish); rejected symlinked `registry-auth/` parent dir in `store.py`; replaced `os.chmod` with `O_NOFOLLOW` + `fstat(S_ISREG)` + `os.fchmod` in `registry.py`; validated `--universe`/`--exclude` syntax before empty-store check, dropped unreachable symlink branch, forwarded `which`, and extracted `_failed_result`/`_refresh_one_registry`/`_handle_auth_all` in `batch.py`/`cli.py`; added zsh runtime, `BOTH` engine, `docker-auth --all` failure/`--fail-fast`, and `-- --global` tests; converged `.agent/specs/v0.4-refresh-all.md` and updated `.agent/CONTEXT.md`.
- Why: close the `v0.4-refresh-all` spec with full convergence, zero open findings, and verified code + security reviews before opening the PR.
- Proof: `uv lock --check && uv sync --locked --offline` (exit 0), `uv run ruff format --check .` (exit 0, 39 files), `uv run ruff check .` (exit 0), `uv run mypy .` (exit 0, 29 source files), `uv run pytest --cov=gcloud_config_manager --cov-report=term-missing --cov-fail-under=85` (exit 0, 191 passed, 93.93% coverage); spec Stories 1–5 acceptance commands all exited 0 (`5`, `4`, `24`, `1`, `21 passed`); `cobot-deps check --fresh` (`0 of 0 behind`, `uv tree` offline in sandbox, `pip-audit not installed`); `challenger` + `auditor` all findings folded; domain consultants `not run` (no CI workflows, IaC, containerfiles, or Kubernetes manifests touched); `findings list --open`: none open; `noticed list`: nothing parked.
- Open: optionally run `/cobot:security-sweep` before release; push `feat/v0.4-refresh-all`, open PR, merge to `main`, and tag `v0.4.0` once `ci.yml` is green.
- Next: `git push -u origin feat/v0.4-refresh-all` and `gh pr create`.
verified: tree ad73d1d4f34f77e0d9bbd7b97bfeccad4ab1e5a4e93238da7ba680782689c545 · uv lock --check && uv sync --locked --offline && uv run ruff format --check . && uv run ruff check . && uv run mypy . && uv run pytest --cov=gcloud_config_manager --cov-report=term-missing --cov-fail-under=85

## 2026-12-09 — v0.5.0: offline INI config sync and `gcm doctor --live`
- Changed: replaced `gcloud config set` calls in `gcloud.py:ensure_named_config` with atomic offline `0600` INI updates (preserving unmanaged sections, syncing `billing/quota_project`, unsetting cleared keys, and avoiding `gcloud` SDK validator crashes on expired WIF tokens); added `ProjectProbeStatus` + `probe_project_access` (`gcloud.py`), `gcm doctor --live [--profile <name>]` (`CLI_TOKEN_EXPIRED` / `ADC_TOKEN_EXPIRED` vs `PROJECT_NOT_FOUND` / `PROJECT_INACCESSIBLE` / `QUOTA_PROJECT_NOT_FOUND`), offline `CONFIG_DRIFT` and `PROJECT_PREFIX_MISMATCH` (`diagnostics.py`, `cli.py`), bumped to `0.5.0` (`pyproject.toml`, `uv.lock`, `CHANGELOG.md`, `README.md`).
- Why: real-world diagnostics exposed `gcloud config set` failing offline on expired WIF tokens and the need to clearly distinguish `TOKEN_EXPIRED` from `PROJECT_NOT_FOUND` without printing tokens.
- Proof: `uv lock --check && uv sync --locked --offline` (exit 0, `gcloud-config-manager==0.5.0`), `uv run ruff format --check .` (exit 0, 39 files), `uv run ruff check .` (exit 0), `uv run mypy .` (exit 0, 29 source files), `uv run pytest --cov=gcloud_config_manager --cov-report=term-missing --cov-fail-under=85` (exit 0, 194 passed, 93.93% coverage).
- Open: push `feat/v0.5-live-doctor`, open PR, merge to `main`, reinstall local tool, and tag `v0.5.0` once `ci.yml` is green.
- Next: `git push -u origin feat/v0.5-live-doctor` and `gh pr create`.
verified: tree 4fed4f2a8b00af69dd3b1e5c3f9e24c9dccd5489b56a8d79edcbff0ea2e7f93c · uv lock --check && uv sync --locked --offline && uv run ruff format --check . && uv run ruff check . && uv run mypy . && uv run pytest --cov=gcloud_config_manager --cov-report=term-missing --cov-fail-under=85

## 2026-12-14 — Small: add `gcm -V`/`--version` and polish onboarding README
- Changed: added `-V`/`--version` to `_build_parser()` in `src/gcloud_config_manager/cli.py` using `__version__`; added parametrized `test_cli_version_flag_outputs_package_version` in `tests/test_cli.py`; verified and polished `README.md` (`gcm --version` verify step, `setopt PROMPT_SUBST` for zsh prompt, custom sovereign universe `--web-domain` example).
- Why: expose installed package version on CLI and ensure smooth onboarding for new users.
- Proof: `uv run ruff format --check .` (exit 0, 39 files), `uv run ruff check .` (exit 0), `uv run mypy .` (exit 0, 29 source files), `uv run pytest tests/test_cli.py -k version -q` (exit 0, 2 passed), `uv run pytest --cov=gcloud_config_manager --cov-report=term-missing --cov-fail-under=85` (exit 0, 193 passed, 93.91% coverage), `uv run gcm --version` (`gcm 0.5.2`); `challenger` verdict `SOUND` (1 MINOR folded).
- Open: run `/cobot:security-sweep` as planned, then push `feat/cli-version-and-docs` and open PR.
- Next: `/cobot:security-sweep`.

## 2026-12-14 — Release v0.6.0: handle `MALFORMED_GCLOUD_CONFIG` in `doctor` and bump `0.6.0`
- Changed: caught `configparser.Error` in `diagnostics.py:_check_gcloud_config` returning `DoctorFinding("error", "MALFORMED_GCLOUD_CONFIG", ...)` (resolving `CORE-HAZ-07` from `/cobot:security-sweep`); added `test_run_doctor_reports_malformed_gcloud_config_without_crashing` (`tests/test_diagnostics.py`); bumped `pyproject.toml`, `uv.lock`, `tests/test_models.py`, and `CHANGELOG.md` to `0.6.0`.
- Why: complete `v0.6.0` cleanly with the security-sweep robustness fix and `--version` support.
- Proof: `uv lock --check && uv sync --locked --offline` (exit 0, `gcloud-config-manager==0.6.0`), `uv run ruff format --check .` (exit 0, 39 files), `uv run ruff check .` (exit 0), `uv run mypy .` (exit 0, 29 source files), `uv run pytest --cov=gcloud_config_manager --cov-report=term-missing --cov-fail-under=85` (exit 0, 194 passed, 93.91% coverage), `uv run gcm --version` (`gcm 0.6.0`).
- Open: push `feat/cli-version-and-docs`, open PR, merge to `main`, tag `v0.6.0` once `ci.yml` is green, and reinstall local `gcm`.
- Next: `git push -u origin feat/cli-version-and-docs` and `gh pr create`.
