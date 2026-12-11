"""Settings › Plugins: the plugin cards and one page per plugin (plan 127).

  GET  /settings/plugins              — the Plugins tab: a card per plugin
  GET  /settings/plugins/{plugin}     — one plugin's page
  POST /settings/plugins/{plugin}     — save its credential, settings and tool policy; admins
  POST /settings/plugins/{plugin}/enable  — enable it (needs its credential); admins
  POST /settings/plugins/{plugin}/disable — delete its credential and disable it; admins
  GET  /settings/plugins/{plugin}/account — "Connected as …" for an OAuth plugin (a fragment)

A plugin page renders from the plugin's manifest (title, summary, labels, hints and
constraints) and its stored ``plugin:<id>`` document. Its one form saves by the form
conventions in ``forms.py``: everything is validated first (the document, and the static
credential by ``settings_web.credential_changes``'s rules), then the document is saved at
the revision the form carries (a newer one is a 409) and the credential after it. A
field's empty value removes its key, so the manifest default applies again; a path that
wasn't stored and still has its default isn't written (plan 126 D5). Secrets show only
their stored hints. Members see the same pages read-only, and every POST needs ``ADMIN``.

Enable and Disable are direct POSTs (no Save): Enable only once the credential the
manifest declares is stored; Disable (confirmed on the page) deletes the stored credential,
OAuth tokens included, and keeps the settings and the admin-managed OAuth client. Both
answer htmx with the page and a notice, and a plain POST with a 303 back to the page.

An OAuth plugin's credential row has Connect (``static/settings/plugin.js`` starts the flow
through ``/api/auth/login`` and polls it; the callback enables the plugin), the connected
account (looked up when the page loads, ``oauth_identity``), and, for google and slack, the
admin-managed OAuth client, saved with the form.
"""

from __future__ import annotations

import asyncio
import copy
import logging
from dataclasses import dataclass, field
from typing import Any, Final

import msgspec
from archie_shared.config import home_dir
from archie_shared.config_errors import ConfigValidationError, FieldError
from archie_shared.credentials.providers import PROVIDERS, StaticProvider
from archie_shared.plugins.config import always_enabled
from archie_shared.plugins.manifest import CredentialField, LoadedPlugin, load_manifests
from archie_shared.plugins.schema import FieldSpec, label_for
from starlette.datastructures import FormData
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route

from archie_orchestrator import access, config_store, forms, oauth_identity, settings_web
from archie_orchestrator.auth import AuthError
from archie_orchestrator.credential_store import (
    CredentialsLocked,
    CredentialStore,
    OAuthClientInfo,
    uses_admin_client,
)
from archie_orchestrator.crypto import DecryptError
from archie_orchestrator.store import db_path
from archie_orchestrator.web import _viewer_response

log = logging.getLogger(__name__)

TEMPLATE: Final = "settings/plugin.html"
BASE: Final = "/settings/plugins"

READ_WHEN: Final = "Read when a session starts."
POLICY_WHEN: Final = "Running sessions pick up changes within 5 minutes."

_MISSING = settings_web._MISSING
_REMOVE = object()
"""A parsed value meaning "remove this key": the field was submitted empty."""


# --- what a plugin page edits ----------------------------------------------


@dataclass(frozen=True)
class PageField:
    """One field of a plugin's document on its page.

    Attributes:
        path: The dotted path in the ``plugin:<id>`` document, also the input's ``name``.
        label: The visible label.
        type: The manifest type (``str``, ``int``, ``float``, ``bool``, ``list[str]``,
            ``dict[str,str]``).
        hint: A line under the control.
        default: The value when nothing is stored (None for no default).
        choices: ``(value, label)`` pairs for a select; empty for free input.
        attrs: Extra input attributes (number limits from the compiled struct).
        summary_label: The label in the error summary.
    """

    path: str
    label: str
    type: str
    hint: str | None = None
    default: Any = None
    choices: tuple[tuple[Any, str], ...] = ()
    attrs: dict[str, str] = field(default_factory=dict)
    summary_label: str | None = None


def _spec_default(spec: FieldSpec) -> Any:
    return None if spec.default is msgspec.UNSET else spec.default


