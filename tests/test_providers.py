"""Tests for the provider registry (providers.py)."""

import pytest
from archie_shared.credentials.providers import (
    PROVIDERS,
    OAuthProvider,
    StaticProvider,
    is_secret_field,
)
from archie_shared.plugins.manifest import CredentialField


def test_all_services_present():
    """Registry covers all configured services."""
    expected = {
        "bedrock",
        "cloudflare",
        "notion",
        "slack",
        "github",
        "aws",
        "scalr",
        "jira",
        "datadog",
        "dash0",
        "incident_io",
        "circleci",
        "openai",
        "kiro",
        "google",
    }
    assert set(PROVIDERS.keys()) == expected


def test_static_providers():
    """Static providers have correct type and fields."""
    static_services = {
        "bedrock",
        "cloudflare",
        "github",
        "aws",
        "scalr",
        "jira",
        "datadog",
        "dash0",
        "incident_io",
        "circleci",
        "openai",
        "kiro",
    }
    for name in static_services:
        provider = PROVIDERS[name]
        assert isinstance(provider, StaticProvider), f"{name} should be StaticProvider"
        assert provider.name == name
        assert len(provider.fields) > 0, f"{name} should have at least one field"


def test_oauth_providers():
    """OAuth providers have correct type and endpoints."""
    oauth_services = {"notion", "slack", "google"}
    for name in oauth_services:
        provider = PROVIDERS[name]
        assert isinstance(provider, OAuthProvider), f"{name} should be OAuthProvider"
        assert provider.name == name
        assert provider.can_refresh_noninteractive is True


def test_dash0_uses_auth_token_only():
    dash0 = PROVIDERS["dash0"]
    assert isinstance(dash0, StaticProvider)
    assert dash0.fields == ["auth_token"]
    assert dash0.env == {}
    assert dash0.set_env is False


def test_incident_io_uses_api_key_only():
    incident_io = PROVIDERS["incident_io"]
    assert isinstance(incident_io, StaticProvider)
    assert incident_io.fields == ["api_key"]


def test_circleci_uses_api_token_only_and_does_not_export_it():
    circleci = PROVIDERS["circleci"]
    assert isinstance(circleci, StaticProvider)
    assert circleci.fields == ["api_token"]
    assert circleci.env == {}
    assert circleci.set_env is False


def test_openai_reads_api_key_from_env_and_is_not_exported():
    openai = PROVIDERS["openai"]
    assert isinstance(openai, StaticProvider)
    assert openai.fields == ["api_key"]
    assert openai.env == {"api_key": "OPENAI_API_KEY"}
    assert openai.set_env is False


def test_datadog_uses_key_fields_and_site_is_not_a_provider_field():
    datadog = PROVIDERS["datadog"]
    assert isinstance(datadog, StaticProvider)
    assert datadog.fields == ["api_key", "app_key"]
    assert "site" not in StaticProvider.__struct_fields__


def test_bedrock_not_refreshable():
    """Bedrock cannot be refreshed non-interactively."""
    assert PROVIDERS["bedrock"].can_refresh_noninteractive is False


def test_slack_has_custom_token_paths():
    """Slack uses nested token paths for its non-standard response."""
    slack = PROVIDERS["slack"]
    assert isinstance(slack, OAuthProvider)
    assert slack.token_path == "authed_user.access_token"
    assert slack.refresh_token_path == "authed_user.refresh_token"


def test_slack_requests_scopes_for_every_tool():
    """Slack user scopes cover each slack.* tool's API calls, including email."""
    slack = PROVIDERS["slack"]
    assert isinstance(slack, OAuthProvider)
    scopes = slack.extra_params["user_scope"].split(" ")
    assert len(scopes) == len(set(scopes))
    assert set(scopes) == {
        "channels:read",
        "groups:read",
        "im:read",
        "mpim:read",
        "channels:history",
        "groups:history",
        "im:history",
        "mpim:history",
        "users:read",
        "users:read.email",
        "search:read.public",
        "search:read.private",
        "search:read.im",
        "search:read.mpim",
        "search:read.files",
        "search:read.users",
        "reactions:read",
        "reactions:write",
        "chat:write",
        "files:read",
    }
    # The legacy bundled scope is not used by assistant.search.context.
    assert "search:read" not in scopes


def test_slack_search_scopes_are_requested():
    """Every scope the search tool can require is in the OAuth request."""
    from archie_plugins.slack.search import required_scopes

    requested = set(PROVIDERS["slack"].extra_params["user_scope"].split(" "))
    needed = required_scopes(
        ["messages", "files", "users"], ["public_channel", "private_channel", "im", "mpim"]
    )
    assert set(needed) <= requested


