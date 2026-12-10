"""Tests for shell environment generation, fish/POSIX escaping, and fail-closed ADC."""

from __future__ import annotations

import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from gcloud_config_manager.errors import ValidationError
from gcloud_config_manager.models import AuthMode, Profile, ShellKind
from gcloud_config_manager.shell import (
    quote_fish,
    quote_posix,
    render_env,
    render_shell_init,
)


def _s3ns_profile() -> Profile:
    return Profile(
        name="org-a",
        gcloud_config="s3ns-org-a",
        universe_domain="s3nsapis.fr",
        project_prefix="s3ns",
        auth_mode=AuthMode.WIF,
        project="s3ns:org-a-tools",
        quota_project="s3ns:org-a-tools",
        billing_project="s3ns:org-a-tools",
        user_project_override=True,
    )


def _gcp_profile() -> Profile:
    return Profile(
        name="dev",
        gcloud_config="gcm-dev",
        universe_domain="googleapis.com",
        project_prefix="",
        auth_mode=AuthMode.CLASSIC,
        project="my-gcp-project-01",
    )


def test_render_env_s3ns_posix_and_fail_closed_warning(tmp_path: Path) -> None:
    adc_file = tmp_path / "adc-profiles" / "org-a" / "application_default_credentials.json"
    script, warnings = render_env(_s3ns_profile(), adc_file, ShellKind.ZSH)

    assert "export CLOUDSDK_ACTIVE_CONFIG_NAME=s3ns-org-a" in script
    assert f"export GOOGLE_APPLICATION_CREDENTIALS={quote_posix(str(adc_file))}" in script
    assert "export GOOGLE_CLOUD_UNIVERSE_DOMAIN=s3nsapis.fr" in script
    assert "unset CLOUDSDK_CORE_UNIVERSE_DOMAIN" in script
    assert "export GOOGLE_BILLING_PROJECT=s3ns:org-a-tools" in script
    assert "export USER_PROJECT_OVERRIDE=true" in script
    assert "export GCM_PROFILE=org-a" in script
    assert len(warnings) == 1
    assert "gauth org-a" in warnings[0]


def test_render_env_public_gcp_unsets_universe_and_billing(tmp_path: Path) -> None:
    adc_file = tmp_path / "application_default_credentials.json"
    adc_file.write_text("{}", encoding="utf-8")

    script, warnings = render_env(_gcp_profile(), adc_file, ShellKind.BASH)
    assert warnings == []
    assert "unset GOOGLE_CLOUD_UNIVERSE_DOMAIN" in script
    assert "unset CLOUDSDK_CORE_UNIVERSE_DOMAIN" in script
    assert "unset GOOGLE_BILLING_PROJECT" in script
    assert "unset USER_PROJECT_OVERRIDE" in script
    assert f"export GOOGLE_APPLICATION_CREDENTIALS={quote_posix(str(adc_file))}" in script


def test_render_env_fish_syntax(tmp_path: Path) -> None:
    adc_file = tmp_path / "my dir" / "application_default_credentials.json"
    adc_file.parent.mkdir()
    adc_file.write_text("{}", encoding="utf-8")

    script, _ = render_env(_s3ns_profile(), adc_file, ShellKind.FISH)
    assert "set -gx CLOUDSDK_ACTIVE_CONFIG_NAME 's3ns-org-a'" in script
    assert "set -e CLOUDSDK_CORE_UNIVERSE_DOMAIN" in script
    assert "export " not in script


def test_quote_fish_escapes_backslashes_and_single_quotes_hostile() -> None:
    payload = r"a\' ; id ; echo '"
    escaped = quote_fish(payload)
    assert escaped == r"'a\\\' ; id ; echo \''"


@pytest.mark.parametrize("bad", ["a\nb", "a\x00b", "a\rb"])
def test_quote_rejects_control_chars_hostile(bad: str) -> None:
    with pytest.raises(ValidationError):
        quote_posix(bad)
    with pytest.raises(ValidationError):
        quote_fish(bad)


def test_render_shell_init_all_shells() -> None:
    zsh_init = render_shell_init(ShellKind.ZSH)
    assert "unalias gcm gsw gauth 2>/dev/null || true" in zsh_init
    assert "function gsw {" in zsh_init
    assert "function gauth {" in zsh_init
    assert "function gcm_prompt_info {" in zsh_init

    fish_init = render_shell_init(ShellKind.FISH)
    assert "function gsw" in fish_init
    assert "| source" in fish_init

    with pytest.raises(ValidationError):
        render_shell_init(ShellKind.ZSH, gcm_bin="gcm\nid")


def test_render_env_impersonate_and_kubeconfig(tmp_path: Path) -> None:
    adc_file = tmp_path / "adc.json"
    adc_file.write_text("{}", encoding="utf-8")
    kc_file = tmp_path / "kubeconfigs" / "org-a.yaml"
    p = Profile(
        name="org-a",
        gcloud_config="s3ns-org-a",
        universe_domain="s3nsapis.fr",
        project_prefix="s3ns",
        auth_mode=AuthMode.WIF,
        impersonate_service_account="tf@org-a.s3ns.iam.gserviceaccount.com",
        kubeconfig_isolated=True,
    )
    script, _ = render_env(p, adc_file, ShellKind.ZSH, kubeconfig_file=kc_file)
    assert (
        "export CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT=tf@org-a.s3ns.iam.gserviceaccount.com"
        in script
    )
    assert f"export KUBECONFIG={quote_posix(str(kc_file))}" in script

    # Profile without impersonation or isolated kubeconfig explicitly unsets both
    script2, _ = render_env(_gcp_profile(), adc_file, ShellKind.BASH)
    assert "unset CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT" in script2
    assert "unset KUBECONFIG" in script2


