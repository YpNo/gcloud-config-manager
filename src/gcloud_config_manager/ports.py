"""Boundary ports and concrete runtime adapters for subprocesses, prompts, and time."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol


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
        timeout: float = 30.0,
        capture_output: bool = True,
        discard_stdout: bool = False,
    ) -> CommandResult: ...


class Prompter(Protocol):
    """Port for interactive CLI prompts."""

    def ask(self, prompt: str, *, default: str | None = None) -> str: ...

    def choose(self, prompt: str, options: Sequence[str], *, default_index: int = 0) -> int: ...

    def confirm(self, prompt: str, *, default: bool = False) -> bool: ...


class Clock(Protocol):
    """Port for current UTC time."""

    def now(self) -> datetime: ...


class SubprocessRunner:
    """Concrete ``CommandRunner`` executing argv lists with ``shell=False``."""

    def run(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        timeout: float = 30.0,
        capture_output: bool = True,
        discard_stdout: bool = False,
    ) -> CommandResult:
        stdout_target = (
            subprocess.DEVNULL if discard_stdout else (subprocess.PIPE if capture_output else None)
        )
        stderr_target = subprocess.PIPE if capture_output else None
        merged_env = dict(env) if env is not None else dict(os.environ)
        completed = subprocess.run(  # noqa: S603 - argv list with shell=False
            list(argv),
            shell=False,
            check=False,
            env=merged_env,
            timeout=timeout,
            text=True,
            stdout=stdout_target,
            stderr=stderr_target,
        )
        return CommandResult(
            returncode=completed.returncode,
            stdout="" if discard_stdout else (completed.stdout or ""),
            stderr=completed.stderr or "",
        )


class SystemClock:
    """Concrete ``Clock`` returning UTC timestamps."""

    def now(self) -> datetime:
        return datetime.now(UTC)
