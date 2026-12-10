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
    *,
    kubeconfig_file: Path | None = None,
    registry_auth_file: Path | None = None,
) -> tuple[dict[str, str | None], list[str]]:
    """Compute fail-closed environment variables and warnings for ``profile``."""
    validate_profile(profile)
    warnings: list[str] = []
    if not adc_file.is_file():
        warnings.append(
            f"ADC file missing at {adc_file}; run 'gauth {profile.name}' to authenticate."
        )

    reg_val: str | None = None
    if (
        registry_auth_file is not None
        and registry_auth_file.is_file()
        and not registry_auth_file.is_symlink()
    ):
        reg_val = str(registry_auth_file)
    elif profile.registries:
        warnings.append(
            f"Registry auth missing for {profile.name!r}; "
            f"run 'gcm docker-auth {profile.name}' to authenticate."
        )

    universe_val = None if profile.universe_domain == "googleapis.com" else profile.universe_domain
    billing_val = profile.billing_project if profile.billing_project else None
    override_val = "true" if (profile.user_project_override and billing_val) else None
    kc_val = str(kubeconfig_file) if (profile.kubeconfig_isolated and kubeconfig_file) else None

    env_map: dict[str, str | None] = {
        "CLOUDSDK_ACTIVE_CONFIG_NAME": profile.gcloud_config,
        "GOOGLE_APPLICATION_CREDENTIALS": str(adc_file),
        "GOOGLE_CLOUD_UNIVERSE_DOMAIN": universe_val,
        "CLOUDSDK_CORE_UNIVERSE_DOMAIN": None,
        "GOOGLE_BILLING_PROJECT": billing_val,
        "USER_PROJECT_OVERRIDE": override_val,
        "CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT": profile.impersonate_service_account,
        "KUBECONFIG": kc_val,
        "REGISTRY_AUTH_FILE": reg_val,
        "GCM_PROFILE": profile.name,
    }
    return env_map, warnings


def render_env(
    profile: Profile,
    adc_file: Path,
    shell: ShellKind,
    *,
    kubeconfig_file: Path | None = None,
    registry_auth_file: Path | None = None,
) -> tuple[str, list[str]]:
    """Render shell statements to activate ``profile`` in the current shell."""
    env_map, warnings = build_profile_env(
        profile, adc_file, kubeconfig_file=kubeconfig_file, registry_auth_file=registry_auth_file
    )
    lines = [format_env_export(key, value, shell) for key, value in env_map.items()]
    return "\n".join(lines) + "\n", warnings


def _render_fish_init(quoted_bin: str, *, auto_switch: bool) -> str:
    hook = ""
    if auto_switch:
        hook = (
            f"\nfunction _gcm_auto_switch --on-variable PWD\n"
            f"    set -l out (command {quoted_bin} auto-switch --shell fish 2>/dev/null)\n"
            f'    if test $status -eq 0; and test -n "$out"\n'
            f"        printf '%s\\n' $out | source\n"
            f"    end\n"
            f"end\n"
        )
    return (
        f"function gsw\n"
        f"    set -l target $argv\n"
        f"    if test (count $argv) -eq 0\n"
        f"        set target (command {quoted_bin} pick)\n"
        f"        or return $status\n"
        f"    end\n"
        f"    set -l out (command {quoted_bin} env --shell fish $target)\n"
        f"    or return $status\n"
        f"    printf '%s\\n' $out | source\n"
        f"end\n\n"
        f"function gauth\n"
        f"    command {quoted_bin} auth $argv\n"
        f"    or return $status\n"
        f"    if contains -- -h $argv; or contains -- --help $argv\n"
        f"        return 0\n"
        f"    end\n"
        f"    if test (count $argv) -ge 1; and not string match -q -- '-*' $argv[1]\n"
        f"        set -l out (command {quoted_bin} env --shell fish -- $argv[1])\n"
        f"        or return $status\n"
        f"        printf '%s\\n' $out | source\n"
        f"    else if contains -- --all $argv; and set -q GCM_PROFILE; "
        f'and test -n "$GCM_PROFILE"\n'
        f"        set -l out (command {quoted_bin} env --shell fish -- "
        f'"$GCM_PROFILE" 2>/dev/null)\n'
        f"        and printf '%s\\n' $out | source\n"
        f"        return 0\n"
        f"    end\n"
        f"end\n\n"
        f"function gcm_prompt_info\n"
        f'    if set -q GCM_PROFILE; and test -n "$GCM_PROFILE"\n'
        f'        command {quoted_bin} prompt "$GCM_PROFILE" 2>/dev/null\n'
        f"        or printf '[gcm:%s]' \"$GCM_PROFILE\"\n"
        f"    end\n"
        f"end\n"
        f"{hook}"
    )


