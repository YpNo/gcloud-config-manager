"""Interactive onboarding wizard, config importer, and profile removal."""

from __future__ import annotations

import configparser
import json
import shutil
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from gcloud_config_manager.errors import ValidationError, WifConfigError
from gcloud_config_manager.gcloud import GcloudAdapter
from gcloud_config_manager.models import AuthMode, Profile, UniversePreset
from gcloud_config_manager.ports import Prompter
from gcloud_config_manager.store import ProfileStore, atomic_write_private, ensure_private_dir
from gcloud_config_manager.universes import UNIVERSE_PRESETS, find_preset_by_domain, get_preset
from gcloud_config_manager.validation import (
    read_no_symlink,
    validate_gcloud_config_name,
    validate_profile,
    validate_profile_name,
    validate_project_prefix,
    validate_universe_domain,
    validate_wif_audience,
    validate_wif_login_config,
)

_DEFAULT_REGIONS: dict[str, tuple[str, str]] = {
    "s3nsapis.fr": ("u-france-east1", "u-france-east1-c"),
    "apis-berlin-build0.goog": ("u-germany-northeast1", "u-germany-northeast1-a"),
}


class ConsolePrompter:
    """Stdlib interactive prompter reading from stdin."""

    def ask(self, prompt: str, *, default: str | None = None) -> str:
        suffix = f" [{default}]" if default is not None else ""
        raw = input(f"{prompt}{suffix}: ").strip()
        return raw if raw else (default or "")

    def choose(self, prompt: str, options: Sequence[str], *, default_index: int = 0) -> int:
        print(prompt)
        for idx, opt in enumerate(options, start=1):
            marker = "*" if idx - 1 == default_index else " "
            print(f"  {marker} {idx}) {opt}")
        while True:
            raw = input(f"Choice [{default_index + 1}]: ").strip()
            if not raw:
                return default_index
            if raw.isdigit() and 1 <= int(raw) <= len(options):
                return int(raw) - 1
            print(f"Please enter a number between 1 and {len(options)}.")

    def confirm(self, prompt: str, *, default: bool = False) -> bool:
        hint = "Y/n" if default else "y/N"
        raw = input(f"{prompt} [{hint}]: ").strip().lower()
        if not raw:
            return default
        return raw in {"y", "yes", "o", "oui"}


@dataclass(frozen=True, slots=True)
class CreateRequest:
    """Parameters for ``gcm create`` (used by flags or interactive wizard)."""

    name: str | None = None
    universe: str | None = None
    universe_domain: str | None = None
    project_prefix: str | None = None
    auth_mode: AuthMode | None = None
    gcloud_config: str | None = None
    project: str | None = None
    quota_project: str | None = None
    billing_project: str | None = None
    user_project_override: bool | None = None
    region: str | None = None
    zone: str | None = None
    wif_login_config: str | None = None
    wif_audience: str | None = None
    authenticate_now: bool | None = None
    impersonate_service_account: str | None = None
    kubeconfig_isolated: bool | None = None
    registries: tuple[str, ...] | None = None
    web_domain: str | None = None


@dataclass(slots=True)
class ImportReport:
    """Summary of ``gcm import`` results."""

    imported: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _resolve_universe(
    req: CreateRequest,
    prompter: Prompter,
) -> tuple[str, str, str | None, bool]:
    """Return ``(universe_domain, project_prefix, web_domain, requires_wif)``."""
    if req.universe_domain is not None:
        domain = validate_universe_domain(req.universe_domain)
        prefix = validate_project_prefix(req.project_prefix or "")
        preset = find_preset_by_domain(domain)
        web_dom = (
            validate_universe_domain(req.web_domain)
            if req.web_domain
            else (preset.web_domain if preset else None)
        )
        return domain, prefix, web_dom, domain != "googleapis.com"

    if req.universe is not None:
        preset = get_preset(req.universe)
        return preset.universe_domain, preset.project_prefix, preset.web_domain, preset.requires_wif

    preset_list: list[UniversePreset] = list(UNIVERSE_PRESETS.values())
    labels = [f"{p.name} ({p.universe_domain} — {p.description})" for p in preset_list]
    labels.append("custom (specify universe_domain & project_prefix)")
    choice = prompter.choose("Select target Google Cloud universe:", labels, default_index=0)
    if choice < len(preset_list):
        picked = preset_list[choice]
        return picked.universe_domain, picked.project_prefix, picked.web_domain, picked.requires_wif

    domain = validate_universe_domain(prompter.ask("Universe domain (e.g. s3nsapis.fr)"))
    prefix = validate_project_prefix(
        prompter.ask("Project prefix (e.g. s3ns, eu0, or empty)", default="")
    )
    return domain, prefix, None, domain != "googleapis.com"


