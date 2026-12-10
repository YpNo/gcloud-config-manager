"""Tests for multi-profile batch token refresh orchestration."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from gcloud_config_manager.batch import (
    DockerRefreshPolicy,
    ProfileRefreshOutcome,
    format_batch_report,
    refresh_all_auth,
    refresh_all_registries,
    select_profiles,
)
from gcloud_config_manager.errors import AuthError, GcloudError, StoreError, ValidationError
from gcloud_config_manager.gcloud import GcloudAdapter
from gcloud_config_manager.models import AuthMode, ContainerEngine, Profile
from gcloud_config_manager.ports import CommandResult
from gcloud_config_manager.registry import has_resolvable_registry
from gcloud_config_manager.store import GcmPaths, ProfileStore, atomic_write_private


def _write_wif_json(path: Path, universe: str = "s3nsapis.fr") -> Path:
    web = "auth.s3nscloud.fr" if "s3ns" in universe else "auth.example.org"
    path.write_text(
        json.dumps(
            {
                "type": "external_account_authorized_user_login_config",
                "universe_domain": universe,
                "auth_url": f"https://{web}/authorize",
                "token_url": f"https://sts.{universe}/v1/oauthtoken",
                "token_info_url": f"https://sts.{universe}/v1/introspect",
            }
        ),
        encoding="utf-8",
    )
    return path


class _BatchFakeRunner:
    def __init__(
        self,
        *,
        cli_valid: set[str] | None = None,
        adc_valid: set[str] | None = None,
        fail_cli_login: set[str] | None = None,
        fail_adc_login: set[str] | None = None,
        fail_podman_hosts: set[str] | None = None,
        interrupt_on_cli_login: str | None = None,
        docker_version_stdout: str = "podman version 6.2.0\n",
    ) -> None:
        self.calls: list[list[str]] = []
        self.cli_valid = set(cli_valid or ())
        self.adc_valid = set(adc_valid or ())
        self.fail_cli_login = set(fail_cli_login or ())
        self.fail_adc_login = set(fail_adc_login or ())
        self.fail_podman_hosts = set(fail_podman_hosts or ())
        self.interrupt_on_cli_login = interrupt_on_cli_login
        self.docker_version_stdout = docker_version_stdout
        self.docker_version_calls = 0

    def _cfg_from_argv(self, cmd: list[str]) -> str:
        if "--configuration" in cmd:
            return cmd[cmd.index("--configuration") + 1]
        return ""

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
        del timeout, capture_output, discard_stdout, input
        cmd = list(argv)
        self.calls.append(cmd)
        env_map = env or {}

        if cmd == ["docker", "--version"]:
            self.docker_version_calls += 1
            return CommandResult(returncode=0, stdout=self.docker_version_stdout)

        if cmd[:4] == ["gcloud", "auth", "application-default", "print-access-token"]:
            cfg = env_map.get("CLOUDSDK_ACTIVE_CONFIG_NAME", "")
            return CommandResult(returncode=0 if cfg in self.adc_valid else 1)

        if cmd[:3] == ["gcloud", "auth", "print-access-token"]:
            cfg = self._cfg_from_argv(cmd)
            if cfg in self.cli_valid:
                return CommandResult(returncode=0, stdout="secret-bearer-sample\n")
            return CommandResult(returncode=1, stderr="expired")

        if cmd[:3] == ["gcloud", "auth", "login"]:
            cfg = self._cfg_from_argv(cmd)
            if self.interrupt_on_cli_login == cfg:
                raise KeyboardInterrupt
            if cfg in self.fail_cli_login:
                return CommandResult(returncode=1, stderr="browser cancelled")
            self.cli_valid.add(cfg)
            return CommandResult(returncode=0)

        if cmd[:4] == ["gcloud", "auth", "application-default", "login"]:
            adc_dir = Path(env_map.get("CLOUDSDK_CONFIG", ""))
            profile_name = adc_dir.name
            if profile_name in self.fail_adc_login:
                return CommandResult(returncode=1, stderr="adc cancelled")
            if adc_dir:
                atomic_write_private(
                    adc_dir / "application_default_credentials.json",
                    '{"type":"authorized_user"}',
                )
            return CommandResult(returncode=0)

        if cmd[:2] == ["podman", "login"]:
            host = cmd[-1]
            if host in self.fail_podman_hosts:
                return CommandResult(returncode=1, stderr="login denied")
            if "--authfile" in cmd:
                auth_path = Path(cmd[cmd.index("--authfile") + 1])
                auth_path.write_text('{"auths":{}}', encoding="utf-8")
            return CommandResult(returncode=0)

        return CommandResult(returncode=0)


def _seed_profiles(tmp_path: Path) -> ProfileStore:
    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))
    wif_s3ns = str(_write_wif_json(tmp_path / "wif-s3ns.json", "s3nsapis.fr"))
    wif_custom = str(_write_wif_json(tmp_path / "wif-custom.json", "custom.example.org"))

    profiles = [
        Profile(
            name="dev",
            gcloud_config="gcm-dev",
            universe_domain="googleapis.com",
            project_prefix="",
            auth_mode=AuthMode.CLASSIC,
            region="europe-west1",
        ),
        Profile(
            name="org-a",
            gcloud_config="s3ns-org-a",
            universe_domain="s3nsapis.fr",
            project_prefix="s3ns",
            auth_mode=AuthMode.WIF,
            region="u-france-east1",
            wif_login_config=wif_s3ns,
        ),
        Profile(
            name="org-b",
            gcloud_config="s3ns-org-b",
            universe_domain="s3nsapis.fr",
            project_prefix="s3ns",
            auth_mode=AuthMode.WIF,
            wif_login_config=wif_s3ns,
        ),
        Profile(
            name="custom-env",
            gcloud_config="gcm-custom",
            universe_domain="custom.example.org",
            project_prefix="cust",
            auth_mode=AuthMode.WIF,
            region="custom-region1",
            wif_login_config=wif_custom,
        ),
    ]
    for prof in profiles:
        store.upsert(prof)
        atomic_write_private(store.adc_file_for(prof.name), '{"type":"authorized_user"}')
    return store


def test_has_resolvable_registry_checks_explicit_region_and_custom() -> None:
    explicit = Profile(
        name="a",
        gcloud_config="a",
        universe_domain="custom.example.org",
        project_prefix="",
        auth_mode=AuthMode.WIF,
        registries=("europe-docker.custom.example.org",),
    )
    regional = Profile(
        name="b",
        gcloud_config="b",
        universe_domain="s3nsapis.fr",
        project_prefix="s3ns",
        auth_mode=AuthMode.WIF,
        region="u-france-east1",
    )
    no_region = Profile(
        name="c",
        gcloud_config="c",
        universe_domain="s3nsapis.fr",
        project_prefix="s3ns",
        auth_mode=AuthMode.WIF,
    )
    custom_no_reg = Profile(
        name="d",
        gcloud_config="d",
        universe_domain="custom.example.org",
        project_prefix="",
        auth_mode=AuthMode.WIF,
        region="eu-west1",
    )
    assert has_resolvable_registry(explicit) is True
    assert has_resolvable_registry(regional) is True
    assert has_resolvable_registry(no_region) is False
    assert has_resolvable_registry(custom_no_reg) is False


def test_select_profiles_filter_by_universe_and_exclude(tmp_path: Path) -> None:
    store = _seed_profiles(tmp_path)
    all_names = [p.name for p in select_profiles(store)]
    assert all_names == ["custom-env", "dev", "org-a", "org-b"]

    s3ns_only = [p.name for p in select_profiles(store, universe="s3ns")]
    assert s3ns_only == ["org-a", "org-b"]

    custom_by_domain = [p.name for p in select_profiles(store, universe="custom.example.org")]
    assert custom_by_domain == ["custom-env"]

    filtered = [p.name for p in select_profiles(store, universe="s3ns", exclude=("org-b",))]
    assert filtered == ["org-a"]


def test_select_profiles_hostile_and_empty_filters_fail_fast(tmp_path: Path) -> None:
    empty_store = ProfileStore(GcmPaths(tmp_path / "empty-gcm", tmp_path / "empty-gcloud"))
    with pytest.raises(StoreError):
        select_profiles(empty_store)
    with pytest.raises(ValidationError):
        select_profiles(empty_store, universe="bad domain!")
    with pytest.raises(ValidationError):
        select_profiles(empty_store, exclude=("../evil",))

    store = _seed_profiles(tmp_path)
    with pytest.raises(StoreError):
        select_profiles(store, universe="unmatched.example.org")
    with pytest.raises(ValidationError):
        select_profiles(store, exclude=("nonexistent",))
    with pytest.raises(ValidationError):
        select_profiles(store, exclude=("../evil",))
    with pytest.raises(ValidationError):
        select_profiles(store, universe="bad domain!")


def test_batch_auth_default_existing_policy_refreshes_expired_and_existing_registry(
    tmp_path: Path,
) -> None:
    store = _seed_profiles(tmp_path)
    store.delete("custom-env")
    # Only org-a has an existing registry-auth/org-a.json file
    atomic_write_private(store.registry_auth_file_for("org-a"), '{"auths":{}}')

    runner = _BatchFakeRunner(
        cli_valid={"gcm-dev", "s3ns-org-b"},
        adc_valid={"gcm-dev", "s3ns-org-a"},
    )
    adapter = GcloudAdapter(store, runner=runner)
    seen_banners: list[tuple[str, int, int]] = []

    report = refresh_all_auth(
        store,
        adapter,
        docker_policy=DockerRefreshPolicy.EXISTING,
        on_profile_start=lambda prof, idx, total: seen_banners.append((prof.name, idx, total)),
        which=lambda cmd: f"/usr/bin/{cmd}" if cmd in {"podman", "docker"} else None,
    )

    assert seen_banners == [("dev", 1, 3), ("org-a", 2, 3), ("org-b", 3, 3)]
    assert runner.docker_version_calls == 1
    assert report.has_failures is False

    by_name = {r.profile: r for r in report.results}
    assert by_name["dev"].cli_state == "cached"
    assert by_name["dev"].adc_state == "cached"
    assert by_name["dev"].registry_state == "skipped"
    assert by_name["dev"].outcome == ProfileRefreshOutcome.CACHED

    assert by_name["org-a"].cli_state == "authenticated"
    assert by_name["org-a"].adc_state == "cached"
    assert by_name["org-a"].registry_state == "authenticated"
    assert by_name["org-a"].outcome == ProfileRefreshOutcome.OK

    assert by_name["org-b"].cli_state == "cached"
    assert by_name["org-b"].adc_state == "authenticated"
    assert by_name["org-b"].registry_state == "skipped"
    assert by_name["org-b"].outcome == ProfileRefreshOutcome.OK

    table = format_batch_report(report)
    assert "PROFILE" in table
    assert "REGISTRY" in table
    assert "secret-bearer-sample" not in table


def test_batch_auth_docker_all_and_no_docker_and_existing_without_files(tmp_path: Path) -> None:
    store = _seed_profiles(tmp_path)
    store.delete("custom-env")
    runner = _BatchFakeRunner(
        cli_valid={"gcm-dev", "s3ns-org-a", "s3ns-org-b"},
        adc_valid={"gcm-dev", "s3ns-org-a", "s3ns-org-b"},
    )
    adapter = GcloudAdapter(store, runner=runner)

    # EXISTING with 0 authfiles on a host with NO podman/docker succeeds without probing engine
    rep_none_existing = refresh_all_auth(
        store,
        adapter,
        docker_policy=DockerRefreshPolicy.EXISTING,
        which=lambda _cmd: None,
    )
    assert rep_none_existing.has_failures is False
    assert all(r.registry_state == "skipped" for r in rep_none_existing.results)

    # ALL refreshes dev + org-a, marks regionless org-b as registry=skipped (not failed)
    rep_all = refresh_all_auth(
        store,
        adapter,
        docker_policy=DockerRefreshPolicy.ALL,
        which=lambda cmd: "/usr/bin/podman" if cmd == "podman" else None,
    )
    assert rep_all.has_failures is False
    by_name = {r.profile: r for r in rep_all.results}
    assert by_name["dev"].registry_state == "authenticated"
    assert by_name["org-a"].registry_state == "authenticated"
    assert by_name["org-b"].registry_state == "skipped"
    assert by_name["org-b"].outcome == ProfileRefreshOutcome.CACHED

    # NONE skips registries even when authfile exists and host has no container engines
    rep_no_docker = refresh_all_auth(
        store,
        adapter,
        docker_policy=DockerRefreshPolicy.NONE,
        which=lambda _cmd: None,
    )
    assert rep_no_docker.has_failures is False
    assert all(r.registry_state == "skipped" for r in rep_no_docker.results)

    # EXISTING + adc_only skips registry cleanly
    rep_adc = refresh_all_auth(
        store,
        adapter,
        adc_only=True,
        docker_policy=DockerRefreshPolicy.EXISTING,
        which=lambda _cmd: None,
    )
    assert rep_adc.has_failures is False
    assert all(r.cli_state == "skipped" and r.registry_state == "skipped" for r in rep_adc.results)


def test_batch_auth_continue_preserves_partial_columns_and_fail_fast_stops(tmp_path: Path) -> None:
    store = _seed_profiles(tmp_path)
    store.delete("custom-env")
    atomic_write_private(store.registry_auth_file_for("org-a"), '{"auths":{}}')

    runner = _BatchFakeRunner(
        cli_valid={"gcm-dev", "s3ns-org-a", "s3ns-org-b"},
        adc_valid={"gcm-dev", "s3ns-org-b"},
        fail_adc_login={"org-a"},
    )
    adapter = GcloudAdapter(store, runner=runner)

    rep_cont = refresh_all_auth(
        store,
        adapter,
        docker_policy=DockerRefreshPolicy.EXISTING,
        fail_fast=False,
        which=lambda cmd: "/usr/bin/podman" if cmd == "podman" else None,
    )
    assert rep_cont.has_failures is True
    assert [r.profile for r in rep_cont.results] == ["dev", "org-a", "org-b"]
    by_name = {r.profile: r for r in rep_cont.results}
    assert by_name["org-a"].cli_state == "cached"
    assert by_name["org-a"].adc_state == "failed"
    assert by_name["org-a"].registry_state == "skipped"
    assert by_name["org-a"].outcome == ProfileRefreshOutcome.FAILED
    assert by_name["org-b"].outcome == ProfileRefreshOutcome.CACHED

    rep_ff = refresh_all_auth(
        store,
        adapter,
        docker_policy=DockerRefreshPolicy.EXISTING,
        fail_fast=True,
        which=lambda cmd: "/usr/bin/podman" if cmd == "podman" else None,
    )
    assert rep_ff.has_failures is True
    assert [r.profile for r in rep_ff.results] == ["dev", "org-a"]


def test_batch_auth_propagates_keyboard_interrupt(tmp_path: Path) -> None:
    store = _seed_profiles(tmp_path)
    runner = _BatchFakeRunner(interrupt_on_cli_login="gcm-dev")
    adapter = GcloudAdapter(store, runner=runner)
    with pytest.raises(KeyboardInterrupt):
        refresh_all_auth(store, adapter, docker_policy=DockerRefreshPolicy.NONE)


def test_batch_docker_refresh_all_registries_skips_unconfigured_and_formats_table(
    tmp_path: Path,
) -> None:
    store = _seed_profiles(tmp_path)
    store.delete("custom-env")
    runner = _BatchFakeRunner(cli_valid={"gcm-dev", "s3ns-org-a", "s3ns-org-b"})

    report = refresh_all_registries(
        store,
        runner,
        engine=ContainerEngine.AUTO,
        which=lambda cmd: f"/usr/bin/{cmd}" if cmd in {"podman", "docker"} else None,
    )
    assert report.has_failures is False
    assert runner.docker_version_calls == 1
    by_name = {r.profile: r for r in report.results}
    assert by_name["dev"].outcome == ProfileRefreshOutcome.OK
    assert by_name["org-a"].outcome == ProfileRefreshOutcome.OK
    assert by_name["org-b"].registry_state == "skipped"
    assert by_name["org-b"].outcome == ProfileRefreshOutcome.SKIPPED

    table = format_batch_report(report, include_auth_cols=False)
    assert "REGISTRY" in table
    assert "CLI" not in table
    assert "ADC" not in table


def test_batch_hostile_guards_upfront_engine_symlink_and_stale_authfile(tmp_path: Path) -> None:
    store = _seed_profiles(tmp_path)
    store.delete("custom-env")
    runner = _BatchFakeRunner(
        cli_valid={"gcm-dev", "s3ns-org-a", "s3ns-org-b"},
        adc_valid={"gcm-dev", "s3ns-org-a", "s3ns-org-b"},
    )
    adapter = GcloudAdapter(store, runner=runner)

    # Pre-loop AuthError guards
    with pytest.raises(AuthError):
        refresh_all_auth(store, adapter, cli_only=True, adc_only=True)
    with pytest.raises(AuthError):
        refresh_all_auth(store, adapter, adc_only=True, docker_policy=DockerRefreshPolicy.ALL)
    assert runner.calls == []

    # Upfront engine detection fails before any browser login
    with pytest.raises(GcloudError):
        refresh_all_auth(
            store,
            adapter,
            force=True,
            docker_policy=DockerRefreshPolicy.ALL,
            which=lambda _cmd: None,
        )
    assert runner.calls == []

    with pytest.raises(GcloudError):
        refresh_all_registries(store, runner, which=lambda _cmd: None)

    # Symlinked registry-auth/org-a.json is FAILED (never silently skipped)
    target = tmp_path / "outside.json"
    target.write_text("{}", encoding="utf-8")
    reg_org_a = store.registry_auth_file_for("org-a")
    reg_org_a.parent.mkdir(parents=True, exist_ok=True)
    reg_org_a.symlink_to(target)

    # Existing regular registry-auth/org-b.json on unconfigured profile is FAILED with hint
    atomic_write_private(store.registry_auth_file_for("org-b"), '{"auths":{}}')

    rep = refresh_all_auth(
        store,
        adapter,
        docker_policy=DockerRefreshPolicy.EXISTING,
        which=lambda cmd: "/usr/bin/podman" if cmd == "podman" else None,
    )
    assert rep.has_failures is True
    by_name = {r.profile: r for r in rep.results}
    assert by_name["org-a"].outcome == ProfileRefreshOutcome.FAILED
    assert by_name["org-a"].error is not None and "symlink" in by_name["org-a"].error.lower()
    assert by_name["org-b"].outcome == ProfileRefreshOutcome.FAILED
    assert by_name["org-b"].error is not None and "--region" in by_name["org-b"].error


def test_batch_docker_failure_fail_fast_both_engines_and_symlink_dir(tmp_path: Path) -> None:
    store = _seed_profiles(tmp_path)
    store.delete("custom-env")
    # Real Docker + Podman -> ContainerEngine.BOTH resolved once upfront
    runner = _BatchFakeRunner(
        cli_valid={"gcm-dev", "s3ns-org-a", "s3ns-org-b"},
        fail_podman_hosts={"europe-west1-docker.pkg.dev"},
        docker_version_stdout="Docker version 27.3.1\n",
    )

    rep_cont = refresh_all_registries(
        store,
        runner,
        engine=ContainerEngine.AUTO,
        fail_fast=False,
        which=lambda cmd: f"/usr/bin/{cmd}" if cmd in {"podman", "docker"} else None,
    )
    assert runner.docker_version_calls == 1
    assert rep_cont.has_failures is True
    assert [r.profile for r in rep_cont.results] == ["dev", "org-a", "org-b"]
    assert rep_cont.results[0].outcome == ProfileRefreshOutcome.FAILED
    assert rep_cont.results[1].outcome == ProfileRefreshOutcome.OK
    assert any("configure-docker" in c for c in runner.calls)

    rep_ff = refresh_all_registries(
        store,
        runner,
        engine=ContainerEngine.AUTO,
        fail_fast=True,
        which=lambda cmd: f"/usr/bin/{cmd}" if cmd in {"podman", "docker"} else None,
    )
    assert rep_ff.has_failures is True
    assert [r.profile for r in rep_ff.results] == ["dev"]

    # Symlinked registry-auth parent directory is rejected fail-closed
    sym_root = tmp_path / "sym"
    sym_root.mkdir()
    store_sym = _seed_profiles(sym_root)
    outside_dir = tmp_path / "outside-dir"
    outside_dir.mkdir()
    store_sym.paths.registry_auth_dir.parent.mkdir(parents=True, exist_ok=True)
    store_sym.paths.registry_auth_dir.symlink_to(outside_dir)
    with pytest.raises(ValidationError):
        store_sym.registry_auth_file_for("dev")