def _render_posix_auto_switch(quoted_bin: str, shell: ShellKind) -> str:
    flag = shell.value
    if shell == ShellKind.ZSH:
        return (
            f"\nfunction _gcm_auto_switch {{\n"
            f"  local out\n"
            f'  out="$(command {quoted_bin} auto-switch --shell zsh 2>/dev/null)" || return 0\n'
            f'  [ -n "$out" ] && eval "$out"\n'
            f"}}\n"
            f"typeset -ag chpwd_functions\n"
            f"chpwd_functions=(${{chpwd_functions:#_gcm_auto_switch}} _gcm_auto_switch)\n"
        )
    return (
        f'\n_GCM_LAST_DIR=""\n'
        f"function _gcm_auto_switch {{\n"
        f'  if [ "$PWD" != "$_GCM_LAST_DIR" ]; then\n'
        f'    _GCM_LAST_DIR="$PWD"\n'
        f"    local out\n"
        f'    out="$(command {quoted_bin} auto-switch --shell {flag} 2>/dev/null)" || return 0\n'
        f'    [ -n "$out" ] && eval "$out"\n'
        f"  fi\n"
        f"}}\n"
        f'PROMPT_COMMAND="_gcm_auto_switch${{PROMPT_COMMAND:+;$PROMPT_COMMAND}}"\n'
    )


def render_shell_init(
    shell: ShellKind,
    gcm_bin: str = "gcm",
    *,
    auto_switch: bool = False,
) -> str:
    """Render shell helper functions (``gsw``, ``gauth``, ``gcm_prompt_info``)."""
    if shell == ShellKind.FISH:
        return _render_fish_init(quote_fish(gcm_bin), auto_switch=auto_switch)

    quoted_bin = quote_posix(gcm_bin)
    shell_flag = shell.value
    hook = _render_posix_auto_switch(quoted_bin, shell) if auto_switch else ""
    return (
        f"unalias gcm gsw gauth 2>/dev/null || true\n\n"
        f"function gsw {{\n"
        f"  local out target\n"
        f'  if [ "$#" -eq 0 ]; then\n'
        f'    target="$(command {quoted_bin} pick)" || return $?\n'
        f'    out="$(command {quoted_bin} env --shell {shell_flag} "$target")" || return $?\n'
        f"  else\n"
        f'    out="$(command {quoted_bin} env --shell {shell_flag} "$@")" || return $?\n'
        f"  fi\n"
        f'  eval "$out"\n'
        f"}}\n\n"
        f"function gauth {{\n"
        f'  command {quoted_bin} auth "$@" || return $?\n'
        f"  local out has_all=0 arg\n"
        f'  for arg in "$@"; do\n'
        f'    case "$arg" in\n'
        f"      -h|--help) return 0 ;;\n"
        f"      --all) has_all=1 ;;\n"
        f"    esac\n"
        f"  done\n"
        f'  if [ "$#" -ge 1 ] && [ "${{1#-}}" = "$1" ]; then\n'
        f'    out="$(command {quoted_bin} env --shell {shell_flag} -- "$1")" || return $?\n'
        f'    eval "$out"\n'
        f"    return 0\n"
        f"  fi\n"
        f'  if [ "$has_all" -eq 1 ] && [ -n "${{GCM_PROFILE:-}}" ]; then\n'
        f'    out="$(command {quoted_bin} env --shell {shell_flag} -- "$GCM_PROFILE" 2>/dev/null)" '
        f'&& eval "$out" || true\n'
        f"  fi\n"
        f"}}\n\n"
        f"function gcm_prompt_info {{\n"
        f'  if [ -n "${{GCM_PROFILE:-}}" ]; then\n'
        f'    command {quoted_bin} prompt "$GCM_PROFILE" 2>/dev/null \\\n'
        f'      || printf "[gcm:%s]" "$GCM_PROFILE"\n'
        f"  fi\n"
        f"}}\n"
        f"{hook}"
    )
