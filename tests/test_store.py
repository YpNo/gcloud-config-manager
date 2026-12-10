"""Tests for atomic TOML profile store and ADC path confinement."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from gcloud_config_manager.errors import StoreError, ValidationError
from gcloud_config_manager.models import AuthMode, Profile
from gcloud_config_manager.store import GcmPaths, ProfileStore


def _make_store(tmp_path: Path) -> ProfileStore:
    paths = GcmPaths(
        gcm_config_dir=tmp_path / "gcm",
        gcloud_config_dir=tmp_path / "gcloud",
    )
    return ProfileStore(paths)


def test_store_round_trip_and_permissions(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    p1 = Profile(
        name="org-a",
        gcloud_config="s3ns-org-a",
        universe_domain="s3nsapis.fr",
        project_prefix="s3ns",
        auth_mode=AuthMode.WIF,
        project="s3ns:org-a-tools",
        quota_project="s3ns:org-a-tools",
        billing_project="s3ns:org-a-tools",
        user_project_override=True,
        region="u-france-east1",
        zone="u-france-east1-c",
        wif_login_config=str(tmp_path / "my configs" / "wif-org-a.json"),
    )
    p2 = Profile(
        name="dev",
        gcloud_config="gcm-dev",
        universe_domain="googleapis.com",
        project_prefix="",
        auth_mode=AuthMode.CLASSIC,
        project="my-gcp-project-01",
        quota_project="my-gcp-project-01",
    )
    store.save({"org-a": p1, "dev": p2})

    loaded = store.load()
    assert loaded == {"dev": p2, "org-a": p1}

    dir_mode = stat.S_IMODE(store.paths.gcm_config_dir.stat().st_mode)
    file_mode = stat.S_IMODE(store.paths.profiles_file.stat().st_mode)
    assert dir_mode == 0o700
    assert file_mode == 0o600


def test_store_load_missing_returns_empty(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    assert store.load() == {}


def test_store_load_rejects_symlink_and_hostile_toml(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    store.paths.gcm_config_dir.mkdir(parents=True)
    real = tmp_path / "evil.toml"
    real.write_text("", encoding="utf-8")
    store.paths.profiles_file.symlink_to(real)

    with pytest.raises(ValidationError):
        store.load()

    store.paths.profiles_file.unlink()
    store.paths.profiles_file.write_text(
        '[profiles."org-a"]\n'
        'gcloud_config = "s3ns-org-a"\n'
        'universe_domain = "s3nsapis.fr"\n'
        'project_prefix = "s3ns"\n'
        'auth_mode = "wif"\n'
        'user_project_override = "false"\n',
        encoding="utf-8",
    )
    with pytest.raises(StoreError):
        store.load()

    store.paths.profiles_file.write_text(
        '[profiles."org-a"]\n'
        'gcloud_config = "s3ns-org-a"\n'
        'universe_domain = "s3nsapis.fr"\n'
        'project_prefix = "s3ns"\n'
        'auth_mode = "wif"\n'
        'project = "--flag-injection"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        store.load()

    store.paths.profiles_file.write_text(
        '[profiles."org-a"]\n'
        'gcloud_config = "s3ns-org-a"\n'
        'universe_domain = "s3nsapis.fr"\n'
        'project_prefix = "s3ns"\n'
        'auth_mode = "wif"\n'
        'user_project_override = "false"\n',
        encoding="utf-8",
    )
    with pytest.raises(StoreError):
        store.load()


def test_store_adc_paths_and_delete(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    p = Profile(
        name="dev",
        gcloud_config="gcm-dev",
        universe_domain="googleapis.com",
        project_prefix="",
        auth_mode=AuthMode.CLASSIC,
    )
    store.upsert(p)
    assert store.get("dev") == p
    adc_file = store.adc_file_for("dev")
    assert adc_file == (
        tmp_path / "gcloud" / "adc-profiles" / "dev" / "application_default_credentials.json"
    )

    store.delete("dev")
    assert store.load() == {}
    with pytest.raises(StoreError):
        store.get("dev")
    lock_file = store.paths.gcm_config_dir / "profiles.toml.lock"
    assert lock_file.is_file()
    assert stat.S_IMODE(lock_file.stat().st_mode) == 0o600


def test_store_kubeconfig_and_impersonate_round_trip(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    p = Profile(
        name="prod",
        gcloud_config="s3ns-prod",
        universe_domain="s3nsapis.fr",
        project_prefix="s3ns",
        auth_mode=AuthMode.WIF,
        impersonate_service_account="tf@prod.s3ns.iam.gserviceaccount.com",
        kubeconfig_isolated=True,
    )
    store.upsert(p)
    assert store.get("prod") == p
    kc = store.kubeconfig_file_for("prod")
    assert kc == tmp_path / "gcloud" / "kubeconfigs" / "prod.yaml"
    assert stat.S_IMODE(kc.parent.stat().st_mode) == 0o700


def test_store_registries_round_trip_and_readonly_registry_auth_path(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    p = Profile(
        name="org-a",
        gcloud_config="s3ns-org-a",
        universe_domain="s3nsapis.fr",
        project_prefix="s3ns",
        auth_mode=AuthMode.WIF,
        registries=("u-france-east1-docker.s3nsregistry.fr",),
        web_domain="console.example.org",
    )
    store.upsert(p)
    assert store.get("org-a") == p

    # registry_auth_file_for must be read-only (must NOT create directory on disk)
    reg_file = store.registry_auth_file_for("org-a")
    assert reg_file == tmp_path / "gcloud" / "registry-auth" / "org-a.json"
    assert not reg_file.parent.exists()
