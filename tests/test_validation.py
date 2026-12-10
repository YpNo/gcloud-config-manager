"""Tests for input validation, path confinement, and WIF JSON verification."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from gcloud_config_manager.errors import ValidationError, WifConfigError
from gcloud_config_manager.models import AuthMode, Profile
from gcloud_config_manager.validation import (
    read_no_symlink,
    validate_gcloud_config_name,
    validate_profile,
    validate_profile_name,
    validate_project_id,
    validate_registry_host,
    validate_safe_path,
    validate_service_account_email,
    validate_universe_domain,
    validate_wif_audience,
    validate_wif_login_config,
)


@pytest.mark.parametrize("name", ["dev", "org-a", "org-b", "custom1", "s3ns-prod_1", "a"])
def test_validate_profile_name_valid_succeeds(name: str) -> None:
    assert validate_profile_name(name) == name


@pytest.mark.parametrize(
    "hostile",
    [
        "",
        "../evil",
        "a/b",
        "-leading-dash",
        "a;rm -rf /",
        "name with space",
        "UPPER",
        "a\nb",
        "a" * 33,
    ],
)
def test_validate_profile_name_hostile_raises(hostile: str) -> None:
    with pytest.raises(ValidationError):
        validate_profile_name(hostile)


@pytest.mark.parametrize("cfg", ["gcm-dev", "s3ns-org-b", "default"])
def test_validate_gcloud_config_name_valid_succeeds(cfg: str) -> None:
    assert validate_gcloud_config_name(cfg) == cfg


@pytest.mark.parametrize("hostile", ["", "1abc", "-bad", "bad_name", "bad;cmd", "../x"])
def test_validate_gcloud_config_name_hostile_raises(hostile: str) -> None:
    with pytest.raises(ValidationError):
        validate_gcloud_config_name(hostile)


@pytest.mark.parametrize(
    "domain",
    ["googleapis.com", "s3nsapis.fr", "custom.example.org", "apis-berlin-build0.goog"],
)
def test_validate_universe_domain_valid_succeeds(domain: str) -> None:
    assert validate_universe_domain(domain) == domain


@pytest.mark.parametrize("hostile", ["", "https://s3nsapis.fr", "localhost", "-bad.fr", "a b.fr"])
def test_validate_universe_domain_hostile_raises(hostile: str) -> None:
    with pytest.raises(ValidationError):
        validate_universe_domain(hostile)


@pytest.mark.parametrize(
    "project",
    ["my-gcp-project-01", "s3ns:org-a-tools", "eu0:my-project", "example.com:proj-1"],
)
def test_validate_project_id_valid_succeeds(project: str) -> None:
    assert validate_project_id(project) == project


@pytest.mark.parametrize(
    "hostile",
    ["", "--impersonate-service-account=evil", "proj with space", "proj\nnewline", "s3ns:"],
)
def test_validate_project_id_hostile_raises(hostile: str) -> None:
    with pytest.raises(ValidationError):
        validate_project_id(hostile)


def test_validate_safe_path_allows_spaces_and_blocks_traversal(tmp_path: Path) -> None:
    spaced = tmp_path / "my folder" / "wif-login.json"
    spaced.parent.mkdir()
    spaced.write_text("{}", encoding="utf-8")
    assert validate_safe_path(spaced, base=tmp_path) == spaced.resolve()

    with pytest.raises(ValidationError):
        validate_safe_path(tmp_path / ".." / "escape.json", base=tmp_path)

    with pytest.raises(ValidationError):
        validate_safe_path(tmp_path / "bad\npath.json")


def test_read_no_symlink_rejects_symlink(tmp_path: Path) -> None:
    target = tmp_path / "real.txt"
    target.write_text("secret", encoding="utf-8")
    link = tmp_path / "link.txt"
    link.symlink_to(target)

    assert read_no_symlink(target) == "secret"
    with pytest.raises(ValidationError):
        read_no_symlink(link)


def test_validate_wif_login_config_valid_s3ns_succeeds(tmp_path: Path) -> None:
    wif_file = tmp_path / "wif-s3ns.json"
    wif_file.write_text(
        json.dumps(
            {
                "type": "external_account_authorized_user_login_config",
                "universe_domain": "s3nsapis.fr",
                "audience": "//iam.googleapis.com/locations/global/workforcePools/p/providers/idp",
                "auth_url": "https://auth.s3nscloud.fr/authorize",
                "token_url": "https://sts.s3nsapis.fr/v1/oauthtoken",
                "token_info_url": "https://sts.s3nsapis.fr/v1/introspect",
            }
        ),
        encoding="utf-8",
    )
    data = validate_wif_login_config(wif_file, "s3nsapis.fr", allowed_web_domain="s3nscloud.fr")
    assert data["universe_domain"] == "s3nsapis.fr"


def test_validate_wif_login_config_public_gcp_omitted_universe_succeeds(tmp_path: Path) -> None:
    wif_file = tmp_path / "wif-gcp.json"
    wif_file.write_text(
        json.dumps(
            {
                "type": "external_account_authorized_user_login_config",
                "auth_url": "https://auth.cloud.google/authorize",
                "token_url": "https://sts.googleapis.com/v1/oauthtoken",
            }
        ),
        encoding="utf-8",
    )
    data = validate_wif_login_config(wif_file, "googleapis.com")
    assert data["auth_url"] == "https://auth.cloud.google/authorize"


@pytest.mark.parametrize(
    "payload",
    [
        {"type": "service_account", "token_url": "https://sts.s3nsapis.fr/v1/oauthtoken"},
        {
            "type": "external_account_authorized_user_login_config",
            "universe_domain": "s3nsapis.fr",
            "token_url": "https://evil.tld/.s3nsapis.fr/token",
        },
        {
            "type": "external_account_authorized_user_login_config",
            "universe_domain": "s3nsapis.fr",
            "token_url": "https://sts.s3nsapis.fr/v1/oauthtoken",
            "token_info_url": "https://evil.tld/introspect",
        },
        {
            "type": "external_account_authorized_user_login_config",
            "universe_domain": "s3nsapis.fr",
            "token_url": "http://sts.s3nsapis.fr/v1/oauthtoken",
        },
        {
            "type": "external_account_authorized_user_login_config",
            "universe_domain": "s3nsapis.fr",
            "token_url": "https://user:pass@sts.s3nsapis.fr/v1/oauthtoken",
        },
        {
            "type": "external_account_authorized_user_login_config",
            "universe_domain": "s3nsapis.fr",
            "token_url": "https://sts.s3nsapis.fr/v1/oauthtoken",
            "credential_source": {"executable": {"command": "id"}},
        },
        {
            "type": "external_account_authorized_user_login_config",
            "token_url": "https://sts.s3nsapis.fr/v1/oauthtoken",
        },
    ],
)
def test_validate_wif_login_config_hostile_raises(
    tmp_path: Path, payload: dict[str, object]
) -> None:
    wif_file = tmp_path / "wif-bad.json"
    wif_file.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(WifConfigError):
        validate_wif_login_config(wif_file, "s3nsapis.fr", allowed_web_domain="s3nscloud.fr")


def test_validate_profile_rejects_flag_like_fields() -> None:
    bad = Profile(
        name="org-a",
        gcloud_config="s3ns-org-a",
        universe_domain="s3nsapis.fr",
        project_prefix="s3ns",
        auth_mode=AuthMode.WIF,
        region="--impersonate-service-account=evil",
    )
    with pytest.raises(ValidationError):
        validate_profile(bad)


def test_validate_wif_audience_valid_and_hostile() -> None:
    valid = "//iam.googleapis.com/locations/global/workforcePools/pool-1/providers/saml"
    assert validate_wif_audience(valid) == valid
    assert validate_wif_audience("locations/global/workforcePools/p/providers/idp")

    for hostile in ("--flag-injection", "locations/global/workforcePools/p", "bad\nline"):
        with pytest.raises(ValidationError):
            validate_wif_audience(hostile)


def test_validate_wif_login_config_rejects_bad_auth_url_domain(tmp_path: Path) -> None:
    wif_file = tmp_path / "wif-bad-auth.json"
    wif_file.write_text(
        json.dumps(
            {
                "type": "external_account_authorized_user_login_config",
                "universe_domain": "s3nsapis.fr",
                "auth_url": "https://evil.tld/authorize",
                "token_url": "https://sts.s3nsapis.fr/v1/oauthtoken",
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(WifConfigError):
        validate_wif_login_config(wif_file, "s3nsapis.fr", allowed_web_domain="s3nscloud.fr")
    with pytest.raises(WifConfigError):
        validate_wif_login_config(wif_file, "s3nsapis.fr", allowed_web_domain=None)


def test_validate_service_account_email_valid_and_hostile() -> None:
    assert (
        validate_service_account_email("tf@my-proj.s3ns.iam.gserviceaccount.com")
        == "tf@my-proj.s3ns.iam.gserviceaccount.com"
    )
    assert validate_service_account_email("sa@proj.iam.gserviceaccount.com")
    for bad in ("--flag@evil.com", "not-an-email", "a b@evil.com", "sa@evil\n.com"):
        with pytest.raises(ValidationError):
            validate_service_account_email(bad)


def test_read_no_symlink_enforces_max_bytes_and_regular_file(tmp_path: Path) -> None:
    small = tmp_path / "small.txt"
    small.write_text("org-a\n", encoding="utf-8")
    assert read_no_symlink(small, max_bytes=64) == "org-a\n"

    big = tmp_path / "big.txt"
    big.write_text("a" * 65, encoding="utf-8")
    with pytest.raises(ValidationError, match="exceeds"):
        read_no_symlink(big, max_bytes=64)

    with pytest.raises(ValidationError):
        read_no_symlink(tmp_path)


def test_validate_registry_host_valid_and_hostile() -> None:
    assert (
        validate_registry_host("u-france-east1-docker.s3nsregistry.fr", ("s3nsregistry.fr",))
        == "u-france-east1-docker.s3nsregistry.fr"
    )
    assert (
        validate_registry_host(
            "u-france-east1-docker.s3nsregistry.fr",
            ("custom-registry.example.org", "s3nsregistry.fr"),
        )
        == "u-france-east1-docker.s3nsregistry.fr"
    )
    assert (
        validate_registry_host("custom-docker.my-cloud.example") == "custom-docker.my-cloud.example"
    )

    for hostile in (
        "",
        "https://u-france-east1-docker.s3nsregistry.fr",
        "u-france-east1-docker.s3nsregistry.fr/repo",
        "u-france-east1-docker.s3nsregistry.fr:443",
        "-flag.s3nsregistry.fr",
        "evil.tld;id",
        "bad\nhost.pkg.dev",
    ):
        with pytest.raises(ValidationError):
            validate_registry_host(hostile)

    # Cross-universe rejection (public pkg.dev on s3ns preset)
    with pytest.raises(ValidationError):
        validate_registry_host("europe-west1-docker.pkg.dev", ("s3nsregistry.fr",))
