"""Boundary ports and concrete runtime adapters for subprocesses, prompts, and time."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from gcloud_config_manager.errors import GcloudError


@dataclass(frozen=True, slots=True)
class CommandResult:
    """Outcome of a subprocess invocation."""

    returncode: int
    stdout: str = ""
    stderr: str = ""


class CommandRunner(Protocol):
    """Port for executing external CLI commands without shell interpolation."""

    def run(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        timeout: float | None = 30.0,
        capture_output: bool = True,
        discard_stdout: bool = False,
        input: str | None = None,
    ) -> CommandResult: ...


class Prompter(Protocol):
    """Port for interactive CLI prompts."""

    def ask(self, prompt: str, *, default: str | None = None) -> str: ...

    def choose(self, prompt: str, options: Sequence[str], *, default_index: int = 0) -> int: ...

    def confirm(self, prompt: str, *, default: bool = False) -> bool: ...


class SubprocessRunner:
    """Concrete ``CommandRunner`` executing argv lists with ``shell=False``."""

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
        stdout_target = (
            subprocess.DEVNULL if discard_stdout else (subprocess.PIPE if capture_output else None)
        )
        stderr_target = subprocess.PIPE if capture_output else None
        merged_env = dict(env) if env is not None else dict(os.environ)
        try:
            completed = subprocess.run(  # noqa: S603 - argv list with shell=False
                list(argv),
                shell=False,
                check=False,
                env=merged_env,
                timeout=timeout,
                text=True,
                input=input,
                stdout=stdout_target,
                stderr=stderr_target,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            cmd_name = argv[0] if argv else "<empty>"
            raise GcloudError(f"Command {cmd_name!r} failed: {exc}") from exc
        return CommandResult(
            returncode=completed.returncode,
            stdout="" if discard_stdout else (completed.stdout or ""),
            stderr=completed.stderr or "",
        )
