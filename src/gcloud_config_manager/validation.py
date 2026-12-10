"""Input validation, path confinement, and WIF login-config verification."""

from __future__ import annotations

import json
import os
import re
import stat
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from gcloud_config_manager.errors import ValidationError, WifConfigError
from gcloud_config_manager.models import Profile
from gcloud_config_manager.universes import find_preset_by_domain

_PROFILE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_GCLOUD_CONFIG_RE = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
_UNIVERSE_DOMAIN_RE = re.compile(
    r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$"
)
_PROJECT_PREFIX_RE = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
_PROJECT_ID_RE = re.compile(r"^([a-z0-9][a-z0-9.-]{0,63}:)?[a-z][a-z0-9-]{3,62}$")
_REGION_RE = re.compile(r"^[a-z]+-[a-z0-9-]+$")
_ZONE_RE = re.compile(r"^[a-z]+-[a-z0-9-]+-[a-z]$")
_ACCOUNT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@:/+#-]{0,255}$")
_SA_EMAIL_RE = re.compile(r"^[a-zA-Z0-9._-]+@[a-zA-Z0-9.-]+\.[a-z]{2,}$")
_WIF_AUDIENCE_RE = re.compile(
    r"^(//iam\.googleapis\.com/)?locations/[a-z0-9-]+/workforcePools/[a-zA-Z0-9._-]+/providers/[a-zA-Z0-9._-]+$"
)
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")

_WIF_TYPE = "external_account_authorized_user_login_config"
_API_URL_FIELDS = (
    "token_url",
    "token_info_url",
    "revoke_url",
    "service_account_impersonation_url",
)


def reject_control_chars(value: str, field: str) -> str:
    """Reject ASCII control characters (including newlines and NUL)."""
    if _CONTROL_CHARS_RE.search(value):
        raise ValidationError(f"{field} contains forbidden control characters")
    return value


def _check_regex(value: str, pattern: re.Pattern[str], field: str) -> str:
    reject_control_chars(value, field)
    if value.startswith("-") or not pattern.fullmatch(value):
        raise ValidationError(f"Invalid {field}: {value!r}")
    return value


def validate_profile_name(name: str) -> str:
    """Validate a gcm profile name."""
    return _check_regex(name, _PROFILE_NAME_RE, "profile name")


def validate_gcloud_config_name(name: str) -> str:
    """Validate a gcloud named configuration identifier."""
    return _check_regex(name, _GCLOUD_CONFIG_RE, "gcloud config name")


def validate_universe_domain(domain: str) -> str:
    """Validate a Google Cloud universe domain."""
    return _check_regex(domain, _UNIVERSE_DOMAIN_RE, "universe_domain")


def validate_project_prefix(prefix: str) -> str:
    """Validate an explicit universe project prefix (empty string for public GCP)."""
    if prefix == "":
        return ""
    return _check_regex(prefix, _PROJECT_PREFIX_RE, "project_prefix")


def validate_project_id(project: str) -> str:
    """Validate a GCP or universe-prefixed project ID."""
    return _check_regex(project, _PROJECT_ID_RE, "project")


def validate_region(region: str) -> str:
    """Validate a compute region identifier."""
    return _check_regex(region, _REGION_RE, "region")


def validate_zone(zone: str) -> str:
    """Validate a compute zone identifier."""
    return _check_regex(zone, _ZONE_RE, "zone")


def validate_account(account: str) -> str:
    """Validate a gcloud account or workforce principal string."""
    return _check_regex(account, _ACCOUNT_RE, "account")


def validate_service_account_email(email: str) -> str:
    """Validate a service account email for impersonation."""
    return _check_regex(email, _SA_EMAIL_RE, "impersonate_service_account")


def validate_wif_audience(audience: str) -> str:
    """Validate a Workforce Identity Federation provider audience resource name."""
    return _check_regex(audience, _WIF_AUDIENCE_RE, "wif_audience")


def validate_registry_host(
    host: str,
    allowed_domains: Sequence[str] | None = None,
) -> str:
    """Validate an Artifact Registry hostname and optionally enforce universe domain suffixes."""
    checked = _check_regex(host, _UNIVERSE_DOMAIN_RE, "registry host")
    if allowed_domains is not None and not any(
        _host_matches_domain(checked, d) for d in allowed_domains
    ):
        allowed_str = ", ".join(allowed_domains)
        raise ValidationError(
            f"Registry host {checked!r} is outside allowed universe domains ({allowed_str})"
        )
    return checked


def validate_safe_path(path: Path, base: Path | None = None) -> Path:
    """Validate a filesystem path without traversal, control chars, or symlinks."""
    raw = str(path)
    reject_control_chars(raw, "path")
    if ".." in path.parts:
        raise ValidationError(f"Path traversal ('..') is forbidden: {raw!r}")
    if path.is_symlink():
        raise ValidationError(f"Symlink path is forbidden: {raw!r}")
    resolved = path.resolve()
    if base is not None and not resolved.is_relative_to(base.resolve()):
        raise ValidationError(f"Path {raw!r} escapes base directory {str(base)!r}")
    return resolved


