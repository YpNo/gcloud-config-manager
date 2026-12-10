"""Google Cloud SDK multi-account and multi-organization configuration manager."""

from importlib.metadata import PackageNotFoundError, version

__all__ = ["__version__"]


def _resolve_version() -> str:
    try:
        return version("gcloud-config-manager")
    except PackageNotFoundError:
        return "0.0.0+unknown"


__version__: str = _resolve_version()
