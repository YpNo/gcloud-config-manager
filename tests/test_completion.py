"""Tests for shell completion, interactive picker, and .gcm-profile directory lookup."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from gcloud_config_manager.completion import pick_profile, read_dir_profile, render_completion
from gcloud_config_manager.errors import StoreError, ValidationError
from gcloud_config_manager.models import AuthMode, Profile, ShellKind
from gcloud_config_manager.ports import CommandResult
from gcloud_config_manager.store import GcmPaths, ProfileStore


class FakeFzfRunner:
    def __init__(self, stdout: str = "org-a\n", returncode: int = 0) -> None:
        self.calls: list[tuple[list[str], str | None]] = []
        self._stdout = stdout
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
        del env, timeout, capture_output, discard_stdout
        self.calls.append((list(argv), input))
        return CommandResult(returncode=self._rc, stdout=self._stdout, stderr="")


class FakeChoosePrompter:
    def __init__(self, choice: int = 0) -> None:
        self._choice = choice

    def ask(self, prompt: str, *, default: str | None = None) -> str:
        del prompt
        return default or ""

    def choose(self, prompt: str, options: Sequence[str], *, default_index: int = 0) -> int:
        del prompt, options, default_index
        return self._choice

    def confirm(self, prompt: str, *, default: bool = False) -> bool:
        del prompt
        return default


def _seed_two(tmp_path: Path) -> ProfileStore:
    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))
    for name in ("dev", "org-a"):
        store.upsert(
            Profile(
                name=name,
                gcloud_config=f"gcm-{name}",
                universe_domain="googleapis.com" if name == "dev" else "s3nsapis.fr",
                project_prefix="" if name == "dev" else "s3ns",
                auth_mode=AuthMode.CLASSIC if name == "dev" else AuthMode.WIF,
            )
        )
    return store


@pytest.mark.parametrize("shell", [ShellKind.ZSH, ShellKind.BASH, ShellKind.FISH])
def test_render_completion_all_shells(shell: ShellKind) -> None:
    out = render_completion(shell)
    assert "exec" in out
    assert "docker-auth" in out
    assert "completion" in out
    assert "gsw" in out


def test_pick_profile_fzf_and_stdlib_fallback(tmp_path: Path) -> None:
    store = _seed_two(tmp_path)
    runner = FakeFzfRunner(stdout="org-a\n", returncode=0)
    picked = pick_profile(store, runner, FakeChoosePrompter(), has_fzf=lambda: True)
    assert picked == "org-a"
    assert runner.calls[0][0][0] == "fzf"
    assert runner.calls[0][1] == "dev\norg-a\n"

    # Fallback to stdlib menu when fzf is absent
    picked_menu = pick_profile(store, runner, FakeChoosePrompter(choice=0), has_fzf=lambda: False)
    assert picked_menu == "dev"


def test_pick_profile_empty_store_raises(tmp_path: Path) -> None:
    store = ProfileStore(GcmPaths(tmp_path / "gcm", tmp_path / "gcloud"))
    with pytest.raises(StoreError):
        pick_profile(store, FakeFzfRunner(), FakeChoosePrompter(), has_fzf=lambda: False)


def test_read_dir_profile_walks_up_and_enforces_boundaries(tmp_path: Path) -> None:
    home = tmp_path / "home"
    repo = home / "work" / "infra"
    nested = repo / "envs" / "prod"
    nested.mkdir(parents=True)

    # Outside home should not be read
    (tmp_path / ".gcm-profile").write_text("evil\n", encoding="utf-8")
    assert read_dir_profile(nested, home_dir=home) is None

    # Valid .gcm-profile inside repo
    (repo / ".gcm-profile").write_text("org-a\n", encoding="utf-8")
    assert read_dir_profile(nested, home_dir=home) == "org-a"

    # Hostile content (>64 bytes or invalid name or symlink) is rejected
    (nested / ".gcm-profile").write_text("../evil\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        read_dir_profile(nested, home_dir=home)

    (nested / ".gcm-profile").unlink()
    (nested / ".gcm-profile").symlink_to(repo / ".gcm-profile")
    with pytest.raises(ValidationError):
        read_dir_profile(nested, home_dir=home)