def test_google_has_required_scopes():
    """Google has the complete Workspace tooling OAuth scope set configured."""
    google = PROVIDERS["google"]
    assert isinstance(google, OAuthProvider)
    assert google.scopes is not None
    assert set(google.scopes) == {
        "https://www.googleapis.com/auth/gmail.readonly",
        "https://www.googleapis.com/auth/calendar.readonly",
        "https://www.googleapis.com/auth/drive.readonly",
        "https://www.googleapis.com/auth/userinfo.email",
        "https://www.googleapis.com/auth/gmail.modify",
        "https://www.googleapis.com/auth/meetings.space.readonly",
        "https://www.googleapis.com/auth/drive.meet.readonly",
    }


def test_notion_uses_discovery():
    """Notion uses server_url for endpoint discovery."""
    notion = PROVIDERS["notion"]
    assert isinstance(notion, OAuthProvider)
    assert notion.server_url is not None
    assert notion.authorization_endpoint is None  # discovered at login time
    assert notion.server_url == "https://mcp.notion.com"


_SLACK_USER_SCOPE = (
    "channels:read groups:read im:read mpim:read "
    "channels:history groups:history im:history mpim:history "
    "users:read users:read.email "
    "search:read.public search:read.private search:read.im search:read.mpim "
    "search:read.files search:read.users "
    "reactions:read reactions:write "
    "chat:write files:read"
)

# Hard-coded snapshot of the hand-written registry before plan 070 M3; the
# manifest-generated registry must reproduce it exactly. Deliberate change since:
# aws set_env is False (its credential_process reads the store per call).
EXPECTED_PROVIDERS = {
    "bedrock": StaticProvider(
        name="bedrock",
        fields=["aws_access_key_id", "aws_secret_access_key", "aws_session_token"],
        field_specs={"aws_access_key_id": CredentialField("aws_access_key_id", secret=False)},
        env={
            "aws_access_key_id": "AWS_ACCESS_KEY_ID",
            "aws_secret_access_key": "AWS_SECRET_ACCESS_KEY",
            "aws_session_token": "AWS_SESSION_TOKEN",
        },
        set_env=False,
        login="aws_chain",
    ),
    "aws": StaticProvider(
        name="aws",
        fields=["access_key_id", "secret_access_key", "session_token"],
        field_specs={"access_key_id": CredentialField("access_key_id", secret=False)},
        env={
            "access_key_id": "AWS_ACCESS_KEY_ID",
            "secret_access_key": "AWS_SECRET_ACCESS_KEY",
            "session_token": "AWS_SESSION_TOKEN",
        },
        set_env=False,
        login="aws_chain",
    ),
    "circleci": StaticProvider(name="circleci", fields=["api_token"]),
    "cloudflare": StaticProvider(
        name="cloudflare",
        fields=["api_token"],
        env={"api_token": "CLOUDFLARE_API_TOKEN"},
        set_env=True,
    ),
    "datadog": StaticProvider(name="datadog", fields=["api_key", "app_key"]),
    "dash0": StaticProvider(name="dash0", fields=["auth_token"]),
    "github": StaticProvider(
        name="github",
        fields=["personal_token", "work_token"],
        field_specs={
            "personal_token": CredentialField("personal_token", prefix="github_pat_"),
            "work_token": CredentialField("work_token", prefix="github_pat_"),
        },
    ),
    "google": OAuthProvider(
        name="google",
        authorization_endpoint="https://accounts.google.com/o/oauth2/v2/auth",
        token_endpoint="https://oauth2.googleapis.com/token",
        scopes=[
            "https://www.googleapis.com/auth/gmail.readonly",
            "https://www.googleapis.com/auth/calendar.readonly",
            "https://www.googleapis.com/auth/drive.readonly",
            "https://www.googleapis.com/auth/userinfo.email",
            "https://www.googleapis.com/auth/gmail.modify",
            "https://www.googleapis.com/auth/meetings.space.readonly",
            "https://www.googleapis.com/auth/drive.meet.readonly",
        ],
        extra_params={"access_type": "offline", "prompt": "consent"},
    ),
    "incident_io": StaticProvider(name="incident_io", fields=["api_key"]),
    "jira": StaticProvider(
        name="jira",
        fields=["email", "token", "cloud_id"],
        field_specs={
            "email": CredentialField("email", secret=False),
            "token": CredentialField("token", prefix="ATATT"),
            "cloud_id": CredentialField("cloud_id", secret=False),
        },
    ),
    # Plan 077: API key for the Kiro ACP backend; passed only to kiro-cli.
    "kiro": StaticProvider(
        name="kiro",
        fields=["api_key"],
        field_specs={"api_key": CredentialField("api_key", prefix="ksk_")},
        env={"api_key": "KIRO_API_KEY"},
    ),
    "notion": OAuthProvider(name="notion", server_url="https://mcp.notion.com"),
    # Plan 071: API key for the direct OpenAI backend; not exported into containers.
    "openai": StaticProvider(
        name="openai",
        fields=["api_key"],
        field_specs={"api_key": CredentialField("api_key", prefix="sk-")},
        env={"api_key": "OPENAI_API_KEY"},
    ),
    # D9: hostname/account moved to plugins.scalr.settings (env-projected).
    "scalr": StaticProvider(
        name="scalr", fields=["token"], env={"token": "SCALR_TOKEN"}, set_env=True
    ),
    "slack": OAuthProvider(
        name="slack",
        authorization_endpoint="https://slack.com/oauth/v2/authorize",
        token_endpoint="https://slack.com/api/oauth.v2.access",
        token_path="authed_user.access_token",
        refresh_token_path="authed_user.refresh_token",
        expires_in_path="authed_user.expires_in",
        extra_params={"user_scope": _SLACK_USER_SCOPE},
    ),
}


