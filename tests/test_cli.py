"""End-to-end CLI tests for gcloud_config_manager.cli."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from gcloud_config_manager.cli import main
from gcloud_config_manager.gcloud import GcloudAdapter
from gcloud_config_manager.models import AuthMode, Profile
from gcloud_config_manager.ports import CommandResult
from gcloud_config_manager.store import GcmPaths, ProfileStore, atomic_write_private


class _FakeRunner:
    def __init__(self, *, token_ok: bool = True, fail_cmd: str | None = None) -> None:
        self.calls: list[list[str]] = []
        self.token_ok = token_ok
        self.fail_cmd = fail_cmd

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
        _ = (env, timeout, capture_output, discard_stdout, input)
        cmd = list(argv)
        self.calls.append(cmd)
        joined = " ".join(cmd)
        if self.fail_cmd and self.fail_cmd in joined:
            return CommandResult(returncode=1, stderr="simulated failure")
        if "print-access-token" in cmd:
            return CommandResult(
                returncode=0 if self.token_ok else 1,
                stdout="sample-access-token\n" if self.token_ok else "",
            )
        if cmd[:2] == ["podman", "login"] and "--authfile" in cmd:
            auth_path = Path(cmd[cmd.index("--authfile") + 1])
            auth_path.write_text('{"auths":{}}', encoding="utf-8")
            return CommandResult(returncode=0)
        return CommandResult(returncode=0)


class _FakePrompter:
    def __init__(
        self,
        asks: list[str] | None = None,
        choices: list[int] | None = None,
        confirms: list[bool] | None = None,
    ) -> None:
        self._asks = list(asks or [])
        self._choices = list(choices or [])
        self._confirms = list(confirms or [])

    def ask(self, prompt: str, *, default: str | None = None) -> str:
        _ = prompt
        if self._asks:
            val = self._asks.pop(0)
            return val if val else (default or "")
        return default or ""

    def choose(self, prompt: str, options: Sequence[str], *, default_index: int = 0) -> int:
        _ = (prompt, options)
        return self._choices.pop(0) if self._choices else default_index

    def confirm(self, prompt: str, *, default: bool = False) -> bool:
        _ = prompt
        return self._confirms.pop(0) if self._confirms else default


def _make_env(
    tmp_path: Path, *, token_ok: bool = True, fail_cmd: str | None = None
) -> tuple[ProfileStore, GcloudAdapter, _FakeRunner]:
    paths = GcmPaths(
        gcm_config_dir=tmp_path / "gcm",
        gcloud_config_dir=tmp_path / "gcloud",
    )
    store = ProfileStore(paths)
    runner = _FakeRunner(token_ok=token_ok, fail_cmd=fail_cmd)
    adapter = GcloudAdapter(store, runner=runner)
    return store, adapter, runner


def _seed_profile(store: ProfileStore, name: str = "work", *, with_adc: bool = True) -> Profile:
    profile = Profile(
        name=name,
        gcloud_config=f"gcm-{name}",
        universe_domain="googleapis.com",
        project_prefix="",
        auth_mode=AuthMode.CLASSIC,
        project="proj-123",
    )
    store.upsert(profile)
    cfg_file = store.paths.gcloud_config_dir / "configurations" / f"config_{profile.gcloud_config}"
    atomic_write_private(
        cfg_file, f"[core]\nuniverse_domain = googleapis.com\nproject = {profile.project}\n"
    )
    if with_adc:
        atomic_write_private(store.adc_file_for(name), '{"type": "authorized_user"}')
    return profile


def test_cli_shell_init_outputs_functions(capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["shell-init", "zsh", "--bin", "/usr/local/bin/gcm"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "function gsw {" in out
    assert "/usr/local/bin/gcm" in out


def test_cli_env_outputs_exports_and_warns_when_adc_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store, adapter, _ = _make_env(tmp_path)
    _seed_profile(store, "work", with_adc=False)

    rc = main(["env", "work", "--shell", "bash"], store=store, adapter=adapter)
    assert rc == 0
    captured = capsys.readouterr()
    assert "export CLOUDSDK_ACTIVE_CONFIG_NAME=gcm-work" in captured.out
    assert "ADC file missing" in captured.err


def test_cli_env_global_activates_global_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store, adapter, runner = _make_env(tmp_path)
    _seed_profile(store, "work", with_adc=True)

    rc = main(["env", "work", "--global"], store=store, adapter=adapter)
    assert rc == 0
    _ = capsys.readouterr()
    assert any(c[:4] == ["gcloud", "config", "configurations", "activate"] for c in runner.calls)
    assert store.paths.global_adc_file.is_file()


def test_cli_auth_runs_and_prints_summary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store, adapter, runner = _make_env(tmp_path, token_ok=False)
    _seed_profile(store, "work", with_adc=False)

    rc = main(["auth", "work", "--force"], store=store, adapter=adapter)
    assert rc == 0
    out = capsys.readouterr().out
    assert "work" in out
    assert any(c[:3] == ["gcloud", "auth", "login"] for c in runner.calls)


def test_cli_create_flag_mode_creates_profile(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store, adapter, _ = _make_env(tmp_path)

    rc = main(
        [
            "create",
            "--name",
            "dev",
            "--universe",
            "gcp",
            "--auth-mode",
            "classic",
            "--project",
            "my-proj",
            "--no-auth",
        ],
        store=store,
        adapter=adapter,
    )
    assert rc == 0
    assert "Created profile 'dev'" in capsys.readouterr().out
    loaded = store.get("dev")
    assert loaded.project == "my-proj"


def test_cli_create_interactive_mode_uses_prompter(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store, adapter, _ = _make_env(tmp_path)
    prompter = _FakePrompter(
        asks=["inter", "inter-cfg", "proj-i", "", "", "", ""],
        choices=[0, 0],
        confirms=[False],
    )

    rc = main(["create"], store=store, adapter=adapter, prompter=prompter)
    assert rc == 0
    assert "Created profile 'inter'" in capsys.readouterr().out
    assert store.get("inter").gcloud_config == "inter-cfg"


def test_cli_import_and_remove(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store, adapter, _ = _make_env(tmp_path)
    cfg = store.paths.gcloud_config_dir / "configurations" / "config_legacy"
    atomic_write_private(
        cfg, "[core]\nuniverse_domain = googleapis.com\nproject = my-legacy-proj\n"
    )

    rc_imp = main(["import"], store=store, adapter=adapter)
    assert rc_imp == 0
    assert "legacy" in capsys.readouterr().out

    rc_rm = main(["remove", "legacy", "--delete-gcloud-config"], store=store, adapter=adapter)
    assert rc_rm == 0
    assert "Removed profile 'legacy'" in capsys.readouterr().out
    assert "legacy" not in store.load()


def test_cli_status_table_json_and_live(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store, adapter, runner = _make_env(tmp_path, token_ok=True)
    _seed_profile(store, "work", with_adc=True)

    rc_table = main(["status"], store=store, adapter=adapter)
    assert rc_table == 0
    assert "PROFILE" in capsys.readouterr().out

    rc_json = main(["status", "--json", "--live"], store=store, adapter=adapter)
    assert rc_json == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload) == 1
    assert payload[0]["cli_live_valid"] is True
    assert payload[0]["adc_live_valid"] is True
    assert any("print-access-token" in c for c in runner.calls)


def test_cli_doctor_ok_and_error_exit_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CLOUDSDK_CONFIG", raising=False)
    monkeypatch.delenv("CLOUDSDK_CORE_UNIVERSE_DOMAIN", raising=False)
    monkeypatch.delenv("CLOUDSDK_CORE_PROJECT", raising=False)
    monkeypatch.delenv("CLOUDSDK_CORE_ACCOUNT", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_UNIVERSE_DOMAIN", raising=False)
    monkeypatch.delenv("GCM_PROFILE", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)

    store, adapter, _ = _make_env(tmp_path)
    _seed_profile(store, "work", with_adc=True)

    rc_ok = main(["doctor"], store=store, adapter=adapter)
    assert rc_ok == 0
    assert "OK: no issues found." in capsys.readouterr().out

    cfg_file = store.paths.gcloud_config_dir / "configurations" / "config_gcm-work"
    cfg_file.unlink()
    rc_err = main(["doctor"], store=store, adapter=adapter)
    assert rc_err == 1
    assert "MISSING_GCLOUD_CONFIG" in capsys.readouterr().out


def test_cli_hostile_input_returns_exit_code_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store, adapter, _ = _make_env(tmp_path)
    rc = main(["env", "../bad"], store=store, adapter=adapter)
    assert rc == 2
    assert "Error:" in capsys.readouterr().err


def test_cli_missing_profile_returns_exit_code_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store, adapter, _ = _make_env(tmp_path)
    rc = main(["env", "nonexistent"], store=store, adapter=adapter)
    assert rc == 1
    assert "Error:" in capsys.readouterr().err


def test_cli_create_impersonate_sa_and_kubeconfig_isolated(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store, adapter, _ = _make_env(tmp_path)
    sa = "deployer@my-proj.iam.gserviceaccount.com"
    rc = main(
        [
            "create",
            "--name",
            "k8s",
            "--universe",
            "gcp",
            "--auth-mode",
            "classic",
            "--project",
            "my-proj",
            "--impersonate-sa",
            sa,
            "--kubeconfig-isolated",
            "--no-auth",
        ],
        store=store,
        adapter=adapter,
    )
    assert rc == 0
    _ = capsys.readouterr()
    loaded = store.get("k8s")
    assert loaded.impersonate_service_account == sa
    assert loaded.kubeconfig_isolated is True


def test_cli_env_with_kubeconfig_isolated_exports_kubeconfig(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store, adapter, _ = _make_env(tmp_path)
    profile = Profile(
        name="k8s",
        gcloud_config="gcm-k8s",
        universe_domain="googleapis.com",
        project_prefix="",
        auth_mode=AuthMode.CLASSIC,
        kubeconfig_isolated=True,
    )
    store.upsert(profile)
    atomic_write_private(store.adc_file_for("k8s"), '{"type": "authorized_user"}')

    rc = main(["env", "k8s", "--shell", "bash"], store=store, adapter=adapter)
    assert rc == 0
    out = capsys.readouterr().out
    assert f"export KUBECONFIG={store.kubeconfig_file_for('k8s')}" in out


def test_cli_shell_init_auto_switch_emits_hook(capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["shell-init", "zsh", "--auto-switch"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "_gcm_auto_switch" in out
    assert "chpwd_functions" in out


def test_cli_exec_passes_flags_and_returns_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GCM_PROFILE", "other")
    store, adapter, runner = _make_env(tmp_path, fail_cmd="--help")
    _seed_profile(store, "work", with_adc=True)

    rc = main(["exec", "work", "--", "gcloud", "--help"], store=store, adapter=adapter)
    assert rc == 1
    assert ["gcloud", "--help"] in runner.calls


def test_cli_completion_outputs_script(capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["completion", "zsh"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "#compdef gcm gsw gauth" in out


def test_cli_pick_outputs_selected_profile(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("shutil.which", lambda _cmd: None)
    store, adapter, _ = _make_env(tmp_path)
    _seed_profile(store, "alpha")
    _seed_profile(store, "beta")
    prompter = _FakePrompter(choices=[1])

    rc = main(["pick"], store=store, adapter=adapter, prompter=prompter)
    assert rc == 0
    assert capsys.readouterr().out.strip() == "beta"


def test_cli_prompt_outputs_status_without_newline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store, adapter, _ = _make_env(tmp_path)
    _seed_profile(store, "work")

    rc = main(["prompt", "work"], store=store, adapter=adapter)
    assert rc == 0
    assert capsys.readouterr().out == "[gcm:work]"


def test_cli_auto_switch_respects_gcm_profile_and_presence(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, adapter, _ = _make_env(tmp_path)
    _seed_profile(store, "work", with_adc=True)
    workdir = tmp_path / "repo"
    workdir.mkdir()
    monkeypatch.chdir(workdir)
    monkeypatch.delenv("GCM_PROFILE", raising=False)

    # Absent .gcm-profile -> no output, exit 0
    assert main(["auto-switch", "--shell", "bash"], store=store, adapter=adapter) == 0
    assert capsys.readouterr().out == ""

    # Present .gcm-profile and GCM_PROFILE unset -> emits exports
    (workdir / ".gcm-profile").write_text("work\n", encoding="utf-8")
    assert main(["auto-switch", "--shell", "bash"], store=store, adapter=adapter) == 0
    assert "export CLOUDSDK_ACTIVE_CONFIG_NAME=gcm-work" in capsys.readouterr().out

    # GCM_PROFILE already matches target -> no output, exit 0
    monkeypatch.setenv("GCM_PROFILE", "work")
    assert main(["auto-switch", "--shell", "bash"], store=store, adapter=adapter) == 0
    assert capsys.readouterr().out == ""

    # Unknown profile in .gcm-profile -> no output, exit 0
    (workdir / ".gcm-profile").write_text("unknown\n", encoding="utf-8")
    assert main(["auto-switch", "--shell", "bash"], store=store, adapter=adapter) == 0
    assert capsys.readouterr().out == ""


def test_cli_set_and_show_updates_and_displays_profile(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store, adapter, _ = _make_env(tmp_path)
    assert (
        main(
            [
                "create",
                "--name",
                "work",
                "--universe",
                "gcp",
                "--auth-mode",
                "classic",
                "--no-auth",
            ],
            store=store,
            adapter=adapter,
        )
        == 0
    )
    _ = capsys.readouterr()

    rc = main(
        [
            "set",
            "work",
            "--project",
            "new-proj-123",
            "--region",
            "europe-west1",
            "--zone",
            "europe-west1-b",
            "--quota-project",
            "new-proj-123",
        ],
        store=store,
        adapter=adapter,
    )
    assert rc == 0
    _ = capsys.readouterr()

    assert main(["show", "work"], store=store, adapter=adapter) == 0
    out = capsys.readouterr().out
    assert "new-proj-123" in out
    assert "europe-west1" in out
    assert "europe-west1-b" in out

    assert main(["show", "work", "--json"], store=store, adapter=adapter) == 0
    json_out = json.loads(capsys.readouterr().out)
    assert json_out["project"] == "new-proj-123"
    assert json_out["region"] == "europe-west1"
    assert json_out["zone"] == "europe-west1-b"


def test_cli_docker_auth_podman_and_env_exports_registry_auth_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("REGISTRY_AUTH_FILE", raising=False)
    store, adapter, runner = _make_env(tmp_path, token_ok=True)
    profile = Profile(
        name="work",
        gcloud_config="gcm-work",
        universe_domain="googleapis.com",
        project_prefix="",
        auth_mode=AuthMode.CLASSIC,
        region="europe-west1",
    )
    store.upsert(profile)
    atomic_write_private(store.adc_file_for("work"), '{"type": "authorized_user"}')

    rc = main(["docker-auth", "work", "--engine", "podman"], store=store, adapter=adapter)
    assert rc == 0
    out = capsys.readouterr().out
    assert "europe-west1-docker.pkg.dev" in out
    assert "gsw work" in out
    assert any(c[:2] == ["podman", "login"] for c in runner.calls)

    rc_env = main(["env", "work", "--shell", "bash"], store=store, adapter=adapter)
    assert rc_env == 0
    env_out = capsys.readouterr().out
    assert f"export REGISTRY_AUTH_FILE={store.registry_auth_file_for('work')}" in env_out


def test_cli_auth_docker_flag_and_adc_only_rejection(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store, adapter, runner = _make_env(tmp_path, token_ok=True)
    profile = Profile(
        name="work",
        gcloud_config="gcm-work",
        universe_domain="googleapis.com",
        project_prefix="",
        auth_mode=AuthMode.CLASSIC,
        region="europe-west1",
    )
    store.upsert(profile)
    atomic_write_private(store.adc_file_for("work"), '{"type": "authorized_user"}')

    rc_bad = main(["auth", "work", "--adc-only", "--docker"], store=store, adapter=adapter)
    assert rc_bad == 1
    assert "--adc-only" in capsys.readouterr().err

    rc_ok = main(
        ["auth", "work", "--docker", "--engine", "docker"],
        store=store,
        adapter=adapter,
    )
    assert rc_ok == 0
    out = capsys.readouterr().out
    assert "europe-west1-docker.pkg.dev" in out
    assert any("configure-docker" in c for c in runner.calls)


def test_cli_create_and_set_registries_and_clear(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store, adapter, _ = _make_env(tmp_path)
    rc_create = main(
        [
            "create",
            "--name",
            "regp",
            "--universe",
            "gcp",
            "--auth-mode",
            "classic",
            "--registry",
            "europe-west1-docker.pkg.dev",
            "--registry",
            "us-docker.pkg.dev",
            "--no-auth",
        ],
        store=store,
        adapter=adapter,
    )
    assert rc_create == 0
    _ = capsys.readouterr()
    assert store.get("regp").registries == (
        "europe-west1-docker.pkg.dev",
        "us-docker.pkg.dev",
    )

    rc_set = main(
        ["set", "regp", "--registry", "asia-docker.pkg.dev"],
        store=store,
        adapter=adapter,
    )
    assert rc_set == 0
    assert store.get("regp").registries == ("asia-docker.pkg.dev",)

    rc_clear = main(["set", "regp", "--clear-registries"], store=store, adapter=adapter)
    assert rc_clear == 0
    assert store.get("regp").registries == ()


def test_cli_batch_auth_all_filters_and_continue_or_fail_fast(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store, adapter, runner = _make_env(tmp_path, token_ok=True)
    p1 = Profile(
        name="alpha",
        gcloud_config="gcm-alpha",
        universe_domain="googleapis.com",
        project_prefix="",
        auth_mode=AuthMode.CLASSIC,
        region="europe-west1",
    )
    p2 = Profile(
        name="beta",
        gcloud_config="gcm-beta",
        universe_domain="googleapis.com",
        project_prefix="",
        auth_mode=AuthMode.CLASSIC,
    )
    store.upsert(p1)
    store.upsert(p2)
    atomic_write_private(store.adc_file_for("alpha"), '{"type": "authorized_user"}')
    atomic_write_private(store.adc_file_for("beta"), '{"type": "authorized_user"}')
    atomic_write_private(store.registry_auth_file_for("alpha"), '{"auths":{}}')

    rc = main(["auth", "--all", "--engine", "podman"], store=store, adapter=adapter)
    assert rc == 0
    out = capsys.readouterr().out
    assert "PROFILE" in out
    assert "alpha" in out
    assert "beta" in out
    assert any(c[:2] == ["podman", "login"] for c in runner.calls)

    # --exclude skips alpha and --no-docker skips podman
    runner.calls.clear()
    rc_filt = main(
        ["auth", "--all", "--universe", "gcp", "--exclude", "alpha", "--no-docker"],
        store=store,
        adapter=adapter,
    )
    assert rc_filt == 0
    out_filt = capsys.readouterr().out
    assert "beta" in out_filt
    assert "alpha" not in out_filt
    assert not any(c[:2] == ["podman", "login"] for c in runner.calls)

    # Per-profile failure returns exit 1; --fail-fast stops after first failure
    store_fail, adapter_fail, _ = _make_env(tmp_path / "f", token_ok=False, fail_cmd="auth login")
    store_fail.upsert(p1)
    store_fail.upsert(p2)
    rc_cont = main(["auth", "--all", "--no-docker"], store=store_fail, adapter=adapter_fail)
    assert rc_cont == 1
    out_cont = capsys.readouterr().out
    assert "alpha" in out_cont and "beta" in out_cont

    rc_ff = main(
        ["auth", "--all", "--no-docker", "--fail-fast"], store=store_fail, adapter=adapter_fail
    )
    assert rc_ff == 1
    out_ff = capsys.readouterr().out
    assert "alpha" in out_ff and "beta" not in out_ff


def test_cli_batch_docker_auth_all_summary_and_filters(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store, adapter, runner = _make_env(tmp_path, token_ok=True)
    p1 = Profile(
        name="alpha",
        gcloud_config="gcm-alpha",
        universe_domain="googleapis.com",
        project_prefix="",
        auth_mode=AuthMode.CLASSIC,
        region="europe-west1",
    )
    p2 = Profile(
        name="beta",
        gcloud_config="gcm-beta",
        universe_domain="googleapis.com",
        project_prefix="",
        auth_mode=AuthMode.CLASSIC,
    )
    store.upsert(p1)
    store.upsert(p2)

    rc = main(["docker-auth", "--all", "--engine", "podman"], store=store, adapter=adapter)
    assert rc == 0
    out = capsys.readouterr().out
    assert "REGISTRY" in out
    assert "CLI" not in out
    assert "alpha" in out
    assert "beta" in out
    assert any(c[:2] == ["podman", "login"] for c in runner.calls)


@pytest.mark.parametrize(
    ("argv", "expected_rc"),
    [
        (["auth"], 2),
        (["auth", "work", "--all"], 2),
        (["auth", "--all", "--global"], 2),
        (["auth", "--all", "--registry", "europe-west1-docker.pkg.dev"], 2),
        (["auth", "work", "--universe", "gcp"], 2),
        (["auth", "work", "--exclude", "other"], 2),
        (["auth", "work", "--fail-fast"], 2),
        (["auth", "--all", "--no-docker", "--engine", "podman"], 2),
        (["auth", "--all", "--cli-only", "--adc-only"], 1),
        (["auth", "--all", "--adc-only", "--docker"], 1),
        (["docker-auth"], 2),
        (["docker-auth", "work", "--all"], 2),
        (["docker-auth", "--all", "--global"], 2),
        (["docker-auth", "--all", "--registry", "europe-west1-docker.pkg.dev"], 2),
        (["docker-auth", "work", "--universe", "gcp"], 2),
        (["docker-auth", "work", "--exclude", "other"], 2),
        (["docker-auth", "work", "--fail-fast"], 2),
    ],
)
def test_cli_batch_hostile_flag_combinations_fail_fast(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    expected_rc: int,
) -> None:
    store, adapter, runner = _make_env(tmp_path, token_ok=True)
    _seed_profile(store, "work", with_adc=True)

    rc = main(argv, store=store, adapter=adapter)
    assert rc == expected_rc
    assert "Error:" in capsys.readouterr().err
    assert runner.calls == []


def test_cli_env_double_dash_rejects_flag_like_profile_hostile(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store, adapter, _ = _make_env(tmp_path)
    _seed_profile(store, "work", with_adc=True)
    rc = main(["env", "--shell", "bash", "--", "--global"], store=store, adapter=adapter)
    assert rc == 2
    assert "Error:" in capsys.readouterr().err


def test_cli_batch_docker_auth_all_failure_and_fail_fast(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store, adapter, _ = _make_env(tmp_path, token_ok=False)
    for name in ("alpha", "beta"):
        store.upsert(
            Profile(
                name=name,
                gcloud_config=f"gcm-{name}",
                universe_domain="googleapis.com",
                project_prefix="",
                auth_mode=AuthMode.CLASSIC,
                region="europe-west1",
            )
        )
    rc_cont = main(["docker-auth", "--all", "--engine", "podman"], store=store, adapter=adapter)
    assert rc_cont == 1
    out_cont = capsys.readouterr().out
    assert "alpha" in out_cont and "beta" in out_cont

    rc_ff = main(
        ["docker-auth", "--all", "--engine", "podman", "--fail-fast"],
        store=store,
        adapter=adapter,
    )
    assert rc_ff == 1
    out_ff = capsys.readouterr().out
    assert "alpha" in out_ff and "beta" not in out_ff


def test_cli_doctor_live_and_profile_filter(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    for var in (
        "CLOUDSDK_CONFIG",
        "CLOUDSDK_CORE_UNIVERSE_DOMAIN",
        "CLOUDSDK_CORE_PROJECT",
        "CLOUDSDK_CORE_ACCOUNT",
        "GOOGLE_CLOUD_UNIVERSE_DOMAIN",
        "GCM_PROFILE",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "REGISTRY_AUTH_FILE",
    ):
        monkeypatch.delenv(var, raising=False)
    store, adapter, _ = _make_env(tmp_path, token_ok=True, fail_cmd="projects describe")
    _seed_profile(store, "work", with_adc=True)
    rc = main(["doctor", "--live", "--profile", "work"], store=store, adapter=adapter)
    assert rc == 0
    assert "PROJECT_CHECK_FAILED" in capsys.readouterr().out

    store_exp, adapter_exp, _ = _make_env(tmp_path / "exp", token_ok=False)
    _seed_profile(store_exp, "work", with_adc=True)
    rc_exp = main(["doctor", "--live", "--profile", "work"], store=store_exp, adapter=adapter_exp)
    assert rc_exp == 1
    out_exp = capsys.readouterr().out
    assert "CLI_TOKEN_EXPIRED" in out_exp
    assert "ADC_TOKEN_EXPIRED" in out_exp


@pytest.mark.parametrize("flag", ["-V", "--version"])
def test_cli_version_flag_outputs_package_version(
    flag: str, capsys: pytest.CaptureFixture[str]
) -> None:
    from gcloud_config_manager import __version__

    with pytest.raises(SystemExit) as exc_info:
        main([flag])
    assert exc_info.value.code == 0
    assert capsys.readouterr().out.strip() == f"gcm {__version__}"
