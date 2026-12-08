"""One-shot isolated command execution (`gcm exec`)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from gcloud_config_manager.errors import ValidationError
from gcloud_config_manager.gcloud import scrubbed_gcloud_env
from gcloud_config_manager.ports import CommandRunner
from gcloud_config_manager.store import ProfileStore


def exec_in_profile(
    store: ProfileStore,
    runner: CommandRunner,
    profile_name: str,
    command: Sequence[str],
    *,
    base_env: Mapping[str, str] | None = None,
) -> int:
    """Execute ``command`` in a scrubbed, profile-isolated child environment."""
    argv = list(command)
    if argv and argv[0] == "--":
        argv = argv[1:]
    if not argv:
        raise ValidationError("No command specified after profile name")

    profile = store.get(profile_name)
    adc_file = store.adc_file_for(profile.name)
    extra: dict[str, str] = {
        "CLOUDSDK_ACTIVE_CONFIG_NAME": profile.gcloud_config,
        "GOOGLE_APPLICATION_CREDENTIALS": str(adc_file),
        "GCM_PROFILE": profile.name,
    }
    if profile.universe_domain != "googleapis.com":
        extra["GOOGLE_CLOUD_UNIVERSE_DOMAIN"] = profile.universe_domain
    if profile.billing_project:
        extra["GOOGLE_BILLING_PROJECT"] = profile.billing_project
        if profile.user_project_override:
            extra["USER_PROJECT_OVERRIDE"] = "true"
    if profile.impersonate_service_account:
        extra["CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT"] = profile.impersonate_service_account
    if profile.kubeconfig_isolated:
        extra["KUBECONFIG"] = str(store.kubeconfig_file_for(profile.name))
    reg_file = store.registry_auth_file_for(profile.name)
    if reg_file.is_file() and not reg_file.is_symlink():
        extra["REGISTRY_AUTH_FILE"] = str(reg_file)

    env = scrubbed_gcloud_env(base_env=base_env, extra=extra)
    res = runner.run(argv, env=env, timeout=None, capture_output=False)
    return res.returncode
