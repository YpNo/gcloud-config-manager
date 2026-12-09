"""Unit tests for errors, domain models, and universe presets."""

from dataclasses import FrozenInstanceError
from importlib import metadata

import pytest

import gcloud_config_manager
from gcloud_config_manager.errors import (
    AuthError,
    GcloudError,
    GcmError,
    StoreError,
    ValidationError,
    WifConfigError,
)
from gcloud_config_manager.models import (
    AuthMode,
    Profile,
    ShellKind,
    UniversePreset,
)
from gcloud_config_manager.universes import (
    UNIVERSE_PRESETS,
    find_preset_by_domain,
    get_preset,
)


@pytest.mark.parametrize(
    "exc_cls",
    [ValidationError, StoreError, GcloudError, WifConfigError, AuthError],
)
def test_errors_subclass_inherit_from_gcm_error(exc_cls: type[GcmError]) -> None:
    """Every package exception inherits from GcmError."""
    err = exc_cls("boom")
    assert isinstance(err, GcmError), f"{exc_cls.__name__} must inherit from GcmError"
    assert str(err) == "boom"


def test_auth_mode_values_match_expected_strings() -> None:
    """AuthMode exposes classic and wif string values."""
    assert AuthMode.CLASSIC.value == "classic"
    assert AuthMode.WIF.value == "wif"
    assert str(AuthMode.CLASSIC) == "classic"
    assert list(AuthMode) == [AuthMode.CLASSIC, AuthMode.WIF]


def test_shell_kind_values_match_expected_strings() -> None:
    """ShellKind exposes zsh, bash, and fish string values."""
    assert ShellKind.ZSH.value == "zsh"
    assert ShellKind.BASH.value == "bash"
    assert ShellKind.FISH.value == "fish"
    assert str(ShellKind.ZSH) == "zsh"
    assert list(ShellKind) == [ShellKind.ZSH, ShellKind.BASH, ShellKind.FISH]


def test_profile_is_frozen_and_preserves_fields(sample_wif_profile: Profile) -> None:
    """Profile instances are immutable and store all configured attributes."""
    assert sample_wif_profile.name == "s3ns-prod"
    assert sample_wif_profile.auth_mode is AuthMode.WIF
    assert sample_wif_profile.user_project_override is True
    with pytest.raises(FrozenInstanceError):
        sample_wif_profile.name = "other"  # type: ignore[misc]


def test_profile_defaults_for_optional_fields(sample_classic_profile: Profile) -> None:
    """Optional Profile fields default cleanly without shared mutable state."""
    assert sample_classic_profile.quota_project is None
    assert sample_classic_profile.billing_project is None
    assert sample_classic_profile.user_project_override is False
    assert sample_classic_profile.zone is None
    assert sample_classic_profile.wif_login_config is None
    assert sample_classic_profile.account is None


@pytest.mark.parametrize(
    ("name", "universe_domain", "project_prefix", "web_domain", "requires_wif"),
    [
        ("gcp", "googleapis.com", "", "cloud.google.com", False),
        ("s3ns", "s3nsapis.fr", "s3ns", "s3nscloud.fr", True),
        ("s3ns-qual", "qs3nsapis.fr", "q-s3ns", "qs3nscloud.fr", True),
        ("gcd-berlin", "apis-berlin-build0.goog", "eu0", "berlin-build0.goog", True),
    ],
)
def test_universe_presets_match_explicit_definitions(
    name: str,
    universe_domain: str,
    project_prefix: str,
    web_domain: str,
    requires_wif: bool,
) -> None:
    """Built-in universe presets match explicit domain, prefix, and WIF metadata."""
    preset = get_preset(name)
    assert isinstance(preset, UniversePreset)
    assert preset.name == name
    assert preset.universe_domain == universe_domain
    assert preset.project_prefix == project_prefix
    assert preset.web_domain == web_domain
    assert preset.requires_wif is requires_wif


def test_universe_presets_keep_prefix_and_domain_independent() -> None:
    """Project prefix and universe domain are never derived from each other."""
    s3ns = get_preset("s3ns")
    s3ns_qual = get_preset("s3ns-qual")
    gcd_berlin = get_preset("gcd-berlin")

    assert s3ns.project_prefix == "s3ns"
    assert s3ns_qual.project_prefix == "q-s3ns"
    assert s3ns.universe_domain != s3ns_qual.universe_domain
    assert gcd_berlin.project_prefix == "eu0"
    assert "eu0" not in gcd_berlin.universe_domain
    assert len(UNIVERSE_PRESETS) == 4


def test_get_preset_unknown_name_raises_validation_error() -> None:
    """get_preset raises ValidationError for an unknown preset name."""
    with pytest.raises(ValidationError, match="unknown-universe"):
        get_preset("unknown-universe")


def test_find_preset_by_domain_returns_preset_or_none() -> None:
    """find_preset_by_domain resolves known domains and returns None for custom ones."""
    found = find_preset_by_domain("s3nsapis.fr")
    assert found is not None
    assert found.name == "s3ns"
    assert find_preset_by_domain("custom.example.goog") is None


def test_universe_presets_expose_explicit_registry_domains() -> None:
    """Each preset defines explicit allowed_registry_domains and default registry_domain."""
    assert get_preset("gcp").allowed_registry_domains == ("pkg.dev",)
    assert get_preset("gcp").registry_domain == "pkg.dev"
    assert get_preset("s3ns").allowed_registry_domains == ("s3nsregistry.fr",)
    assert get_preset("s3ns-qual").allowed_registry_domains == (
        "qs3nsregistry.fr",
        "s3nsregistry.fr",
    )
    assert get_preset("s3ns-qual").registry_domain == "qs3nsregistry.fr"
    assert get_preset("gcd-berlin").allowed_registry_domains == ("pkg-berlin-build0.goog",)


def test_package_version_matches_installed_metadata() -> None:
    """Package __version__ dynamically reflects installed package metadata (0.4.0)."""
    assert gcloud_config_manager.__version__ == metadata.version("gcloud-config-manager")
    assert gcloud_config_manager.__version__ == "0.4.0"


def test_package_version_falls_back_when_package_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_resolve_version returns 0.0.0+unknown when distribution metadata is missing."""

    def _raise_not_found(_name: str) -> str:
        raise metadata.PackageNotFoundError("gcloud-config-manager")

    monkeypatch.setattr(gcloud_config_manager, "version", _raise_not_found)
    assert gcloud_config_manager._resolve_version() == "0.0.0+unknown"