def _resolve_auth_mode(
    req: CreateRequest,
    prompter: Prompter,
    requires_wif: bool,
) -> AuthMode:
    if req.auth_mode is not None:
        if requires_wif and req.auth_mode != AuthMode.WIF:
            raise ValidationError("Sovereign universes require Workforce Identity Federation (wif)")
        return req.auth_mode
    if requires_wif:
        return AuthMode.WIF
    idx = prompter.choose(
        "Select authentication mode:",
        ["classic (Google Account OAuth)", "wif (Workforce Identity Federation)"],
        default_index=0,
    )
    return AuthMode.CLASSIC if idx == 0 else AuthMode.WIF


def _generate_and_validate_wif(
    audience: str,
    output_file: Path,
    universe_domain: str,
    web_domain: str | None,
    adapter: GcloudAdapter,
) -> str:
    validated_audience = validate_wif_audience(audience)
    ensure_private_dir(output_file.parent)
    adapter.create_wif_login_config(validated_audience, output_file, universe_domain)
    validate_wif_login_config(output_file, universe_domain, allowed_web_domain=web_domain)
    return str(output_file)


def _resolve_wif_config(
    name: str,
    universe_domain: str,
    web_domain: str | None,
    req: CreateRequest,
    store: ProfileStore,
    adapter: GcloudAdapter,
    prompter: Prompter,
) -> str:
    if req.wif_login_config:
        wif_path = Path(req.wif_login_config).expanduser()
        validate_wif_login_config(wif_path, universe_domain, allowed_web_domain=web_domain)
        return str(wif_path)

    default_out = store.paths.gcloud_config_dir / f"wif-login-{name}.json"
    if req.wif_audience:
        return _generate_and_validate_wif(
            req.wif_audience, default_out, universe_domain, web_domain, adapter
        )

    idx = prompter.choose(
        "How do you want to configure WIF login-config?",
        [
            "Import an existing WIF login-config JSON file",
            "Generate via `gcloud iam workforce-pools create-login-config`",
        ],
        default_index=0,
    )
    if idx == 0:
        wif_path = Path(prompter.ask("Path to WIF login-config JSON")).expanduser()
        validate_wif_login_config(wif_path, universe_domain, allowed_web_domain=web_domain)
        return str(wif_path)

    audience = prompter.ask(
        "Workforce pool provider audience (locations/global/workforcePools/...)"
    )
    return _generate_and_validate_wif(audience, default_out, universe_domain, web_domain, adapter)


def _opt_ask(
    req_val: str | None,
    prompter: Prompter,
    label: str,
    *,
    default: str | None = None,
    interactive: bool,
) -> str | None:
    if req_val is not None:
        return req_val or None
    if not interactive:
        return default
    ans = prompter.ask(label, default=default or "")
    return ans or None


def _opt_confirm(
    req_val: bool | None,
    prompter: Prompter,
    label: str,
    *,
    default: bool,
    interactive: bool,
) -> bool:
    if req_val is not None:
        return req_val
    return prompter.confirm(label, default=default) if interactive else default


