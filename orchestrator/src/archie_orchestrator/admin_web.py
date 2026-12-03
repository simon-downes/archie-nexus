"""Admin pages (plan 101): setting up the credentials key on an existing install (D11).

  GET  /admin/key — generate a key and show it once, with a form to paste it back
  POST /admin/key — check the pasted key; on a match, write the key check value,
                    encrypt every plaintext TOTP secret and import ``credentials.yaml``
                    in one transaction, then delete the file and load the key

Both need an ``ADMIN`` (members get 403). Once a key exists both answer 409. The key is
never put in a URL; pages send ``Cache-Control: no-store`` (``login_web._page``). The
form POST needs an ``Origin``, like every cookie-authenticated write (``access``).
"""

from __future__ import annotations

import asyncio
import hmac
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING

from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from archie_orchestrator import access, crypto
from archie_orchestrator.config_source import config_source
from archie_orchestrator.credential_store import (
    KeyExistsError,
    LegacyImportError,
    encrypt_totp_secrets,
    key_state,
    legacy_file,
    remove_legacy_file,
    write_key_check,
)
from archie_orchestrator.credential_store import (
    import_legacy as import_legacy_file,
)
from archie_orchestrator.login_state import LoginState, login_state
from archie_orchestrator.login_web import KEY_EXPIRED, KEY_MISMATCH, _bad_form, _form, _page
from archie_orchestrator.store import connect

if TYPE_CHECKING:
    from archie_shared.schemas import NexusConfig

KEY_ACTION = "/admin/key"


def create_key(
    db: Path,
    key: bytes,
    *,
    import_legacy: bool = False,
    config: NexusConfig | None = None,
    on_commit: Callable[[], None] | None = None,
) -> int:
    """Set up ``key`` on an existing install in one ``BEGIN IMMEDIATE`` transaction.

    Writes the key check value, encrypts every plaintext TOTP secret and, with
    ``import_legacy``, imports ``credentials.yaml`` into the home's rows (D11, D19; plan
    104 D10; the caller deletes the file afterwards). Freed bytes are overwritten (``secure_delete``) and the
    WAL is checkpointed and truncated afterwards (best effort: a busy reader can delay
    it), so the old plaintext doesn't linger in the files.

    Args:
        db: The ``archie.db`` path.
        key: The new key.
        import_legacy: Whether to import ``credentials.yaml``.
        config: The config, for the import.
        on_commit: Called right after the commit, before the checkpoint: the caller loads
            the key here, so the window in which a key exists but isn't loaded (and TOTP
            enrolment refuses, ``UserStore.set_totp_secret``) is as short as it can be.

    Returns:
        How many TOTP secrets were encrypted.

    Raises:
        KeyExistsError: If a key has already been set up (nothing is changed).
        LegacyImportError: If ``credentials.yaml`` can't be imported (nothing is changed).
    """
    box = crypto.SecretBox(key)
    with closing(connect(db)) as conn:
        conn.isolation_level = None  # explicit transaction below
        conn.execute("PRAGMA secure_delete = ON")
        conn.execute("BEGIN IMMEDIATE")
        try:
            write_key_check(conn, box)
            count = encrypt_totp_secrets(conn, box)
            if import_legacy:
                import_legacy_file(conn, box, config)
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
        if on_commit is not None:
            on_commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return count


def _db(state: LoginState) -> Path:
    return state.users.db


def _exists(request: Request) -> Response:
    return _page(request, "setup_key.html", {"exists": True}, status_code=409)


def _key_page(
    request: Request,
    state: LoginState,
    user_id: str,
    *,
    key_ref: str | None = None,
    error: str | None = None,
    status_code: int = 200,
) -> Response:
    """Show the pending key ``key_ref``, or a newly generated one."""
    pending = state.pending_key(key_ref, user_id) if key_ref else None
    if pending is None:
        key_ref = state.add_pending_key(crypto.parse_key(crypto.generate_key()), user_id)
        pending = state.pending_keys[key_ref]
    context = {
        "action": KEY_ACTION,
        "key": crypto.format_key(pending.key),
        "key_ref": key_ref,
        "error": error,
    }
    return _page(request, "setup_key.html", context, status_code=status_code)


async def key_page(request: Request) -> Response:
    """GET /admin/key — generate a key and show it with the confirmation form."""
    if (refused := access.require_admin(request)) is not None:
        return refused
    state = login_state(request.app)
    if await asyncio.to_thread(key_state, _db(state)) == "present":
        return _exists(request)
    return _key_page(request, state, access.current_user(request).user_id)


async def key_post(request: Request) -> Response:
    """POST /admin/key — check the pasted key, then set it up and load it."""
    if (refused := access.require_admin(request)) is not None:
        return refused
    form = await _form(request)
    if form is None:
        return _bad_form()
    state = login_state(request.app)
    db = _db(state)
    if await asyncio.to_thread(key_state, db) == "present":
        return _exists(request)
    user_id = access.current_user(request).user_id
    key_ref = form.get("key_ref", "")
    pending = state.pending_key(key_ref, user_id) if key_ref else None
    if pending is None:
        return _key_page(request, state, user_id, error=KEY_EXPIRED, status_code=400)
    try:
        pasted = crypto.parse_key(form.get("key", ""))
    except crypto.KeyFormatError:
        pasted = b""
    if not hmac.compare_digest(pasted, pending.key):
        return _key_page(
            request, state, user_id, key_ref=key_ref, error=KEY_MISMATCH, status_code=400
        )
    had_file = await asyncio.to_thread(legacy_file) is not None
    try:
        await asyncio.to_thread(
            create_key,
            db,
            pending.key,
            import_legacy=True,
            config=config_source.latest(),
            on_commit=lambda: crypto.set_key(pending.key),
        )
    except KeyExistsError:
        state.drop_pending_key(key_ref)
        return _exists(request)
    except LegacyImportError as exc:
        # Nothing was stored; the file is kept. The same key can be confirmed again.
        return _key_page(request, state, user_id, key_ref=key_ref, error=str(exc), status_code=500)
    state.drop_pending_key(key_ref)
    removal_error = await asyncio.to_thread(remove_legacy_file) if had_file else None
    context = {"done": True, "imported": had_file, "removal_error": removal_error}
    return _page(request, "setup_key.html", context)


routes = [
    Route(KEY_ACTION, key_page, methods=["GET"]),
    Route(KEY_ACTION, key_post, methods=["POST"]),
]
