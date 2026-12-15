"""Tests for status reporting and doctor diagnostics (split-brain, perms, shadowing)."""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

from gcloud_config_manager.diagnostics import (
    collect_status,
    format_status_json,
    format_status_table,
    prompt_status,
    run_doctor,
)
from gcloud_config_manager.gcloud import GcloudAdapter
from gcloud_config_manager.models import AuthMode, Profile
from gcloud_config_manager.ports import CommandResult
from gcloud_config_manager.store import GcmPaths, ProfileStore


class FakeRunner:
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
        del argv, env, timeout, capture_output, discard_stdout, input
        return CommandResult(returncode=0, stdout="", stderr="")


def _seed_profile(tmp_path: Path) -> tuple[ProfileStore, Profile]:
    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))
    wif = tmp_path / "wif-org-a.json"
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
    p = Profile(
        name="org-a",
        gcloud_config="s3ns-org-a",
        universe_domain="s3nsapis.fr",
        project_prefix="s3ns",
        auth_mode=AuthMode.WIF,
        project="s3ns:org-a-tools",
        wif_login_config=str(wif),
        account="principal://iam.googleapis.com/locations/global/workforcePools/p/subject/u",
    )
    store.upsert(p)
    return store, p


def test_collect_status_and_json_never_leak_secrets(tmp_path: Path) -> None:
    store, p = _seed_profile(tmp_path)
    gcloud_dir = store.paths.gcloud_config_dir
    gcloud_dir.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(gcloud_dir / "credentials.db") as con:
        con.execute("CREATE TABLE credentials (account_id TEXT PRIMARY KEY, value BLOB)")
        con.execute(
            "INSERT INTO credentials VALUES (?, ?)", (f"{p.account}#s3nsapis.fr", b"SECRET_BLOB")
        )
    with sqlite3.connect(gcloud_dir / "access_tokens.db") as con:
        con.execute(
            "CREATE TABLE access_tokens "
            "(account_id TEXT PRIMARY KEY, access_token TEXT, token_expiry TIMESTAMP)"
        )
        con.execute(
            "INSERT INTO access_tokens VALUES (?, ?, ?)",
            (f"{p.account}#s3nsapis.fr", "ya29.SECRET_TOKEN", "2026-12-08 12:00:00"),
        )

    adc_file = store.adc_file_for("org-a")
    adc_file.parent.mkdir(parents=True, exist_ok=True)
    adc_file.write_text('{"refresh_token":"SECRET_RT"}', encoding="utf-8")
    os.chmod(adc_file, 0o600)

    adapter = GcloudAdapter(store=store, runner=FakeRunner())
    rows = collect_status(
        store,
        adapter,
        live=True,
        environ={"CLOUDSDK_ACTIVE_CONFIG_NAME": "s3ns-org-a"},
    )
    assert len(rows) == 1
    assert rows[0]["cli_cached"] is True
    assert rows[0]["adc_present"] is True
    assert rows[0]["cli_live_valid"] is True
    assert rows[0]["adc_live_valid"] is True

    rendered = format_status_json(rows) + "\n" + format_status_table(rows)
    assert "SECRET_BLOB" not in rendered
    assert "SECRET_TOKEN" not in rendered
    assert "SECRET_RT" not in rendered


def test_run_doctor_detects_shadowing_empty_ud_split_brain_and_perms(tmp_path: Path) -> None:
    store, _ = _seed_profile(tmp_path)
    adc_file = store.adc_file_for("org-a")
    adc_file.parent.mkdir(parents=True, exist_ok=True)
    adc_file.write_text("{}", encoding="utf-8")
    os.chmod(adc_file, 0o644)  # weak perms!

    findings = run_doctor(
        store,
        environ={
            "GOOGLE_CLOUD_UNIVERSE_DOMAIN": "",
            "CLOUDSDK_CORE_UNIVERSE_DOMAIN": "googleapis.com",
            "CLOUDSDK_CONFIG": str(tmp_path / "override"),
            "GCM_PROFILE": "org-a",
            "GOOGLE_APPLICATION_CREDENTIALS": str(store.paths.global_adc_file),
        },
    )
    codes = {f.code for f in findings}
    assert "EMPTY_UNIVERSE_DOMAIN" in codes
    assert "CLOUDSDK_SHADOWING" in codes
    assert "ADC_SPLIT_BRAIN" in codes
    assert "WEAK_PERMISSIONS" in codes
    assert "MISSING_GCLOUD_CONFIG" in codes


def test_prompt_status_handles_valid_expired_naive_and_missing_db(tmp_path: Path) -> None:
    store, p = _seed_profile(tmp_path)
    # Missing DB -> graceful [gcm:org-a]
    now = datetime(2026, 12, 8, 12, 0, 0, tzinfo=UTC)
    assert prompt_status(store, "org-a", now=now) == "[gcm:org-a]"

    gcloud_dir = store.paths.gcloud_config_dir
    gcloud_dir.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(gcloud_dir / "access_tokens.db") as con:
        con.execute(
            "CREATE TABLE access_tokens "
            "(account_id TEXT PRIMARY KEY, access_token TEXT, token_expiry TIMESTAMP)"
        )
        # Naive UTC in future (>5m) -> valid
        con.execute(
            "INSERT INTO access_tokens VALUES (?, ?, ?)",
            (f"{p.account}#s3nsapis.fr", "tok", "2026-12-08 12:30:00.123456"),
        )
    assert prompt_status(store, "org-a", now=now) == "[gcm:org-a]"

    # Naive UTC within 5 minutes -> expired indicator '!'
    with sqlite3.connect(gcloud_dir / "access_tokens.db") as con:
        con.execute(
            "UPDATE access_tokens SET token_expiry = ?",
            ("2026-12-08 12:03:00",),
        )
    assert prompt_status(store, "org-a", now=now) == "[gcm:org-a!]"

    # Malformed timestamp -> graceful fallback [gcm:org-a]
    with sqlite3.connect(gcloud_dir / "access_tokens.db") as con:
        con.execute("UPDATE access_tokens SET token_expiry = ?", ("not-a-timestamp",))
    assert prompt_status(store, "org-a", now=now) == "[gcm:org-a]"


