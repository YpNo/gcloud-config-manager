"""Tests for ports, scrubbed gcloud subprocesses, SQLite metadata, and isolated ADC auth."""

from __future__ import annotations

import json
import sqlite3
import stat
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from gcloud_config_manager.errors import AuthError, GcloudError
from gcloud_config_manager.gcloud import (
    GcloudAdapter,
    ProjectProbeStatus,
    read_cached_token_expiries,
    read_credential_accounts,
    scrubbed_gcloud_env,
)
from gcloud_config_manager.models import AuthMode, Profile
from gcloud_config_manager.ports import CommandResult, SubprocessRunner
from gcloud_config_manager.store import GcmPaths, ProfileStore


class FakeRunner:
    """In-memory CommandRunner recording every invocation and env."""

    def __init__(self, responses: list[CommandResult] | None = None) -> None:
        self.calls: list[tuple[list[str], dict[str, str], bool]] = []
        self._responses = list(responses or [])

    def run(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        timeout: float | None = 30.0,
        capture_output: bool = True,
        discard_stdout: bool = False,
        input: str | None = None,
    ) -> CommandResult:
        del timeout, capture_output, input
        self.calls.append((list(argv), dict(env or {}), discard_stdout))
        if self._responses:
            return self._responses.pop(0)
        return CommandResult(returncode=0, stdout="", stderr="")


def _s3ns_profile(tmp_path: Path) -> Profile:
    wif = tmp_path / "wif-thp.json"
    wif.write_text(
        json.dumps(
            {
                "type": "external_account_authorized_user_login_config",
                "universe_domain": "s3nsapis.fr",
                "token_url": "https://sts.s3nsapis.fr/v1/oauthtoken",
            }
        ),
        encoding="utf-8",
    )
    return Profile(
        name="thp",
        gcloud_config="s3ns-thp",
        universe_domain="s3nsapis.fr",
        project_prefix="s3ns",
        auth_mode=AuthMode.WIF,
        project="s3ns:thp-admin-tools",
        quota_project="s3ns:thp-admin-tools",
        wif_login_config=str(wif),
    )


def test_scrubbed_gcloud_env_strips_inherited_vars(tmp_path: Path) -> None:
    isolated = str(tmp_path / "isolated")
    dirty = {
        "PATH": "/usr/bin",
        "CLOUDSDK_ACTIVE_CONFIG_NAME": "s3ns-thp",
        "CLOUDSDK_CORE_UNIVERSE_DOMAIN": "s3nsapis.fr",
        "CLOUDSDK_CONFIG": str(tmp_path / "other"),
        "GOOGLE_CLOUD_UNIVERSE_DOMAIN": "s3nsapis.fr",
        "GOOGLE_APPLICATION_CREDENTIALS": str(tmp_path / "adc.json"),
        "GOOGLE_BILLING_PROJECT": "s3ns:thp-admin-tools",
        "USER_PROJECT_OVERRIDE": "true",
    }
    clean = scrubbed_gcloud_env(dirty, {"CLOUDSDK_CONFIG": isolated})
    assert clean == {"PATH": "/usr/bin", "CLOUDSDK_CONFIG": isolated}


def test_read_sqlite_metadata_projects_no_secrets(tmp_path: Path) -> None:
    gcloud_dir = tmp_path / "gcloud"
    gcloud_dir.mkdir()

    cred_db = gcloud_dir / "credentials.db"
    with sqlite3.connect(cred_db) as con:
        con.execute("CREATE TABLE credentials (account_id TEXT PRIMARY KEY, value BLOB)")
        con.execute(
            "INSERT INTO credentials VALUES (?, ?)",
            ("user@example.com", b'{"refresh_token":"SUPER_SECRET"}'),
        )

    tok_db = gcloud_dir / "access_tokens.db"
    with sqlite3.connect(tok_db) as con:
        con.execute(
            "CREATE TABLE access_tokens "
            "(account_id TEXT PRIMARY KEY, access_token TEXT, token_expiry TIMESTAMP)"
        )
        con.execute(
            "INSERT INTO access_tokens VALUES (?, ?, ?)",
            ("user@example.com", "SECRET_ACCESS_TOKEN", "2026-12-08 10:00:00"),
        )

    assert read_credential_accounts(gcloud_dir) == {"user@example.com"}
    assert read_cached_token_expiries(gcloud_dir) == {"user@example.com": "2026-12-08 10:00:00"}


