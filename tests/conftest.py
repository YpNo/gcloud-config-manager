"""Shared pytest fixtures for gcloud-config-manager tests."""

import pytest

from gcloud_config_manager.models import AuthMode, Profile


@pytest.fixture
def sample_classic_profile() -> Profile:
    """Return a minimal classic-auth GCP profile for tests."""
    return Profile(
        name="work-gcp",
        gcloud_config="gcm-work-gcp",
        universe_domain="googleapis.com",
        project_prefix="",
        auth_mode=AuthMode.CLASSIC,
        project="my-project-123",
        region="europe-west1",
    )


@pytest.fixture
def sample_wif_profile() -> Profile:
    """Return a WIF sovereign-universe profile for tests."""
    return Profile(
        name="s3ns-prod",
        gcloud_config="gcm-s3ns-prod",
        universe_domain="s3nsapis.fr",
        project_prefix="s3ns",
        auth_mode=AuthMode.WIF,
        project="s3ns:my-sovereign-proj",
        quota_project="s3ns:my-sovereign-proj",
        billing_project="s3ns:my-sovereign-proj",
        user_project_override=True,
        region="u-france-east1",
        wif_login_config="/home/user/.config/gcm/wif/s3ns-prod.json",
    )
