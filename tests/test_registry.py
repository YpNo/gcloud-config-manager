"""Tests for Artifact Registry authentication (Podman & Docker, GCP & Sovereign)."""

from __future__ import annotations

import os
import stat
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from gcloud_config_manager.errors import AuthError, GcloudError, ValidationError
from gcloud_config_manager.models import AuthMode, ContainerEngine, Profile
from gcloud_config_manager.ports import CommandResult
from gcloud_config_manager.registry import (
    authenticate_registry,
    detect_container_engine,
    resolve_registries,
)
from gcloud_config_manager.store import GcmPaths, ProfileStore


class FakeRegistryRunner:
    def __init__(
        self,
        responses: list[CommandResult] | None = None,
        *,
        create_authfile: bool = True,
        raise_on_docker_version: bool = False,
    ) -> None:
        self.calls: list[tuple[list[str], dict[str, str], str | None]] = []
        self._responses = list(responses or [])
        self._create_authfile = create_authfile
        self._raise_on_docker_version = raise_on_docker_version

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
        del timeout, capture_output, discard_stdout
        cmd = list(argv)
        self.calls.append((cmd, dict(env or {}), input))
        if self._raise_on_docker_version and cmd == ["docker", "--version"]:
            raise GcloudError("docker not found")
        if self._create_authfile and cmd[:2] == ["podman", "login"] and "--authfile" in cmd:
            auth_path = Path(cmd[cmd.index("--authfile") + 1])
            auth_path.write_text('{"auths":{}}', encoding="utf-8")
            os.chmod(auth_path, 0o644)  # simulate permissive umask to verify 0600 enforcement
        if self._responses:
            return self._responses.pop(0)
        return CommandResult(returncode=0, stdout="", stderr="")


def _s3ns_profile() -> Profile:
    return Profile(
        name="org-a",
        gcloud_config="s3ns-org-a",
        universe_domain="s3nsapis.fr",
        project_prefix="s3ns",
        auth_mode=AuthMode.WIF,
        region="u-france-east1",
    )


def _berlin_profile() -> Profile:
    return Profile(
        name="berlin",
        gcloud_config="gcd-berlin",
        universe_domain="apis-berlin-build0.goog",
        project_prefix="eu0",
        auth_mode=AuthMode.WIF,
        region="u-germany-northeast1",
    )


def test_resolve_registries_defaults_overrides_and_hostile() -> None:
    assert resolve_registries(_s3ns_profile()) == ("u-france-east1-docker.s3nsregistry.fr",)
    assert resolve_registries(_berlin_profile()) == (
        "u-germany-northeast1-docker.pkg-berlin-build0.goog",
    )
    custom = Profile(
        name="custom",
        gcloud_config="gcm-custom",
        universe_domain="custom.example.org",
        project_prefix="cust",
        auth_mode=AuthMode.WIF,
    )
    assert resolve_registries(
        custom, explicit_registries=["eu-docker.custom-registry.example.org"]
    ) == ("eu-docker.custom-registry.example.org",)

    # Missing region and no registries fails fast
    no_region = Profile(
        name="dev",
        gcloud_config="gcm-dev",
        universe_domain="googleapis.com",
        project_prefix="",
        auth_mode=AuthMode.CLASSIC,
    )
    with pytest.raises(ValidationError):
        resolve_registries(no_region)

    # Hostile cross-universe registry rejected
    with pytest.raises(ValidationError):
        resolve_registries(_s3ns_profile(), explicit_registries=["europe-west1-docker.pkg.dev"])


def test_detect_container_engine_podman_shim_real_docker_and_absent_hostile() -> None:
    # Podman shim where docker --version outputs podman to stderr
    shim_runner = FakeRegistryRunner(
        [CommandResult(returncode=0, stdout="", stderr="Emulate Docker CLI using Podman.")]
    )
    assert detect_container_engine(shim_runner, which=lambda b: f"/usr/bin/{b}") == (
        ContainerEngine.PODMAN,
    )

    # Real Docker + Podman -> BOTH
    both_runner = FakeRegistryRunner([CommandResult(returncode=0, stdout="Docker version 27.0.0")])
    assert detect_container_engine(both_runner, which=lambda b: f"/usr/bin/{b}") == (
        ContainerEngine.PODMAN,
        ContainerEngine.DOCKER,
    )

    # Real Docker only
    docker_runner = FakeRegistryRunner(
        [CommandResult(returncode=0, stdout="Docker version 27.0.0")]
    )
    assert detect_container_engine(
        docker_runner, which=lambda b: "/usr/bin/docker" if b == "docker" else None
    ) == (ContainerEngine.DOCKER,)

    # Missing binaries or docker raising GcloudError -> GcloudError
    err_runner = FakeRegistryRunner(raise_on_docker_version=True)
    with pytest.raises(GcloudError):
        detect_container_engine(err_runner, which=lambda b: None)
    with pytest.raises(GcloudError):
        detect_container_engine(
            err_runner, which=lambda b: "/usr/bin/docker" if b == "docker" else None
        )


