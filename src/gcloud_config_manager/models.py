"""Domain models for gcloud-config-manager."""

from dataclasses import dataclass
from enum import StrEnum


class AuthMode(StrEnum):
    """Authentication mode supported by a gcloud-config-manager profile."""

    CLASSIC = "classic"
    WIF = "wif"


class ShellKind(StrEnum):
    """Target shell syntax for environment export generation."""

    ZSH = "zsh"
    BASH = "bash"
    FISH = "fish"


@dataclass(frozen=True, slots=True)
class UniversePreset:
    """Explicit metadata for a Google Cloud universe."""

    name: str
    universe_domain: str
    project_prefix: str
    web_domain: str
    requires_wif: bool
    description: str = ""


@dataclass(frozen=True, slots=True)
class Profile:
    """Managed gcloud configuration profile."""

    name: str
    gcloud_config: str
    universe_domain: str
    project_prefix: str
    auth_mode: AuthMode
    project: str | None = None
    quota_project: str | None = None
    billing_project: str | None = None
    user_project_override: bool = False
    region: str | None = None
    zone: str | None = None
    wif_login_config: str | None = None
    account: str | None = None


@dataclass(frozen=True, slots=True)
class TokenStatus:
    """Diagnostic status of an active credential or token."""

    valid: bool
    expires_at: str | None = None
    account: str | None = None
    detail: str = ""


@dataclass(frozen=True, slots=True)
class ProfileStatus:
    """Diagnostic snapshot of a managed profile against gcloud and ADC state."""

    profile_name: str
    gcloud_config: str
    active_in_gcloud: bool
    adc_configured: bool
    token_status: TokenStatus | None = None
    drift_warnings: tuple[str, ...] = ()
