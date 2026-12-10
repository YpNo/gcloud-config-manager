"""Atomic TOML profile store and confined ADC directory management."""

from __future__ import annotations

import fcntl
import json
import os
import secrets
import tomllib
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gcloud_config_manager.errors import StoreError, ValidationError
from gcloud_config_manager.models import AuthMode, Profile
from gcloud_config_manager.validation import (
    read_no_symlink,
    reject_control_chars,
    validate_profile,
    validate_profile_name,
    validate_safe_path,
)


@dataclass(frozen=True, slots=True)
class GcmPaths:
    """Resolved configuration and credential storage paths."""

    gcm_config_dir: Path
    gcloud_config_dir: Path

    @classmethod
    def default(cls) -> GcmPaths:
        """Build default paths under ``~/.config/gcm`` and ``~/.config/gcloud``."""
        home = Path.home()
        return cls(
            gcm_config_dir=home / ".config" / "gcm",
            gcloud_config_dir=home / ".config" / "gcloud",
        )

    @property
    def profiles_file(self) -> Path:
        return self.gcm_config_dir / "profiles.toml"

    @property
    def adc_profiles_dir(self) -> Path:
        return self.gcloud_config_dir / "adc-profiles"

    @property
    def global_adc_file(self) -> Path:
        return self.gcloud_config_dir / "application_default_credentials.json"

    @property
    def kubeconfigs_dir(self) -> Path:
        return self.gcloud_config_dir / "kubeconfigs"

    @property
    def registry_auth_dir(self) -> Path:
        return self.gcloud_config_dir / "registry-auth"


def ensure_private_dir(path: Path) -> Path:
    """Ensure ``path`` exists (not a symlink) with ``0o700`` permissions."""
    validate_safe_path(path)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)
    return path


def atomic_write_private(path: Path, content: str) -> None:
    """Atomically write ``content`` to ``path`` with ``0o600`` permissions."""
    validate_safe_path(path)
    ensure_private_dir(path.parent)
    tmp_path = path.parent / f".{path.name}.{secrets.token_hex(6)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    try:
        fd = os.open(tmp_path, flags, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except OSError as exc:
        tmp_path.unlink(missing_ok=True)
        raise StoreError(f"Failed atomic write to {path}: {exc}") from exc


def _toml_str(value: str) -> str:
    reject_control_chars(value, "toml string")
    return json.dumps(value)


def _serialize_profiles(profiles: Mapping[str, Profile]) -> str:
    lines: list[str] = ["# Managed by gcloud-config-manager (gcm). Do not store secrets here.", ""]
    for name in sorted(profiles):
        p = validate_profile(profiles[name])
        lines.append(f"[profiles.{_toml_str(p.name)}]")
        lines.append(f"gcloud_config = {_toml_str(p.gcloud_config)}")
        lines.append(f"universe_domain = {_toml_str(p.universe_domain)}")
        lines.append(f"project_prefix = {_toml_str(p.project_prefix)}")
        lines.append(f"auth_mode = {_toml_str(p.auth_mode.value)}")
        lines.append(f"user_project_override = {'true' if p.user_project_override else 'false'}")
        lines.append(f"kubeconfig_isolated = {'true' if p.kubeconfig_isolated else 'false'}")
        if p.registries:
            rendered_regs = ", ".join(_toml_str(r) for r in p.registries)
            lines.append(f"registries = [{rendered_regs}]")
        for opt_key in (
            "project",
            "quota_project",
            "billing_project",
            "region",
            "zone",
            "wif_login_config",
            "account",
            "impersonate_service_account",
            "web_domain",
        ):
            val = getattr(p, opt_key)
            if val is not None:
                lines.append(f"{opt_key} = {_toml_str(val)}")
        lines.append("")
    payload = "\n".join(lines)
    tomllib.loads(payload)
    return payload


def _parse_profile_entry(name: str, raw: Any) -> Profile:
    if not isinstance(raw, dict):
        raise StoreError(f"Profile {name!r} must be a TOML table")
    try:
        auth_mode = AuthMode(str(raw["auth_mode"]))
        profile = Profile(
            name=name,
            gcloud_config=str(raw["gcloud_config"]),
            universe_domain=str(raw["universe_domain"]),
            project_prefix=str(raw.get("project_prefix", "")),
            auth_mode=auth_mode,
            project=_opt_str(raw.get("project")),
            quota_project=_opt_str(raw.get("quota_project")),
            billing_project=_opt_str(raw.get("billing_project")),
            user_project_override=_opt_bool(raw.get("user_project_override", False)),
            region=_opt_str(raw.get("region")),
            zone=_opt_str(raw.get("zone")),
            wif_login_config=_opt_str(raw.get("wif_login_config")),
            account=_opt_str(raw.get("account")),
            impersonate_service_account=_opt_str(raw.get("impersonate_service_account")),
            kubeconfig_isolated=_opt_bool(raw.get("kubeconfig_isolated", False)),
            registries=_opt_str_tuple(raw.get("registries")),
            web_domain=_opt_str(raw.get("web_domain")),
        )
    except (KeyError, ValueError) as exc:
        raise StoreError(f"Malformed profile {name!r}: {exc}") from exc
    return validate_profile(profile)


def _opt_str(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"Expected string, got {type(value).__name__}")
    return value


def _opt_bool(value: Any) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"Expected boolean, got {type(value).__name__}")
    return value


