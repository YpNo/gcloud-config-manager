"""Shell completion, interactive profile picker, and .gcm-profile lookup."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

from gcloud_config_manager.errors import GcmError, StoreError
from gcloud_config_manager.models import ShellKind
from gcloud_config_manager.ports import CommandRunner, Prompter
from gcloud_config_manager.store import ProfileStore
from gcloud_config_manager.validation import read_no_symlink, validate_profile_name

_SUBCOMMANDS = (
    "env",
    "shell-init",
    "auth",
    "docker-auth",
    "create",
    "set",
    "show",
    "import",
    "remove",
    "status",
    "doctor",
    "exec",
    "completion",
    "pick",
    "prompt",
    "auto-switch",
)


def render_completion(shell: ShellKind) -> str:
    """Render dynamic completion script for ``zsh``, ``bash``, or ``fish``."""
    cmds = " ".join(_SUBCOMMANDS)
    if shell == ShellKind.ZSH:
        return (
            "#compdef gcm gsw gauth\n"
            "_gcm_profiles() {\n"
            "  local -a profiles\n"
            "  profiles=(${(f)\"$(command gcm status 2>/dev/null | awk 'NR>1 {print $1}')\"})\n"
            "  _describe 'profile' profiles\n"
            "}\n"
            "_gcm() {\n"
            "  local -a subcmds\n"
            f"  subcmds=({cmds})\n"
            '  if (( CURRENT == 2 )); then _describe "command" subcmds; '
            "else _gcm_profiles; fi\n"
            "}\n"
            "compdef _gcm gcm\n"
            "compdef _gcm_profiles gsw gauth\n"
        )
    if shell == ShellKind.BASH:
        return (
            "_gcm_profile_list() {\n"
            "  command gcm status 2>/dev/null | awk 'NR>1 {print $1}'\n"
            "}\n"
            "_gcm_complete() {\n"
            '  local cur="${COMP_WORDS[COMP_CWORD]}"\n'
            '  if [ "$COMP_CWORD" -eq 1 ]; then\n'
            f'    COMPREPLY=($(compgen -W "{cmds}" -- "$cur"))\n'
            "  else\n"
            '    COMPREPLY=($(compgen -W "$(_gcm_profile_list)" -- "$cur"))\n'
            "  fi\n"
            "}\n"
            "_gcm_profile_complete() {\n"
            '  local cur="${COMP_WORDS[COMP_CWORD]}"\n'
            '  COMPREPLY=($(compgen -W "$(_gcm_profile_list)" -- "$cur"))\n'
            "}\n"
            "complete -F _gcm_complete gcm\n"
            "complete -F _gcm_profile_complete gsw gauth\n"
        )
    return (
        "function __gcm_profiles\n"
        "    command gcm status 2>/dev/null | awk 'NR>1 {print $1}'\n"
        "end\n"
        f"complete -c gcm -f -n '__fish_use_subcommand' -a '{cmds}'\n"
        "complete -c gcm -f -n 'not __fish_use_subcommand' -a '(__gcm_profiles)'\n"
        "complete -c gsw -f -a '(__gcm_profiles)'\n"
        "complete -c gauth -f -a '(__gcm_profiles)'\n"
    )


def pick_profile(
    store: ProfileStore,
    runner: CommandRunner,
    prompter: Prompter,
    *,
    has_fzf: Callable[[], bool] | None = None,
) -> str:
    """Interactively select a profile using ``fzf`` if present, else a numbered menu."""
    profiles = sorted(store.load())
    if not profiles:
        raise StoreError("No profiles configured. Run 'gcm create' or 'gcm import'.")

    use_fzf = has_fzf() if has_fzf is not None else (shutil.which("fzf") is not None)
    if use_fzf:
        res = runner.run(
            ["fzf", "--prompt=gcm> ", "--height=40%", "--reverse"],
            input="\n".join(profiles) + "\n",
            timeout=None,
            capture_output=True,
        )
        selected = res.stdout.strip()
        if res.returncode != 0 or not selected:
            raise GcmError("Profile selection cancelled")
        return validate_profile_name(selected)

    idx = prompter.choose("Select gcloud profile:", profiles, default_index=0)
    return profiles[idx]


def read_dir_profile(start_dir: Path, *, home_dir: Path | None = None) -> str | None:
    """Walk upward from ``start_dir`` to ``home_dir`` looking for ``.gcm-profile``."""
    stop_dir = (home_dir or Path.home()).resolve()
    current = start_dir.resolve()
    while True:
        candidate = current / ".gcm-profile"
        if candidate.exists() or candidate.is_symlink():
            raw = read_no_symlink(candidate, max_bytes=64).strip()
            return validate_profile_name(raw)
        if current == stop_dir or current.parent == current:
            break
        if not current.is_relative_to(stop_dir) and home_dir is not None:
            break
        current = current.parent
    return None
