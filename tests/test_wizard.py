"""Tests for onboarding wizard (create), importer (import), and removal (remove)."""

from __future__ import annotations

import json
import stat
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from gcloud_config_manager.errors import ValidationError
from gcloud_config_manager.gcloud import GcloudAdapter
from gcloud_config_manager.models import AuthMode
from gcloud_config_manager.ports import CommandResult
from gcloud_config_manager.store import GcmPaths, ProfileStore
from gcloud_config_manager.wizard import (
    CreateRequest,
    UpdateRequest,
    create_profile,
    import_existing,
    remove_profile,
    update_profile,
)


class FakeRunner:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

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
        del env, timeout, capture_output, discard_stdout, input
        self.calls.append(list(argv))
        return CommandResult(returncode=0, stdout="", stderr="")


class FakePrompter:
    def __init__(self, answers: list[str], choices: list[int], confirms: list[bool]) -> None:
        self._answers = list(answers)
        self._choices = list(choices)
        self._confirms = list(confirms)

    def ask(self, prompt: str, *, default: str | None = None) -> str:
        del prompt
        if self._answers:
            val = self._answers.pop(0)
            return val if val else (default or "")
        return default or ""

    def choose(self, prompt: str, options: Sequence[str], *, default_index: int = 0) -> int:
        del prompt, options
        return self._choices.pop(0) if self._choices else default_index

    def confirm(self, prompt: str, *, default: bool = False) -> bool:
        del prompt
        return self._confirms.pop(0) if self._confirms else default


def _write_wif_json(path: Path, universe: str = "s3nsapis.fr") -> Path:
    path.write_text(
        json.dumps(
            {
                "type": "external_account_authorized_user_login_config",
                "universe_domain": universe,
                "auth_url": "https://auth.s3nscloud.fr/authorize",
                "token_url": f"https://sts.{universe}/v1/oauthtoken",
                "token_info_url": f"https://sts.{universe}/v1/introspect",
            }
        ),
        encoding="utf-8",
    )
    return path


def test_create_profile_interactive_s3ns_wif_succeeds(tmp_path: Path) -> None:
    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))
    runner = FakeRunner()
    adapter = GcloudAdapter(store=store, runner=runner)
    wif_file = _write_wif_json(tmp_path / "wif-thp.json")

    # Choices: universe=1 (s3ns), wif_source=0 (import existing)
    # Answers: name, gcloud_config, wif_path, project, quota_project, billing_project, region, zone
    prompter = FakePrompter(
        answers=[
            "thp",
            "s3ns-thp",
            str(wif_file),
            "s3ns:thp-admin-tools",
            "s3ns:thp-admin-tools",
            "s3ns:thp-admin-tools",
            "u-france-east1",
            "u-france-east1-c",
        ],
        choices=[1, 0],
        confirms=[True, False],  # user_project_override=True, authenticate_now=False
    )

    profile = create_profile(store, adapter, prompter)
    assert profile.name == "thp"
    assert profile.universe_domain == "s3nsapis.fr"
    assert profile.project_prefix == "s3ns"
    assert profile.auth_mode == AuthMode.WIF
    assert profile.user_project_override is True
    assert store.get("thp") == profile
    assert any(
        call[:4] == ["gcloud", "config", "configurations", "create"] for call in runner.calls
    )


def test_create_profile_flags_public_gcp_classic_succeeds(tmp_path: Path) -> None:
    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))
    runner = FakeRunner()
    adapter = GcloudAdapter(store=store, runner=runner)

    req = CreateRequest(
        name="io",
        universe="gcp",
        auth_mode=AuthMode.CLASSIC,
        gcloud_config="s3ns-io",
        project="mlopez-sbx-01",
        quota_project="mlopez-sbx-01",
    )
    profile = create_profile(store, adapter, FakePrompter([], [], []), request=req)
    assert profile.universe_domain == "googleapis.com"
    assert profile.project_prefix == ""
    assert profile.auth_mode == AuthMode.CLASSIC


def test_create_profile_sovereign_rejects_classic_auth(tmp_path: Path) -> None:
    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))
    adapter = GcloudAdapter(store=store, runner=FakeRunner())
    req = CreateRequest(name="thp", universe="s3ns", auth_mode=AuthMode.CLASSIC)
    with pytest.raises(ValidationError):
        create_profile(store, adapter, FakePrompter([], [], []), request=req)