def _spec_fields(
    prefix: str,
    specs: dict[str, FieldSpec],
    struct: Any,
    *,
    struct_prefix: str = "",
    summary_prefix: str = "",
) -> list[PageField]:
    """A manifest field map as page fields, an ``object`` flattened into its fields."""
    fields: list[PageField] = []
    for name, spec in specs.items():
        struct_path = f"{struct_prefix}{name}"
        if spec.type == "object":
            fields += _spec_fields(
                f"{prefix}.{name}",
                spec.fields or {},
                struct,
                struct_prefix=f"{struct_path}.",
                summary_prefix=summary_prefix,
            )
            continue
        fields.append(
            _page_field(f"{prefix}.{name}", name, spec, struct, struct_path, summary_prefix)
        )
    return fields


def _page_field(
    path: str, name: str, spec: FieldSpec, struct: Any, struct_path: str | None, summary_prefix: str
) -> PageField:
    attrs: dict[str, str] = {}
    if spec.type in ("int", "float") and struct is not None and struct_path is not None:
        attrs = forms.constraint_attrs(struct, struct_path)
        if spec.type == "float" and "step" not in attrs:
            attrs["step"] = "any"
    label = label_for(name, spec.label)
    return PageField(
        path=path,
        label=label,
        type=spec.type,
        hint=spec.hint,
        default=_spec_default(spec),
        choices=tuple(spec.choice_items()),
        attrs=attrs,
        summary_label=f"{summary_prefix}{label}",
    )


def settings_fields(loaded: LoadedPlugin) -> list[PageField]:
    """The plugin's ``settings`` as page fields, in manifest order."""
    return _spec_fields("settings", loaded.manifest.settings, loaded.settings_type)


BLOCK_LABELS: Final = {"read": ("Allow reads", "Reads"), "write": ("Allow writes", "Writes")}


def policy_blocks(loaded: LoadedPlugin) -> list[tuple[str, PageField, list[PageField]]]:
    """``(block, toggle, scope fields)`` for each policy block the plugin has (D9)."""
    policy = loaded.policy
    if policy is None:
        return []
    blocks = [("read", policy.read)] + ([("write", policy.write)] if policy.write else [])
    result = []
    for block, spec in blocks:
        toggle_label, heading = BLOCK_LABELS[block]
        toggle = PageField(
            path=f"policy.{block}.enabled",
            label=toggle_label,
            type="bool",
            hint=spec.hint,
            default=spec.enabled,
            summary_label=toggle_label,
        )
        scope: list[PageField] = []
        if policy.scope is not None:
            prefix = f"policy.{block}.scope"
            if policy.scope.type == "object":
                scope = _spec_fields(
                    prefix,
                    policy.scope.fields or {},
                    loaded.scope_type,
                    summary_prefix=f"{heading} › ",
                )
            else:
                scope = [_page_field(prefix, "scope", policy.scope, None, None, f"{heading} › ")]
        result.append((block, toggle, scope))
    return result


def document_fields(loaded: LoadedPlugin) -> list[PageField]:
    """Every document field the page's form saves."""
    fields = settings_fields(loaded)
    for _, toggle, scope in policy_blocks(loaded):
        fields += [toggle, *scope]
    return fields


def credential_specs(loaded: LoadedPlugin) -> list[CredentialField]:
    """A static credential's fields with their copy; empty for OAuth or none."""
    spec = loaded.manifest.credential
    if spec is None or spec.kind != "static":
        return []
    return spec.field_specs()


# --- reading the form ------------------------------------------------------


def _parse_one(f: PageField, raw: str) -> tuple[Any, str | None]:
    """One submitted value by its type: ``(value or _REMOVE, error message or None)``."""
    text = raw.strip()
    if f.type in ("list[str]", "dict[str,str]"):
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        if not lines:
            return _REMOVE, None
        if f.type == "list[str]":
            return lines, None
        mapping: dict[str, str] = {}
        for line in lines:
            key, sep, value = line.partition("=")
            if not sep or not key.strip():
                return _REMOVE, "Write each line as name = value."
            mapping[key.strip()] = value.strip()
        return mapping, None
    if not text:
        return _REMOVE, None
    if f.type == "int":
        try:
            return int(text), None
        except ValueError:
            return _REMOVE, "Enter a whole number."
    if f.type == "float":
        try:
            return float(text), None
        except ValueError:
            return _REMOVE, "Enter a number."
    if f.choices:
        for value, _ in f.choices:
            if str(value) == text:
                return value, None
    return text, None


