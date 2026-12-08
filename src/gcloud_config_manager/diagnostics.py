"""Status reporting and doctor diagnostics for multi-profile gcloud/ADC setups."""

from __future__ import annotations

import configparser
import json
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from gcloud_config_manager.errors import GcmError, WifConfigError
from gcloud_config_manager.gcloud import (
    GcloudAdapter,
    read_active_global_config,
    read_cached_token_expiries,
    read_credential_accounts,
)
from gcloud_config_manager.models import AuthMode, Profile
from gcloud_config_manager.store import ProfileStore
from gcloud_config_manager.universes import find_preset_by_domain
from gcloud_config_manager.validation import read_no_symlink, validate_wif_login_config


@dataclass(frozen=True, slots=True)
class DoctorFinding:
    """Single diagnostic finding emitted by ``gcm doctor``."""

    severity: str
    code: str
    message: str


def _account_lookup_keys(profile: Profile) -> list[str]:
    if not profile.account:
        return []
    keys = [profile.account]
    if profile.universe_domain != "googleapis.com":
        keys.insert(0, f"{profile.account}#{profile.universe_domain}")
    return keys


def collect_status(
    store: ProfileStore,
    adapter: GcloudAdapter,
    *,
    live: bool = False,
    environ: Mapping[str, str] | None = None,
) -> list[dict[str, object]]:
    """Collect non-secret status metadata for all managed profiles."""
    env = environ if environ is not None else os.environ
    profiles = store.load()
    gcloud_dir = store.paths.gcloud_config_dir
    accounts = read_credential_accounts(gcloud_dir)
    expiries = read_cached_token_expiries(gcloud_dir)
    active_shell = env.get("CLOUDSDK_ACTIVE_CONFIG_NAME")
    active_global = read_active_global_config(gcloud_dir)

    rows: list[dict[str, object]] = []
    for name, profile in sorted(profiles.items()):
        keys = _account_lookup_keys(profile)
        cli_cached = any(k in accounts for k in keys)
        cached_expiry = next((expiries[k] for k in keys if k in expiries), None)
        adc_file = store.adc_file_for(name)
        adc_present = adc_file.is_file() and not adc_file.is_symlink()

        row: dict[str, object] = {
            "profile": name,
            "gcloud_config": profile.gcloud_config,
            "universe_domain": profile.universe_domain,
            "auth_mode": profile.auth_mode.value,
            "project": profile.project or "-",
            "region": profile.region or "-",
            "zone": profile.zone or "-",
            "impersonate_service_account": profile.impersonate_service_account or "-",
            "kubeconfig_isolated": profile.kubeconfig_isolated,
            "active_shell": active_shell == profile.gcloud_config,
            "active_global": active_global == profile.gcloud_config,
            "cli_cached": cli_cached,
            "cached_access_expiry": cached_expiry or "-",
            "adc_present": adc_present,
        }
        if live:
            row["cli_live_valid"] = adapter.is_cli_token_valid(profile)
            row["adc_live_valid"] = adapter.is_adc_token_valid(profile, adc_file)
        rows.append(row)
    return rows


def format_profile_show(profile: Profile, *, json_mode: bool = False) -> str:
    """Format full profile details for ``gcm show``."""
    data: dict[str, object] = {
        "name": profile.name,
        "gcloud_config": profile.gcloud_config,
        "universe_domain": profile.universe_domain,
        "project_prefix": profile.project_prefix,
        "auth_mode": profile.auth_mode.value,
        "project": profile.project,
        "quota_project": profile.quota_project,
        "billing_project": profile.billing_project,
        "user_project_override": profile.user_project_override,
        "region": profile.region,
        "zone": profile.zone,
        "impersonate_service_account": profile.impersonate_service_account,
        "kubeconfig_isolated": profile.kubeconfig_isolated,
        "registries": list(profile.registries),
        "wif_login_config": profile.wif_login_config,
        "account": profile.account,
    }
    if json_mode:
        return json.dumps(data, indent=2)
    return "\n".join(f"{k}: {v if v is not None else '-'}" for k, v in data.items())


def format_status_json(rows: list[dict[str, object]]) -> str:
    """Serialize status rows as formatted JSON."""
    return json.dumps(rows, indent=2)


