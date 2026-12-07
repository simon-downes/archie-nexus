"""Auth CLI commands — manage credentials for archie services.

Commands:
- archie auth login <service>: OAuth or static credential login
- archie auth refresh <service>: non-interactive OAuth token refresh
- archie auth status: show redacted credential status
"""

import json
import os
import sys
from datetime import UTC, datetime

import click
import httpx
from archie_shared.credentials import PROVIDERS
from archie_shared.credentials.providers import StaticProvider, is_secret_field
from archie_shared.protocol import API_PREFIX
from rich.console import Console
from rich.table import Table

# Aliased: ``login`` is the ``archie auth login`` command below. Called as
# ``user_login.<name>(...)`` so tests can patch the module (plan 100 D34).
from archie_cli import login as user_login


@click.group()
def auth():
    """Manage credentials for archie services."""


def _orchestrator_url() -> str:
    """The default profile's orchestrator base URL (plan 100 D29)."""
    from archie_shared.schemas import get_profile, load_host_config

    return user_login.base_url(get_profile(load_host_config().orchestrator))


def _response_error(response: httpx.Response) -> str:
    """Return a safe, useful error from an orchestrator JSON error response."""
    try:
        payload = response.json()
    except ValueError:
        return f"orchestrator returned HTTP {response.status_code}"
    if isinstance(payload, dict) and isinstance(payload.get("error"), str):
        detail = payload["error"].strip()
        if detail:
            return detail
    return f"orchestrator returned HTTP {response.status_code}"


def _http_failure(message: str, exc: httpx.HTTPError) -> click.ClickException:
    """Build a CLI error, adding the server's error text when there is a response.

    Args:
        message: What failed, shown on its own for connection errors.
        exc: The httpx error raised by the request or ``raise_for_status``.

    Returns:
        The exception to raise.
    """
    if isinstance(exc, httpx.HTTPStatusError):
        return click.ClickException(f"{message}: {_response_error(exc.response)}")
    return click.ClickException(message)


def _set_static_from_login(service: str) -> None:
    provider = PROVIDERS.get(service)
    if provider is None:
        raise click.ClickException(f"Unknown provider: {service}")
    if not isinstance(provider, StaticProvider):
        raise click.ClickException(f"{service} requires OAuth login")
    if provider.login == "aws_chain":
        _set_aws_from_chain(service, provider)
        return
    url = _orchestrator_url()
    headers = user_login.auth_headers(url)  # fail before prompting when not logged in
    fields = _static_fields(service, provider)
    try:
        response = httpx.put(
            f"{url}{API_PREFIX}/auth/credential/{service}",
            json=fields,
            headers=headers,
            timeout=10,
        )
        user_login.check_unauthorized(response, url)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise _http_failure("Could not set credentials through orchestrator", exc) from exc
    click.echo(f"✓ Credentials saved for {service}.")


def _static_fields(service: str, provider: StaticProvider) -> dict[str, str]:
    """Collect static credential fields: environment, then JSON stdin or prompts.

    Mapped environment variables that are set are used as they are. If any
    field is still missing, a non-empty JSON object on stdin supplies all
    fields; otherwise login prompts for each missing field on a terminal.
    """
    fields: dict[str, str] = {}
    for field in provider.fields:
        env_name = provider.env.get(field)
        value = os.environ.get(env_name) if env_name else None
        if value:
            fields[field] = value
            click.echo(f"Using {env_name} for {service} {field}.", err=True)
    missing = [field for field in provider.fields if field not in fields]
    if not missing:
        return fields
    if not sys.stdin.isatty():
        stdin_text = sys.stdin.read().strip()
        if stdin_text:
            try:
                piped = json.loads(stdin_text)
            except json.JSONDecodeError as exc:
                raise click.ClickException("Credential stdin must be a JSON object") from exc
            if not isinstance(piped, dict):
                raise click.ClickException("Credential stdin must be a JSON object")
            return piped
        hints = [provider.env[f] if f in provider.env else f for f in missing]
        raise click.ClickException(
            f"Missing {service} credential values: {', '.join(hints)}. "
            "Set the environment variables, pipe a JSON object on stdin, or run in a terminal."
        )
    for field in missing:
        fields[field] = click.prompt(
            f"{service} {field}",
            hide_input=is_secret_field(provider, field),
            err=True,
        )
    return fields


_PROMPT_TYPES = {"str": click.STRING, "int": click.INT, "float": click.FLOAT, "bool": click.BOOL}