def parse_form(form: FormData, fields: list[PageField]) -> tuple[dict[str, Any], list[FieldError]]:
    """The submitted document fields: ``{path: value or _REMOVE}`` and the parse errors.

    A toggle reads True when submitted and False otherwise; any other field missing from
    the form is left alone, and so is a field whose value can't be read (its error says
    why). Names the page doesn't render are ignored.
    """
    values: dict[str, Any] = {}
    errors: list[FieldError] = []
    for f in fields:
        if f.type == "bool":
            values[f.path] = f.path in form
            continue
        if f.path not in form:
            continue
        raw = form.get(f.path)
        value, error = _parse_one(f, raw if isinstance(raw, str) else "")
        if error is not None:
            errors.append(FieldError(f.path, error))
            continue
        values[f.path] = value
    return values, errors


def _set(value: dict[str, Any], path: str, item: Any) -> None:
    """``forms.set_path``, replacing a non-mapping on the way (a stored ``null`` block)."""
    *parents, leaf = path.split(".")
    for part in parents:
        if not isinstance(value.get(part), dict):
            value[part] = {}
        value = value[part]
    value[leaf] = item


def document_value(
    stored: dict[str, Any], values: dict[str, Any], fields: list[PageField]
) -> dict[str, Any]:
    """The document to save: ``values`` over ``stored`` (D7, D8).

    ``_REMOVE`` deletes the key. A path that wasn't stored before and whose new value is
    its default is left out, so saving the page doesn't pin the defaults it shows.
    """
    value = copy.deepcopy(stored)
    defaults = {f.path: f.default for f in fields}
    for path, item in values.items():
        if item is _REMOVE or (
            settings_web._get(stored, path) is _MISSING and item == defaults.get(path)
        ):
            settings_web._remove(value, path)
        else:
            _set(value, path, item)
    return value


# --- the page context --------------------------------------------------------


def _db():
    return db_path(home_dir())


def _credentials(request: Request) -> CredentialStore:
    return request.app.state.auth_service.credentials


def _input_value(f: PageField, value: Any) -> Any:
    """A stored value as its control shows it."""
    if value is None or value is _MISSING:
        return None
    if f.type == "list[str]" and isinstance(value, list | tuple):
        return "\n".join(str(item) for item in value)
    if f.type == "dict[str,str]" and isinstance(value, dict):
        return "\n".join(f"{key} = {item}" for key, item in value.items())
    return value


def _display(f: PageField, value: Any) -> str:
    """A value as read-only text, for members."""
    if f.type == "bool":
        return "On" if value else "Off"
    if value is None or value is _MISSING or value in ("", [], {}):
        return "—"
    for option, label in f.choices:
        if str(option) == str(value):
            return label
    if isinstance(value, dict):
        return ", ".join(f"{key} → {item}" for key, item in value.items())
    if isinstance(value, list | tuple):
        return ", ".join(str(item) for item in value)
    return str(value)


_TEXT_ATTRS: Final = {"autocomplete": "off", "autocapitalize": "none", "spellcheck": "false"}


def field_view(f: PageField, effective: dict[str, Any], form: FormData | None) -> dict[str, Any]:
    """What ``settings/_fields.html`` needs to render one document field.

    Shows ``form``'s value when given (a failed save), else the effective one.
    """
    stored = settings_web._get(effective, f.path)
    if f.type == "bool":
        checked = (f.path in form) if form is not None else bool(stored)
        return _view(f, "toggle", None, _display(f, checked), checked=checked)
    if form is not None and f.path in form:
        raw = form.get(f.path)
        value: Any = raw if isinstance(raw, str) else ""
    else:
        value = _input_value(f, stored)
    if f.choices:
        options = [(str(v), label) for v, label in f.choices]
        if f.default is None:
            options.insert(0, ("", "Not set"))
        listed = {v for v, _ in options}
        if value not in (None, "") and str(value) not in listed:
            options.append((str(value), f"{value} (not a listed choice)"))
        return _view(f, "select", value, _display(f, stored), options=options)
    if f.type in ("int", "float"):
        return _view(
            f, "number", value, _display(f, stored), attrs={**f.attrs, "inputmode": "decimal"}
        )
    if f.type in ("list[str]", "dict[str,str]"):
        return _view(
            f, "textarea", value, _display(f, stored), attrs={**_TEXT_ATTRS, "class": "mono"}
        )
    return _view(f, "text", value, _display(f, stored), attrs=dict(_TEXT_ATTRS))


