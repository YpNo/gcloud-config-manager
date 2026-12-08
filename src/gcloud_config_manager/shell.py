"""Shell environment export generation and shell hook templates."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

from gcloud_config_manager.errors import ValidationError
from gcloud_config_manager.models import Profile, ShellKind
from gcloud_config_manager.validation import reject_control_chars, validate_profile

_ENV_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")


def quote_posix(value: str) -> str:
    """Escape a value safely for POSIX shells (``zsh``/``bash``)."""
    reject_control_chars(value, "shell value")
    return shlex.quote(value)


def quote_fish(value: str) -> str:
    """Escape a value safely for ``fish`` single-quoted strings."""
    reject_control_chars(value, "shell value")
    escaped = value.replace("\\", "\\\\").replace("'", "\\'")
    return f"'{escaped}'"


def format_env_export(key: str, value: str | None, shell: ShellKind) -> str:
    """Format one environment assignment or unset statement for ``shell``."""
    if not _ENV_KEY_RE.fullmatch(key):
        raise ValidationError(f"Invalid environment variable name: {key!r}")
    if shell == ShellKind.FISH:
        if value is None:
            return f"set -e {key}"
        return f"set -gx {key} {quote_fish(value)}"
    if value is None:
        return f"unset {key}"
    return f"export {key}={quote_posix(value)}"


def build_profile_env(
    profile: Profile,
    adc_file: Path,
) -> tuple[dict[str, str | None], list[str]]:
    """Compute fail-closed environment variables and warnings for ``profile``."""
    validate_profile(profile)
    warnings: list[str] = []
    if not adc_file.is_file():
        warnings.append(
            f"ADC file missing at {adc_file}; run 'gauth {profile.name}' to authenticate."
        )

    universe_val = None if profile.universe_domain == "googleapis.com" else profile.universe_domain
    billing_val = profile.billing_project if profile.billing_project else None
    override_val = "true" if (profile.user_project_override and billing_val) else None

    env_map: dict[str, str | None] = {
        "CLOUDSDK_ACTIVE_CONFIG_NAME": profile.gcloud_config,
        "GOOGLE_APPLICATION_CREDENTIALS": str(adc_file),
        "GOOGLE_CLOUD_UNIVERSE_DOMAIN": universe_val,
        "CLOUDSDK_CORE_UNIVERSE_DOMAIN": None,
        "GOOGLE_BILLING_PROJECT": billing_val,
        "USER_PROJECT_OVERRIDE": override_val,
        "GCM_PROFILE": profile.name,
    }
    return env_map, warnings


def render_env(
    profile: Profile,
    adc_file: Path,
    shell: ShellKind,
) -> tuple[str, list[str]]:
    """Render shell statements to activate ``profile`` in the current shell."""
    env_map, warnings = build_profile_env(profile, adc_file)
    lines = [format_env_export(key, value, shell) for key, value in env_map.items()]
    return "\n".join(lines) + "\n", warnings


def render_shell_init(shell: ShellKind, gcm_bin: str = "gcm") -> str:
    """Render shell helper functions (``gsw``, ``gauth``, ``gcm_prompt_info``)."""
    if shell == ShellKind.FISH:
        quoted_bin = quote_fish(gcm_bin)
        return (
            f"function gsw\n"
            f"    set -l out (command {quoted_bin} env --shell fish $argv)\n"
            f"    or return $status\n"
            f"    printf '%s\\n' $out | source\n"
            f"end\n\n"
            f"function gauth\n"
            f"    command {quoted_bin} auth $argv\n"
            f"    or return $status\n"
            f"    if test (count $argv) -ge 1; and not string match -q -- '-*' $argv[1]\n"
            f"        gsw $argv[1]\n"
            f"    end\n"
            f"end\n\n"
            f"function gcm_prompt_info\n"
            f'    if set -q GCM_PROFILE; and test -n "$GCM_PROFILE"\n'
            f"        printf '[gcm:%s]' \"$GCM_PROFILE\"\n"
            f"    end\n"
            f"end\n"
        )

    quoted_bin = quote_posix(gcm_bin)
    shell_flag = shell.value
    return (
        f"unalias gcm gsw gauth 2>/dev/null || true\n\n"
        f"function gsw {{\n"
        f"  local out\n"
        f'  out="$(command {quoted_bin} env --shell {shell_flag} "$@")" || return $?\n'
        f'  eval "$out"\n'
        f"}}\n\n"
        f"function gauth {{\n"
        f'  command {quoted_bin} auth "$@" || return $?\n'
        f'  if [ "$#" -ge 1 ] && [ "${{1#-}}" = "$1" ]; then\n'
        f'    gsw "$1"\n'
        f"  fi\n"
        f"}}\n\n"
        f"function gcm_prompt_info {{\n"
        f'  if [ -n "${{GCM_PROFILE:-}}" ]; then\n'
        f'    printf "[gcm:%s]" "$GCM_PROFILE"\n'
        f"  fi\n"
        f"}}\n"
    )