def test_import_existing_migrates_configs_and_is_idempotent(tmp_path: Path) -> None:
    gcloud_dir = tmp_path / "gcloud"
    cfg_dir = gcloud_dir / "configurations"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "config_default").write_text("", encoding="utf-8")
    (cfg_dir / "config_s3ns-thp").write_text(
        "[core]\n"
        "universe_domain = s3nsapis.fr\n"
        "project = s3ns:thp-admin-tools\n"
        "account = principal://iam.googleapis.com/locations/global/workforcePools/p/subject/u\n"
        "[compute]\n"
        "region = u-france-east1\n"
        "zone = u-france-east1-c\n",
        encoding="utf-8",
    )
    _write_wif_json(gcloud_dir / "wif-loging-thp.json")
    orig_adc = gcloud_dir / "thp_default_credentials.json"
    orig_adc.write_text(
        json.dumps(
            {"type": "external_account_authorized_user", "quota_project_id": "s3ns:thp-admin-tools"}
        ),
        encoding="utf-8",
    )

    store = ProfileStore(GcmPaths(tmp_path / "gcm", gcloud_dir))
    report1 = import_existing(store, force=False)
    assert report1.imported == ["thp"]
    assert report1.skipped == []

    migrated_adc = store.adc_file_for("thp")
    assert migrated_adc.is_file()
    assert stat.S_IMODE(migrated_adc.stat().st_mode) == 0o600
    assert orig_adc.is_file()  # original preserved

    # Modify migrated ADC to verify idempotent second import does not overwrite
    migrated_adc.write_text('{"marker":"newer"}', encoding="utf-8")
    report2 = import_existing(store, force=False)
    assert report2.imported == []
    assert report2.skipped == ["thp"]
    assert migrated_adc.read_text(encoding="utf-8") == '{"marker":"newer"}'

    # --force overwrites
    report3 = import_existing(store, force=True)
    assert report3.imported == ["thp"]
    assert "thp-admin-tools" in migrated_adc.read_text(encoding="utf-8")


def test_remove_profile_deletes_adc_and_keeps_gcloud_config_by_default(tmp_path: Path) -> None:
    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))
    runner = FakeRunner()
    adapter = GcloudAdapter(store=store, runner=runner)
    create_profile(
        store,
        adapter,
        FakePrompter([], [], []),
        request=CreateRequest(
            name="io", universe="gcp", auth_mode=AuthMode.CLASSIC, gcloud_config="s3ns-io"
        ),
    )
    adc_file = store.adc_file_for("io")
    adc_file.parent.mkdir(parents=True)
    adc_file.write_text("{}", encoding="utf-8")

    runner.calls.clear()
    remove_profile(store, adapter, "io", delete_gcloud_config=False)
    assert store.load() == {}
    assert not adc_file.parent.exists()
    assert runner.calls == []

    # Recreate and remove with --delete-gcloud-config
    create_profile(
        store,
        adapter,
        FakePrompter([], [], []),
        request=CreateRequest(
            name="io", universe="gcp", auth_mode=AuthMode.CLASSIC, gcloud_config="s3ns-io"
        ),
    )
    runner.calls.clear()
    remove_profile(store, adapter, "io", delete_gcloud_config=True)
    assert runner.calls == [["gcloud", "config", "configurations", "delete", "s3ns-io", "--quiet"]]


def test_create_profile_with_wif_audience_generates_login_config(tmp_path: Path) -> None:
    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))

    class WifGenRunner(FakeRunner):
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
            res = super().run(
                argv,
                env=env,
                timeout=timeout,
                capture_output=capture_output,
                discard_stdout=discard_stdout,
                input=input,
            )
            if argv[:4] == ["gcloud", "iam", "workforce-pools", "create-login-config"]:
                out_idx = list(argv).index("--output-file") + 1
                _write_wif_json(Path(argv[out_idx]), universe="s3nsapis.fr")
            return res

    runner = WifGenRunner()
    adapter = GcloudAdapter(store=store, runner=runner)
    req = CreateRequest(
        name="thp",
        universe="s3ns",
        auth_mode=AuthMode.WIF,
        wif_audience="locations/global/workforcePools/pool-1/providers/saml",
    )
    profile = create_profile(store, adapter, FakePrompter([], [], []), request=req)
    assert profile.wif_login_config == str(tmp_path / "gcloud" / "wif-login-thp.json")
    assert any(
        c[:4] == ["gcloud", "iam", "workforce-pools", "create-login-config"] for c in runner.calls
    )