def _plugin_config(service: str) -> dict | None:
    """The plugin's config document from the orchestrator, or None without a manifest.

    A provider with no plugin manifest (the core ``bedrock``) has no config and counts
    as enabled (plan 125 D21).

    Returns:
        ``{document, revision, value, effective, ...}`` (``GET /api/config/plugins/<id>``).

    Raises:
        click.ClickException: The orchestrator couldn't be asked.
    """
    from archie_shared.plugins.manifest import load_manifests

    if service not in load_manifests():
        return None
    url = _orchestrator_url()
    headers = user_login.auth_headers(url)
    try:
        response = httpx.get(
            f"{url}{API_PREFIX}/config/plugins/{service}", headers=headers, timeout=10
        )
        user_login.check_unauthorized(response, url)
        response.raise_for_status()
        document = response.json()
    except httpx.HTTPError as exc:
        raise _http_failure(f"Could not read the {service} config", exc) from exc
    except ValueError as exc:
        raise click.ClickException(f"Could not read the {service} config: not JSON") from exc
    if not isinstance(document, dict) or "effective" not in document:
        raise click.ClickException(f"Could not read the {service} config: unexpected reply")
    if not isinstance(document["effective"], dict):
        raise click.ClickException(
            f"The stored {service} config is invalid; fix it on {_settings_page(service)}"
        )
    return document


def _missing_settings(service: str, effective: dict) -> dict[str, str]:
    """Scalar settings with no manifest default and no configured value: ``{name: type}``.

    Args:
        service: The plugin id.
        effective: The plugin's effective config (``effective`` of its document).
    """
    import msgspec
    from archie_shared.plugins.manifest import load_manifests

    manifests = load_manifests()
    if service not in manifests:
        return {}
    current = effective.get("settings") or {}
    return {
        name: spec.type
        for name, spec in manifests[service].manifest.settings.items()
        if spec.type in _PROMPT_TYPES
        and (spec.default is msgspec.UNSET or spec.default is None)
        and current.get(name) is None
    }


def _settings_page(service: str) -> str:
    return f"Settings › Plugins › {service} in the web UI (or PUT /api/config/plugins/{service})"


def _prompt_settings(service: str) -> None:
    """Prompt for missing required scalar settings and save them through the orchestrator.

    The prompted values are merged into the stored settings and saved with
    ``PUT /api/config/plugins/<id>`` at the revision just read.
    """
    document = _plugin_config(service)
    if document is None:
        return
    missing = _missing_settings(service, document["effective"])
    if not missing:
        return
    keys = ", ".join(f"plugins.{service}.settings.{name}" for name in missing)
    if not sys.stdin.isatty():
        click.echo(
            f"Not set: {keys}. Set them on {_settings_page(service)} to finish setting up "
            f"{service}.",
            err=True,
        )
        return
    click.echo(f"{service} needs settings that aren't set yet. Leave blank to skip.", err=True)
    values = {}
    for name, type_name in missing.items():
        while True:
            value = click.prompt(
                f"{service} setting {name}",
                default="",
                show_default=False,
                type=click.STRING,
                err=True,
            ).strip()
            if not value:
                break
            try:
                values[name] = _PROMPT_TYPES[type_name].convert(value, None, None)
                break
            except click.BadParameter as exc:  # re-prompt rather than lose earlier answers
                click.echo(f"Error: {exc.message}", err=True)
    if not values:
        return
    _save_settings(service, document, values)
    click.echo(f"✓ Saved {', '.join(values)} to the {service} config.", err=True)


def _save_settings(service: str, document: dict, values: dict) -> None:
    """Merge ``values`` into the stored settings and save the plugin's document.

    Raises:
        click.ClickException: The save was refused: a conflict (someone saved first), a
            validation error, or a failed request.
    """
    stored = dict(document.get("value") or {})
    stored["settings"] = {**(stored.get("settings") or {}), **values}
    response = _put_document(service, document, stored, f"Could not save the {service} settings")
    if response.status_code == 409:
        raise click.ClickException(
            f"The {service} config changed while you were typing; nothing was saved. "
            f"Run `archie auth login {service}` again."
        )
    if response.status_code == 422:
        errors = _validation_errors(response)
        raise click.ClickException(f"The {service} settings weren't saved: {errors}")
    try:
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise _http_failure(f"Could not save the {service} settings", exc) from exc


