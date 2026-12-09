"""Artifact Registry authentication for Podman and Docker across GCP and sovereign universes."""

from __future__ import annotations

import os
import shutil
import stat
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from gcloud_config_manager.errors import AuthError, GcloudError, ValidationError
from gcloud_config_manager.gcloud import scrubbed_gcloud_env
from gcloud_config_manager.models import ContainerEngine, Profile
from gcloud_config_manager.ports import CommandRunner
from gcloud_config_manager.store import ProfileStore, ensure_private_dir
from gcloud_config_manager.universes import find_preset_by_domain
from gcloud_config_manager.validation import validate_profile, validate_registry_host


@dataclass(frozen=True, slots=True)
class RegistryAuthResult:
    """Summary of an Artifact Registry authentication operation."""

    registries: tuple[str, ...]
    engines: tuple[ContainerEngine, ...]
    auth_file: Path | None = None


def has_resolvable_registry(profile: Profile) -> bool:
    """Return True when ``profile`` has explicit registries or a preset-backed region."""
    if profile.registries:
        return True
    return bool(profile.region and find_preset_by_domain(profile.universe_domain))


def resolve_registries(
    profile: Profile,
    explicit_registries: Sequence[str] = (),
) -> tuple[str, ...]:
    """Resolve and validate Artifact Registry hostnames for ``profile``."""
    validate_profile(profile)
    preset = find_preset_by_domain(profile.universe_domain)
    allowed_domains = preset.allowed_registry_domains if preset else None

    raw_hosts: Sequence[str]
    if explicit_registries:
        raw_hosts = explicit_registries
    elif profile.registries:
        raw_hosts = profile.registries
    elif profile.region and preset:
        raw_hosts = (f"{profile.region}-docker.{preset.registry_domain}",)
    else:
        raise ValidationError(
            f"No Artifact Registry configured for profile {profile.name!r}; "
            "set --region or pass --registry <host>."
        )

    deduped: list[str] = []
    for host in raw_hosts:
        validated = validate_registry_host(host, allowed_domains=allowed_domains)
        if validated not in deduped:
            deduped.append(validated)
    return tuple(deduped)


def detect_container_engine(
    runner: CommandRunner,
    *,
    which: Callable[[str], str | None] = shutil.which,
) -> tuple[ContainerEngine, ...]:
    """Detect available container engines, handling macOS Podman docker shims."""
    has_podman = which("podman") is not None
    has_docker_bin = which("docker") is not None
    has_real_docker = False
    is_podman_shim = False

    if has_docker_bin:
        try:
            res = runner.run(["docker", "--version"], env=scrubbed_gcloud_env(), timeout=5.0)
        except GcloudError:
            res = None
        if res is not None and res.returncode == 0:
            combined = f"{res.stdout}\n{res.stderr}".lower()
            is_podman_shim = "podman" in combined
            has_real_docker = not is_podman_shim

    if has_real_docker and has_podman:
        return (ContainerEngine.PODMAN, ContainerEngine.DOCKER)
    if has_podman or is_podman_shim:
        return (ContainerEngine.PODMAN,)
    if has_real_docker:
        return (ContainerEngine.DOCKER,)
    raise GcloudError("Neither podman nor docker was found on PATH")


def _gcloud_env_for(profile: Profile) -> dict[str, str]:
    extra: dict[str, str] = {
        "CLOUDSDK_ACTIVE_CONFIG_NAME": profile.gcloud_config,
        "CLOUDSDK_CORE_UNIVERSE_DOMAIN": profile.universe_domain,
    }
    if profile.universe_domain != "googleapis.com":
        extra["GOOGLE_CLOUD_UNIVERSE_DOMAIN"] = profile.universe_domain
    return scrubbed_gcloud_env(extra=extra)


