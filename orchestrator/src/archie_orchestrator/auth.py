"""Orchestrator-owned provider and credential authentication.

Every operation acts for one owner (plan 101 D27): a system provider's credential is the
one deployment-wide row, any other provider's the owner's own row in
:class:`~archie_orchestrator.credential_store.CredentialStore`. Read-modify-writes
(OAuth completion, refresh, discovered endpoints) re-read and write the row in one
transaction after the provider's HTTP call (D20).
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx
import msgspec
from archie_shared.config import home_dir
from archie_shared.credentials.api import (
    CredentialStatus,
    OAuthClientRequest,
    OAuthClientResponse,
    OAuthFlowStatus,
    OAuthProviderResponse,
    StaticProviderResponse,
    provider_override,
)
from archie_shared.credentials.models import CREDENTIAL_TYPES
from archie_shared.credentials.oauth import build_auth_url, generate_pkce
from archie_shared.credentials.providers import (
    PROVIDERS,
    OAuthProvider,
    StaticProvider,
    effective_provider,
    is_system,
)
from archie_shared.plugins.config import PluginAuthConfig, is_enabled
from archie_shared.schemas import NexusConfig

from archie_orchestrator.credential_store import (
    TOKEN_FIELDS,
    CredentialStore,
    uses_admin_client,
)
from archie_orchestrator.crypto import DecryptError
from archie_orchestrator.store import db_path
from archie_orchestrator.users import User


class AuthError(Exception):
    status_code = 400


class UnknownProviderError(AuthError):
    status_code = 404


class CredentialValidationError(AuthError):
    status_code = 400


class ProviderUnavailableError(AuthError):
    status_code = 502


class FlowNotFoundError(AuthError):
    """Another user's OAuth flow: answered as if it didn't exist (D27)."""

    status_code = 404


def _oauth_error(response: httpx.Response, operation: str) -> str:
    """Build a safe diagnostic from a provider OAuth error response."""
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if isinstance(payload, dict):
        error = payload.get("error")
        description = payload.get("error_description")
        if isinstance(error, str) and error.strip():
            detail = error.strip()
            if isinstance(description, str) and description.strip():
                detail += f": {description.strip()}"
            return f"OAuth {operation} rejected by provider ({detail})"
    return f"OAuth {operation} rejected by provider (HTTP {response.status_code})"


@dataclass
class AuthFlow:
    flow_id: str
    provider: str
    state: str
    verifier: str
    redirect_uri: str
    client_id: str
    token_endpoint: str
    client_secret: str | None
    created_at: datetime
    expires_at: datetime
    user_id: str | None = None
    """The user who started the flow; its callback writes that user's row (D27)."""
    status: str = "pending"
    error: str | None = None
    credential_status: CredentialStatus | None = None


@dataclass
class AuthFlowStore:
    flows: dict[str, AuthFlow] = field(default_factory=dict)
    login_timeout: timedelta = timedelta(seconds=120)
    retention: timedelta = timedelta(minutes=5)

    def purge(self) -> None:
        now = datetime.now(UTC)
        self.flows = {key: value for key, value in self.flows.items() if value.expires_at > now}

    def add(
        self,
        provider: str,
        verifier: str,
        redirect_uri: str,
        client_id: str,
        token_endpoint: str,
        client_secret: str | None,
        user_id: str | None = None,
    ) -> AuthFlow:
        now = datetime.now(UTC)
        flow = AuthFlow(
            secrets.token_urlsafe(18),
            provider,
            secrets.token_urlsafe(32),
            verifier,
            redirect_uri,
            client_id,
            token_endpoint,
            client_secret,
            now,
            now + self.login_timeout,
            user_id=user_id,
        )
        self.flows[flow.flow_id] = flow
        return flow


def _default_credentials() -> CredentialStore:
    return CredentialStore(db_path(home_dir()))


def _owner(user: User | None) -> str | None:
    return user.user_id if user is not None else None


