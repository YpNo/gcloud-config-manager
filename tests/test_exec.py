"""Tests for isolated one-shot command execution (`gcm exec`)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from gcloud_config_manager.errors import ValidationError
from gcloud_config_manager.exec_runner import exec_in_profile
from gcloud_config_manager.models import AuthMode, Profile
from gcloud_config_manager.ports import CommandResult
from gcloud_config_manager.store import GcmPaths, ProfileStore


class RecordingRunner:
    def __init__(self, returncode: int = 0) -> None:
        self.calls: list[tuple[list[str], dict[str, str], float | None]] = []
        self._rc = returncode

    def run(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        timeout: float | None = 30.0,
        capture_output: bool = True,
        discard_stdout: bool = False,
        input: str | None = None,
    ) -> CommandResult:
        del capture_output, discard_stdout, input
        self.calls.append((list(argv), dict(env or {}), timeout))
        return CommandResult(returncode=self._rc)


def test_exec_in_profile_isolates_env_and_strips_leading_double_dash(tmp_path: Path) -> None:
    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))
    prod = Profile(
        name="prod",
        gcloud_config="s3ns-prod",
        universe_domain="s3nsapis.fr",
        project_prefix="s3ns",
        auth_mode=AuthMode.WIF,
        project="s3ns:prod",
        impersonate_service_account="tf@prod.s3ns.iam.gserviceaccount.com",
        kubeconfig_isolated=True,
    )
    dev = Profile(
        name="dev",
        gcloud_config="s3ns-dev",
        universe_domain="googleapis.com",
        project_prefix="",
        auth_mode=AuthMode.CLASSIC,
        kubeconfig_isolated=False,
    )
    store.upsert(prod)
    store.upsert(dev)

    runner = RecordingRunner(returncode=7)
    dirty_env = {
        "PATH": "/usr/bin",
        "CLOUDSDK_ACTIVE_CONFIG_NAME": "old",
        "GOOGLE_CLOUD_UNIVERSE_DOMAIN": "old.fr",
        "KUBECONFIG": str(tmp_path / "other.yaml"),
    }
    rc = exec_in_profile(
        store, runner, "prod", ["--", "terraform", "plan", "--help"], base_env=dirty_env
    )
    assert rc == 7
    argv, env, timeout = runner.calls[0]
    assert argv == ["terraform", "plan", "--help"]
    assert timeout is None
    assert env["CLOUDSDK_ACTIVE_CONFIG_NAME"] == "s3ns-prod"
    assert env["GOOGLE_CLOUD_UNIVERSE_DOMAIN"] == "s3nsapis.fr"
    assert (
        env["CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT"] == "tf@prod.s3ns.iam.gserviceaccount.com"
    )
    assert env["KUBECONFIG"] == str(store.kubeconfig_file_for("prod"))

    # Switching to dev (kubeconfig_isolated=False) must NOT inherit KUBECONFIG or universe domain
    runner.calls.clear()
    exec_in_profile(store, runner, "dev", ["kubectl", "get", "pods"], base_env=env)
    _, dev_env, _ = runner.calls[0]
    assert "KUBECONFIG" not in dev_env
    assert "GOOGLE_CLOUD_UNIVERSE_DOMAIN" not in dev_env
    assert "CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT" not in dev_env


def test_exec_in_profile_refuses_empty_command(tmp_path: Path) -> None:
    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))
    store.upsert(
        Profile(
            name="dev",
            gcloud_config="dev",
            universe_domain="googleapis.com",
            project_prefix="",
            auth_mode=AuthMode.CLASSIC,
        )
    )
    with pytest.raises(ValidationError):
        exec_in_profile(store, RecordingRunner(), "dev", ["--"])


def test_exec_in_profile_isolates_registry_auth_file(tmp_path: Path) -> None:
    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))
    prod = Profile(
        name="prod",
        gcloud_config="s3ns-prod",
        universe_domain="s3nsapis.fr",
        project_prefix="s3ns",
        auth_mode=AuthMode.WIF,
    )
    dev = Profile(
        name="dev",
        gcloud_config="s3ns-dev",
        universe_domain="googleapis.com",
        project_prefix="",
        auth_mode=AuthMode.CLASSIC,
    )
    store.upsert(prod)
    store.upsert(dev)

    reg_file = store.registry_auth_file_for("prod")
    reg_file.parent.mkdir(parents=True)
    reg_file.write_text('{"auths":{}}', encoding="utf-8")

    runner = RecordingRunner()
    exec_in_profile(store, runner, "prod", ["podman", "pull", "img"], base_env={"PATH": "/usr/bin"})
    prod_env = runner.calls[0][1]
    assert prod_env["REGISTRY_AUTH_FILE"] == str(reg_file)

    runner.calls.clear()
    exec_in_profile(store, runner, "dev", ["podman", "pull", "img"], base_env=prod_env)
    dev_env = runner.calls[0][1]
    assert "REGISTRY_AUTH_FILE" not in dev_env
