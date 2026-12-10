"""Multi-profile batch token refresh orchestration for CLI, ADC, and Artifact Registry."""

from __future__ import annotations

import shutil
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from gcloud_config_manager.errors import AuthError, GcmError, StoreError, ValidationError
from gcloud_config_manager.gcloud import GcloudAdapter
from gcloud_config_manager.models import ContainerEngine, Profile
from gcloud_config_manager.ports import CommandRunner
from gcloud_config_manager.registry import (
    authenticate_registry,
    detect_container_engine,
    has_resolvable_registry,
)
from gcloud_config_manager.store import ProfileStore
from gcloud_config_manager.universes import UNIVERSE_PRESETS
from gcloud_config_manager.validation import validate_profile_name, validate_universe_domain


class DockerRefreshPolicy(StrEnum):
    """Policy governing Artifact Registry refresh during ``gcm auth --all``."""

    NONE = "none"
    EXISTING = "existing"
    ALL = "all"


class ProfileRefreshOutcome(StrEnum):
    """Per-profile summary outcome in a batch refresh report."""

    OK = "ok"
    CACHED = "cached"
    SKIPPED = "skipped"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class ProfileRefreshResult:
    """Outcome of refreshing one profile in batch mode."""

    profile: str
    universe: str
    cli_state: str
    adc_state: str
    registry_state: str
    outcome: ProfileRefreshOutcome
    error: str | None = None


@dataclass(frozen=True, slots=True)
class BatchRefreshReport:
    """Aggregated results for a multi-profile refresh run."""

    results: tuple[ProfileRefreshResult, ...]

    @property
    def has_failures(self) -> bool:
        return any(r.outcome == ProfileRefreshOutcome.FAILED for r in self.results)


type ProfileStartCallback = Callable[[Profile, int, int], None]


def _resolve_universe_filter(universe: str) -> str:
    if universe in UNIVERSE_PRESETS:
        return UNIVERSE_PRESETS[universe].universe_domain
    return validate_universe_domain(universe)


def select_profiles(
    store: ProfileStore,
    *,
    universe: str | None = None,
    exclude: Sequence[str] = (),
) -> list[Profile]:
    """Select and deterministically sort managed profiles matching optional filters."""
    target_domain = _resolve_universe_filter(universe) if universe is not None else None
    validated_excludes = [validate_profile_name(raw_name) for raw_name in exclude]

    loaded = store.load()
    if not loaded:
        raise StoreError("No managed profiles found. Run 'gcm create' or 'gcm import' first.")

    excluded: set[str] = set()
    for valid_name in validated_excludes:
        if valid_name not in loaded:
            raise ValidationError(f"Unknown profile in --exclude: {valid_name!r}")
        excluded.add(valid_name)

    selected = [
        loaded[name]
        for name in sorted(loaded)
        if name not in excluded
        and (target_domain is None or loaded[name].universe_domain == target_domain)
    ]
    if not selected:
        raise StoreError("No profiles match the requested filters.")
    return selected


def _resolve_upfront_engine(
    engine: ContainerEngine,
    runner: CommandRunner,
    which: Callable[[str], str | None],
) -> ContainerEngine:
    if engine != ContainerEngine.AUTO:
        return engine
    targets = detect_container_engine(runner, which=which)
    if len(targets) > 1:
        return ContainerEngine.BOTH
    return targets[0]


def _needs_registry_upfront(
    store: ProfileStore,
    profiles: Sequence[Profile],
    policy: DockerRefreshPolicy,
    *,
    adc_only: bool,
) -> bool:
    if policy == DockerRefreshPolicy.NONE or adc_only:
        return False
    if policy == DockerRefreshPolicy.ALL:
        return any(has_resolvable_registry(p) for p in profiles)
    for prof in profiles:
        try:
            reg_file = store.registry_auth_file_for(prof.name)
        except ValidationError:
            continue
        if reg_file.is_file() and has_resolvable_registry(prof):
            return True
    return False


