"""Logging the CLI and TUI in to an orchestrator (plan 100 D10, D11, D29-D33).

The orchestrator answers every API call without a valid login with 401. Clients get a
login token through the RFC 8628 device flow: ``archie login`` asks the orchestrator for
a code, a person approves it on the logged-in ``/device`` page, and the next poll hands
the token over. Tokens are kept per orchestrator base URL in
``$XDG_CONFIG_HOME/archie/tokens.json`` (default ``~/.config/archie/tokens.json``), not
under ``~/.nexus``, which containers can read (D30).

Every orchestrator call site sends :func:`auth_headers` and passes the response to
:func:`check_unauthorized`. Call them as ``login.<name>(...)`` after
``from archie_cli import login`` so the test suite's ``_login_bypass`` fixture can patch
them (D34). Tokens are never printed or logged.
"""

import ipaddress
import json
import os
import socket
import tempfile
import time
import webbrowser
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import click
import httpx
from archie_shared.protocol import API_PREFIX

DEVICE_TIMEOUT = 10.0
"""Seconds allowed for one device-flow or logout request."""

SLOW_DOWN_STEP = 5
"""Seconds added to the poll interval on ``slow_down`` (RFC 8628 §3.5)."""

_DEVICE_ERRORS = {
    "access_denied": "The login was denied in the browser.",
    "expired_token": "The login code expired before it was approved; run `archie login` again.",
    "invalid_grant": "The orchestrator no longer knows this login; run `archie login` again.",
    "invalid_request": "The orchestrator refused the login request (invalid_request).",
}


# --- Base URL and transport security --------------------------------------------------


def base_url(profile) -> str:
    """The orchestrator base URL for an ``OrchestratorProfile`` (D29).

    Returns:
        The profile's ``public_url`` without a trailing ``/`` when set, else
        ``http://host:port`` (an IPv6 host in brackets).
    """
    if profile.public_url:
        return profile.public_url.strip().rstrip("/")
    host = profile.host
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{profile.port}"


def is_loopback_host(host: str) -> bool:
    """Whether a host is loopback: ``127.0.0.0/8``, ``::1`` or ``localhost``.

    Wildcards (``0.0.0.0``, ``::``) and names other than ``localhost`` are not.
    """
    host = host.strip().lower()
    if host == "localhost":
        return True
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv4Address):
        return address in ipaddress.IPv4Network("127.0.0.0/8")
    return address == ipaddress.IPv6Address("::1")


def not_logged_in_message(url: str) -> str:
    """The D33 message for an orchestrator this client has no valid login for."""
    return f"Not logged in to {url}: run `archie login`"


def _refuse_insecure(url: str) -> None:
    """Refuse to send a token to a non-loopback ``http://`` URL (D11).

    Raises:
        click.ClickException: The URL is plain HTTP to a host other than loopback.
    """
    parts = urlsplit(url)
    if parts.scheme.lower() == "https":
        return
    if parts.scheme.lower() == "http" and is_loopback_host(parts.hostname or ""):
        return
    raise click.ClickException(
        f"Refusing to send a login token to {url} without HTTPS. Set the profile's "
        "public_url (orchestrator.profiles.<name>.public_url) to the orchestrator's "
        "https:// URL, or connect to it on a loopback address."
    )


# --- Token store ----------------------------------------------------------------------


def tokens_path() -> Path:
    """``$XDG_CONFIG_HOME/archie/tokens.json``, default ``~/.config/archie/tokens.json``."""
    config_home = os.environ.get("XDG_CONFIG_HOME", "")
    root = Path(config_home) if os.path.isabs(config_home) else Path.home() / ".config"
    return root / "archie" / "tokens.json"