def test_liveness_checks_discard_stdout_and_scrub_env(tmp_path: Path) -> None:
    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))
    profile = _s3ns_profile(tmp_path)
    adc_file = store.adc_file_for("thp")
    adc_file.parent.mkdir(parents=True)
    adc_file.write_text("{}", encoding="utf-8")

    runner = FakeRunner(
        [
            CommandResult(returncode=0, stdout="", stderr=""),
            CommandResult(returncode=0, stdout="", stderr=""),
        ]
    )
    adapter = GcloudAdapter(store=store, runner=runner)
    assert adapter.is_cli_token_valid(profile) is True
    assert adapter.is_adc_token_valid(profile, adc_file) is True

    cli_argv, cli_env, cli_discard = runner.calls[0]
    assert cli_argv == ["gcloud", "auth", "print-access-token", "--configuration", "s3ns-thp"]
    assert cli_discard is True
    assert "GOOGLE_APPLICATION_CREDENTIALS" not in cli_env

    adc_argv, adc_env, adc_discard = runner.calls[1]
    assert adc_argv == ["gcloud", "auth", "application-default", "print-access-token"]
    assert adc_discard is True
    assert adc_env["GOOGLE_APPLICATION_CREDENTIALS"] == str(adc_file)
    assert adc_env["GOOGLE_CLOUD_UNIVERSE_DOMAIN"] == "s3nsapis.fr"
    assert adc_env["CLOUDSDK_ACTIVE_CONFIG_NAME"] == "s3ns-thp"
    assert adc_env["CLOUDSDK_CORE_UNIVERSE_DOMAIN"] == "s3nsapis.fr"


def test_authenticate_isolated_adc_and_skips_valid_tokens(tmp_path: Path) -> None:
    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))
    profile = _s3ns_profile(tmp_path)
    adc_file = store.adc_file_for("thp")
    adc_file.parent.mkdir(parents=True)
    adc_file.write_text("{}", encoding="utf-8")

    # 1. CLI valid (rc=0), ADC expired (rc=1) -> only ADC login + set-quota-project run
    runner = FakeRunner(
        [
            CommandResult(returncode=0, stdout="", stderr=""),  # is_cli_token_valid
            CommandResult(returncode=1, stdout="", stderr="expired"),  # is_adc_token_valid
            CommandResult(returncode=0, stdout="", stderr=""),  # adc login
            CommandResult(returncode=0, stdout="", stderr=""),  # set-quota-project
        ]
    )
    adapter = GcloudAdapter(store=store, runner=runner)
    cli_did_login, adc_did_login = adapter.authenticate(profile)
    assert (cli_did_login, adc_did_login) == (False, True)

    adc_login_argv, adc_login_env, _ = runner.calls[2]
    assert adc_login_argv[:4] == ["gcloud", "auth", "application-default", "login"]
    assert adc_login_env["CLOUDSDK_CONFIG"] == str(adc_file.parent)
    assert adc_login_env["CLOUDSDK_CORE_UNIVERSE_DOMAIN"] == "s3nsapis.fr"
    assert "GOOGLE_APPLICATION_CREDENTIALS" not in adc_login_env
    assert "CLOUDSDK_ACTIVE_CONFIG_NAME" not in adc_login_env

    quota_argv, quota_env, _ = runner.calls[3]
    assert quota_argv == [
        "gcloud",
        "auth",
        "application-default",
        "set-quota-project",
        "s3ns:thp-admin-tools",
    ]
    assert quota_env["CLOUDSDK_CONFIG"] == str(adc_file.parent)