def _put_document(service: str, document: dict, value: dict, failure: str) -> httpx.Response:
    """``PUT /api/config/plugins/<id>`` with ``value`` at the document's revision.

    Raises:
        click.ClickException: ``failure``, when the request itself failed.
    """
    url = _orchestrator_url()
    headers = user_login.auth_headers(url)
    try:
        response = httpx.put(
            f"{url}{API_PREFIX}/config/plugins/{service}",
            json={"revision": document.get("revision", 0), "value": value},
            headers=headers,
            timeout=10,
        )
        user_login.check_unauthorized(response, url)
    except httpx.HTTPError as exc:
        raise _http_failure(failure, exc) from exc
    return response


def _enable(service: str, *, was_enabled: bool) -> None:
    """Enable the plugin once its credential is saved (plan 127 D1).

    Its document is read again first: an OAuth login's callback has already enabled it.

    Raises:
        click.ClickException: The save was refused or failed.
    """
    document = _plugin_config(service)
    if document is None:
        return
    if document["effective"].get("enabled") is not True:
        value = {**(document.get("value") or {}), "enabled": True}
        failure = f"The {service} credential is saved, but {service} couldn't be enabled"
        response = _put_document(service, document, value, failure)
        if response.status_code == 409:
            raise click.ClickException(
                f"{failure}: its config changed meanwhile. Run `archie auth login {service}` "
                "again, or enable it on " + _settings_page(service) + "."
            )
        if response.status_code == 422:
            raise click.ClickException(f"{failure}: {_validation_errors(response)}")
        try:
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise _http_failure(failure, exc) from exc
    if not was_enabled:
        click.echo(f"✓ Enabled {service}.")


def _validation_errors(response: httpx.Response) -> str:
    """``path: message; ...`` from a 422 reply, or its plain error."""
    try:
        payload = response.json()
    except ValueError:
        return _response_error(response)
    errors = payload.get("errors") if isinstance(payload, dict) else None
    if not isinstance(errors, list) or not errors:
        return _response_error(response)
    return "; ".join(
        f"{item.get('path') or 'config'}: {item.get('message')}"
        for item in errors
        if isinstance(item, dict)
    )


def _set_aws_from_chain(service: str, provider: StaticProvider) -> None:
    """Store AWS chain credentials into ``provider.fields`` (access key, secret, token order)."""
    if len(provider.fields) != 3:
        raise click.ClickException(
            f"{service} uses aws_chain login but does not declare exactly three fields"
        )
    access_key_field, secret_key_field, session_token_field = provider.fields
    url = _orchestrator_url()
    headers = user_login.auth_headers(url)
    try:
        import boto3
        import botocore.exceptions
    except ImportError:
        raise click.ClickException("boto3 is required for AWS credential login") from None
    try:
        session = boto3.Session()
        credentials = session.get_credentials()
        if credentials is None:
            raise click.ClickException("No AWS credentials found in the standard chain")
        resolved = credentials.get_frozen_credentials()
        fields = {
            access_key_field: resolved.access_key,
            secret_key_field: resolved.secret_key,
            session_token_field: resolved.token,
        }
        identity = session.client("sts").get_caller_identity()
        click.echo(f"  Account: {identity.get('Account', 'unknown')}")
    except (botocore.exceptions.BotoCoreError, botocore.exceptions.ClientError) as exc:
        raise click.ClickException("AWS credentials could not be validated") from exc
    try:
        response = httpx.put(
            f"{url}{API_PREFIX}/auth/credential/{service}",
            json=fields,
            headers=headers,
            timeout=10,
        )
        user_login.check_unauthorized(response, url)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise _http_failure("Could not set credentials through orchestrator", exc) from exc
    click.echo(f"✓ Credentials saved for {service}.")


@auth.command(name="login")
@click.argument("service")
def login(service: str):
    """Authenticate an OAuth or static provider through the local orchestrator.

    A disabled plugin is enabled once its credential is saved.
    """
    document = _plugin_config(service)
    if isinstance(PROVIDERS.get(service), StaticProvider):
        _set_static_from_login(service)
    else:
        _oauth_login(service)
    if document is not None:
        _enable(service, was_enabled=document["effective"].get("enabled") is True)
    _prompt_settings(service)


