"""Provider registry — service descriptors.

Defines how each service authenticates (static token vs OAuth) and the
configuration needed for OAuth flows (endpoints, scopes, etc.). The core model
providers (:data:`CORE_PROVIDERS`: ``bedrock``, ``kiro``, ``openai``) are defined here and
set on the Settings › Providers page; every other provider comes from a
``plugins/<id>/plugin.yaml`` ``credential`` block.
"""

from typing import Final

import msgspec

from archie_shared.plugins.credentials import credential_plugins, provider_from_manifest
from archie_shared.plugins.manifest import CredentialField, load_manifests


class StaticProvider(msgspec.Struct, forbid_unknown_fields=True):
    """A service that uses static credentials (tokens, API keys).

    Attributes:
        name: Service name (matches CREDENTIAL_TYPES key).
        fields: List of credential field names the user must provide.
        field_specs: Each field's secrecy and type prefix, by name; a field without an
            entry is a secret with no prefix.
        login: Login method; ``"aws_chain"`` reads fields from the standard AWS
            credential chain (in ``fields`` order: access key, secret, session token).
        can_refresh_noninteractive: Whether credentials can be refreshed
            without user interaction. Always False for static providers.
    """

    name: str
    fields: list[str]
    field_specs: dict[str, CredentialField] = msgspec.field(default_factory=dict)
    env: dict[str, str] = msgspec.field(default_factory=dict)
    set_env: bool = False
    login: str | None = None
    can_refresh_noninteractive: bool = False


class OAuthProvider(msgspec.Struct, forbid_unknown_fields=True):
    """A service that uses OAuth2 + PKCE for authentication.

    Attributes:
        name: Service name.
        server_url: OAuth resource server URL for endpoint discovery (RFC 9470).
            None if endpoints are specified directly.
        authorization_endpoint: OAuth authorization endpoint (direct or discovered).
        token_endpoint: OAuth token endpoint (direct or discovered).
        scopes: OAuth scopes to request.
        token_path: Dot-path to extract access_token from token response.
        refresh_token_path: Dot-path to extract refresh_token from token response.
        extra_params: Additional parameters for the authorization request.
        can_refresh_noninteractive: Whether tokens can be refreshed without
            user interaction (True if service issues refresh tokens).
    """

    name: str
    server_url: str | None = None
    authorization_endpoint: str | None = None
    token_endpoint: str | None = None
    registration_endpoint: str | None = None
    scopes: list[str] | None = None
    token_path: str = "access_token"
    refresh_token_path: str = "refresh_token"
    expires_in_path: str = "expires_in"
    extra_params: dict[str, str] | None = None
    can_refresh_noninteractive: bool = True


HINT_MIN_TAIL: Final = 8
"""A secret shows its last 4 characters only when at least this many follow its prefix."""


def _field_spec(provider: StaticProvider, field: str) -> CredentialField:
    return provider.field_specs.get(field) or CredentialField(field)


def is_secret_field(provider: StaticProvider, field: str) -> bool:
    """Whether a static credential field holds a secret, so it is never shown as typed.

    The CLI prompts for it with hidden input, the ``/auth`` page renders it as a password
    input, and its hint is masked. Declared per field in the credential spec; a field
    without a declaration is a secret.
    """
    return _field_spec(provider, field).secret


def field_hint(spec: CredentialField, value: str) -> str:
    """The hint a page shows for one stored value, so it never needs to decrypt it.

    A non-secret value is shown in full. A secret shows ``…`` and its last 4 characters,
    after the declared prefix when the value starts with it (``github_pat_…abcd``); when
    fewer than :data:`HINT_MIN_TAIL` characters follow the prefix, no characters are shown.
    """
    if not spec.secret:
        return value
    prefix = spec.prefix if spec.prefix and value.startswith(spec.prefix) else ""
    tail = value[len(prefix) :]
    return f"{prefix}…{tail[-4:]}" if len(tail) >= HINT_MIN_TAIL else f"{prefix}…"


def credential_hints(provider: str, fields: dict[str, object]) -> dict[str, str]:
    """``{field: hint}`` for a static provider's non-empty string fields; ``{}`` otherwise.

    OAuth tokens get no hints: their pages show the connected account instead.
    """
    spec = PROVIDERS.get(provider)
    if not isinstance(spec, StaticProvider):
        return {}
    return {
        field: field_hint(_field_spec(spec, field), value)
        for field, value in fields.items()
        if field in spec.fields and isinstance(value, str) and value
    }


# --- Provider registry ---


def _generated_providers() -> dict[str, StaticProvider | OAuthProvider]:
    plugins = load_manifests()
    return {loaded.name: provider_from_manifest(loaded) for loaded in credential_plugins(plugins)}


CORE_PROVIDERS: Final = ("bedrock", "kiro", "openai")
"""The model providers that are core config rather than plugins (plan 126), in page order."""

# Core providers (D10, plan 126): no plugin manifest. Every other provider is
# generated from its plugin's ``credential`` block, ordered by plugin id.
PROVIDERS: dict[str, StaticProvider | OAuthProvider] = {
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
        can_refresh_noninteractive=False,
    ),
    # Kiro sessions (``archie start --kiro``) and Kiro titles; never exported to shells.
    "kiro": StaticProvider(
        name="kiro",
        fields=["api_key"],
        field_specs={"api_key": CredentialField("api_key", prefix="ksk_")},
        env={"api_key": "KIRO_API_KEY"},
        set_env=False,
    ),
    # The direct OpenAI Responses backend (``openai-*`` models); never exported to shells.
    "openai": StaticProvider(
        name="openai",
        fields=["api_key"],
        field_specs={"api_key": CredentialField("api_key", prefix="sk-")},
        env={"api_key": "OPENAI_API_KEY"},
        set_env=False,
    ),
    **_generated_providers(),
}
