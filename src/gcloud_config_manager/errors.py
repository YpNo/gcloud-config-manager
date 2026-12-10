"""Exception hierarchy for gcloud-config-manager."""


class GcmError(Exception):
    """Base exception for all gcloud-config-manager errors."""


class ValidationError(GcmError):
    """Raised when user input, profile fields, or presets fail validation."""


class StoreError(GcmError):
    """Raised when reading or writing local profile or state storage fails."""


class GcloudError(GcmError):
    """Raised when invoking or parsing output from the gcloud CLI fails."""


class WifConfigError(GcmError):
    """Raised when a Workforce Identity Federation login config is invalid or unsafe."""


class AuthError(GcmError):
    """Raised when authentication or token inspection fails."""