def _collect_optional_fields(
    req: CreateRequest,
    domain: str,
    prompter: Prompter,
    *,
    interactive: bool,
) -> dict[str, str | bool | None]:
    project = _opt_ask(
        req.project, prompter, "Default project ID (optional)", interactive=interactive
    )
    quota_project = _opt_ask(
        req.quota_project,
        prompter,
        "ADC quota project ID (optional)",
        default=project,
        interactive=interactive,
    )
    billing_project = _opt_ask(
        req.billing_project,
        prompter,
        "Billing project override (optional)",
        interactive=interactive,
    )
    user_override = _opt_confirm(
        req.user_project_override,
        prompter,
        "Enable USER_PROJECT_OVERRIDE?",
        default=bool(billing_project),
        interactive=interactive and bool(billing_project),
    )
    def_region, def_zone = _DEFAULT_REGIONS.get(domain, ("", ""))
    region = _opt_ask(
        req.region,
        prompter,
        "Default compute region (optional)",
        default=def_region or None,
        interactive=interactive,
    )
    zone = _opt_ask(
        req.zone,
        prompter,
        "Default compute zone (optional)",
        default=def_zone or None,
        interactive=interactive,
    )
    impersonate_sa = _opt_ask(
        req.impersonate_service_account,
        prompter,
        "Impersonate service account (optional)",
        interactive=interactive,
    )
    kubeconfig_isolated = _opt_confirm(
        req.kubeconfig_isolated,
        prompter,
        "Isolate KUBECONFIG per profile?",
        default=False,
        interactive=interactive,
    )
    return {
        "project": project,
        "quota_project": quota_project,
        "billing_project": billing_project,
        "user_project_override": user_override,
        "region": region,
        "zone": zone,
        "impersonate_service_account": impersonate_sa,
        "kubeconfig_isolated": kubeconfig_isolated,
    }


def _maybe_authenticate(
    req: CreateRequest,
    profile: Profile,
    adapter: GcloudAdapter,
    prompter: Prompter,
    *,
    interactive: bool,
) -> None:
    should_auth = (
        req.authenticate_now
        if req.authenticate_now is not None
        else (
            prompter.confirm("Authenticate now (CLI + isolated ADC)?", default=True)
            if interactive
            else False
        )
    )
    if should_auth:
        adapter.authenticate(profile)


def create_profile(
    store: ProfileStore,
    adapter: GcloudAdapter,
    prompter: Prompter,
    request: CreateRequest | None = None,
) -> Profile:
    """Create a managed profile + gcloud named config and optionally authenticate."""
    req = request or CreateRequest()
    interactive = request is None
    name = validate_profile_name(req.name or prompter.ask("Profile name (e.g. prod, dev)"))
    domain, prefix, web_domain, requires_wif = _resolve_universe(req, prompter)
    auth_mode = _resolve_auth_mode(req, prompter, requires_wif)

    default_cfg = f"s3ns-{name}" if prefix == "s3ns" else name
    gcloud_cfg = validate_gcloud_config_name(
        req.gcloud_config
        or (
            prompter.ask("gcloud configuration name", default=default_cfg)
            if interactive
            else default_cfg
        )
    )
    wif_path = (
        _resolve_wif_config(name, domain, web_domain, req, store, adapter, prompter)
        if auth_mode == AuthMode.WIF
        else None
    )
    opts = _collect_optional_fields(req, domain, prompter, interactive=interactive)
    profile = validate_profile(
        Profile(
            name=name,
            gcloud_config=gcloud_cfg,
            universe_domain=domain,
            project_prefix=prefix,
            auth_mode=auth_mode,
            project=opts["project"] if isinstance(opts["project"], str) else None,
            quota_project=opts["quota_project"] if isinstance(opts["quota_project"], str) else None,
            billing_project=(
                opts["billing_project"] if isinstance(opts["billing_project"], str) else None
            ),
            user_project_override=bool(opts["user_project_override"]),
            region=opts["region"] if isinstance(opts["region"], str) else None,
            zone=opts["zone"] if isinstance(opts["zone"], str) else None,
            wif_login_config=wif_path,
            impersonate_service_account=(
                opts["impersonate_service_account"]
                if isinstance(opts["impersonate_service_account"], str)
                else None
            ),
            kubeconfig_isolated=bool(opts["kubeconfig_isolated"]),
            registries=req.registries or (),
            web_domain=req.web_domain or None,
        )
    )
    adapter.ensure_named_config(profile)
    store.upsert(profile)
    _maybe_authenticate(req, profile, adapter, prompter, interactive=interactive)
    return profile