def _opt_str_tuple(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError("Expected list of strings for registries")
    return tuple(value)


class ProfileStore:
    """Persistent, atomic, validated store for ``gcm`` profiles."""

    def __init__(self, paths: GcmPaths | None = None) -> None:
        self.paths = paths or GcmPaths.default()

    def load(self) -> dict[str, Profile]:
        """Load and validate all profiles from ``profiles.toml``."""
        target = self.paths.profiles_file
        if not target.exists() and not target.is_symlink():
            return {}
        raw_text = read_no_symlink(target)
        try:
            doc = tomllib.loads(raw_text)
        except tomllib.TOMLDecodeError as exc:
            raise StoreError(f"Invalid TOML in {target}: {exc}") from exc
        raw_profiles = doc.get("profiles", {})
        if not isinstance(raw_profiles, dict):
            raise StoreError("'profiles' must be a TOML table")
        return {
            name: _parse_profile_entry(name, entry) for name, entry in sorted(raw_profiles.items())
        }

    def save(self, profiles: Mapping[str, Profile]) -> None:
        """Validate and atomically persist ``profiles`` to ``profiles.toml``."""
        payload = _serialize_profiles(profiles)
        atomic_write_private(self.paths.profiles_file, payload)

    def get(self, name: str) -> Profile:
        """Return profile ``name`` or raise ``StoreError``."""
        validate_profile_name(name)
        profiles = self.load()
        if name not in profiles:
            raise StoreError(f"Profile {name!r} does not exist")
        return profiles[name]

    @contextmanager
    def _profile_lock(self) -> Iterator[None]:
        lock_path = self.paths.gcm_config_dir / "profiles.toml.lock"
        ensure_private_dir(lock_path.parent)
        validate_safe_path(lock_path)
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            os.chmod(lock_path, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def upsert(self, profile: Profile) -> None:
        """Insert or update ``profile`` in ``profiles.toml``."""
        validated = validate_profile(profile)
        with self._profile_lock():
            profiles = self.load()
            profiles[validated.name] = validated
            self.save(profiles)

    def delete(self, name: str) -> Profile:
        """Remove ``name`` from ``profiles.toml`` and return it."""
        validate_profile_name(name)
        with self._profile_lock():
            profiles = self.load()
            if name not in profiles:
                raise StoreError(f"Profile {name!r} does not exist")
            removed = profiles.pop(name)
            self.save(profiles)
            return removed

    def adc_dir_for(self, name: str) -> Path:
        """Return the confined isolated ADC directory for ``name``."""
        validate_profile_name(name)
        candidate = self.paths.adc_profiles_dir / name
        validate_safe_path(candidate, base=self.paths.adc_profiles_dir)
        return candidate

    def adc_file_for(self, name: str) -> Path:
        """Return the confined isolated ADC JSON path for ``name``."""
        adc_dir = self.adc_dir_for(name)
        candidate = adc_dir / "application_default_credentials.json"
        if candidate.is_symlink():
            raise ValidationError(f"ADC file cannot be a symlink: {candidate}")
        return candidate

    def kubeconfig_file_for(self, name: str) -> Path:
        """Return the confined isolated KUBECONFIG path for ``name``."""
        validate_profile_name(name)
        kc_dir = ensure_private_dir(self.paths.kubeconfigs_dir)
        candidate = kc_dir / f"{name}.yaml"
        validate_safe_path(candidate, base=self.paths.kubeconfigs_dir)
        if candidate.is_symlink():
            raise ValidationError(f"KUBECONFIG file cannot be a symlink: {candidate}")
        return candidate

    def registry_auth_file_for(self, name: str) -> Path:
        """Return the confined isolated REGISTRY_AUTH_FILE path without mutating disk."""
        validate_profile_name(name)
        if self.paths.registry_auth_dir.is_symlink():
            raise ValidationError(
                f"Registry auth directory cannot be a symlink: {self.paths.registry_auth_dir}"
            )
        candidate = self.paths.registry_auth_dir / f"{name}.json"
        validate_safe_path(candidate, base=self.paths.registry_auth_dir)
        if candidate.is_symlink():
            raise ValidationError(f"Registry auth file cannot be a symlink: {candidate}")
        return candidate