def test_authenticate_registry_podman_isolated_0600_and_no_token_in_argv(tmp_path: Path) -> None:
    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))
    sample_bearer = "dummy-bearer-value-123"
    runner = FakeRegistryRunner(
        [
            CommandResult(returncode=0, stdout=f"{sample_bearer}\n"),
            CommandResult(returncode=0, stdout="Login Succeeded!\n"),
        ]
    )
    result = authenticate_registry(store, runner, _s3ns_profile(), engine=ContainerEngine.PODMAN)
    expected_auth = store.registry_auth_file_for("org-a")
    assert result.auth_file == expected_auth
    assert result.engines == (ContainerEngine.PODMAN,)
    assert expected_auth.is_file()
    assert stat.S_IMODE(expected_auth.stat().st_mode) == 0o600
    assert stat.S_IMODE(expected_auth.parent.stat().st_mode) == 0o700

    podman_argv, podman_env, podman_stdin = runner.calls[1]
    assert podman_argv == [
        "podman",
        "login",
        "--authfile",
        str(expected_auth),
        "-u",
        "oauth2accesstoken",
        "--password-stdin",
        "u-france-east1-docker.s3nsregistry.fr",
    ]
    assert sample_bearer not in " ".join(podman_argv)
    assert podman_stdin == f"{sample_bearer}\n"
    assert "REGISTRY_AUTH_FILE" not in podman_env


def test_authenticate_registry_podman_global_scrubs_registry_auth_file(tmp_path: Path) -> None:
    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))
    runner = FakeRegistryRunner(
        [
            CommandResult(returncode=0, stdout="dummy-tok\n"),
            CommandResult(returncode=0, stdout="Login Succeeded!\n"),
        ]
    )
    result = authenticate_registry(
        store, runner, _s3ns_profile(), engine=ContainerEngine.PODMAN, global_mode=True
    )
    assert result.auth_file is None
    podman_argv, podman_env, _ = runner.calls[1]
    assert "--authfile" not in podman_argv
    assert "REGISTRY_AUTH_FILE" not in podman_env


def test_authenticate_registry_docker_sets_unrecognized_registry_on_sovereign(
    tmp_path: Path,
) -> None:
    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))
    runner = FakeRegistryRunner()
    result = authenticate_registry(store, runner, _s3ns_profile(), engine=ContainerEngine.DOCKER)
    assert result.engines == (ContainerEngine.DOCKER,)
    assert result.auth_file is None
    assert runner.calls[0][0] == [
        "gcloud",
        "config",
        "set",
        "artifacts/allow_unrecognized_registry",
        "true",
        "--configuration",
        "s3ns-org-a",
    ]
    assert runner.calls[1][0] == [
        "gcloud",
        "auth",
        "configure-docker",
        "u-france-east1-docker.s3nsregistry.fr",
        "--configuration",
        "s3ns-org-a",
        "--quiet",
    ]


def test_authenticate_registry_hostile_token_redaction_and_multiline_rejected(
    tmp_path: Path,
) -> None:
    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))
    leaked_tok = "SENSITIVE_TOKEN_NEVER_LEAK"
    # Failure on podman login must never include token in AuthError
    runner = FakeRegistryRunner(
        [
            CommandResult(returncode=0, stdout=f"{leaked_tok}\n"),
            CommandResult(returncode=1, stdout="", stderr="unauthorized"),
        ],
        create_authfile=False,
    )
    with pytest.raises(AuthError) as exc_info:
        authenticate_registry(store, runner, _s3ns_profile(), engine=ContainerEngine.PODMAN)
    assert leaked_tok not in str(exc_info.value)

    # Empty or multiline token rejected before invoking podman
    for bad_stdout in ("", "line1\nline2\n"):
        bad_runner = FakeRegistryRunner([CommandResult(returncode=0, stdout=bad_stdout)])
        with pytest.raises(AuthError):
            authenticate_registry(store, bad_runner, _s3ns_profile(), engine=ContainerEngine.PODMAN)
        assert len(bad_runner.calls) == 1