@dataclass
class AuthService:
    """Auth operations against the current config and the credential store.

    ``source`` is a fixed ``NexusConfig`` or a zero-argument callable returning
    one; a callable is invoked on every ``config`` access so config edits apply
    without restarting the orchestrator. ``credentials`` defaults to ``archie.db`` in
    the Archie home. Store calls raise ``CredentialsLocked`` while no key is loaded.
    """

    source: NexusConfig | Callable[[], NexusConfig]
    credentials: CredentialStore = field(default_factory=_default_credentials)
    flows: AuthFlowStore = field(default_factory=AuthFlowStore)
    transport: object | None = None

    @property
    def config(self) -> NexusConfig:
        return self.source() if callable(self.source) else self.source

    def redirect_uri(self, request_origin: str, provider: str) -> str:
        public_url = self.config.orchestrator.profiles.get("default")
        origin = public_url.public_url if public_url and public_url.public_url else request_origin
        return origin.rstrip("/") + f"/auth/callback/{provider}"

    async def _request(self, method: str, url: str, **kwargs):
        if self.transport is not None:
            return await self.transport.request(method, url, **kwargs)
        async with httpx.AsyncClient(timeout=30) as client:
            return await client.request(method, url, **kwargs)

    async def _discover(self, server_url: str) -> dict:
        try:
            response = await self._request(
                "GET", f"{server_url}/.well-known/oauth-protected-resource"
            )
            response.raise_for_status()
            servers = response.json().get("authorization_servers", [])
            if not servers:
                raise AuthError("OAuth discovery returned no authorization server")
            response = await self._request(
                "GET", f"{servers[0].rstrip('/')}/.well-known/oauth-authorization-server"
            )
            response.raise_for_status()
            return response.json()
        except AuthError:
            raise
        except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
            raise ProviderUnavailableError("OAuth discovery failed") from exc

    async def _register(self, endpoint: str, redirect_uri: str) -> dict:
        try:
            response = await self._request(
                "POST",
                endpoint,
                json={
                    "client_name": "Archie",
                    "redirect_uris": [redirect_uri],
                    "grant_types": ["authorization_code", "refresh_token"],
                    "response_types": ["code"],
                    "token_endpoint_auth_method": "none",
                },
            )
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
            raise ProviderUnavailableError("OAuth client registration failed") from exc

    async def complete(self, flow: AuthFlow, code: str) -> CredentialStatus:
        provider = self.provider(flow.provider)
        try:
            response = await self._request(
                "POST",
                flow.token_endpoint,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "client_id": flow.client_id,
                    "redirect_uri": flow.redirect_uri,
                    "code_verifier": flow.verifier,
                    **({"client_secret": flow.client_secret} if flow.client_secret else {}),
                },
            )
            if getattr(response, "is_error", False):
                raise AuthError(_oauth_error(response, "token exchange"))
            tokens = response.json()
        except AuthError:
            raise
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            raise ProviderUnavailableError("OAuth token exchange failed") from exc
        access = _nested(tokens, provider.token_path)
        if not access:
            raise AuthError("OAuth provider returned no access token")
        admin_client = uses_admin_client(provider)
        # An admin-client provider's row holds only its tokens (D15); a dynamic one keeps
        # the client it registered.
        update = {"access_token": access}
        if not admin_client:
            update["client_id"] = flow.client_id
        refresh = _nested(tokens, provider.refresh_token_path)
        if refresh:
            update["refresh_token"] = refresh
        expires = _nested(tokens, provider.expires_in_path)
        if expires is not None:
            update["expires_at"] = (datetime.now(UTC) + timedelta(seconds=int(expires))).isoformat()

        def merged(current: dict | None) -> dict:
            if not admin_client:
                return {**(current or {}), **update}
            # A provider may omit the refresh token on a repeat consent: keep the stored one.
            stored = (current or {}).get("refresh_token")
            return {**({"refresh_token": stored} if stored else {}), **update}

        # Merged into the row of the user who started the flow, re-read now (D20, D27).
        self.credentials.merge(flow.provider, flow.user_id, merged)
        return self.status_for(flow.provider, flow.user_id)

    async def refresh(self, provider_name: str, owner_id: str | None) -> CredentialStatus:
        """Refresh ``owner_id``'s OAuth credential with its refresh token.

        The new tokens are merged into the row as it is after the token call (D20).
        """
        provider = self.provider(provider_name)
        if not isinstance(provider, OAuthProvider):
            raise AuthError(f"Provider '{provider_name}' cannot be refreshed")
        try:
            credential = self.credentials.typed(provider_name, owner_id)
        except (DecryptError, ValueError) as exc:
            raise AuthError(f"Provider '{provider_name}' requires reauthentication") from exc
        refresh = getattr(credential, "refresh_token", None) if credential else None
        if not refresh:
            raise AuthError(f"Provider '{provider_name}' requires reauthentication")
        admin_client = uses_admin_client(provider)
        if admin_client:
            # The admin-managed client (D15, D16); the row holds only tokens.
            client_id, client_secret = self._admin_client(provider_name)
            token_endpoint = provider.token_endpoint
        else:
            override = provider_override(self.config, provider_name) or PluginAuthConfig()
            client_id = override.client_id or getattr(credential, "client_id", None)
            client_secret = getattr(credential, "client_secret", None)
            token_endpoint = (
                override.token_endpoint
                or getattr(credential, "token_endpoint", None)
                or provider.token_endpoint
            )
        if not client_id or not token_endpoint:
            raise AuthError(f"Provider '{provider_name}' requires reauthentication")
        try:
            response = await self._request(
                "POST",
                token_endpoint,
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": refresh,
                    "client_id": client_id,
                    **({"client_secret": client_secret} if client_secret else {}),
                },
            )
        except httpx.HTTPError as exc:
            raise ProviderUnavailableError("OAuth token refresh failed") from exc

        if getattr(response, "is_error", False):
            raise AuthError(_oauth_error(response, "token refresh"))
        try:
            tokens = response.json()
            if not isinstance(tokens, dict):
                raise TypeError("OAuth token response was not an object")
            access = _nested(tokens, provider.token_path) or tokens.get("access_token")
            if not access:
                raise AuthError("OAuth provider returned no access token")
            fields = {"access_token": access}
            rotated = _nested(tokens, provider.refresh_token_path) or tokens.get("refresh_token")
            if rotated:
                fields["refresh_token"] = rotated
            expires = _nested(tokens, provider.expires_in_path)
            if expires is None:
                expires = tokens.get("expires_in")
            if expires is not None:
                fields["expires_at"] = (
                    datetime.now(UTC) + timedelta(seconds=int(expires))
                ).isoformat()
        except AuthError:
            raise
        except (ValueError, TypeError, KeyError) as exc:
            raise ProviderUnavailableError(
                "OAuth token refresh returned an invalid response"
            ) from exc

        # A row deleted during the token call stays deleted; an admin-client provider's
        # row keeps only its tokens (D15).
        def merged(current: dict | None) -> dict | None:
            if current is None:
                return None
            if admin_client:
                current = {key: current[key] for key in TOKEN_FIELDS if key in current}
            return {**current, **fields}

        self.credentials.merge(provider_name, owner_id, merged)
        return self.status_for(provider_name, owner_id)

    async def start_login(
        self, provider_name: str, redirect_uri: str, user: User | None
    ) -> tuple[AuthFlow, str]:
        """Start an OAuth login for ``user``.

        A provider without ``server_url`` (google, slack) uses its admin-managed client
        (D15, D16) and reads nothing from the user's row; one with ``server_url`` (notion)
        stores its discovered endpoints and dynamic registration in the user's row.

        Raises:
            AuthError: Not an OAuth provider, incomplete endpoints, or no client (for an
                admin-client provider: "an admin must configure the OAuth client for <p>").
        """
        provider = self.provider(provider_name)
        if not isinstance(provider, OAuthProvider):
            raise AuthError(f"Provider '{provider_name}' is not an OAuth provider")
        owner_id = _owner(user)
        if uses_admin_client(provider):
            if not provider.authorization_endpoint or not provider.token_endpoint:
                raise AuthError(
                    f"OAuth provider '{provider_name}' has incomplete endpoint configuration"
                )
            client_id, client_secret = self._admin_client(provider_name)
            authorization_endpoint = provider.authorization_endpoint
            token_endpoint = provider.token_endpoint
        else:
            (
                authorization_endpoint,
                token_endpoint,
                client_id,
                client_secret,
            ) = await self._dynamic_client(provider_name, provider, redirect_uri, owner_id)
        verifier, challenge = generate_pkce()
        flow = self.flows.add(
            provider_name,
            verifier,
            redirect_uri,
            client_id,
            token_endpoint,
            client_secret,
            user_id=owner_id,
        )
        return flow, build_auth_url(
            authorization_endpoint,
            client_id,
            redirect_uri,
            flow.state,
            challenge,
            scopes=provider.scopes,
            extra_params=provider.extra_params,
        )

    def _admin_client(self, provider_name: str) -> tuple[str, str | None]:
        """``(client_id, client_secret)`` of an admin-client provider (D16).

        The ``oauth_clients`` row wins; without one, ``plugins.<id>.auth.client_id`` from
        config with no secret.

        Raises:
            AuthError: Neither is configured (400), or the stored secret can't be read.
        """
        try:
            client = self.credentials.oauth_client(provider_name)
        except DecryptError as exc:
            raise AuthError(
                f"The OAuth client for {provider_name} can't be read; "
                "an admin must configure it again"
            ) from exc
        if client is not None:
            return client.client_id, client.client_secret
        override = provider_override(self.config, provider_name) or PluginAuthConfig()
        if override.client_id:
            return override.client_id, None
        raise AuthError(f"an admin must configure the OAuth client for {provider_name}")

    async def _dynamic_client(
        self,
        provider_name: str,
        provider: OAuthProvider,
        redirect_uri: str,
        owner_id: str | None,
    ) -> tuple[str, str, str, str | None]:
        """Endpoints and client of a ``server_url`` provider, from the owner's row,
        discovery and dynamic registration; what is found is merged into that row.

        Returns:
            ``(authorization_endpoint, token_endpoint, client_id, client_secret)``.
        """
        try:
            credential = self.credentials.typed(provider_name, owner_id)
        except (DecryptError, ValueError):
            credential = None
        metadata = {
            key: getattr(credential, key)
            for key in (
                "authorization_endpoint",
                "token_endpoint",
                "registration_endpoint",
                "client_id",
                "client_secret",
            )
            if credential is not None and getattr(credential, key, None) is not None
        }
        override = provider_override(self.config, provider_name) or PluginAuthConfig()
        endpoints = {
            "authorization_endpoint": provider.authorization_endpoint,
            "token_endpoint": provider.token_endpoint,
            "registration_endpoint": provider.registration_endpoint,
        }
        for key in endpoints:
            if getattr(override, key, None) is None and metadata.get(key):
                endpoints[key] = metadata[key]
        if (
            not endpoints["authorization_endpoint"] or not endpoints["token_endpoint"]
        ) and provider.server_url:
            discovery = await self._discover(provider.server_url)
            for key in endpoints:
                if (
                    getattr(override, key, None) is None
                    and not metadata.get(key)
                    and discovery.get(key)
                ):
                    endpoints[key] = discovery[key]
            discovered = {key: value for key, value in endpoints.items() if value}
            self._merge_metadata(provider_name, owner_id, discovered)
        if not endpoints["authorization_endpoint"] or not endpoints["token_endpoint"]:
            raise AuthError(
                f"OAuth provider '{provider_name}' has incomplete endpoint configuration"
            )
        client_id = override.client_id or metadata.get("client_id")
        client_secret = metadata.get("client_secret")
        if not client_id and endpoints["registration_endpoint"]:
            registration = await self._register(endpoints["registration_endpoint"], redirect_uri)
            client_id = registration.get("client_id")
            if not client_id:
                raise AuthError(
                    f"OAuth provider '{provider_name}' registration returned no client_id"
                )
            client_secret = registration.get("client_secret") or client_secret
            self._merge_metadata(
                provider_name,
                owner_id,
                {
                    **{key: value for key, value in endpoints.items() if value},
                    "client_id": client_id,
                    **({"client_secret": client_secret} if client_secret else {}),
                },
            )
        if not client_id:
            raise AuthError(f"OAuth provider '{provider_name}' requires a configured client_id")
        return (
            endpoints["authorization_endpoint"],
            endpoints["token_endpoint"],
            client_id,
            client_secret,
        )

    def _merge_metadata(self, provider_name: str, owner_id: str | None, metadata: dict) -> None:
        """Merge discovered OAuth metadata into the owner's row, re-read now (D20)."""
        self.credentials.merge(
            provider_name, owner_id, lambda current: {**(current or {}), **metadata}
        )

    def flow_status(self, flow_id: str, user: User | None) -> OAuthFlowStatus:
        """The status of ``user``'s flow ``flow_id`` (D27).

        Raises:
            AuthError: No such flow, or it expired (400).
            FlowNotFoundError: The flow belongs to another user (404).
        """
        self.flows.purge()
        flow = self.flows.flows.get(flow_id)
        if flow is None:
            raise AuthError("Unknown or expired OAuth flow")
        if flow.user_id != _owner(user):
            raise FlowNotFoundError("Unknown or expired OAuth flow")
        return OAuthFlowStatus(
            flow_id,
            flow.provider,
            flow.status,
            credential_status=flow.credential_status,
            error=flow.error,
        )

    def find_flow(self, provider_name: str, state: str) -> AuthFlow:
        self.flows.purge()
        flow = next((item for item in self.flows.flows.values() if item.state == state), None)
        if flow is None or flow.provider != provider_name:
            raise AuthError("Invalid or expired OAuth flow")
        if flow.status != "pending":
            raise AuthError("OAuth flow already used")
        flow.status = "exchanging"
        return flow

    def provider(self, name: str):
        if name not in PROVIDERS or not is_enabled(name, self.config):
            raise UnknownProviderError(f"Unknown auth provider '{name}'")
        return effective_provider(name, provider_override(self.config, name))

    def provider_names(self):
        """Provider ids, omitting plugins disabled in config (startup-only)."""
        return [name for name in PROVIDERS if is_enabled(name, self.config)]

    @staticmethod
    def is_system(name: str) -> bool:
        """Whether ``name`` is a system provider, which only admins may write (D14, D27)."""
        return is_system(name)

    def providers(self, user: User | None, redirect_uri: str | None = None):
        """Provider definitions; OAuth endpoints and client IDs include what ``user``'s
        logins discovered."""
        owner_id = _owner(user)
        result = []
        for name in self.provider_names():
            provider = self.provider(name)
            if isinstance(provider, StaticProvider):
                result.append(
                    StaticProviderResponse(
                        name=name,
                        fields=provider.fields,
                        can_refresh_noninteractive=provider.can_refresh_noninteractive,
                        env=provider.env,
                        set_env=provider.set_env,
                    )
                )
            else:
                override = provider_override(self.config, name) or PluginAuthConfig()
                if uses_admin_client(provider):
                    # The row holds only tokens; the client is the admin-managed one (D16).
                    try:
                        client = self.credentials.oauth_client(name)
                    except DecryptError:
                        client = None
                    persisted = {}
                    client_id = (client.client_id if client else None) or override.client_id
                else:
                    try:
                        credential = self.credentials.typed(name, owner_id)
                    except (DecryptError, ValueError):
                        credential = None
                    persisted = (
                        {
                            key: getattr(credential, key, None)
                            for key in (
                                "authorization_endpoint",
                                "token_endpoint",
                                "registration_endpoint",
                                "client_id",
                            )
                        }
                        if credential
                        else {}
                    )
                    client_id = override.client_id or persisted.get("client_id")
                result.append(
                    OAuthProviderResponse(
                        name=name,
                        server_url=provider.server_url,
                        authorization_endpoint=provider.authorization_endpoint
                        or persisted.get("authorization_endpoint"),
                        token_endpoint=provider.token_endpoint or persisted.get("token_endpoint"),
                        registration_endpoint=provider.registration_endpoint
                        or persisted.get("registration_endpoint"),
                        scopes=provider.scopes or [],
                        token_path=provider.token_path,
                        refresh_token_path=provider.refresh_token_path,
                        expires_in_path=provider.expires_in_path,
                        extra_params=provider.extra_params or {},
                        can_refresh_noninteractive=provider.can_refresh_noninteractive,
                        client_id=client_id,
                        redirect_uri=redirect_uri,
                    )
                )
        return result

    def status(self, name: str, user: User | None) -> CredentialStatus:
        """The redacted status of ``name`` for ``user``: the system row or their own."""
        return self.status_for(name, _owner(user))

    def status_for(self, name: str, owner_id: str | None) -> CredentialStatus:
        """The redacted status of ``name`` for the user ``owner_id`` (None: no user)."""
        provider = self.provider(name)
        auth_type = "oauth" if isinstance(provider, OAuthProvider) else "static"
        scope = provider.scope
        try:
            credential = self.credentials.typed(name, owner_id)
        except (ValueError, TypeError, DecryptError):
            return CredentialStatus(
                name,
                auth_type,
                False,
                "needs_reauthentication",
                error="Invalid stored credential",
                scope=scope,
            )
        if credential is None:
            return CredentialStatus(name, auth_type, False, "missing", scope=scope)
        values = {field: getattr(credential, field) for field in credential.__struct_fields__}
        fields = provider.fields if isinstance(provider, StaticProvider) else ["access_token"]
        configured = all(values.get(field) for field in fields)
        if not configured:
            return CredentialStatus(name, auth_type, False, "missing", scope=scope)
        expires_at = values.get("expires_at")
        state = (
            "expired"
            if expires_at and _expired(expires_at)
            else "valid"
            if auth_type == "oauth"
            else "configured"
        )
        return CredentialStatus(name, auth_type, True, state, expires_at=expires_at, scope=scope)

    def replace_static(self, name: str, body: bytes, user: User | None) -> CredentialStatus:
        """Replace a static credential: the system row, or ``user``'s own row.

        The caller checks that only admins write system providers.
        """
        provider = self.provider(name)
        if not isinstance(provider, StaticProvider):
            raise CredentialValidationError(f"Provider '{name}' requires OAuth login")
        try:
            credential = msgspec.json.decode(body, type=CREDENTIAL_TYPES[name])
        except (msgspec.DecodeError, msgspec.ValidationError, TypeError) as exc:
            raise CredentialValidationError("Invalid credential fields") from exc
        values = {field: getattr(credential, field) for field in credential.__struct_fields__}
        missing = [field for field in provider.fields if not values.get(field)]
        if missing:
            raise CredentialValidationError(f"Missing required fields: {', '.join(missing)}")
        if user is None and not is_system(name):
            raise CredentialValidationError(f"Provider '{name}' credentials belong to a user")
        self.credentials.put(
            name, _owner(user), {key: value for key, value in values.items() if value is not None}
        )
        return self.status(name, user)

    def delete(self, name: str, user: User | None) -> CredentialStatus:
        """Delete the system row, or ``user``'s own row, of ``name``."""
        self.provider(name)
        self.credentials.delete(name, _owner(user))
        return self.status(name, user)

    # -- Admin-managed OAuth clients (D15, D16, D27); the caller checks for ADMIN --

    def _client_provider(self, name: str) -> OAuthProvider:
        """The provider ``name`` if it takes an admin-managed OAuth client.

        Raises:
            UnknownProviderError: Unknown or disabled provider (404).
            AuthError: A static provider, or one with ``server_url`` whose client is
                registered per user (400).
        """
        provider = self.provider(name)
        if not isinstance(provider, OAuthProvider):
            raise AuthError(f"Provider '{name}' is not an OAuth provider")
        if not uses_admin_client(provider):
            raise AuthError(
                f"OAuth provider '{name}' registers its client per user; "
                "it has no admin-managed client"
            )
        return provider

    def oauth_clients(self) -> list[OAuthClientResponse]:
        """Every stored OAuth client, without its secret."""
        return [
            OAuthClientResponse(item.provider, item.client_id, item.has_secret)
            for item in self.credentials.oauth_clients()
        ]

    def put_oauth_client(
        self, name: str, body: bytes, *, keep_secret: bool = False
    ) -> OAuthClientResponse:
        """Replace ``name``'s OAuth client from a ``{client_id, client_secret?}`` body.

        An omitted, null or empty ``client_secret`` stores a public client, or, with
        ``keep_secret`` (the ``/auth`` page form), keeps the stored secret and changes only
        the client_id.

        Raises:
            UnknownProviderError: See :meth:`_client_provider`.
            AuthError: See :meth:`_client_provider`.
            CredentialValidationError: The body isn't valid.
        """
        self._client_provider(name)
        try:
            request = msgspec.json.decode(body, type=OAuthClientRequest)
        except (msgspec.DecodeError, msgspec.ValidationError) as exc:
            raise CredentialValidationError("Invalid OAuth client fields") from exc
        client_id = request.client_id.strip()
        if not client_id:
            raise CredentialValidationError("Missing required fields: client_id")
        secret = request.client_secret or None
        if secret is None and keep_secret:
            has_secret = self.credentials.set_oauth_client_id(name, client_id)
            return OAuthClientResponse(name, client_id, has_secret)
        self.credentials.put_oauth_client(name, client_id, secret)
        return OAuthClientResponse(name, client_id, secret is not None)

    def delete_oauth_client(self, name: str) -> bool:
        """Delete ``name``'s OAuth client; returns whether there was one.

        Raises:
            UnknownProviderError: See :meth:`_client_provider`.
            AuthError: See :meth:`_client_provider`.
        """
        self._client_provider(name)
        return self.credentials.delete_oauth_client(name)


def _nested(data: dict, path: str):
    current = data
    for part in path.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current


def _expired(value: str) -> bool:
    from datetime import UTC, datetime, timedelta

    try:
        return datetime.fromisoformat(value).astimezone(UTC) <= datetime.now(UTC) + timedelta(
            seconds=60
        )
    except ValueError:
        return True