def _format_status_row(row: dict[str, object]) -> list[str]:
    cli_live = row.get("cli_live_valid")
    cli_state = (
        "valid"
        if cli_live is True
        else ("expired" if cli_live is False else ("cached" if row["cli_cached"] else "none"))
    )
    adc_live = row.get("adc_live_valid")
    adc_state = (
        "valid"
        if adc_live is True
        else ("expired" if adc_live is False else ("ok" if row["adc_present"] else "missing"))
    )
    return [
        str(row["profile"]),
        str(row["universe_domain"]),
        str(row["auth_mode"]),
        str(row["project"]),
        str(row["region"]),
        "*" if row["active_shell"] else "-",
        "*" if row["active_global"] else "-",
        cli_state,
        adc_state,
        str(row["cached_access_expiry"]),
    ]


def format_status_table(rows: list[dict[str, object]]) -> str:
    """Render status rows as a compact aligned table."""
    if not rows:
        return "No profiles configured. Run 'gcm create' or 'gcm import'."
    headers = [
        "PROFILE",
        "UNIVERSE",
        "AUTH",
        "PROJECT",
        "REGION",
        "SHELL",
        "GLOBAL",
        "CLI",
        "ADC",
        "EXPIRY(cache)",
    ]
    table = [headers, *(_format_status_row(r) for r in rows)]
    widths = [max(len(row[i]) for row in table) for i in range(len(headers))]
    return "\n".join(
        "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip() for row in table
    )


def _check_env_findings(
    store: ProfileStore,
    profiles: Mapping[str, Profile],
    env: Mapping[str, str],
) -> list[DoctorFinding]:
    findings: list[DoctorFinding] = []
    if env.get("GOOGLE_CLOUD_UNIVERSE_DOMAIN") == "":
        findings.append(
            DoctorFinding(
                "warn",
                "EMPTY_UNIVERSE_DOMAIN",
                "GOOGLE_CLOUD_UNIVERSE_DOMAIN is set to '' (empty string); unset it on public GCP.",
            )
        )
    for key in (
        "CLOUDSDK_CONFIG",
        "CLOUDSDK_CORE_UNIVERSE_DOMAIN",
        "CLOUDSDK_CORE_PROJECT",
        "CLOUDSDK_CORE_ACCOUNT",
    ):
        if key in env:
            findings.append(
                DoctorFinding(
                    "warn",
                    "CLOUDSDK_SHADOWING",
                    f"{key} is set in shell and may shadow CLOUDSDK_ACTIVE_CONFIG_NAME.",
                )
            )
    gcm_prof = env.get("GCM_PROFILE")
    gac = env.get("GOOGLE_APPLICATION_CREDENTIALS")
    if gcm_prof and gcm_prof in profiles and gac:
        expected = str(store.adc_file_for(gcm_prof))
        if Path(gac).resolve() != Path(expected).resolve():
            findings.append(
                DoctorFinding(
                    "error",
                    "ADC_SPLIT_BRAIN",
                    f"GOOGLE_APPLICATION_CREDENTIALS ({gac}) != active profile {gcm_prof!r}.",
                )
            )
    raf = env.get("REGISTRY_AUTH_FILE")
    if gcm_prof and gcm_prof in profiles and raf:
        expected_reg = store.paths.registry_auth_dir / f"{gcm_prof}.json"
        if Path(raf).resolve() != expected_reg.resolve():
            findings.append(
                DoctorFinding(
                    "error",
                    "REGISTRY_AUTH_SPLIT_BRAIN",
                    f"REGISTRY_AUTH_FILE ({raf}) != active profile {gcm_prof!r}.",
                )
            )
    return findings


def _check_file_mode(path: Path, expected_mode: int, label: str) -> DoctorFinding | None:
    if path.is_symlink():
        return DoctorFinding(
            "error",
            "SYMLINK_CREDENTIAL",
            f"{label} ({path}) is a symlink; symlinks are forbidden for credential files.",
        )
    if not path.exists():
        return None
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode != expected_mode:
        return DoctorFinding(
            "warn",
            "WEAK_PERMISSIONS",
            f"{label} ({path}) has mode {oct(mode)}; expected {oct(expected_mode)}.",
        )
    return None