def _find_wif_file(gcloud_dir: Path, name: str, domain: str, web_domain: str | None) -> str | None:
    candidate = gcloud_dir / f"wif-login-{name}.json"
    if candidate.is_file() and not candidate.is_symlink():
        try:
            validate_wif_login_config(candidate, domain, allowed_web_domain=web_domain)
            return str(candidate)
        except WifConfigError:
            return None
    return None


def import_existing(store: ProfileStore, *, force: bool = False) -> ImportReport:
    """Import existing ``~/.config/gcloud`` configurations and ``*_default_credentials.json``."""
    report = ImportReport()
    cfg_dir = store.paths.gcloud_config_dir / "configurations"
    if not cfg_dir.is_dir():
        return report

    existing = store.load()
    for cfg_file in sorted(cfg_dir.glob("config_*")):
        gcloud_cfg = cfg_file.name.removeprefix("config_")
        if gcloud_cfg == "default" or cfg_file.is_symlink() or not cfg_file.is_file():
            continue
        name = gcloud_cfg.removeprefix("s3ns-")
        if name in existing and not force:
            report.skipped.append(name)
            continue
        profile = _build_imported_profile(name, gcloud_cfg, cfg_file, store, report, force=force)
        if profile is not None:
            existing[name] = profile
            report.imported.append(name)

    if report.imported:
        store.save(existing)
    return report


def _read_gcloud_ini(cfg_file: Path) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(read_no_symlink(cfg_file))
    return parser


def _build_imported_profile(
    name: str,
    gcloud_cfg: str,
    cfg_file: Path,
    store: ProfileStore,
    report: ImportReport,
    *,
    force: bool,
) -> Profile | None:
    try:
        parser = _read_gcloud_ini(cfg_file)
    except configparser.Error as exc:
        report.warnings.append(f"{name}: malformed gcloud config ({exc})")
        return None
    domain = (
        parser.get("core", "universe_domain", fallback="googleapis.com").strip() or "googleapis.com"
    )
    preset = find_preset_by_domain(domain)
    account = parser.get("core", "account", fallback=None)
    project = parser.get("core", "project", fallback=None)
    is_wif = domain != "googleapis.com" or (
        account is not None and account.startswith("principal://")
    )
    wif_path = (
        _find_wif_file(
            store.paths.gcloud_config_dir, name, domain, preset.web_domain if preset else None
        )
        if is_wif
        else None
    )
    if is_wif and wif_path is None:
        report.warnings.append(
            f"{name}: no valid WIF login-config JSON found in {store.paths.gcloud_config_dir}"
        )
    return validate_profile(
        Profile(
            name=name,
            gcloud_config=gcloud_cfg,
            universe_domain=domain,
            project_prefix=preset.project_prefix if preset else "",
            auth_mode=AuthMode.WIF if is_wif else AuthMode.CLASSIC,
            project=project,
            quota_project=_migrate_adc_file(name, store, report, force=force) or project,
            region=parser.get("compute", "region", fallback=None),
            zone=parser.get("compute", "zone", fallback=None),
            wif_login_config=wif_path,
            account=account,
        )
    )


