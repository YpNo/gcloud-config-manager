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


class ContainerEngine(StrEnum):
    """Container engine target for Artifact Registry authentication."""

    AUTO = "auto"
    PODMAN = "podman"
    DOCKER = "docker"
    BOTH = "both"


@dataclass(frozen=True, slots=True)
class UniversePreset:
    """Explicit metadata for a Google Cloud universe."""

    name: str
    universe_domain: str
    project_prefix: str
    web_domain: str
    requires_wif: bool
    allowed_registry_domains: tuple[str, ...] = ("pkg.dev",)
    description: str = ""

    @property
    def registry_domain(self) -> str:
        """Default Artifact Registry domain suffix for this universe."""
        return self.allowed_registry_domains[0]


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
    impersonate_service_account: str | None = None
    kubeconfig_isolated: bool = False
    registries: tuple[str, ...] = ()
    web_domain: str | None = None