def _view(
    f: PageField,
    input_type: str,
    value: Any,
    display: str,
    *,
    attrs: dict[str, str] | None = None,
    options: list | None = None,
    checked: bool = False,
) -> dict[str, Any]:
    return {
        "name": f.path,
        "label": f.label,
        "type": input_type,
        "value": value,
        "checked": checked,
        "hint": f.hint,
        "attrs": attrs or {},
        "options": options or [],
        "groups": [],
        "mask": None,
        "display": display,
        "code": input_type == "textarea",
    }


def credential_views(
    loaded: LoadedPlugin, hints: dict[str, str], form: FormData | None
) -> list[dict[str, Any]]:
    """A static credential's fields: secrets as their stored hints, the rest in full."""
    views = []
    for spec in credential_specs(loaded):
        path = settings_web.credential_path(loaded.name, spec.name)
        hint = hints.get(spec.name)
        common = {
            "name": path,
            "label": spec.title,
            "hint": spec.hint,
            "options": [],
            "groups": [],
            "checked": False,
            "display": hint or "Not set",
            "code": True,
        }
        if spec.secret:
            views.append(
                {
                    **common,
                    "type": "secret",
                    "value": None,
                    "mask": hint,
                    "attrs": {"class": "mono"},
                }
            )
        else:
            if form is not None and path in form:
                raw = form.get(path)
                value = raw.strip() if isinstance(raw, str) else ""
            else:
                value = hint
            views.append(
                {
                    **common,
                    "type": "text",
                    "value": value,
                    "mask": None,
                    "attrs": {**_TEXT_ATTRS, "class": "mono"},
                }
            )
    return views


CLIENT_ID: Final = "oauth_client.client_id"
CLIENT_SECRET: Final = "oauth_client.client_secret"
CLIENT_LABELS: Final = {CLIENT_ID: "OAuth client ID", CLIENT_SECRET: "OAuth client secret"}


def has_admin_client(loaded: LoadedPlugin) -> bool:
    """Whether the plugin's OAuth client is the admin-managed ``oauth_clients`` row."""
    return uses_admin_client(PROVIDERS.get(loaded.name))


def _stored_client(request: Request, name: str) -> OAuthClientInfo | None:
    """The plugin's admin-managed OAuth client, never its secret. Blocking.

    Raises:
        CredentialsLocked: No key is loaded.
    """
    return next((c for c in _credentials(request).oauth_clients() if c.provider == name), None)


def client_view(
    loaded: LoadedPlugin, client: OAuthClientInfo | None, redirect_uri: str, form: FormData | None
) -> dict[str, Any]:
    """The admin OAuth client's fields: the ID in full, the secret as its hint."""
    spec = loaded.manifest.credential
    if form is not None and CLIENT_ID in form:
        raw = form.get(CLIENT_ID)
        client_id = raw.strip() if isinstance(raw, str) else ""
    else:
        client_id = client.client_id if client else None
    common = {"options": [], "groups": [], "checked": False, "code": True}
    secret_set = bool(client and client.has_secret)
    return {
        "redirect_uri": redirect_uri,
        "fields": [
            {
                **common,
                "name": CLIENT_ID,
                "label": CLIENT_LABELS[CLIENT_ID],
                "type": "text",
                "value": client_id,
                "hint": spec.client_hint if spec else None,
                "attrs": {**_TEXT_ATTRS, "class": "mono"},
                "mask": None,
                "display": (client.client_id if client else None) or "Not set",
            },
            {
                **common,
                "name": CLIENT_SECRET,
                "label": CLIENT_LABELS[CLIENT_SECRET],
                "type": "secret",
                "value": None,
                "hint": None if secret_set else "Leave it empty for a public client.",
                "attrs": {"class": "mono"},
                # A secret stored before migration 9 has no hint until it's backfilled.
                "mask": (client.secret_hint or "…") if secret_set else None,
                "display": (client.secret_hint or "Set") if secret_set else "Not set",
            },
        ],
    }


def client_change(
    form: FormData, client: OAuthClientInfo | None
) -> tuple[dict[str, str | None] | None, list[FieldError]]:
    """The OAuth client a save writes (``{client_id, client_secret}``), or None, and errors.

    It changes when the client ID differs from the stored one or a secret was typed; an
    empty secret keeps the stored one.
    """
    client_id = settings_web._submitted(form, CLIENT_ID)
    secret = settings_web._submitted(form, CLIENT_SECRET)
    stored_id = client.client_id if client else ""
    if not secret and (CLIENT_ID not in form or client_id == stored_id):
        return None, []
    if not client_id:
        return None, [FieldError(CLIENT_ID, "Enter the OAuth client ID.")]
    return {"client_id": client_id, "client_secret": secret or None}, []