def _migrate_adc_file(
    name: str,
    store: ProfileStore,
    report: ImportReport,
    *,
    force: bool,
) -> str | None:
    legacy_adc = store.paths.gcloud_config_dir / f"{name}_default_credentials.json"
    if not legacy_adc.is_file() or legacy_adc.is_symlink():
        return None
    raw = read_no_symlink(legacy_adc)
    target = store.adc_file_for(name)
    if target.exists() and not force:
        report.warnings.append(f"{name}: kept existing isolated ADC (use --force to overwrite)")
    else:
        atomic_write_private(target, raw)
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict) and isinstance(parsed.get("quota_project_id"), str):
            return str(parsed["quota_project_id"])
    except json.JSONDecodeError:
        report.warnings.append(f"{name}: legacy ADC file is not valid JSON")
    return None


@dataclass(frozen=True, slots=True)
class UpdateRequest:
    """Parameters for ``gcm set`` to update an existing profile."""

    project: str | None = None
    quota_project: str | None = None
    billing_project: str | None = None
    user_project_override: bool | None = None
    region: str | None = None
    zone: str | None = None
    impersonate_service_account: str | None = None
    kubeconfig_isolated: bool | None = None
    wif_login_config: str | None = None
    account: str | None = None
    registries: tuple[str, ...] | None = None
    clear_registries: bool = False
    web_domain: str | None = None


def _opt_update_str(new_val: str | None, current_val: str | None) -> str | None:
    if new_val is None:
        return current_val
    return new_val or None


def update_profile(
    store: ProfileStore,
    adapter: GcloudAdapter,
    name: str,
    request: UpdateRequest,
) -> Profile:
    """Update profile fields in ``profiles.toml`` and sync to ``gcloud`` config."""
    if request.clear_registries and request.registries is not None:
        raise ValidationError("Cannot combine --registry and --clear-registries")
    current = store.get(name)
    preset = find_preset_by_domain(current.universe_domain)
    synced_prefix = preset.project_prefix if preset is not None else current.project_prefix
    new_registries: tuple[str, ...] = (
        ()
        if request.clear_registries
        else (request.registries if request.registries is not None else current.registries)
    )
    updated = validate_profile(
        Profile(
            name=current.name,
            gcloud_config=current.gcloud_config,
            universe_domain=current.universe_domain,
            project_prefix=synced_prefix,
            auth_mode=current.auth_mode,
            project=_opt_update_str(request.project, current.project),
            quota_project=_opt_update_str(request.quota_project, current.quota_project),
            billing_project=_opt_update_str(request.billing_project, current.billing_project),
            user_project_override=(
                request.user_project_override
                if request.user_project_override is not None
                else current.user_project_override
            ),
            region=_opt_update_str(request.region, current.region),
            zone=_opt_update_str(request.zone, current.zone),
            wif_login_config=_opt_update_str(request.wif_login_config, current.wif_login_config),
            account=_opt_update_str(request.account, current.account),
            impersonate_service_account=_opt_update_str(
                request.impersonate_service_account, current.impersonate_service_account
            ),
            kubeconfig_isolated=(
                request.kubeconfig_isolated
                if request.kubeconfig_isolated is not None
                else current.kubeconfig_isolated
            ),
            registries=new_registries,
            web_domain=_opt_update_str(request.web_domain, current.web_domain),
        )
    )
    adapter.ensure_named_config(updated)
    store.upsert(updated)
    return updated


def remove_profile(
    store: ProfileStore,
    adapter: GcloudAdapter,
    name: str,
    *,
    delete_gcloud_config: bool = False,
) -> Profile:
    """Delete ``name`` from ``profiles.toml``, its isolated ADC dir, and registry auth file."""
    adc_dir = store.adc_dir_for(name)
    reg_auth = store.registry_auth_file_for(name)
    if reg_auth.is_symlink():
        raise ValidationError(f"Refusing to remove symlinked registry auth file: {reg_auth}")
    removed = store.delete(name)
    if adc_dir.exists() and not adc_dir.is_symlink():
        shutil.rmtree(adc_dir)
    if reg_auth.is_file() and not reg_auth.is_symlink():
        reg_auth.unlink()
    if delete_gcloud_config:
        adapter.delete_named_config(removed.gcloud_config)
    return removed
