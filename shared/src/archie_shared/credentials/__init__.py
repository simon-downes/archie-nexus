"""Credential subsystem — typed, multi-service credential store.

Public API (safe for container import — no httpx dependency):
- store: store_path, load_store (the legacy file, read only to import it)
- models: BedrockCredential, OAuthCredential, CREDENTIAL_TYPES (static plugin
  credential structs are generated from manifests)
- providers: StaticProvider, OAuthProvider, PROVIDERS registry
- refresh: is_expired, can_refresh_noninteractive, InteractiveReauthRequired

Stored credentials live encrypted in ``archie.db``; only the orchestrator reads and
writes them (``archie_orchestrator.credential_store``).

OAuth primitives (credentials.oauth) are NOT re-exported here — they require
httpx which is a CLI-only dependency. Import directly:
    from archie_shared.credentials.oauth import ...
"""

from archie_shared.credentials.api import (
    CredentialStatus,
    OAuthFlowStatus,
    OAuthLoginResponse,
    OAuthProviderResponse,
    StaticProviderResponse,
    provider_override,
)
from archie_shared.credentials.models import (
    CREDENTIAL_TYPES,
    BedrockCredential,
    OAuthCredential,
)
from archie_shared.credentials.providers import (
    PROVIDERS,
    OAuthProvider,
    StaticProvider,
    effective_provider,
)
from archie_shared.credentials.refresh import (
    InteractiveReauthRequired,
    can_refresh_noninteractive,
    extract_nested,
    is_expired,
)
from archie_shared.credentials.runtime import runtime_environment
from archie_shared.credentials.store import load_store, store_path

__all__ = [
    "CredentialStatus",
    "OAuthFlowStatus",
    "OAuthLoginResponse",
    "OAuthProviderResponse",
    "StaticProviderResponse",
    "BedrockCredential",
    "CREDENTIAL_TYPES",
    "InteractiveReauthRequired",
    "OAuthCredential",
    "OAuthProvider",
    "PROVIDERS",
    "StaticProvider",
    "can_refresh_noninteractive",
    "effective_provider",
    "extract_nested",
    "provider_override",
    "is_expired",
    "load_store",
    "runtime_environment",
    "store_path",
]
