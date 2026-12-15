"""Command-line interface entrypoint for gcloud-config-manager (``gcm``)."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from gcloud_config_manager import __version__
from gcloud_config_manager.batch import (
    DockerRefreshPolicy,
    format_batch_report,
    refresh_all_auth,
    refresh_all_registries,
)
from gcloud_config_manager.completion import pick_profile, read_dir_profile, render_completion
from gcloud_config_manager.diagnostics import (
    collect_status,
    format_profile_show,
    format_status_json,
    format_status_table,
    prompt_status,
    run_doctor,
)
from gcloud_config_manager.errors import AuthError, GcmError, ValidationError, WifConfigError
from gcloud_config_manager.exec_runner import exec_in_profile
from gcloud_config_manager.gcloud import GcloudAdapter
from gcloud_config_manager.models import AuthMode, ContainerEngine, Profile, ShellKind
from gcloud_config_manager.ports import Prompter
from gcloud_config_manager.registry import RegistryAuthResult, authenticate_registry
from gcloud_config_manager.shell import render_env, render_shell_init
from gcloud_config_manager.store import ProfileStore
from gcloud_config_manager.universes import UNIVERSE_PRESETS
from gcloud_config_manager.wizard import (
    ConsolePrompter,
    CreateRequest,
    UpdateRequest,
    create_profile,
    import_existing,
    remove_profile,
    update_profile,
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
    "impersonate_service_account",
    "kubeconfig_isolated",
    "registries",
    "web_domain",
)


def _add_create_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("create", help="Create a new managed profile (interactive or flags)")
    p.add_argument("--name", default=None, help="Profile name (e.g. prod, dev)")
    preset_names = ", ".join(UNIVERSE_PRESETS)
    p.add_argument("--universe", default=None, help=f"Universe preset ({preset_names})")
    p.add_argument("--universe-domain", default=None, help="Custom universe domain")
    p.add_argument(
        "--web-domain",
        default=None,
        help="Optional console/auth web domain for custom sovereign universes",
    )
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
        "--impersonate-sa",
        dest="impersonate_service_account",
        default=None,
        help="Service account email to impersonate",
    )
    p.add_argument(
        "--kubeconfig-isolated",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Isolate KUBECONFIG per profile",
    )
    p.add_argument(
        "--registry",
        dest="registries",
        action="append",
        default=None,
        help="Artifact Registry hostname (repeatable)",
    )
    p.add_argument(
        "--auth",
        dest="authenticate_now",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Authenticate immediately after creation",
    )


def _add_set_and_show_parsers(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    p_set = subparsers.add_parser("set", help="Update profile parameters and sync gcloud config")
    p_set.add_argument("profile", help="Managed profile name")
    p_set.add_argument("--project", default=None, help="Default project ID ('' to clear)")
    p_set.add_argument("--quota-project", default=None, help="ADC quota project ID ('' to clear)")
    p_set.add_argument("--billing-project", default=None, help="Billing project ('' to clear)")
    p_set.add_argument(
        "--user-project-override", action=argparse.BooleanOptionalAction, default=None
    )
    p_set.add_argument("--region", default=None, help="Compute region ('' to clear)")
    p_set.add_argument("--zone", default=None, help="Compute zone ('' to clear)")
    p_set.add_argument("--impersonate-sa", dest="impersonate_service_account", default=None)
    p_set.add_argument("--kubeconfig-isolated", action=argparse.BooleanOptionalAction, default=None)
    p_set.add_argument("--wif-login-config", default=None, help="WIF login-config path")
    p_set.add_argument(
        "--web-domain", default=None, help="Custom universe web domain ('' to clear)"
    )
    p_set.add_argument("--account", default=None, help="Account identifier")
    p_set.add_argument(
        "--registry",
        dest="registries",
        action="append",
        default=None,
        help="Artifact Registry hostname (repeatable, replaces existing list)",
    )
    p_set.add_argument(
        "--clear-registries",
        action="store_true",
        help="Clear explicit Artifact Registry hostnames",
    )

    p_show = subparsers.add_parser("show", help="Show full details of a managed profile")
    p_show.add_argument("profile", help="Managed profile name")
    p_show.add_argument("--json", dest="json_output", action="store_true")


def _add_ux_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_exec = sub.add_parser("exec", help="Execute a command in an isolated profile environment")
    p_exec.add_argument("profile", help="Managed profile name")
    p_exec.add_argument("exec_command", nargs=argparse.REMAINDER, help="Command to execute")

    p_comp = sub.add_parser("completion", help="Print shell completion script")
    p_comp.add_argument("shell", choices=[s.value for s in ShellKind])

    sub.add_parser("pick", help="Interactively pick a managed profile")

    p_prompt = sub.add_parser("prompt", help="Print compact shell prompt status")
    p_prompt.add_argument("profile", help="Managed profile name")

    p_auto = sub.add_parser("auto-switch", help="Emit env exports for .gcm-profile in cwd")
    p_auto.add_argument(
        "--shell", choices=[s.value for s in ShellKind], default=ShellKind.ZSH.value
    )


def _add_batch_filter_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--all",
        dest="all_profiles",
        action="store_true",
        help="Refresh all managed profiles (sorted by name)",
    )
    parser.add_argument(
        "--universe",
        default=None,
        help="Filter --all by universe preset or domain (e.g. s3ns, s3nsapis.fr)",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=None,
        help="Exclude a profile when using --all (repeatable)",
    )
    parser.add_argument(
        "--fail-fast",
        action="store_true",
        help="Stop immediately on the first failing profile when using --all",
    )


def _add_auth_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_auth = sub.add_parser("auth", help="Authenticate CLI and isolated ADC for a profile")
    p_auth.add_argument("profile", nargs="?", default=None, help="Managed profile name")
    _add_batch_filter_args(p_auth)
    p_auth.add_argument("--force", action="store_true", help="Force re-authentication")
    p_auth.add_argument("--cli-only", action="store_true", help="Authenticate CLI only")
    p_auth.add_argument("--adc-only", action="store_true", help="Authenticate ADC only")
    p_auth.add_argument(
        "--docker",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Refresh Artifact Registry (on --all: defaults to profiles with existing auth file)",
    )
    p_auth.add_argument(
        "--engine",
        choices=[e.value for e in ContainerEngine],
        default=None,
        help="Container engine when refreshing Artifact Registry (default: auto)",
    )
    p_auth.add_argument(
        "--registry",
        dest="registries",
        action="append",
        default=None,
        help="Artifact Registry hostname override when --docker is passed",
    )
    p_auth.add_argument(
        "--global",
        dest="global_mode",
        action="store_true",
        help="Write Podman auth to global ~/.config/containers/auth.json when --docker is passed",
    )

    p_docker = sub.add_parser(
        "docker-auth", help="Authenticate Podman and/or Docker against Artifact Registry"
    )
    p_docker.add_argument("profile", nargs="?", default=None, help="Managed profile name")
    _add_batch_filter_args(p_docker)
    p_docker.add_argument(
        "--engine",
        choices=[e.value for e in ContainerEngine],
        default=ContainerEngine.AUTO.value,
        help="Container engine to authenticate (default: auto)",
    )
    p_docker.add_argument(
        "--registry",
        dest="registries",
        action="append",
        default=None,
        help="Artifact Registry hostname override (repeatable)",
    )
    p_docker.add_argument(
        "--global",
        dest="global_mode",
        action="store_true",
        help="Write Podman auth to global ~/.config/containers/auth.json",
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gcm",
        description="Multi-account and multi-organization gcloud configuration manager.",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_env = sub.add_parser("env", help="Emit shell exports for a profile")
    p_env.add_argument("profile", help="Managed profile name")
    p_env.add_argument("--shell", choices=[s.value for s in ShellKind], default=ShellKind.ZSH.value)
    p_env.add_argument("--global", dest="global_mode", action="store_true")

    p_init = sub.add_parser("shell-init", help="Print shell helper functions (gsw, gauth)")
    p_init.add_argument("shell", choices=[s.value for s in ShellKind])
    p_init.add_argument("--bin", default="gcm", help="Path to the gcm executable")
    p_init.add_argument("--auto-switch", action="store_true", help="Enable cwd .gcm-profile hook")

    _add_auth_parsers(sub)
    _add_create_parser(sub)
    _add_set_and_show_parsers(sub)

    p_imp = sub.add_parser("import", help="Import existing gcloud configs and ADC files")
    p_imp.add_argument("--force", action="store_true", help="Overwrite existing profiles/ADC")

    p_rm = sub.add_parser("remove", help="Remove a managed profile and its isolated ADC")
    p_rm.add_argument("profile", help="Managed profile name")
    p_rm.add_argument("--delete-gcloud-config", action="store_true")

    p_st = sub.add_parser("status", help="Show status of all managed profiles")
    p_st.add_argument("--json", dest="json_output", action="store_true")
    p_st.add_argument("--live", action="store_true", help="Probe live token validity via gcloud")

    p_doc = sub.add_parser("doctor", help="Diagnose split-brain, shadowing, and permission issues")
    p_doc.add_argument(
        "--live",
        action="store_true",
        help="Probe live CLI/ADC token validity and default/quota project accessibility",
    )
    p_doc.add_argument(
        "--profile",
        default=None,
        help="Limit profile and live checks to a single managed profile",
    )
    _add_ux_parsers(sub)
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
        impersonate_service_account=args.impersonate_service_account,
        kubeconfig_isolated=args.kubeconfig_isolated,
        registries=tuple(args.registries) if args.registries is not None else None,
        web_domain=args.web_domain,
    )


def _emit_profile_env(profile: Profile, store: ProfileStore, shell: ShellKind) -> None:
    kubeconfig = store.kubeconfig_file_for(profile.name) if profile.kubeconfig_isolated else None
    script, warnings = render_env(
        profile,
        store.adc_file_for(profile.name),
        shell,
        kubeconfig_file=kubeconfig,
        registry_auth_file=store.registry_auth_file_for(profile.name),
    )
    sys.stdout.write(script)
    for warning in warnings:
        print(f"Warning: {warning}", file=sys.stderr)


def _handle_env(args: argparse.Namespace, store: ProfileStore, adapter: GcloudAdapter) -> int:
    profile = store.get(args.profile)
    if args.global_mode:
        adapter.activate_global(profile)
    _emit_profile_env(profile, store, ShellKind(args.shell))
    return 0


def _handle_auto_switch(args: argparse.Namespace, store: ProfileStore) -> int:
    target = read_dir_profile(Path.cwd())
    if target is None or os.environ.get("GCM_PROFILE") == target:
        return 0
    profile = store.load().get(target)
    if profile is None:
        return 0
    _emit_profile_env(profile, store, ShellKind(args.shell))
    return 0


def _print_registry_result(
    profile: Profile,
    result: RegistryAuthResult,
    *,
    show_gsw_hint: bool,
) -> None:
    engines = ", ".join(e.value for e in result.engines)
    hosts = ", ".join(result.registries)
    extra = f" (authfile={result.auth_file})" if result.auth_file is not None else ""
    print(f"Registry auth [{engines}] for {profile.name!r}: {hosts}{extra}")
    if (
        show_gsw_hint
        and result.auth_file is not None
        and os.environ.get("REGISTRY_AUTH_FILE") != str(result.auth_file)
    ):
        print(f"Hint: run 'gsw {profile.name}' to export REGISTRY_AUTH_FILE in this shell.")


def _validate_batch_target(args: argparse.Namespace) -> None:
    if args.all_profiles and args.profile is not None:
        raise ValidationError("Cannot specify both a profile name and --all")
    if not args.all_profiles and args.profile is None:
        raise ValidationError("Specify a profile name or pass --all")
    if not args.all_profiles and (args.universe is not None or args.exclude or args.fail_fast):
        raise ValidationError("--universe, --exclude, and --fail-fast require --all")
    if args.all_profiles and args.global_mode:
        raise ValidationError(
            "Cannot combine --all with --global (isolated per-profile auth required)"
        )
    if args.all_profiles and args.registries:
        raise ValidationError("Cannot combine --all with --registry")


def _print_batch_progress(profile: Profile, idx: int, total: int) -> None:
    print(
        f"[{idx}/{total}] Refreshing profile {profile.name!r} ({profile.universe_domain})...",
        file=sys.stderr,
    )


def _handle_docker_auth(
    args: argparse.Namespace, store: ProfileStore, adapter: GcloudAdapter
) -> int:
    _validate_batch_target(args)
    if args.all_profiles:
        report = refresh_all_registries(
            store,
            adapter.runner,
            engine=ContainerEngine(args.engine),
            universe=args.universe,
            exclude=tuple(args.exclude or ()),
            fail_fast=args.fail_fast,
            on_profile_start=_print_batch_progress,
        )
        print(format_batch_report(report, include_auth_cols=False))
        return 1 if report.has_failures else 0
    profile = store.get(args.profile)
    result = authenticate_registry(
        store,
        adapter.runner,
        profile,
        engine=ContainerEngine(args.engine),
        registries=tuple(args.registries or ()),
        global_mode=args.global_mode,
    )
    _print_registry_result(profile, result, show_gsw_hint=True)
    return 0


def _handle_auth_all(
    args: argparse.Namespace,
    store: ProfileStore,
    adapter: GcloudAdapter,
    engine: ContainerEngine,
) -> int:
    policy = (
        DockerRefreshPolicy.ALL
        if args.docker is True
        else (DockerRefreshPolicy.NONE if args.docker is False else DockerRefreshPolicy.EXISTING)
    )
    report = refresh_all_auth(
        store,
        adapter,
        force=args.force,
        cli_only=args.cli_only,
        adc_only=args.adc_only,
        docker_policy=policy,
        engine=engine,
        universe=args.universe,
        exclude=tuple(args.exclude or ()),
        fail_fast=args.fail_fast,
        on_profile_start=_print_batch_progress,
    )
    print(format_batch_report(report, include_auth_cols=True))
    return 1 if report.has_failures else 0


def _handle_auth(args: argparse.Namespace, store: ProfileStore, adapter: GcloudAdapter) -> int:
    _validate_batch_target(args)
    if args.docker is False and args.engine is not None:
        raise ValidationError("Cannot combine --engine with --no-docker")
    engine = ContainerEngine(args.engine) if args.engine is not None else ContainerEngine.AUTO
    if args.all_profiles:
        return _handle_auth_all(args, store, adapter, engine)

    if args.adc_only and args.docker is True:
        raise AuthError("Cannot combine --adc-only and --docker (CLI token required)")
    profile = store.get(args.profile)
    cli_did, adc_did = adapter.authenticate(
        profile, force=args.force, cli_only=args.cli_only, adc_only=args.adc_only
    )
    cli_state = "authenticated" if cli_did else ("skipped" if args.adc_only else "cached/valid")
    adc_state = "authenticated" if adc_did else ("skipped" if args.cli_only else "cached/valid")
    print(f"Profile {profile.name!r}: CLI={cli_state}, ADC={adc_state}")
    if args.docker is True:
        result = authenticate_registry(
            store,
            adapter.runner,
            profile,
            engine=engine,
            registries=tuple(args.registries or ()),
            global_mode=args.global_mode,
        )
        _print_registry_result(profile, result, show_gsw_hint=False)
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


def _handle_doctor(args: argparse.Namespace, store: ProfileStore, adapter: GcloudAdapter) -> int:
    findings = run_doctor(
        store,
        adapter=adapter,
        live=args.live,
        profile_name=args.profile,
    )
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
            sys.stdout.write(
                render_shell_init(
                    ShellKind(args.shell), gcm_bin=args.bin, auto_switch=args.auto_switch
                )
            )
            return 0
        case "auth":
            return _handle_auth(args, store, adapter)
        case "docker-auth":
            return _handle_docker_auth(args, store, adapter)
        case "create":
            req = _build_create_request(args)
            prof = create_profile(store, adapter, prompter, request=req)
            print(
                f"Created profile {prof.name!r} "
                f"(gcloud={prof.gcloud_config}, universe={prof.universe_domain})"
            )
            return 0
        case "set":
            upd = UpdateRequest(
                project=args.project,
                quota_project=args.quota_project,
                billing_project=args.billing_project,
                user_project_override=args.user_project_override,
                region=args.region,
                zone=args.zone,
                impersonate_service_account=args.impersonate_service_account,
                kubeconfig_isolated=args.kubeconfig_isolated,
                wif_login_config=args.wif_login_config,
                account=args.account,
                registries=tuple(args.registries) if args.registries is not None else None,
                clear_registries=args.clear_registries,
                web_domain=args.web_domain,
            )
            prof = update_profile(store, adapter, args.profile, upd)
            print(
                f"Updated profile {prof.name!r} "
                f"(project={prof.project or '-'}, region={prof.region or '-'}, "
                f"zone={prof.zone or '-'})"
            )
            return 0
        case "show":
            print(format_profile_show(store.get(args.profile), json_mode=args.json_output))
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
            return _handle_doctor(args, store, adapter)
        case "exec":
            return exec_in_profile(store, adapter.runner, args.profile, args.exec_command)
        case "completion":
            sys.stdout.write(render_completion(ShellKind(args.shell)))
            return 0
        case "pick":
            print(pick_profile(store, adapter.runner, prompter))
            return 0
        case "prompt":
            print(prompt_status(store, args.profile), end="")
            return 0
        case "auto-switch":
            return _handle_auto_switch(args, store)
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