def _refresh_profile_registry(
    store: ProfileStore,
    runner: CommandRunner,
    profile: Profile,
    policy: DockerRefreshPolicy,
    engine: ContainerEngine,
    *,
    adc_only: bool,
    which: Callable[[str], str | None],
) -> str:
    if policy == DockerRefreshPolicy.NONE or adc_only:
        return "skipped"
    reg_file = store.registry_auth_file_for(profile.name)
    if policy == DockerRefreshPolicy.EXISTING:
        if not reg_file.is_file():
            return "skipped"
        if not has_resolvable_registry(profile):
            raise ValidationError(
                f"Registry auth file exists at {reg_file} for {profile.name!r}, "
                "but no --region or --registry is configured; set them or remove the stale file."
            )
    elif not has_resolvable_registry(profile):
        return "skipped"
    authenticate_registry(store, runner, profile, engine=engine, global_mode=False, which=which)
    return "authenticated"


def _failed_result(
    profile: Profile,
    cli_state: str,
    adc_state: str,
    registry_state: str,
    exc: GcmError,
) -> ProfileRefreshResult:
    return ProfileRefreshResult(
        profile.name,
        profile.universe_domain,
        cli_state,
        adc_state,
        registry_state,
        ProfileRefreshOutcome.FAILED,
        str(exc),
    )


def _step_cli(adapter: GcloudAdapter, profile: Profile, *, force: bool, adc_only: bool) -> str:
    if adc_only:
        return "skipped"
    if force or not adapter.is_cli_token_valid(profile):
        adapter.login_cli(profile)
        return "authenticated"
    return "cached"


def _step_adc(adapter: GcloudAdapter, profile: Profile, *, force: bool, cli_only: bool) -> str:
    if cli_only:
        return "skipped"
    if force or not adapter.is_adc_token_valid(profile):
        adapter.login_adc_isolated(profile)
        return "authenticated"
    return "cached"


def _refresh_one_auth(
    store: ProfileStore,
    adapter: GcloudAdapter,
    profile: Profile,
    *,
    force: bool,
    cli_only: bool,
    adc_only: bool,
    docker_policy: DockerRefreshPolicy,
    engine: ContainerEngine,
    which: Callable[[str], str | None],
) -> ProfileRefreshResult:
    try:
        cli_state = _step_cli(adapter, profile, force=force, adc_only=adc_only)
    except GcmError as exc:
        return _failed_result(profile, "failed", "skipped", "skipped", exc)

    try:
        adc_state = _step_adc(adapter, profile, force=force, cli_only=cli_only)
    except GcmError as exc:
        return _failed_result(profile, cli_state, "failed", "skipped", exc)

    try:
        reg_state = _refresh_profile_registry(
            store,
            adapter.runner,
            profile,
            docker_policy,
            engine,
            adc_only=adc_only,
            which=which,
        )
    except GcmError as exc:
        return _failed_result(profile, cli_state, adc_state, "failed", exc)

    outcome = (
        ProfileRefreshOutcome.OK
        if "authenticated" in (cli_state, adc_state, reg_state)
        else ProfileRefreshOutcome.CACHED
    )
    return ProfileRefreshResult(
        profile.name, profile.universe_domain, cli_state, adc_state, reg_state, outcome
    )


def _refresh_one_registry(
    store: ProfileStore,
    runner: CommandRunner,
    profile: Profile,
    engine: ContainerEngine,
    which: Callable[[str], str | None],
) -> ProfileRefreshResult:
    try:
        reg_state = _refresh_profile_registry(
            store,
            runner,
            profile,
            DockerRefreshPolicy.ALL,
            engine,
            adc_only=False,
            which=which,
        )
    except GcmError as exc:
        return _failed_result(profile, "skipped", "skipped", "failed", exc)
    outcome = (
        ProfileRefreshOutcome.OK if reg_state == "authenticated" else ProfileRefreshOutcome.SKIPPED
    )
    return ProfileRefreshResult(
        profile.name, profile.universe_domain, "skipped", "skipped", reg_state, outcome
    )