def _oauth_login(service: str) -> None:
    url = _orchestrator_url()
    headers = user_login.auth_headers(url)
    try:
        response = httpx.post(
            f"{url}{API_PREFIX}/auth/login/{service}", headers=headers, timeout=10
        )
        user_login.check_unauthorized(response, url)
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPStatusError as exc:
        detail = _response_error(exc.response)
        raise click.ClickException(f"Could not start OAuth login for {service}: {detail}") from exc
    except (httpx.RequestError, ValueError, KeyError) as exc:
        raise click.ClickException(
            f"Could not start OAuth login for {service}: orchestrator unavailable or returned invalid data"
        ) from exc
    from archie_shared.credentials.oauth import open_browser

    redirect_uri = data.get("redirect_uri")
    if not isinstance(redirect_uri, str) or not redirect_uri:
        raise click.ClickException(
            f"Could not start OAuth login for {service}: orchestrator omitted the callback URI"
        )
    click.echo(f"OAuth callback: {redirect_uri}", err=True)
    if not open_browser(data["authorization_url"]):
        click.echo(f"Open this URL in your browser:\n{data['authorization_url']}", err=True)
    click.echo("Waiting for authentication...", err=True)
    flow_id = data["flow_id"]
    for _ in range(120):
        import time

        time.sleep(1)
        try:
            flow = httpx.get(f"{url}{API_PREFIX}/auth/flow/{flow_id}", headers=headers, timeout=10)
            user_login.check_unauthorized(flow, url)
            status = flow.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise click.ClickException("Could not query orchestrator OAuth flow") from exc
        if status["status"] == "succeeded":
            click.echo(f"✓ Authenticated with {service}.")
            return
        if status["status"] == "failed":
            raise click.ClickException(status.get("error") or "Authentication failed")
    raise click.ClickException("Authentication timed out.")


@auth.command(name="refresh")
@click.argument("service")
def refresh(service: str):
    """Refresh OAuth tokens through the local orchestrator."""
    url = _orchestrator_url()
    headers = user_login.auth_headers(url)
    try:
        response = httpx.post(
            f"{url}{API_PREFIX}/auth/refresh/{service}", headers=headers, timeout=10
        )
        user_login.check_unauthorized(response, url)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise _http_failure("Could not refresh credentials through orchestrator", exc) from exc
    click.echo(f"✓ Refreshed {service} credentials.")


def _status_style(state: str) -> str:
    return {
        "valid": "green",
        "configured": "green",
        "expired": "yellow",
        "missing": "red",
        "needs_reauthentication": "red",
    }.get(state, "white")


def _format_expiry(value: str | None) -> tuple[str, str]:
    if not value:
        return "—", "—"
    try:
        expiry = datetime.fromisoformat(value)
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=UTC)
        expiry = expiry.astimezone(UTC)
    except (TypeError, ValueError):
        return value, "unknown"

    delta = expiry - datetime.now(UTC)
    seconds = int(abs(delta.total_seconds()))
    days, remainder = divmod(seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, _ = divmod(remainder, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours and len(parts) < 2:
        parts.append(f"{hours}h")
    if minutes and len(parts) < 2:
        parts.append(f"{minutes}m")
    relative = " ".join(parts) or "<1m"
    return expiry.strftime("%Y-%m-%d %H:%M:%S UTC"), (
        f"in {relative}" if delta.total_seconds() >= 0 else f"{relative} ago"
    )


def _status_table(title: str, statuses: list[dict], *, oauth: bool) -> Table:
    table = Table(
        title=title,
        title_style="bold cyan",
        title_justify="left",
        show_header=True,
        header_style="bold",
        box=None,
        padding=(0, 1),
    )
    table.add_column("Provider", style="bold", justify="left")
    table.add_column("State", justify="left")
    if oauth:
        table.add_column("Expires (UTC)", style="dim", justify="left")
        table.add_column("Relative", style="dim", justify="left")
    for item in sorted(statuses, key=lambda value: value["provider"].lower()):
        state = item["state"]
        row = [item["provider"], f"[{_status_style(state)}]{state}[/]"]
        if oauth:
            expiry, relative = _format_expiry(item.get("expires_at"))
            row.extend((expiry, relative))
        table.add_row(*row)
    return table


@auth.command()
def status():
    """Show redacted credential status from the local orchestrator."""
    url = _orchestrator_url()
    headers = user_login.auth_headers(url)
    try:
        response = httpx.get(f"{url}{API_PREFIX}/auth/status", headers=headers, timeout=10)
        user_login.check_unauthorized(response, url)
        response.raise_for_status()
        statuses = response.json()
    except httpx.HTTPError as exc:
        raise _http_failure("Could not query credentials through orchestrator", exc) from exc

    grouped = {
        "oauth": [item for item in statuses if item.get("auth_type") == "oauth"],
        "static": [item for item in statuses if item.get("auth_type") == "static"],
    }
    console = Console()
    for index, (auth_type, items) in enumerate(grouped.items()):
        if items:
            if index:
                console.print()
            title = "OAuth" if auth_type == "oauth" else "Static"
            console.print(_status_table(f"{title} credentials", items, oauth=auth_type == "oauth"))
