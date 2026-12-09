"""Google Cloud SDK (gcloud) adapter, isolated ADC auth, and read-only SQLite metadata."""

from __future__ import annotations

import configparser
import os
import sqlite3
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path

from gcloud_config_manager.errors import AuthError, GcloudError
from gcloud_config_manager.models import AuthMode, Profile
from gcloud_config_manager.ports import CommandRunner, SubprocessRunner
from gcloud_config_manager.store import ProfileStore, atomic_write_private, ensure_private_dir
from gcloud_config_manager.universes import find_preset_by_domain
from gcloud_config_manager.validation import (
    read_no_symlink,
    validate_gcloud_config_name,
    validate_profile,
    validate_project_id,
    validate_wif_audience,
    validate_wif_login_config,
)


class ProjectProbeStatus(StrEnum):
    """Classification of a live ``gcloud projects describe`` accessibility probe."""

    OK = "ok"
    NOT_FOUND = "not_found"
    PERMISSION_DENIED = "permission_denied"
    TOKEN_EXPIRED = "token_expired"  # noqa: S105 — status enum label, not a secret
    ERROR = "error"


_SCRUB_EXACT = frozenset(
    {
        "GOOGLE_CLOUD_UNIVERSE_DOMAIN",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "GOOGLE_BILLING_PROJECT",
        "USER_PROJECT_OVERRIDE",
        "KUBECONFIG",
        "REGISTRY_AUTH_FILE",
    }
)