def test_generated_providers_match_previous_registry_exactly():
    """Manifest-generated PROVIDERS reproduce every pre-M3 value, field by field."""
    from archie_shared.credentials.providers import CORE_PROVIDERS

    # The core providers first, then plugin ids sorted.
    plugins = sorted(set(EXPECTED_PROVIDERS) - set(CORE_PROVIDERS))
    assert list(PROVIDERS) == [*CORE_PROVIDERS, *plugins]
    for name, expected in EXPECTED_PROVIDERS.items():
        actual = PROVIDERS[name]
        assert type(actual) is type(expected), name
        for field in expected.__struct_fields__:
            if field == "field_specs":
                # Secrecy and prefix per field; labels and hints are page copy (plan 127).
                for f in expected.fields:
                    want = expected.field_specs.get(f) or CredentialField(f)
                    got = actual.field_specs.get(f) or CredentialField(f)
                    assert (got.secret, got.prefix) == (want.secret, want.prefix), f"{name}.{f}"
                continue
            assert getattr(actual, field) == getattr(expected, field), f"{name}.{field}"


def test_providers_have_no_scope():
    """No credential belongs to a user, so no provider declares a scope."""
    from archie_shared.credentials import providers

    assert not hasattr(providers, "is_system")
    assert all("scope" not in p.__struct_fields__ for p in PROVIDERS.values())


def test_only_the_core_providers_are_hand_written():
    """Every provider but bedrock, kiro and openai has a plugin manifest declaring its
    credential; the core ones have no plugin at all (plan 126)."""
    from archie_shared.credentials.models import CREDENTIAL_TYPES
    from archie_shared.credentials.providers import CORE_PROVIDERS
    from archie_shared.plugins import load_manifests

    manifests = load_manifests()
    with_credential = {pid for pid, loaded in manifests.items() if loaded.manifest.credential}
    assert set(PROVIDERS) - with_credential == {"bedrock", "kiro", "openai"}
    assert set(CORE_PROVIDERS) == {"bedrock", "kiro", "openai"}
    assert not set(CORE_PROVIDERS) & set(manifests)
    assert list(CREDENTIAL_TYPES) == list(PROVIDERS)
    for name in ("kiro", "openai"):
        assert CREDENTIAL_TYPES[name].__struct_fields__ == ("api_key",)


def test_aws_chain_login_providers():
    assert {n for n, p in PROVIDERS.items() if getattr(p, "login", None) == "aws_chain"} == {
        "aws",
        "bedrock",
    }


@pytest.mark.parametrize(
    ("provider", "name", "secret"),
    [
        ("cloudflare", "api_token", True),
        ("bedrock", "aws_secret_access_key", True),
        ("bedrock", "aws_access_key_id", False),
        ("aws", "access_key_id", False),
        ("jira", "token", True),
        ("jira", "email", False),
        ("jira", "cloud_id", False),
        ("jira", "undeclared", True),
    ],
)
def test_is_secret_field(provider, name, secret):
    assert is_secret_field(PROVIDERS[provider], name) is secret