def test_authenticate_aborts_on_cli_failure_without_touching_adc(tmp_path: Path) -> None:
    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))
    profile = _s3ns_profile(tmp_path)
    runner = FakeRunner([CommandResult(returncode=1, stdout="", stderr="cancelled")])
    adapter = GcloudAdapter(store=store, runner=runner)

    with pytest.raises(AuthError):
        adapter.authenticate(profile, force=True)
    assert len(runner.calls) == 1


def test_activate_global_copies_adc_with_0600(tmp_path: Path) -> None:
    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))
    profile = _s3ns_profile(tmp_path)
    adc_file = store.adc_file_for("thp")
    adc_file.parent.mkdir(parents=True)
    adc_file.write_text('{"type":"external_account_authorized_user"}', encoding="utf-8")

    runner = FakeRunner([CommandResult(returncode=0, stdout="", stderr="")])
    adapter = GcloudAdapter(store=store, runner=runner)
    adapter.activate_global(profile)

    assert runner.calls[0][0] == ["gcloud", "config", "configurations", "activate", "s3ns-thp"]
    assert store.paths.global_adc_file.read_text(encoding="utf-8") == adc_file.read_text(
        encoding="utf-8"
    )
    assert stat.S_IMODE(store.paths.global_adc_file.stat().st_mode) == 0o600


def test_liveness_hostile_error_does_not_leak_tokens(tmp_path: Path) -> None:
    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))
    profile = _s3ns_profile(tmp_path)
    runner = FakeRunner(
        [CommandResult(returncode=1, stdout="ya29.SHOULD_NOT_APPEAR", stderr="err")]
    )
    adapter = GcloudAdapter(store=store, runner=runner)
    assert adapter.is_cli_token_valid(profile) is False


def test_delete_named_config_calls_gcloud(tmp_path: Path) -> None:
    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))
    runner = FakeRunner([CommandResult(returncode=1, stdout="", stderr="boom")])
    adapter = GcloudAdapter(store=store, runner=runner)
    with pytest.raises(GcloudError):
        adapter.delete_named_config("s3ns-thp")


def test_subprocess_runner_wraps_oserror_and_timeout_in_gcloud_error() -> None:
    runner = SubprocessRunner()
    with pytest.raises(GcloudError, match="Command"):
        runner.run(["nonexistent-gcm-binary-12345"])
    with pytest.raises(GcloudError, match="Command"):
        runner.run([sys.executable, "-c", "import time; time.sleep(1)"], timeout=0.05)


def test_scrubbed_gcloud_env_strips_kubeconfig(tmp_path: Path) -> None:
    clean = scrubbed_gcloud_env({"PATH": "/usr/bin", "KUBECONFIG": str(tmp_path / "kc.yaml")})
    assert clean == {"PATH": "/usr/bin"}


def test_impersonate_service_account_in_adc_and_named_config(tmp_path: Path) -> None:
    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))
    sa = "tf@my-proj.s3ns.iam.gserviceaccount.com"
    p = Profile(
        name="thp",
        gcloud_config="s3ns-thp",
        universe_domain="s3nsapis.fr",
        project_prefix="s3ns",
        auth_mode=AuthMode.WIF,
        wif_login_config=_s3ns_profile(tmp_path).wif_login_config,
        impersonate_service_account=sa,
    )
    runner = FakeRunner()
    adapter = GcloudAdapter(store=store, runner=runner)
    adapter.ensure_named_config(p)
    assert [
        "gcloud",
        "config",
        "set",
        "auth/impersonate_service_account",
        sa,
        "--configuration",
        "s3ns-thp",
        "--quiet",
    ] in [c[0] for c in runner.calls]

    runner.calls.clear()
    adapter.login_adc_isolated(p)
    adc_argv = runner.calls[0][0]
    assert f"--impersonate-service-account={sa}" in adc_argv