def refresh_all_auth(
    store: ProfileStore,
    adapter: GcloudAdapter,
    *,
    force: bool = False,
    cli_only: bool = False,
    adc_only: bool = False,
    docker_policy: DockerRefreshPolicy = DockerRefreshPolicy.EXISTING,
    engine: ContainerEngine = ContainerEngine.AUTO,
    universe: str | None = None,
    exclude: Sequence[str] = (),
    fail_fast: bool = False,
    on_profile_start: ProfileStartCallback | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> BatchRefreshReport:
    """Refresh CLI, isolated ADC, and optional Artifact Registry tokens across profiles."""
    if cli_only and adc_only:
        raise AuthError("Cannot combine --cli-only and --adc-only")
    if adc_only and docker_policy == DockerRefreshPolicy.ALL:
        raise AuthError("Cannot combine --adc-only and --docker (CLI token required)")

    profiles = select_profiles(store, universe=universe, exclude=exclude)
    resolved_engine = (
        _resolve_upfront_engine(engine, adapter.runner, which)
        if _needs_registry_upfront(store, profiles, docker_policy, adc_only=adc_only)
        else engine
    )

    results: list[ProfileRefreshResult] = []
    total = len(profiles)
    for idx, profile in enumerate(profiles, start=1):
        if on_profile_start is not None:
            on_profile_start(profile, idx, total)
        res = _refresh_one_auth(
            store,
            adapter,
            profile,
            force=force,
            cli_only=cli_only,
            adc_only=adc_only,
            docker_policy=docker_policy,
            engine=resolved_engine,
            which=which,
        )
        results.append(res)
        if fail_fast and res.outcome == ProfileRefreshOutcome.FAILED:
            break
    return BatchRefreshReport(tuple(results))


def refresh_all_registries(
    store: ProfileStore,
    runner: CommandRunner,
    *,
    engine: ContainerEngine = ContainerEngine.AUTO,
    universe: str | None = None,
    exclude: Sequence[str] = (),
    fail_fast: bool = False,
    on_profile_start: ProfileStartCallback | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> BatchRefreshReport:
    """Refresh Artifact Registry credentials across selected profiles."""
    profiles = select_profiles(store, universe=universe, exclude=exclude)
    resolved_engine = (
        _resolve_upfront_engine(engine, runner, which)
        if any(has_resolvable_registry(p) for p in profiles)
        else engine
    )

    results: list[ProfileRefreshResult] = []
    total = len(profiles)
    for idx, profile in enumerate(profiles, start=1):
        if on_profile_start is not None:
            on_profile_start(profile, idx, total)
        res = _refresh_one_registry(store, runner, profile, resolved_engine, which)
        results.append(res)
        if fail_fast and res.outcome == ProfileRefreshOutcome.FAILED:
            break
    return BatchRefreshReport(tuple(results))


def format_batch_report(report: BatchRefreshReport, *, include_auth_cols: bool = True) -> str:
    """Format an aligned summary table (and non-secret error details) for a batch refresh."""
    headers = (
        ["PROFILE", "UNIVERSE", "CLI", "ADC", "REGISTRY", "RESULT"]
        if include_auth_cols
        else ["PROFILE", "UNIVERSE", "REGISTRY", "RESULT"]
    )
    rows: list[list[str]] = [headers]
    for item in report.results:
        if include_auth_cols:
            rows.append(
                [
                    item.profile,
                    item.universe,
                    item.cli_state,
                    item.adc_state,
                    item.registry_state,
                    item.outcome.value.upper(),
                ]
            )
        else:
            rows.append(
                [item.profile, item.universe, item.registry_state, item.outcome.value.upper()]
            )

    widths = [max(len(r[col]) for r in rows) for col in range(len(headers))]
    lines = ["  ".join(cell.ljust(widths[idx]) for idx, cell in enumerate(row)) for row in rows]
    errors = [f"  - {item.profile}: {item.error}" for item in report.results if item.error]
    if errors:
        lines.append("")
        lines.append("Failures:")
        lines.extend(errors)
    return "\n".join(lines)