def _check_gcloud_config(store: ProfileStore, profile: Profile) -> list[DoctorFinding]:
    cfg_file = store.paths.gcloud_config_dir / "configurations" / f"config_{profile.gcloud_config}"
    if not cfg_file.is_file() or cfg_file.is_symlink():
        return [
            DoctorFinding(
                "error",
                "MISSING_GCLOUD_CONFIG",
                f"gcloud config {cfg_file} is missing for profile {profile.name!r}.",
            )
        ]
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(read_no_symlink(cfg_file))
    cfg_ud = (
        parser.get("core", "universe_domain", fallback="googleapis.com").strip() or "googleapis.com"
    )
    if cfg_ud != profile.universe_domain:
        return [
            DoctorFinding(
                "error",
                "UNIVERSE_MISMATCH",
                f"{profile.name!r} expects {profile.universe_domain!r}, config has {cfg_ud!r}.",
            )
        ]
    return []


def _check_wif_config(profile: Profile) -> list[DoctorFinding]:
    if profile.auth_mode != AuthMode.WIF:
        return []
    if not profile.wif_login_config:
        return [
            DoctorFinding(
                "error", "MISSING_WIF_CONFIG", f"{profile.name}: wif_login_config not set."
            )
        ]
    preset = find_preset_by_domain(profile.universe_domain)
    try:
        validate_wif_login_config(
            Path(profile.wif_login_config),
            profile.universe_domain,
            allowed_web_domain=preset.web_domain if preset else None,
        )
    except WifConfigError as exc:
        return [DoctorFinding("error", "INVALID_WIF_CONFIG", f"{profile.name}: {exc}")]
    return []


def _check_profile_findings(store: ProfileStore, profile: Profile) -> list[DoctorFinding]:
    findings: list[DoctorFinding] = []
    if perm := _check_file_mode(
        store.paths.adc_profiles_dir / profile.name / "application_default_credentials.json",
        0o600,
        f"ADC for {profile.name}",
    ):
        findings.append(perm)
    if reg_perm := _check_file_mode(
        store.paths.registry_auth_dir / f"{profile.name}.json",
        0o600,
        f"Registry auth for {profile.name}",
    ):
        findings.append(reg_perm)
    findings.extend(_check_gcloud_config(store, profile))
    findings.extend(_check_wif_config(profile))
    return findings


def run_doctor(
    store: ProfileStore,
    *,
    environ: Mapping[str, str] | None = None,
) -> list[DoctorFinding]:
    """Run all configuration, split-brain, shadowing, and permission checks."""
    env = environ if environ is not None else os.environ
    profiles = store.load()
    findings = _check_env_findings(store, profiles, env)
    if perm := _check_file_mode(store.paths.profiles_file, 0o600, "profiles.toml"):
        findings.append(perm)
    for profile in profiles.values():
        findings.extend(_check_profile_findings(store, profile))
    return findings


def _parse_utc_expiry(raw_expiry: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(raw_expiry.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def prompt_status(
    store: ProfileStore,
    profile_name: str,
    *,
    now: datetime | None = None,
    warn_window_seconds: int = 300,
) -> str:
    """Return compact prompt indicator ``[gcm:<name>]`` or ``[gcm:<name>!]``."""
    try:
        profile = store.get(profile_name)
    except (GcmError, OSError):
        return f"[gcm:{profile_name}]"
    keys = _account_lookup_keys(profile)
    if not keys:
        return f"[gcm:{profile.name}]"
    expiries = read_cached_token_expiries(store.paths.gcloud_config_dir)
    raw_exp = next((expiries[k] for k in keys if k in expiries), None)
    if not raw_exp:
        return f"[gcm:{profile.name}]"
    expiry_dt = _parse_utc_expiry(raw_exp)
    if expiry_dt is None:
        return f"[gcm:{profile.name}]"
    current = now or datetime.now(UTC)
    if expiry_dt <= current + timedelta(seconds=warn_window_seconds):
        return f"[gcm:{profile.name}!]"
    return f"[gcm:{profile.name}]"