def scrubbed_gcloud_env(
    base_env: Mapping[str, str] | None = None,
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Return an environment stripped of inherited CLOUDSDK_*/GOOGLE_* overrides."""
    source = base_env if base_env is not None else os.environ
    cleaned = {
        key: value
        for key, value in source.items()
        if not key.startswith("CLOUDSDK_") and key not in _SCRUB_EXACT
    }
    if extra:
        cleaned.update(extra)
    return cleaned


def _open_readonly_sqlite(db_path: Path) -> sqlite3.Connection | None:
    if not db_path.is_file() or db_path.is_symlink():
        return None
    uri = f"file:{db_path.resolve()}?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=1.0)


def read_credential_accounts(gcloud_dir: Path) -> set[str]:
    """Read only ``account_id`` values from ``credentials.db`` (never secret blobs)."""
    conn = _open_readonly_sqlite(gcloud_dir / "credentials.db")
    if conn is None:
        return set()
    try:
        rows = conn.execute("SELECT account_id FROM credentials").fetchall()
        return {str(row[0]) for row in rows if row and row[0]}
    except sqlite3.Error:
        return set()
    finally:
        conn.close()


def read_cached_token_expiries(gcloud_dir: Path) -> dict[str, str]:
    """Read only ``(account_id, token_expiry)`` from ``access_tokens.db``."""
    conn = _open_readonly_sqlite(gcloud_dir / "access_tokens.db")
    if conn is None:
        return {}
    try:
        rows = conn.execute("SELECT account_id, token_expiry FROM access_tokens").fetchall()
        return {str(row[0]): str(row[1]) for row in rows if row and row[0] and row[1]}
    except sqlite3.Error:
        return {}
    finally:
        conn.close()


def read_active_global_config(gcloud_dir: Path) -> str | None:
    """Read ``~/.config/gcloud/active_config`` safely without following symlinks."""
    active_file = gcloud_dir / "active_config"
    if not active_file.is_file() or active_file.is_symlink():
        return None
    value = read_no_symlink(active_file).strip()
    return value or None


def _universe_env(universe_domain: str) -> dict[str, str]:
    if universe_domain == "googleapis.com":
        return {}
    return {"GOOGLE_CLOUD_UNIVERSE_DOMAIN": universe_domain}


class GcloudAdapter:
    """Safe wrapper around ``gcloud`` CLI operations and isolated ADC storage."""

    def __init__(self, store: ProfileStore, runner: CommandRunner | None = None) -> None:
        self.store = store
        self.runner: CommandRunner = runner or SubprocessRunner()

    def is_cli_token_valid(self, profile: Profile) -> bool:
        """Return True when ``gcloud`` can mint/refresh a CLI access token."""
        validate_profile(profile)
        env = scrubbed_gcloud_env(extra=_universe_env(profile.universe_domain))
        res = self.runner.run(
            ["gcloud", "auth", "print-access-token", "--configuration", profile.gcloud_config],
            env=env,
            timeout=10.0,
            discard_stdout=True,
        )
        return res.returncode == 0

    def is_adc_token_valid(self, profile: Profile, adc_file: Path | None = None) -> bool:
        """Return True when the profile's isolated ADC file can mint an access token."""
        validate_profile(profile)
        target = adc_file or self.store.adc_file_for(profile.name)
        if not target.is_file() or target.is_symlink():
            return False
        extra = {
            "GOOGLE_APPLICATION_CREDENTIALS": str(target),
            "CLOUDSDK_ACTIVE_CONFIG_NAME": profile.gcloud_config,
            "CLOUDSDK_CORE_UNIVERSE_DOMAIN": profile.universe_domain,
            **_universe_env(profile.universe_domain),
        }
        res = self.runner.run(
            ["gcloud", "auth", "application-default", "print-access-token"],
            env=scrubbed_gcloud_env(extra=extra),
            timeout=10.0,
            discard_stdout=True,
        )
        return res.returncode == 0

    def _wif_login_args(self, profile: Profile) -> list[str]:
        if profile.auth_mode != AuthMode.WIF:
            return []
        if not profile.wif_login_config:
            raise AuthError(f"Profile {profile.name!r} uses WIF but has no wif_login_config")
        wif_path = Path(profile.wif_login_config)
        preset = find_preset_by_domain(profile.universe_domain)
        web_domain = preset.web_domain if preset else None
        validate_wif_login_config(wif_path, profile.universe_domain, allowed_web_domain=web_domain)
        return ["--login-config", str(wif_path), "--universe-domain", profile.universe_domain]

    def login_cli(self, profile: Profile) -> None:
        """Run interactive ``gcloud auth login`` scoped to the profile's configuration."""
        validate_profile(profile)
        argv = ["gcloud", "auth", "login", "--configuration", profile.gcloud_config]
        argv.extend(self._wif_login_args(profile))
        env = scrubbed_gcloud_env(extra=_universe_env(profile.universe_domain))
        res = self.runner.run(argv, env=env, timeout=300.0, capture_output=False)
        if res.returncode != 0:
            raise AuthError(
                f"gcloud auth login failed for {profile.name!r} (exit {res.returncode})"
            )

    def login_adc_isolated(self, profile: Profile) -> Path:
        """Run interactive ADC login inside ``adc-profiles/<name>/``."""
        validate_profile(profile)
        adc_dir = ensure_private_dir(self.store.adc_dir_for(profile.name))
        adc_file = self.store.adc_file_for(profile.name)
        env = scrubbed_gcloud_env(
            extra={
                "CLOUDSDK_CONFIG": str(adc_dir),
                "CLOUDSDK_CORE_UNIVERSE_DOMAIN": profile.universe_domain,
            }
        )
        argv = ["gcloud", "auth", "application-default", "login", *self._wif_login_args(profile)]
        if profile.impersonate_service_account:
            argv.append(f"--impersonate-service-account={profile.impersonate_service_account}")
        res = self.runner.run(argv, env=env, timeout=300.0, capture_output=False)
        if res.returncode != 0:
            raise AuthError(f"ADC login failed for {profile.name!r} (exit {res.returncode})")
        if profile.quota_project:
            quota_res = self.runner.run(
                [
                    "gcloud",
                    "auth",
                    "application-default",
                    "set-quota-project",
                    profile.quota_project,
                ],
                env=env,
                timeout=30.0,
                capture_output=False,
            )
            if quota_res.returncode != 0:
                msg = (
                    f"set-quota-project {profile.quota_project!r} failed "
                    f"(exit {quota_res.returncode})"
                )
                raise AuthError(msg)
        if adc_file.is_file() and not adc_file.is_symlink():
            os.chmod(adc_file, 0o600)
        return adc_file

    def authenticate(
        self,
        profile: Profile,
        *,
        force: bool = False,
        cli_only: bool = False,
        adc_only: bool = False,
    ) -> tuple[bool, bool]:
        """Authenticate CLI and/or isolated ADC, skipping flows whose tokens are still valid."""
        if cli_only and adc_only:
            raise AuthError("Cannot combine --cli-only and --adc-only")
        cli_did_login = False
        adc_did_login = False
        if not adc_only and (force or not self.is_cli_token_valid(profile)):
            self.login_cli(profile)
            cli_did_login = True
        if not cli_only and (force or not self.is_adc_token_valid(profile)):
            self.login_adc_isolated(profile)
            adc_did_login = True
        return cli_did_login, adc_did_login

    def probe_project_access(self, profile: Profile, project_id: str) -> ProjectProbeStatus:
        """Probe whether ``project_id`` is accessible using ``profile``'s CLI credentials."""
        validate_profile(profile)
        valid_project = validate_project_id(project_id)
        env = scrubbed_gcloud_env(extra=_universe_env(profile.universe_domain))
        res = self.runner.run(
            [
                "gcloud",
                "projects",
                "describe",
                valid_project,
                "--configuration",
                profile.gcloud_config,
                "--format=value(projectId)",
            ],
            env=env,
            timeout=15.0,
            capture_output=True,
        )
        if res.returncode == 0:
            return ProjectProbeStatus.OK
        err = res.stderr.lower()
        if any(
            marker in err
            for marker in ("invalid_grant", "refresh token", "reauthentication", "not logged in")
        ):
            return ProjectProbeStatus.TOKEN_EXPIRED
        if any(marker in err for marker in ("not found", "does not exist", "404")):
            return ProjectProbeStatus.NOT_FOUND
        if any(marker in err for marker in ("permission", "forbidden", "denied", "403")):
            return ProjectProbeStatus.PERMISSION_DENIED
        return ProjectProbeStatus.ERROR

    def _existing_ini_keys(self, cfg_file: Path) -> set[str]:
        if not cfg_file.is_file() or cfg_file.is_symlink():
            return set()
        parser = configparser.ConfigParser(interpolation=None)
        try:
            parser.read_string(read_no_symlink(cfg_file))
        except configparser.Error:
            return set()
        return {f"{sec}/{opt}" for sec in parser.sections() for opt in parser.options(sec)}

    def _sync_config_properties(
        self,
        profile: Profile,
        existing_keys: set[str],
        offline_env: dict[str, str],
    ) -> None:
        props: list[tuple[str, str]] = [("core/universe_domain", profile.universe_domain)]
        if profile.universe_domain != "googleapis.com":
            props.append(("artifacts/allow_unrecognized_registry", "true"))
        optional_props = (
            ("core/project", profile.project),
            ("billing/quota_project", profile.quota_project),
            ("core/account", profile.account),
            ("compute/region", profile.region),
            ("compute/zone", profile.zone),
            ("auth/impersonate_service_account", profile.impersonate_service_account),
        )
        for prop, val in optional_props:
            if val:
                props.append((prop, val))
            elif prop in existing_keys or prop == "auth/impersonate_service_account":
                self.runner.run(
                    [
                        "gcloud",
                        "config",
                        "unset",
                        prop,
                        "--configuration",
                        profile.gcloud_config,
                        "--quiet",
                    ],
                    env=offline_env,
                )
        for prop, val in props:
            res = self.runner.run(
                [
                    "gcloud",
                    "config",
                    "set",
                    prop,
                    val,
                    "--configuration",
                    profile.gcloud_config,
                    "--quiet",
                ],
                env=offline_env,
            )
            if res.returncode != 0:
                raise GcloudError(
                    f"Failed setting {prop} on {profile.gcloud_config!r}: {res.stderr}"
                )

    def ensure_named_config(self, profile: Profile) -> None:
        """Create (if absent) and populate the ``gcloud`` named configuration offline."""
        validate_profile(profile)
        cfg_file = (
            self.store.paths.gcloud_config_dir
            / "configurations"
            / f"config_{profile.gcloud_config}"
        )
        # Blank CLOUDSDK_CORE_ACCOUNT disables gcloud's live project-access check during
        # `config set core/project`, keeping offline updates working on expired WIF tokens.
        offline_env = scrubbed_gcloud_env(extra={"CLOUDSDK_CORE_ACCOUNT": ""})
        if not cfg_file.exists():
            res = self.runner.run(
                [
                    "gcloud",
                    "config",
                    "configurations",
                    "create",
                    profile.gcloud_config,
                    "--no-activate",
                ],
                env=scrubbed_gcloud_env(),
            )
            if res.returncode != 0:
                raise GcloudError(
                    f"Failed creating configuration {profile.gcloud_config!r}: {res.stderr}"
                )
        self._sync_config_properties(profile, self._existing_ini_keys(cfg_file), offline_env)

    def activate_global(self, profile: Profile) -> None:
        """Explicitly update global ``active_config`` and global ADC."""
        validate_profile(profile)
        res = self.runner.run(
            ["gcloud", "config", "configurations", "activate", profile.gcloud_config],
            env=scrubbed_gcloud_env(),
        )
        if res.returncode != 0:
            raise GcloudError(f"Failed activating {profile.gcloud_config!r}: {res.stderr}")
        adc_file = self.store.adc_file_for(profile.name)
        if adc_file.is_file():
            atomic_write_private(self.store.paths.global_adc_file, read_no_symlink(adc_file))

    def delete_named_config(self, gcloud_config: str) -> None:
        """Delete a ``gcloud`` named configuration."""
        validate_gcloud_config_name(gcloud_config)
        res = self.runner.run(
            ["gcloud", "config", "configurations", "delete", gcloud_config, "--quiet"],
            env=scrubbed_gcloud_env(),
        )
        if res.returncode != 0:
            raise GcloudError(f"Failed deleting configuration {gcloud_config!r}: {res.stderr}")

    def create_wif_login_config(
        self,
        audience: str,
        output_file: Path,
        universe_domain: str,
    ) -> None:
        """Generate a WIF login-config JSON file via ``gcloud iam workforce-pools``."""
        validated_audience = validate_wif_audience(audience)
        argv = [
            "gcloud",
            "iam",
            "workforce-pools",
            "create-login-config",
            validated_audience,
            "--output-file",
            str(output_file),
        ]
        res = self.runner.run(
            argv,
            env=scrubbed_gcloud_env(extra=_universe_env(universe_domain)),
            timeout=30.0,
        )
        if res.returncode != 0:
            raise GcloudError(f"create-login-config failed: {res.stderr}")