def test_run_doctor_checks_registry_auth_perms_split_brain_and_symlink_hostile(
    tmp_path: Path,
) -> None:
    store, _ = _seed_profile(tmp_path)
    reg_file = store.registry_auth_file_for("org-a")
    reg_file.parent.mkdir(parents=True, exist_ok=True)
    reg_file.write_text('{"auths":{}}', encoding="utf-8")
    os.chmod(reg_file, 0o644)

    findings = run_doctor(
        store,
        environ={
            "GCM_PROFILE": "org-a",
            "REGISTRY_AUTH_FILE": str(tmp_path / "other-auth.json"),
        },
    )
    codes = {f.code for f in findings}
    assert "WEAK_PERMISSIONS" in codes
    assert "REGISTRY_AUTH_SPLIT_BRAIN" in codes

    # Symlink registry auth file flagged by doctor
    reg_file.unlink()
    real = tmp_path / "real.json"
    real.write_text("{}", encoding="utf-8")
    reg_file.symlink_to(real)
    sym_findings = run_doctor(store, environ={})
    assert "SYMLINK_CREDENTIAL" in {f.code for f in sym_findings}


def test_run_doctor_live_distinguishes_token_expired_from_project_not_found(
    tmp_path: Path,
) -> None:
    store, p = _seed_profile(tmp_path)
    cfg_file = store.paths.gcloud_config_dir / "configurations" / f"config_{p.gcloud_config}"
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    cfg_file.write_text(
        "[core]\nuniverse_domain = s3nsapis.fr\nproject = s3ns:other-proj\n",
        encoding="utf-8",
    )
    adc_file = store.adc_file_for("org-a")
    adc_file.parent.mkdir(parents=True, exist_ok=True)
    adc_file.write_text("{}", encoding="utf-8")
    os.chmod(adc_file, 0o600)

    # Offline CONFIG_DRIFT & PROJECT_PREFIX_MISMATCH
    bad_prefix_profile = Profile(
        name="custom-env",
        gcloud_config="gcm-custom",
        universe_domain="custom.example.org",
        project_prefix="cust",
        auth_mode=AuthMode.WIF,
        project="s3ns:wrong-prefix",
        quota_project="cust:missing-quota",
        wif_login_config=None,
    )
    store.upsert(bad_prefix_profile)

    offline = run_doctor(store, environ={})
    offline_codes = {f.code for f in offline}
    assert "CONFIG_DRIFT" in offline_codes
    assert "PROJECT_PREFIX_MISMATCH" in offline_codes

    # Live Case 1: tokens valid, project missing -> PROJECT_NOT_FOUND (no TOKEN_EXPIRED)
    class _ProjectNotFoundRunner:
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
            del env, timeout, capture_output, discard_stdout, input
            if "print-access-token" in argv:
                return CommandResult(returncode=0, stdout="", stderr="")
            if argv[:3] == ["gcloud", "projects", "describe"]:
                return CommandResult(
                    returncode=1,
                    stdout="",
                    stderr="The resource 'projects/s3ns:org-a-tools' was not found.",
                )
            return CommandResult(returncode=0)

    live_not_found = run_doctor(
        store,
        environ={},
        adapter=GcloudAdapter(store, runner=_ProjectNotFoundRunner()),
        live=True,
        profile_name="org-a",
    )
    codes_nf = {f.code for f in live_not_found}
    assert "PROJECT_NOT_FOUND" in codes_nf
    assert "CLI_TOKEN_EXPIRED" not in codes_nf
    assert "ADC_TOKEN_EXPIRED" not in codes_nf

    # Live Case 2: CLI & ADC expired -> CLI/ADC_TOKEN_EXPIRED (no PROJECT_NOT_FOUND)
    class _ExpiredRunner:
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
            del argv, env, timeout, capture_output, discard_stdout, input
            return CommandResult(returncode=1, stdout="", stderr="invalid_grant: expired")

    live_expired = run_doctor(
        store,
        environ={},
        adapter=GcloudAdapter(store, runner=_ExpiredRunner()),
        live=True,
        profile_name="org-a",
    )
    codes_exp = {f.code for f in live_expired}
    assert "CLI_TOKEN_EXPIRED" in codes_exp
    assert "ADC_TOKEN_EXPIRED" in codes_exp
    assert "PROJECT_NOT_FOUND" not in codes_exp


def test_run_doctor_reports_malformed_gcloud_config_without_crashing(tmp_path: Path) -> None:
    store, p = _seed_profile(tmp_path)
    cfg_file = store.paths.gcloud_config_dir / "configurations" / f"config_{p.gcloud_config}"
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    cfg_file.write_text("not-an-ini-section\n", encoding="utf-8")

    findings = run_doctor(store, environ={})
    assert any(f.severity == "error" and f.code == "MALFORMED_GCLOUD_CONFIG" for f in findings)
