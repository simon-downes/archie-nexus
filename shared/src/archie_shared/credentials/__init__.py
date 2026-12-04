"""Credential subsystem — typed, multi-service credential store.

Public API (safe for container import — no httpx dependency):
- store: store_path, load_store, save_store, get_credential, set_credential
- models: BedrockCredential, OAuthCredential, CREDENTIAL_TYPES (static plugin
  credential structs are generated from manifests)
- providers: StaticProvider, OAuthProvider, PROVIDERS registry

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
from archie_shared.credentials.runtime import runtime_environment
from archie_shared.credentials.store import (
    delete_credential,
    get_credential,
    load_store,
    replace_credential,
    save_store,
    set_credential,
    store_path,
)

__all__ = [
    "CredentialStatus",
    "OAuthFlowStatus",
    "OAuthLoginResponse",
    "OAuthProviderResponse",
    "StaticProviderResponse",
    "BedrockCredential",
    "CREDENTIAL_TYPES",
    "OAuthCredential",
    "OAuthProvider",
    "PROVIDERS",
    "StaticProvider",
    "delete_credential",
    "effective_provider",
    "provider_override",
    "get_credential",
    "load_store",
    "replace_credential",
    "runtime_environment",
    "save_store",
    "set_credential",
    "store_path",
]