def _mint_access_token(profile: Profile, runner: CommandRunner) -> str:
    res = runner.run(
        ["gcloud", "auth", "print-access-token", "--configuration", profile.gcloud_config],
        env=_gcloud_env_for(profile),
        timeout=15.0,
        capture_output=True,
    )
    if res.returncode != 0:
        raise AuthError(
            f"Failed to obtain access token for profile {profile.name!r}; "
            f"run 'gauth {profile.name}' first."
        )
    token = res.stdout.strip()
    if not token or "\n" in token or "\r" in token:
        raise AuthError(f"Received invalid access token from gcloud for profile {profile.name!r}")
    return token


def _chmod_private_regular(path: Path) -> None:
    """Enforce ``0o600`` on ``path`` using ``O_NOFOLLOW`` and ``fchmod`` to avoid TOCTOU."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise ValidationError(f"Registry auth file cannot be a symlink: {path}") from exc
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValidationError(f"Registry auth file must be a regular file: {path}")
        os.fchmod(fd, 0o600)
    finally:
        os.close(fd)


def _login_podman(
    profile: Profile,
    registries: Sequence[str],
    auth_file: Path,
    runner: CommandRunner,
    *,
    global_mode: bool,
) -> Path | None:
    token = _mint_access_token(profile, runner)
    if not global_mode:
        ensure_private_dir(auth_file.parent)
        if auth_file.is_symlink():
            raise ValidationError(f"Registry auth file cannot be a symlink: {auth_file}")

    env = scrubbed_gcloud_env()
    for host in registries:
        argv = ["podman", "login"]
        if not global_mode:
            argv.extend(["--authfile", str(auth_file)])
        argv.extend(["-u", "oauth2accesstoken", "--password-stdin", host])
        res = runner.run(argv, env=env, input=f"{token}\n", timeout=30.0, capture_output=True)
        if res.returncode != 0:
            raise AuthError(f"podman login failed for {host!r} (exit {res.returncode})")

    if not global_mode:
        _chmod_private_regular(auth_file)
        return auth_file
    return None


def _configure_docker(
    profile: Profile,
    registries: Sequence[str],
    runner: CommandRunner,
) -> None:
    env = _gcloud_env_for(profile)
    if profile.universe_domain != "googleapis.com":
        set_res = runner.run(
            [
                "gcloud",
                "config",
                "set",
                "artifacts/allow_unrecognized_registry",
                "true",
                "--configuration",
                profile.gcloud_config,
            ],
            env=env,
            timeout=15.0,
        )
        if set_res.returncode != 0:
            raise GcloudError(
                f"Failed enabling allow_unrecognized_registry for {profile.gcloud_config!r}"
            )
    cfg_res = runner.run(
        [
            "gcloud",
            "auth",
            "configure-docker",
            ",".join(registries),
            "--configuration",
            profile.gcloud_config,
            "--quiet",
        ],
        env=env,
        timeout=30.0,
    )
    if cfg_res.returncode != 0:
        raise GcloudError(f"gcloud auth configure-docker failed (exit {cfg_res.returncode})")


def authenticate_registry(
    store: ProfileStore,
    runner: CommandRunner,
    profile: Profile,
    *,
    engine: ContainerEngine = ContainerEngine.AUTO,
    registries: Sequence[str] = (),
    global_mode: bool = False,
    which: Callable[[str], str | None] = shutil.which,
) -> RegistryAuthResult:
    """Authenticate Podman and/or Docker against Artifact Registry for ``profile``."""
    resolved_hosts = resolve_registries(profile, registries)
    if engine == ContainerEngine.AUTO:
        targets = detect_container_engine(runner, which=which)
    elif engine == ContainerEngine.BOTH:
        targets = (ContainerEngine.PODMAN, ContainerEngine.DOCKER)
    else:
        targets = (engine,)

    auth_file: Path | None = None
    if ContainerEngine.PODMAN in targets:
        auth_file = _login_podman(
            profile,
            resolved_hosts,
            store.registry_auth_file_for(profile.name),
            runner,
            global_mode=global_mode,
        )
    if ContainerEngine.DOCKER in targets:
        _configure_docker(profile, resolved_hosts, runner)

    return RegistryAuthResult(registries=resolved_hosts, engines=targets, auth_file=auth_file)