def test_render_shell_init_auto_switch_and_picker() -> None:
    zsh_default = render_shell_init(ShellKind.ZSH)
    assert "gcm pick" in zsh_default
    assert "auto-switch" not in zsh_default
    assert '[ -n "${GCM_PROFILE:-}" ]' in zsh_default

    zsh_auto = render_shell_init(ShellKind.ZSH, auto_switch=True)
    assert "chpwd_functions" in zsh_auto
    assert "auto-switch" in zsh_auto

    bash_auto = render_shell_init(ShellKind.BASH, auto_switch=True)
    assert "_GCM_LAST_DIR" in bash_auto
    assert "PROMPT_COMMAND" in bash_auto

    fish_auto = render_shell_init(ShellKind.FISH, auto_switch=True)
    assert "--on-variable PWD" in fish_auto


def test_render_env_registry_auth_file_present_absent_and_warning(tmp_path: Path) -> None:
    adc_file = tmp_path / "adc.json"
    adc_file.write_text("{}", encoding="utf-8")
    reg_file = tmp_path / "registry-auth" / "org-a.json"
    p = Profile(
        name="org-a",
        gcloud_config="s3ns-org-a",
        universe_domain="s3nsapis.fr",
        project_prefix="s3ns",
        auth_mode=AuthMode.WIF,
        registries=("u-france-east1-docker.s3nsregistry.fr",),
    )

    # Absent auth file -> unset REGISTRY_AUTH_FILE + stderr hint because registries is configured
    script_absent, warnings_absent = render_env(
        p, adc_file, ShellKind.ZSH, registry_auth_file=reg_file
    )
    assert "unset REGISTRY_AUTH_FILE" in script_absent
    assert any("gcm docker-auth org-a" in w for w in warnings_absent)

    # Present regular auth file -> export REGISTRY_AUTH_FILE
    reg_file.parent.mkdir(parents=True)
    reg_file.write_text('{"auths":{}}', encoding="utf-8")
    script_present, warnings_present = render_env(
        p, adc_file, ShellKind.ZSH, registry_auth_file=reg_file
    )
    assert f"export REGISTRY_AUTH_FILE={quote_posix(str(reg_file))}" in script_present
    assert warnings_present == []


def test_render_shell_init_gauth_all_refreshes_active_profile_and_guards_help(
    tmp_path: Path,
) -> None:
    zsh_init = render_shell_init(ShellKind.ZSH)
    fish_init = render_shell_init(ShellKind.FISH)

    assert '-- "$GCM_PROFILE"' in zsh_init
    assert "contains -- -h $argv; or contains -- --help $argv" in fish_init
    assert "contains -- --all $argv" in fish_init
    assert '-- "$GCM_PROFILE"' in fish_init

    # Execute generated bash and zsh gauth functions with a stub gcm binary
    log_file = tmp_path / "calls.log"
    expected_auth = tmp_path / "org-a.json"
    stub = tmp_path / "gcm-stub"
    stub.write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" >> "{log_file}"\n'
        'if [ "$1" = "env" ]; then\n'
        "  shift 3\n"
        '  if [ "$1" = "--" ]; then shift; fi\n'
        '  case "$1" in -*|deleted) exit 2 ;; esac\n'
        f'  printf "export REGISTRY_AUTH_FILE={tmp_path}/%s.json\\n" "$1"\n'
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    stub.chmod(stat.S_IRWXU)

    for shell_kind in (ShellKind.BASH, ShellKind.ZSH):
        shell_bin = shutil.which(shell_kind.value)
        if shell_bin is None:
            continue
        init_script = render_shell_init(shell_kind, gcm_bin=str(stub))

        # 1. gauth --all with GCM_PROFILE=org-a refreshes REGISTRY_AUTH_FILE and exits 0
        script_all = (
            f"{init_script}\n"
            "export GCM_PROFILE=org-a\n"
            "gauth --all --docker\n"
            "rc=$?\n"
            'printf "%s|%s" "$rc" "$REGISTRY_AUTH_FILE"'
        )
        run_all = subprocess.run(  # noqa: S603
            [shell_bin, "-c", script_all], capture_output=True, text=True, check=True
        )
        assert run_all.stdout == f"0|{expected_auth}"

        # 2. gauth --help, gauth org-a --help, gauth --force other must NOT call gcm env
        log_file.write_text("", encoding="utf-8")
        subprocess.run(  # noqa: S603
            [
                shell_bin,
                "-c",
                f"{init_script}\nexport GCM_PROFILE=org-a\n"
                "gauth --help\ngauth org-a --help\ngauth --force other\n",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        logged = log_file.read_text(encoding="utf-8").splitlines()
        assert logged == ["auth --help", "auth org-a --help", "auth --force other"]

        # 3. Stale or crafted GCM_PROFILE exits 0 on gauth --all without exporting
        for bad_profile in ("deleted", "--global"):
            script_bad = (
                f"{init_script}\n"
                f"export GCM_PROFILE={bad_profile}\n"
                "gauth --all\n"
                "rc=$?\n"
                'printf "%s|%s" "$rc" "${REGISTRY_AUTH_FILE:-}"'
            )
            run_bad = subprocess.run(  # noqa: S603
                [shell_bin, "-c", script_bad], capture_output=True, text=True, check=True
            )
            assert run_bad.stdout == "0|"