def read_no_symlink(path: Path, *, max_bytes: int | None = None) -> str:
    """Read UTF-8 text from regular ``path`` while refusing symlinks via O_NOFOLLOW."""
    validate_safe_path(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ValidationError(f"Cannot safely open {path}: {exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValidationError(f"Path must be a regular file: {path}")
    except BaseException:
        os.close(fd)
        raise
    with os.fdopen(fd, "rb") as handle:
        if max_bytes is not None:
            raw_bytes = handle.read(max_bytes + 1)
            if len(raw_bytes) > max_bytes:
                raise ValidationError(f"File {path} exceeds {max_bytes} bytes")
        else:
            raw_bytes = handle.read()
    try:
        return raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValidationError(f"File {path} is not valid UTF-8: {exc}") from exc


def validate_profile(profile: Profile) -> Profile:
    """Re-validate every field of a ``Profile`` instance."""
    validate_profile_name(profile.name)
    validate_gcloud_config_name(profile.gcloud_config)
    validate_universe_domain(profile.universe_domain)
    validate_project_prefix(profile.project_prefix)
    if profile.project is not None:
        validate_project_id(profile.project)
    if profile.quota_project is not None:
        validate_project_id(profile.quota_project)
    if profile.billing_project is not None:
        validate_project_id(profile.billing_project)
    if profile.region is not None:
        validate_region(profile.region)
    if profile.zone is not None:
        validate_zone(profile.zone)
    if profile.account is not None:
        validate_account(profile.account)
    if profile.impersonate_service_account is not None:
        validate_service_account_email(profile.impersonate_service_account)
    if profile.wif_login_config is not None:
        validate_safe_path(Path(profile.wif_login_config))
    if profile.web_domain is not None:
        validate_universe_domain(profile.web_domain)
    preset = find_preset_by_domain(profile.universe_domain)
    allowed_domains = preset.allowed_registry_domains if preset else None
    for reg in profile.registries:
        validate_registry_host(reg, allowed_domains=allowed_domains)
    return profile


def _validate_https_url(url: object, field: str) -> str:
    if not isinstance(url, str) or not url:
        raise WifConfigError(f"WIF config field {field!r} must be a non-empty string")
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.username or parsed.password or not parsed.hostname:
        raise WifConfigError(f"WIF config URL {field!r} must be clean HTTPS: {url!r}")
    return parsed.hostname.lower()


def _host_matches_domain(hostname: str, domain: str) -> bool:
    target = domain.lower()
    return hostname == target or hostname.endswith(f".{target}")


def validate_wif_login_config(
    path: Path,
    expected_universe: str,
    allowed_web_domain: str | None = None,
) -> dict[str, Any]:
    """Load and strictly validate a WIF login-config JSON file."""
    try:
        raw = read_no_symlink(path)
        data = json.loads(raw)
    except (ValidationError, json.JSONDecodeError) as exc:
        raise WifConfigError(f"Invalid WIF login-config {path}: {exc}") from exc

    if not isinstance(data, dict):
        raise WifConfigError("WIF login-config must be a JSON object")
    if data.get("type") != _WIF_TYPE:
        raise WifConfigError(f"WIF login-config type must be {_WIF_TYPE!r}")
    cred_src = data.get("credential_source")
    if isinstance(cred_src, dict) and "executable" in cred_src:
        raise WifConfigError("WIF login-config must not contain credential_source.executable")

    _validate_wif_universe_and_urls(data, expected_universe, allowed_web_domain)
    return data


def _validate_wif_universe_and_urls(
    data: dict[str, Any],
    expected_universe: str,
    allowed_web_domain: str | None,
) -> None:
    universe = data.get("universe_domain")
    if universe is None:
        if expected_universe != "googleapis.com":
            raise WifConfigError(
                "WIF login-config must specify universe_domain outside googleapis.com"
            )
    elif universe != expected_universe:
        raise WifConfigError(f"WIF universe_domain {universe!r} != expected {expected_universe!r}")

    if "token_url" not in data:
        raise WifConfigError("WIF login-config missing required 'token_url'")
    for field in _API_URL_FIELDS:
        if field in data:
            host = _validate_https_url(data[field], field)
            if not _host_matches_domain(host, expected_universe):
                raise WifConfigError(f"WIF {field!r} host {host!r} outside {expected_universe!r}")

    if "auth_url" in data:
        auth_host = _validate_https_url(data["auth_url"], "auth_url")
        if expected_universe != "googleapis.com":
            allowed = _host_matches_domain(auth_host, expected_universe) or (
                allowed_web_domain is not None
                and _host_matches_domain(auth_host, allowed_web_domain)
            )
            if not allowed:
                domain_label = allowed_web_domain or expected_universe
                raise WifConfigError(f"WIF 'auth_url' host {auth_host!r} outside {domain_label!r}")
