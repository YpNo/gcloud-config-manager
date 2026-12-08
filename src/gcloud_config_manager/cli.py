"""Command-line interface entrypoint for gcloud-config-manager (``gcm``)."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from gcloud_config_manager.diagnostics import (
    collect_status,
    format_status_json,
    format_status_table,
    run_doctor,
)
from gcloud_config_manager.errors import GcmError, ValidationError, WifConfigError
from gcloud_config_manager.gcloud import GcloudAdapter
from gcloud_config_manager.models import AuthMode, ShellKind
from gcloud_config_manager.ports import Prompter
from gcloud_config_manager.shell import render_env, render_shell_init
from gcloud_config_manager.store import ProfileStore
from gcloud_config_manager.universes import UNIVERSE_PRESETS
from gcloud_config_manager.wizard import (
    ConsolePrompter,
    CreateRequest,
    create_profile,
    import_existing,
    remove_profile,
)

_CREATE_FLAG_ATTRS = (
    "name",
    "universe",
    "universe_domain",
    "project_prefix",
    "auth_mode",
    "gcloud_config",
    "project",
    "quota_project",
    "billing_project",
    "user_project_override",
    "region",
    "zone",
    "wif_login_config",
    "wif_audience",
    "authenticate_now",
)


def _add_create_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("create", help="Create a new managed profile (interactive or flags)")
    p.add_argument("--name", default=None, help="Profile name (e.g. thp, io)")
    preset_names = ", ".join(UNIVERSE_PRESETS)
    p.add_argument("--universe", default=None, help=f"Universe preset ({preset_names})")
    p.add_argument("--universe-domain", default=None, help="Custom universe domain")
    p.add_argument("--project-prefix", default=None, help="Project ID prefix (e.g. s3ns)")
    p.add_argument("--auth-mode", choices=[m.value for m in AuthMode], default=None)
    p.add_argument("--gcloud-config", default=None, help="Underlying gcloud configuration name")
    p.add_argument("--project", default=None, help="Default GCP project ID")
    p.add_argument("--quota-project", default=None, help="ADC quota project ID")
    p.add_argument("--billing-project", default=None, help="Billing project override")
    p.add_argument("--user-project-override", action=argparse.BooleanOptionalAction, default=None)
    p.add_argument("--region", default=None, help="Default compute region")
    p.add_argument("--zone", default=None, help="Default compute zone")
    p.add_argument("--wif-login-config", default=None, help="Path to WIF login-config JSON")
    p.add_argument("--wif-audience", default=None, help="Workforce pool provider audience")
    p.add_argument(
        "--auth",
        dest="authenticate_now",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Authenticate immediately after creation",
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gcm",
        description="Multi-account and multi-organization gcloud configuration manager.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_env = sub.add_parser("env", help="Emit shell exports for a profile")
    p_env.add_argument("profile", help="Managed profile name")
    p_env.add_argument("--shell", choices=[s.value for s in ShellKind], default=ShellKind.ZSH.value)
    p_env.add_argument("--global", dest="global_mode", action="store_true")

    p_init = sub.add_parser("shell-init", help="Print shell helper functions (gsw, gauth)")
    p_init.add_argument("shell", choices=[s.value for s in ShellKind])
    p_init.add_argument("--bin", default="gcm", help="Path to the gcm executable")

    p_auth = sub.add_parser("auth", help="Authenticate CLI and isolated ADC for a profile")
    p_auth.add_argument("profile", help="Managed profile name")
    p_auth.add_argument("--force", action="store_true", help="Force re-authentication")
    p_auth.add_argument("--cli-only", action="store_true", help="Authenticate CLI only")
    p_auth.add_argument("--adc-only", action="store_true", help="Authenticate ADC only")

    _add_create_parser(sub)

    p_imp = sub.add_parser("import", help="Import existing gcloud configs and ADC files")
    p_imp.add_argument("--force", action="store_true", help="Overwrite existing profiles/ADC")

    p_rm = sub.add_parser("remove", help="Remove a managed profile and its isolated ADC")
    p_rm.add_argument("profile", help="Managed profile name")
    p_rm.add_argument("--delete-gcloud-config", action="store_true")

    p_st = sub.add_parser("status", help="Show status of all managed profiles")
    p_st.add_argument("--json", dest="json_output", action="store_true")
    p_st.add_argument("--live", action="store_true", help="Probe live token validity via gcloud")

    sub.add_parser("doctor", help="Diagnose split-brain, shadowing, and permission issues")
    return parser


def _build_create_request(args: argparse.Namespace) -> CreateRequest | None:
    if all(getattr(args, attr) is None for attr in _CREATE_FLAG_ATTRS):
        return None
    auth_mode = AuthMode(args.auth_mode) if args.auth_mode is not None else None
    return CreateRequest(
        name=args.name,
        universe=args.universe,
        universe_domain=args.universe_domain,
        project_prefix=args.project_prefix,
        auth_mode=auth_mode,
        gcloud_config=args.gcloud_config,
        project=args.project,
        quota_project=args.quota_project,
        billing_project=args.billing_project,
        user_project_override=args.user_project_override,
        region=args.region,
        zone=args.zone,
        wif_login_config=args.wif_login_config,
        wif_audience=args.wif_audience,
        authenticate_now=args.authenticate_now,
    )


def _handle_env(args: argparse.Namespace, store: ProfileStore, adapter: GcloudAdapter) -> int:
    profile = store.get(args.profile)
    if args.global_mode:
        adapter.activate_global(profile)
    script, warnings = render_env(profile, store.adc_file_for(profile.name), ShellKind(args.shell))
    sys.stdout.write(script)
    for warning in warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    return 0


def _handle_auth(args: argparse.Namespace, store: ProfileStore, adapter: GcloudAdapter) -> int:
    profile = store.get(args.profile)
    cli_did, adc_did = adapter.authenticate(
        profile, force=args.force, cli_only=args.cli_only, adc_only=args.adc_only
    )
    cli_state = "authenticated" if cli_did else ("skipped" if args.adc_only else "cached/valid")
    adc_state = "authenticated" if adc_did else ("skipped" if args.cli_only else "cached/valid")
    print(f"Profile {profile.name!r}: CLI={cli_state}, ADC={adc_state}")
    return 0


def _handle_import(args: argparse.Namespace, store: ProfileStore) -> int:
    report = import_existing(store, force=args.force)
    print(
        f"Imported: {', '.join(report.imported) or 'none'}; "
        f"skipped: {', '.join(report.skipped) or 'none'}"
    )
    for warning in report.warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    return 0


def _handle_doctor(store: ProfileStore) -> int:
    findings = run_doctor(store)
    if not findings:
        print("OK: no issues found.")
        return 0
    for finding in findings:
        print(f"[{finding.severity.upper()}] {finding.code}: {finding.message}")
    return 1 if any(f.severity == "error" for f in findings) else 0


def _dispatch(
    args: argparse.Namespace,
    store: ProfileStore,
    adapter: GcloudAdapter,
    prompter: Prompter,
) -> int:
    match args.command:
        case "env":
            return _handle_env(args, store, adapter)
        case "shell-init":
            sys.stdout.write(render_shell_init(ShellKind(args.shell), gcm_bin=args.bin))
            return 0
        case "auth":
            return _handle_auth(args, store, adapter)
        case "create":
            req = _build_create_request(args)
            prof = create_profile(store, adapter, prompter, request=req)
            print(
                f"Created profile {prof.name!r} "
                f"(gcloud={prof.gcloud_config}, universe={prof.universe_domain})"
            )
            return 0
        case "import":
            return _handle_import(args, store)
        case "remove":
            removed = remove_profile(
                store, adapter, args.profile, delete_gcloud_config=args.delete_gcloud_config
            )
            print(f"Removed profile {removed.name!r}.")
            return 0
        case "status":
            rows = collect_status(store, adapter, live=args.live)
            print(format_status_json(rows) if args.json_output else format_status_table(rows))
            return 0
        case "doctor":
            return _handle_doctor(store)
        case _:
            return 2


def main(
    argv: Sequence[str] | None = None,
    *,
    store: ProfileStore | None = None,
    adapter: GcloudAdapter | None = None,
    prompter: Prompter | None = None,
) -> int:
    """CLI entrypoint for ``gcm``."""
    args = _build_parser().parse_args(list(argv) if argv is not None else None)
    resolved_store = store or ProfileStore()
    resolved_adapter = adapter or GcloudAdapter(resolved_store)
    resolved_prompter = prompter or ConsolePrompter()
    try:
        return _dispatch(args, resolved_store, resolved_adapter, resolved_prompter)
    except (ValidationError, WifConfigError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except GcmError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