def _and_list(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def exported_names(loaded: LoadedPlugin) -> str | None:
    """The environment variables sessions get from the plugin, for its page; None if none."""
    names: list[str] = []
    provider = PROVIDERS.get(loaded.name)
    if isinstance(provider, StaticProvider) and provider.set_env:
        names += [provider.env[f] for f in provider.fields if f in provider.env]
    names += [spec.env for spec in loaded.manifest.settings.values() if spec.env]
    return _and_list(names) if names else None


def _status(request: Request, name: str) -> tuple[bool, bool]:
    """``(configured, locked)`` of the plugin's stored credential. Blocking."""
    try:
        return request.app.state.auth_service.status(name).configured, False
    except CredentialsLocked:
        return False, True


def _effective_enabled(document: str, value: dict[str, Any], manifests) -> bool:
    effective = config_store.effective_value(document, value, manifests)
    return bool(effective and effective.get("enabled"))


async def _plugin_view(
    request: Request,
    loaded: LoadedPlugin,
    stored: config_store.StoredDocument,
    form: FormData | None,
) -> dict[str, Any]:
    """Everything ``settings/plugin.html`` shows about one plugin."""
    manifests = {loaded.name: loaded}
    effective = config_store.effective_value(stored.document, stored.value, manifests) or {}
    hints = await asyncio.to_thread(_credentials(request).hints)
    spec = loaded.manifest.credential
    configured, locked = (
        await asyncio.to_thread(_status, request, loaded.name)
        if spec is not None
        else (True, False)
    )
    always = always_enabled(loaded.name)
    enabled = always or bool(effective.get("enabled"))
    blocker = None
    if not enabled and not configured:
        blocker = (
            "The credentials key isn't set up yet, so this plugin can't be enabled."
            if locked
            else "Connect an account to enable it."
            if spec is not None and spec.kind == "oauth"
            else "Save the credential to enable it."
        )
    # The effective document with the stored policy blocks' defaults filled.
    shown = copy.deepcopy(effective)
    policy = []
    # An always-enabled plugin has no tool policy to edit (it isn't in the snapshot).
    for block, toggle, scope in [] if always else policy_blocks(loaded):
        if settings_web._get(shown, toggle.path) in (None, _MISSING):
            _set(shown, toggle.path, toggle.default)
        policy.append(
            {
                "block": block,
                "heading": BLOCK_LABELS[block][1],
                "toggle": field_view(toggle, shown, form),
                "scope": [field_view(f, shown, form) for f in scope],
            }
        )
    client = None
    if spec is not None and spec.kind == "oauth" and has_admin_client(loaded):
        try:
            stored_client = await asyncio.to_thread(_stored_client, request, loaded.name)
        except CredentialsLocked:
            stored_client = None
        origin = f"{request.url.scheme}://{request.url.netloc}"
        redirect_uri = request.app.state.auth_service.redirect_uri(origin, loaded.name)
        client = client_view(loaded, stored_client, redirect_uri, form)
    return {
        "id": loaded.name,
        "title": loaded.title,
        "summary": loaded.manifest.summary,
        "enabled": enabled,
        "always": always,
        "client": client,
        "account_url": f"{BASE}/{loaded.name}/account",
        "badge": ("Enabled", "ok") if enabled else ("Disabled", "neutral"),
        "kind": None if spec is None else spec.kind,
        "configured": configured,
        "locked": locked,
        "blocker": blocker,
        "credential": credential_views(loaded, hints.get(loaded.name, {}), form),
        "settings": [field_view(f, shown, form) for f in settings_fields(loaded)],
        "policy": policy,
        "cli": f"archie auth login {loaded.name}",
        "exported": exported_names(loaded),
        "url": f"{BASE}/{loaded.name}",
    }


def _labels(loaded: LoadedPlugin) -> dict[str, str]:
    """The error summary's label for each field path on the page."""
    labels = {f.path: f.summary_label or f.label for f in document_fields(loaded)}
    for spec in credential_specs(loaded):
        labels[settings_web.credential_path(loaded.name, spec.name)] = spec.title
    if has_admin_client(loaded):
        labels |= CLIENT_LABELS
    return labels


async def _context(
    request: Request,
    loaded: LoadedPlugin,
    *,
    form: FormData | None = None,
    revision: int | None = None,
) -> dict[str, Any]:
    """The plugin page's context; ``form`` shows a failed save's values."""
    stored = await asyncio.to_thread(
        config_store.read_document, _db(), config_store.plugin_document(loaded.name)
    )
    user = access.current_user(request)
    return {
        "user": user,
        "editable": user is not None and user.role == "ADMIN",
        "plugin": await _plugin_view(request, loaded, stored, form),
        "action": f"{BASE}/{loaded.name}",
        "revision": stored.revision if revision is None else revision,
        "labels": _labels(loaded),
        "read_when": READ_WHEN,
        "policy_when": POLICY_WHEN,
        "notice": None,
        "notice_tone": "ok",
        "errors": [],
        "saved": False,
    }


# --- the Plugins tab ---------------------------------------------------------


def plugin_cards(manifests: dict[str, LoadedPlugin]) -> list[dict[str, Any]]:
    """One card per plugin: enabled first, then disabled, each by title. Blocking."""
    documents = config_store.read_documents(_db())
    cards = []
    for pid, loaded in manifests.items():
        document = config_store.plugin_document(pid)
        stored = documents.get(document)
        enabled = always_enabled(pid) or _effective_enabled(
            document, stored.value if stored else {}, manifests
        )
        cards.append(
            {
                "id": pid,
                "title": loaded.title,
                "summary": loaded.manifest.summary,
                "enabled": enabled,
                "badge": ("Enabled", "ok") if enabled else ("Disabled", "neutral"),
                "url": f"{BASE}/{pid}",
            }
        )
    return sorted(cards, key=lambda c: (not c["enabled"], c["title"].lower()))


async def plugins_tab(request: Request) -> Response:
    """GET /settings/plugins — the Plugins tab."""
    context = await settings_web._context(request, "plugins")
    context["plugins"] = await asyncio.to_thread(plugin_cards, load_manifests())
    response = _viewer_response(request, settings_web.TEMPLATE, context)
    response.headers["Cache-Control"] = "no-store"
    return response


# --- the plugin page -------------------------------------------------------


def _plugin(request: Request) -> LoadedPlugin | None:
    return load_manifests().get(request.path_params["plugin"])


async def plugin_page(request: Request) -> Response:
    """GET /settings/plugins/{plugin} — the plugin's page."""
    loaded = _plugin(request)
    if loaded is None:
        return await settings_web.not_found(request)
    context = await _context(request, loaded)
    context["saved"] = forms.just_saved(request)
    response = _viewer_response(request, TEMPLATE, context)
    response.headers["Cache-Control"] = "no-store"
    return response


async def plugin_save(request: Request) -> Response:
    """POST /settings/plugins/{plugin} — save the page's form (admins)."""
    if (refused := access.require_admin(request)) is not None:
        return refused
    loaded = _plugin(request)
    if loaded is None:
        return await settings_web.not_found(request)
    form = await request.form()
    revision = settings_web._revision(form)
    db = _db()
    document = config_store.plugin_document(loaded.name)
    url = f"{BASE}/{loaded.name}"
    stored = await asyncio.to_thread(config_store.read_document, db, document)
    fields = document_fields(loaded)
    values, errors = parse_form(form, fields)
    value = document_value(stored.value, values, fields)
    try:
        await asyncio.to_thread(config_store.validate_document, document, value)
    except ConfigValidationError as exc:
        errors += exc.errors
    changes: list[tuple[str, dict[str, str]]] = []
    specs = credential_specs(loaded)
    if specs:
        credentials = _credentials(request)
        hints = await asyncio.to_thread(credentials.hints)
        copy_ = {loaded.name: (loaded.title, {s.name: s.title for s in specs})}
        changes, credential_errors = await asyncio.to_thread(
            settings_web.credential_changes, credentials, form, hints, (loaded.name,), copy_
        )
        errors += credential_errors
    client: dict[str, str | None] | None = None
    if has_admin_client(loaded):
        try:
            stored_client = await asyncio.to_thread(_stored_client, request, loaded.name)
        except CredentialsLocked:
            # The page showed no client while locked; only typing one needs the store.
            if settings_web._submitted(form, CLIENT_ID) or settings_web._submitted(
                form, CLIENT_SECRET
            ):
                errors.append(FieldError("", settings_web.LOCKED_NOTICE))
        else:
            client, client_errors = client_change(form, stored_client)
            errors += client_errors

    if errors:
        context = await _context(request, loaded, form=form, revision=revision)
        return forms.save_response(request, TEMPLATE, context, errors=errors, redirect=url)
    try:
        if value != stored.value:  # an unchanged page writes no revision
            await asyncio.to_thread(
                config_store.save_document,
                db,
                document,
                value,
                revision=revision,
                **settings_web._user_fields(request),
            )
    except config_store.ConfigConflict:
        context = await _context(request, loaded)
        context.update(notice=settings_web.CONFLICT_NOTICE, notice_tone="err")
        return _viewer_response(request, TEMPLATE, context, status_code=409)
    except ConfigValidationError as exc:  # not expected: the value was just validated
        context = await _context(request, loaded, form=form, revision=revision)
        return forms.save_response(request, TEMPLATE, context, errors=exc.errors, redirect=url)
    service = request.app.state.auth_service
    for name, fields_to_save in changes:
        try:
            await asyncio.to_thread(
                service.replace_static, name, msgspec.json.encode(fields_to_save)
            )
        except (AuthError, CredentialsLocked) as exc:
            log.error("Saving the %s credential failed: %s", name, exc)
            context = await _context(request, loaded)
            context.update(
                notice=f"The credential wasn't saved: {exc}. Other changes on this page were saved.",
                notice_tone="err",
            )
            return _viewer_response(request, TEMPLATE, context, status_code=422)
        log.info("Saved the %s credential from its plugin page", name)
    if client is not None:
        try:
            await asyncio.to_thread(
                service.put_oauth_client, loaded.name, msgspec.json.encode(client), keep_secret=True
            )
        except (AuthError, CredentialsLocked) as exc:
            log.error("Saving the %s OAuth client failed: %s", loaded.name, exc)
            context = await _context(request, loaded)
            context.update(
                notice=f"The OAuth client wasn't saved: {exc}. Other changes on this page were saved.",
                notice_tone="err",
            )
            return _viewer_response(request, TEMPLATE, context, status_code=422)
        log.info("Saved the %s OAuth client from its plugin page", loaded.name)
    return forms.save_response(
        request, TEMPLATE, await _context(request, loaded), errors=[], redirect=url
    )


# --- the connected account ---------------------------------------------------------

ACCOUNT_TEMPLATE: Final = "settings/_plugin_account.html"
RECONNECT: Final = "Reconnect to restore access."
EXPIRED_NOTE: Final = (
    "The access token has expired. It renews automatically while the plugin is enabled."
)


async def _account(request: Request, name: str) -> dict[str, Any]:
    """``{connected, account, problem, note}`` for the plugin's stored OAuth token."""
    service = request.app.state.auth_service
    try:
        status = await asyncio.to_thread(service.status, name)
    except CredentialsLocked:
        return {"connected": False, "problem": settings_web.LOCKED_NOTICE}
    if status.state == "needs_reauthentication":
        return {"connected": False, "problem": RECONNECT}
    if not status.configured:
        return {"connected": False}
    if status.state == "expired":
        # Not refreshed here: a page load racing credential_refresh could spend a rotating
        # refresh token twice. The loop renews it while the plugin is enabled.
        return {"connected": True, "note": EXPIRED_NOTE}
    try:
        credential = await asyncio.to_thread(_credentials(request).typed, name)
    except (CredentialsLocked, DecryptError, ValueError, TypeError):
        return {"connected": False, "problem": RECONNECT}
    token = getattr(credential, "access_token", None) if credential is not None else None
    if not token:
        return {"connected": False}
    identity = await oauth_identity.lookup(name, token)
    if identity is None:
        return {"connected": True}
    if identity.refused:
        return {"connected": True, "problem": RECONNECT}
    if identity.failed:
        return {"connected": True, "note": "The account couldn't be looked up."}
    return {"connected": True, "account": identity.account}


async def plugin_account(request: Request) -> Response:
    """GET /settings/plugins/{plugin}/account — who the stored token belongs to (a fragment).

    The page asks for it when it loads. Always 200, so htmx swaps it; never cached.
    """
    loaded = _plugin(request)
    spec = loaded.manifest.credential if loaded is not None else None
    if loaded is None or spec is None or spec.kind != "oauth":
        return await settings_web.not_found(request)
    context = {"account": await _account(request, loaded.name), "enabled": None}
    context["enabled"] = _effective_enabled(
        config_store.plugin_document(loaded.name),
        (
            await asyncio.to_thread(
                config_store.read_document, _db(), config_store.plugin_document(loaded.name)
            )
        ).value,
        {loaded.name: loaded},
    )
    response = _viewer_response(request, ACCOUNT_TEMPLATE, context)
    response.headers["Cache-Control"] = "no-store"
    return response


# --- enable and disable ---------------------------------------------------------


def _message(exc: Exception) -> str:
    if isinstance(exc, ConfigValidationError):
        return " ".join(error.message for error in exc.errors)
    return str(exc)


async def _answer(
    request: Request, loaded: LoadedPlugin, notice: str, *, tone: str = "ok", status: int = 200
) -> Response:
    """The plugin page with ``notice``: for htmx, and for every failure; else a 303."""
    if status == 200 and not forms.is_htmx(request):
        return RedirectResponse(f"{BASE}/{loaded.name}", status_code=303)
    context = await _context(request, loaded)
    context.update(notice=notice, notice_tone=tone)
    return _viewer_response(request, TEMPLATE, context, status_code=status)


async def plugin_enable(request: Request) -> Response:
    """POST /settings/plugins/{plugin}/enable — enable it (admins).

    Refused (409) until the credential the manifest declares is stored; the page offers
    Enable only then.
    """
    if (refused := access.require_admin(request)) is not None:
        return refused
    loaded = _plugin(request)
    if loaded is None:
        return await settings_web.not_found(request)
    title = loaded.title
    if loaded.manifest.credential is not None:
        configured, locked = await asyncio.to_thread(_status, request, loaded.name)
        if not configured:
            notice = settings_web.LOCKED_NOTICE if locked else f"Save the {title} credential first."
            return await _answer(request, loaded, notice, tone="err", status=409)
    try:
        await asyncio.to_thread(
            config_store.set_plugin_enabled,
            _db(),
            loaded.name,
            True,
            **settings_web._user_fields(request),
        )
    except (config_store.ConfigConflict, ConfigValidationError) as exc:
        notice = f"{title} couldn't be enabled: {_message(exc)}"
        return await _answer(request, loaded, notice, tone="err", status=422)
    log.info("Enabled the %s plugin", loaded.name)
    return await _answer(request, loaded, f"{title} is enabled. New sessions get it.")


async def plugin_disable(request: Request) -> Response:
    """POST /settings/plugins/{plugin}/disable — delete the credential, then disable (admins).

    The credential goes first, so a locked store (503) changes nothing. If disabling then
    fails, the page says the credential is gone and asks to try again (422).
    """
    if (refused := access.require_admin(request)) is not None:
        return refused
    loaded = _plugin(request)
    if loaded is None:
        return await settings_web.not_found(request)
    title = loaded.title
    if always_enabled(loaded.name):
        notice = f"{title} is always enabled: task sessions use it to finish or block."
        return await _answer(request, loaded, notice, tone="err", status=409)
    has_credential = loaded.manifest.credential is not None
    if has_credential:
        try:
            await asyncio.to_thread(request.app.state.auth_service.delete, loaded.name)
        except CredentialsLocked:
            return await _answer(
                request, loaded, settings_web.LOCKED_NOTICE, tone="err", status=503
            )
    try:
        await asyncio.to_thread(
            config_store.set_plugin_enabled,
            _db(),
            loaded.name,
            False,
            **settings_web._user_fields(request),
        )
    except (config_store.ConfigConflict, ConfigValidationError) as exc:
        notice = (
            f"The credential was deleted, but {title} couldn't be disabled: {_message(exc)} "
            "Try again."
        )
        return await _answer(request, loaded, notice, tone="err", status=422)
    log.info("Disabled the %s plugin and deleted its credential", loaded.name)
    deleted = " and its credential deleted" if has_credential else ""
    return await _answer(request, loaded, f"{title} is disabled{deleted}. Its settings are kept.")


routes = [
    Route(BASE, plugins_tab, methods=["GET"]),
    Route(BASE + "/{plugin}", plugin_page, methods=["GET"]),
    Route(BASE + "/{plugin}", plugin_save, methods=["POST"]),
    Route(BASE + "/{plugin}/enable", plugin_enable, methods=["POST"]),
    Route(BASE + "/{plugin}/disable", plugin_disable, methods=["POST"]),
    Route(BASE + "/{plugin}/account", plugin_account, methods=["GET"]),
]
