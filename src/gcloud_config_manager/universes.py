"""Explicit Google Cloud universe presets.

Universe domains, project prefixes, and web domains are defined explicitly
and never derived from one another.
"""

from collections.abc import Mapping
from types import MappingProxyType

from gcloud_config_manager.errors import ValidationError
from gcloud_config_manager.models import UniversePreset

_PRESETS: dict[str, UniversePreset] = {
    "gcp": UniversePreset(
        name="gcp",
        universe_domain="googleapis.com",
        project_prefix="",
        web_domain="cloud.google.com",
        requires_wif=False,
        allowed_registry_domains=("pkg.dev",),
        description="Public Google Cloud",
    ),
    "s3ns": UniversePreset(
        name="s3ns",
        universe_domain="s3nsapis.fr",
        project_prefix="s3ns",
        web_domain="s3nscloud.fr",
        requires_wif=True,
        allowed_registry_domains=("s3nsregistry.fr",),
        description="S3NS Cloud de Confiance (France)",
    ),
    "s3ns-qual": UniversePreset(
        name="s3ns-qual",
        universe_domain="qs3nsapis.fr",
        project_prefix="q-s3ns",
        web_domain="qs3nscloud.fr",
        requires_wif=True,
        allowed_registry_domains=("qs3nsregistry.fr", "s3nsregistry.fr"),
        description="S3NS Qualification",
    ),
    "gcd-berlin": UniversePreset(
        name="gcd-berlin",
        universe_domain="apis-berlin-build0.goog",
        project_prefix="eu0",
        web_domain="berlin-build0.goog",
        requires_wif=True,
        allowed_registry_domains=("pkg-berlin-build0.goog",),
        description="Google Cloud Dedicated (Berlin)",
    ),
}

UNIVERSE_PRESETS: Mapping[str, UniversePreset] = MappingProxyType(_PRESETS)

_BY_DOMAIN: Mapping[str, UniversePreset] = MappingProxyType(
    {preset.universe_domain: preset for preset in _PRESETS.values()}
)


def get_preset(name: str) -> UniversePreset:
    """Return the built-in universe preset for ``name`` or raise ``ValidationError``."""
    preset = UNIVERSE_PRESETS.get(name)
    if preset is None:
        known = ", ".join(sorted(UNIVERSE_PRESETS))
        raise ValidationError(f"Unknown universe preset {name!r}; expected one of: {known}")
    return preset


def find_preset_by_domain(domain: str) -> UniversePreset | None:
    """Return the built-in universe preset matching ``domain``, or ``None``."""
    return _BY_DOMAIN.get(domain)