def test_import_existing_skips_directories_and_malformed_ini(tmp_path: Path) -> None:
    gcloud_dir = tmp_path / "gcloud"
    cfg_dir = gcloud_dir / "configurations"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "config_s3ns-dir").mkdir()
    (cfg_dir / "config_s3ns-bad").write_text("not-an-ini-section\n", encoding="utf-8")

    store = ProfileStore(GcmPaths(tmp_path / "gcm", gcloud_dir))
    report = import_existing(store)
    assert report.imported == []
    assert any("bad" in w for w in report.warnings)


def test_update_profile_updates_store_and_syncs_gcloud_config(tmp_path: Path) -> None:
    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))
    runner = FakeRunner()
    adapter = GcloudAdapter(store=store, runner=runner)
    create_profile(
        store,
        adapter,
        FakePrompter([], [], []),
        request=CreateRequest(
            name="thp",
            universe="s3ns",
            auth_mode=AuthMode.WIF,
            wif_login_config=str(_write_wif_json(tmp_path / "wif.json")),
            project="s3ns:old-proj",
            region="u-france-east1",
        ),
    )
    runner.calls.clear()
    updated = update_profile(
        store,
        adapter,
        "thp",
        UpdateRequest(
            project="s3ns:new-proj",
            zone="u-france-east1-b",
            impersonate_service_account="tf@new-proj.s3ns.iam.gserviceaccount.com",
            kubeconfig_isolated=True,
        ),
    )
    assert updated.project == "s3ns:new-proj"
    assert updated.region == "u-france-east1"
    assert updated.zone == "u-france-east1-b"
    assert updated.impersonate_service_account == "tf@new-proj.s3ns.iam.gserviceaccount.com"
    assert updated.kubeconfig_isolated is True
    assert store.get("thp") == updated
    assert [
        "gcloud",
        "config",
        "set",
        "core/project",
        "s3ns:new-proj",
        "--configuration",
        "s3ns-thp",
        "--quiet",
    ] in runner.calls
    assert [
        "gcloud",
        "config",
        "set",
        "compute/zone",
        "u-france-east1-b",
        "--configuration",
        "s3ns-thp",
        "--quiet",
    ] in runner.calls


def test_create_and_update_profile_registries_and_clear(tmp_path: Path) -> None:
    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))
    adapter = GcloudAdapter(store=store, runner=FakeRunner())
    wif = _write_wif_json(tmp_path / "wif.json")

    created = create_profile(
        store,
        adapter,
        FakePrompter([], [], []),
        request=CreateRequest(
            name="thp",
            universe="s3ns",
            auth_mode=AuthMode.WIF,
            wif_login_config=str(wif),
            registries=("u-france-east1-docker.s3nsregistry.fr",),
        ),
    )
    assert created.registries == ("u-france-east1-docker.s3nsregistry.fr",)
    assert store.get("thp").registries == ("u-france-east1-docker.s3nsregistry.fr",)

    with pytest.raises(ValidationError):
        update_profile(
            store,
            adapter,
            "thp",
            UpdateRequest(
                registries=("u-france-east1-docker.s3nsregistry.fr",),
                clear_registries=True,
            ),
        )

    cleared = update_profile(store, adapter, "thp", UpdateRequest(clear_registries=True))
    assert cleared.registries == ()
    assert store.get("thp").registries == ()


def test_remove_profile_registry_auth_file_cleanup_and_symlink_refusal(tmp_path: Path) -> None:
    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))
    adapter = GcloudAdapter(store=store, runner=FakeRunner())
    create_profile(
        store,
        adapter,
        FakePrompter([], [], []),
        request=CreateRequest(name="io", universe="gcp", auth_mode=AuthMode.CLASSIC),
    )
    reg_file = store.registry_auth_file_for("io")
    reg_file.parent.mkdir(parents=True)
    reg_file.write_text('{"auths":{}}', encoding="utf-8")

    remove_profile(store, adapter, "io")
    assert not reg_file.exists()

    # Symlinked registry auth file is refused before deleting the profile
    create_profile(
        store,
        adapter,
        FakePrompter([], [], []),
        request=CreateRequest(name="io", universe="gcp", auth_mode=AuthMode.CLASSIC),
    )
    target = tmp_path / "target.json"
    target.write_text("{}", encoding="utf-8")
    reg_file.symlink_to(target)

    with pytest.raises(ValidationError):
        remove_profile(store, adapter, "io")
    assert "io" in store.load()
    assert target.is_file()