def _read_store() -> dict:
    """The stored tokens by base URL; a missing, unreadable or corrupt file is empty."""
    try:
        data = json.loads(tokens_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_store(data: dict) -> None:
    """Replace the token file atomically: directory 0700, file 0600."""
    path = tokens_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tokens-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _expired(expires_at: object) -> bool:
    """Whether a stored ``expires_at`` has passed; a value that doesn't parse counts."""
    if expires_at is None:
        return False
    try:
        moment = datetime.fromisoformat(str(expires_at))
    except ValueError:
        return True
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment <= datetime.now(UTC)


def load_token(url: str) -> str | None:
    """The stored token for ``url``, or None when there is none or it has expired."""
    entry = _read_store().get(url)
    if not isinstance(entry, dict):
        return None
    token = entry.get("token")
    if not isinstance(token, str) or not token or _expired(entry.get("expires_at")):
        return None
    return token


def save_token(url: str, token: str, expires_at: str | None) -> None:
    """Store the token for ``url``, replacing any earlier one."""
    data = _read_store()
    data[url] = {"token": token, "expires_at": expires_at}
    _write_store(data)


def delete_token(url: str) -> None:
    """Forget the token for ``url``; nothing happens when none is stored."""
    data = _read_store()
    if url in data:
        del data[url]
        _write_store(data)


# --- Call-site helpers (patched by tests, D34) ----------------------------------------


def auth_headers(url: str) -> dict[str, str]:
    """The ``Authorization`` header for a call to the orchestrator at ``url``.

    Raises:
        click.ClickException: ``url`` is non-loopback ``http://`` (D11), or no token
            is stored for it (D33).
    """
    _refuse_insecure(url)
    token = load_token(url)
    if token is None:
        raise click.ClickException(not_logged_in_message(url))
    return {"Authorization": f"Bearer {token}"}


def check_unauthorized(response, url: str) -> None:
    """On a 401, forget the stored token and fail with the D33 message.

    Responses that aren't 401, including test doubles without an integer
    ``status_code``, pass through.

    Raises:
        click.ClickException: The orchestrator answered 401.
    """
    if getattr(response, "status_code", None) == 401:
        delete_token(url)
        raise click.ClickException(not_logged_in_message(url))


def ensure_login(url: str) -> None:
    """Run the device flow in the terminal when no token is stored for ``url`` (D32)."""
    if load_token(url) is None:
        device_login(url, client_label())


# --- Device flow ----------------------------------------------------------------------


def client_label() -> str:
    """The label the orchestrator stores for this client's user session."""
    return f"archie on {socket.gethostname()}"


def _json(response: httpx.Response) -> dict:
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _post(url: str, path: str, body: dict) -> httpx.Response:
    try:
        return httpx.post(f"{url}{API_PREFIX}{path}", json=body, timeout=DEVICE_TIMEOUT)
    except httpx.HTTPError as exc:
        raise click.ClickException(
            f"Cannot reach the orchestrator at {url}: {exc}\nStart it first with: archie serve"
        ) from None


def device_login(
    url: str,
    label: str,
    *,
    open_browser: bool = True,
    sleep: Callable[[float], object] = time.sleep,
    echo: Callable[[str], object] = click.echo,
) -> str:
    """Log in to the orchestrator at ``url`` through the device flow and store the token.

    Prints the verification URL and user code, tries to open the browser on the
    approval page, then polls at the server's interval (plus 5 s per ``slow_down``)
    until the login is approved or fails.

    Args:
        url: The orchestrator base URL (:func:`base_url`).
        label: Names this client on the approval page and in the user session.
        open_browser: Try to open the approval page in a browser.
        sleep: Waits between polls (injected by tests).
        echo: Prints a line for the user.

    Returns:
        The new token (also stored for ``url``).

    Raises:
        click.ClickException: The URL is insecure, the orchestrator is unreachable,
            or the login was denied, expired or refused.
    """
    _refuse_insecure(url)
    response = _post(url, "/device/code", {"label": label})
    grant = _json(response)
    device_code = grant.get("device_code")
    if response.status_code != 200 or not isinstance(device_code, str):
        detail = grant.get("error") or f"HTTP {response.status_code}"
        raise click.ClickException(f"Could not start a login at {url}: {detail}")
    verification_uri = grant.get("verification_uri", f"{url}/device")
    complete = grant.get("verification_uri_complete") or verification_uri
    interval = float(grant.get("interval") or 5)

    echo(f"To log in to {url}, open {verification_uri} and enter the code {grant.get('user_code')}")
    echo(f"  or open {complete}")
    if open_browser:
        try:
            webbrowser.open(complete)
        except Exception:  # noqa: BLE001 — the printed URL is the fallback
            pass
    echo("Waiting for approval…")

    while True:
        sleep(interval)
        response = _post(url, "/device/token", {"device_code": device_code})
        body = _json(response)
        token = body.get("access_token")
        if response.status_code == 200 and isinstance(token, str) and token:
            save_token(url, token, body.get("expires_at"))
            echo(f"Logged in to {url}.")
            return token
        error = body.get("error")
        if error == "authorization_pending":
            continue
        if error == "slow_down":
            interval += SLOW_DOWN_STEP
            continue
        raise click.ClickException(
            _DEVICE_ERRORS.get(
                str(error), f"Login failed: {error or f'HTTP {response.status_code}'}"
            )
        )


# --- Commands -------------------------------------------------------------------------


def _command_url(profile: str | None) -> str:
    """The base URL a ``[PROFILE]`` argument names, as ``archie ls`` resolves it.

    ``ARCHIE_HOST`` wins; else a named profile; else the default profile.

    Raises:
        click.ClickException: The profile is unknown or ``ARCHIE_HOST`` is malformed.
    """
    from archie_shared.schemas import get_profile, load_nexus_config

    from archie_cli.cli import _parse_archie_host

    env_host = os.environ.get("ARCHIE_HOST", "")
    if env_host:
        return base_url(_parse_archie_host(env_host))
    config = load_nexus_config()
    if profile is None:
        return base_url(get_profile(config.orchestrator))
    prof = config.orchestrator.profiles.get(profile)
    if prof is None:
        raise click.ClickException(
            f"Unknown profile: '{profile}'.\n"
            "Add it to ~/.nexus/config.yaml under orchestrator.profiles."
        )
    return base_url(prof)


@click.command(name="login")
@click.argument("profile", required=False, default=None)
def login_cmd(profile: str | None):
    """Log in to an orchestrator from this terminal.

    Prints a URL and a code to approve in a logged-in browser (and tries to open it),
    then stores the token. PROFILE selects a configured profile (default: the default
    profile); ARCHIE_HOST overrides it.
    """
    device_login(_command_url(profile), client_label())


@click.command(name="logout")
@click.argument("profile", required=False, default=None)
def logout_cmd(profile: str | None):
    """Log out of an orchestrator and forget the stored token.

    The token is deleted on the orchestrator when it can be reached, and from this
    machine in any case. PROFILE works as for ``archie login``.
    """
    url = _command_url(profile)
    token = load_token(url)
    if token is not None:
        try:
            _refuse_insecure(url)
            httpx.post(
                f"{url}{API_PREFIX}/logout",
                headers={"Authorization": f"Bearer {token}"},
                timeout=DEVICE_TIMEOUT,
            )
        except (httpx.HTTPError, click.ClickException):
            pass  # the local token goes regardless
    delete_token(url)
    click.echo(f"Logged out of {url}.")