def test_scrubbed_env_strips_registry_auth_and_sovereign_sets_unrecognized_registry(
    tmp_path: Path,
) -> None:
    clean = scrubbed_gcloud_env(
        {"PATH": "/usr/bin", "REGISTRY_AUTH_FILE": str(tmp_path / "auth.json")}
    )
    assert clean == {"PATH": "/usr/bin"}

    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))
    runner = FakeRunner()
    adapter = GcloudAdapter(store=store, runner=runner)
    adapter.ensure_named_config(_s3ns_profile(tmp_path))
    assert [
        "gcloud",
        "config",
        "set",
        "artifacts/allow_unrecognized_registry",
        "true",
        "--configuration",
        "s3ns-thp",
        "--quiet",
    ] in [c[0] for c in runner.calls]
    assert [
        "gcloud",
        "config",
        "set",
        "billing/quota_project",
        "s3ns:thp-admin-tools",
        "--configuration",
        "s3ns-thp",
        "--quiet",
    ] in [c[0] for c in runner.calls]
    # Config sets run offline with CLOUDSDK_CORE_ACCOUNT="" so expired WIF tokens don't block
    set_calls = [c for c in runner.calls if c[0][:3] == ["gcloud", "config", "set"]]
    assert set_calls and all(c[1].get("CLOUDSDK_CORE_ACCOUNT") == "" for c in set_calls)


def test_ensure_named_config_unsets_cleared_properties_and_probes_project_access(
    tmp_path: Path,
) -> None:
    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))
    cfg_file = store.paths.gcloud_config_dir / "configurations" / "config_s3ns-thp"
    cfg_file.parent.mkdir(parents=True)
    cfg_file.write_text(
        "[core]\nproject = s3ns:old\n[billing]\nquota_project = s3ns:old\n",
        encoding="utf-8",
    )
    p = Profile(
        name="thp",
        gcloud_config="s3ns-thp",
        universe_domain="s3nsapis.fr",
        project_prefix="s3ns",
        auth_mode=AuthMode.WIF,
        wif_login_config=_s3ns_profile(tmp_path).wif_login_config,
    )
    runner = FakeRunner()
    adapter = GcloudAdapter(store=store, runner=runner)
    adapter.ensure_named_config(p)
    argvs = [c[0] for c in runner.calls]
    assert [
        "gcloud",
        "config",
        "unset",
        "core/project",
        "--configuration",
        "s3ns-thp",
        "--quiet",
    ] in argvs
    assert [
        "gcloud",
        "config",
        "unset",
        "billing/quota_project",
        "--configuration",
        "s3ns-thp",
        "--quiet",
    ] in argvs

    probe_runner = FakeRunner(
        [
            CommandResult(returncode=0, stdout="s3ns:ok\n", stderr=""),
            CommandResult(
                returncode=1, stdout="", stderr="The resource 'projects/x' was not found"
            ),
            CommandResult(returncode=1, stdout="", stderr="PERMISSION_DENIED: 403 forbidden"),
            CommandResult(
                returncode=1, stdout="", stderr="invalid_grant: Refresh token has expired"
            ),
            CommandResult(returncode=1, stdout="", stderr="network unreachable"),
        ]
    )
    probe_adapter = GcloudAdapter(store=store, runner=probe_runner)
    assert probe_adapter.probe_project_access(p, "s3ns:ok-proj") == ProjectProbeStatus.OK
    assert probe_adapter.probe_project_access(p, "s3ns:missing") == ProjectProbeStatus.NOT_FOUND
    assert (
        probe_adapter.probe_project_access(p, "s3ns:denied") == ProjectProbeStatus.PERMISSION_DENIED
    )
    assert probe_adapter.probe_project_access(p, "s3ns:expired") == ProjectProbeStatus.TOKEN_EXPIRED
    assert probe_adapter.probe_project_access(p, "s3ns:err-proj") == ProjectProbeStatus.ERROR
