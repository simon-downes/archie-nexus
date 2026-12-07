"""The Settings pages: core config in ``archie.db``, edited in the browser (plan 126).

  GET  /settings                    — 303 to the General tab
  GET  /settings/{tab}              — one tab: general, agents, providers, plugins, host,
                                      history
  POST /settings/{general|agents|providers} — save that tab's form; admins

General, Agents and Providers are each one form (``templates/settings/settings.html``)
that saves into the ``core`` document by the form conventions in ``forms.py``: a 422 page
with the errors, or the saved page (htmx) or a 303 (plain). A tab writes only its own
fields, overlaid on the stored value, and leaves out a field that still has its code
default and wasn't stored before, so later default changes keep applying (plan 125 D4).
The form carries the ``core`` revision it was rendered from; a save against a newer one
is a 409 asking the user to reload. Members see every tab read-only, and every POST
needs ``ADMIN``. Host is read-only for everyone (``config.yaml``); History lists
``config_history``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final

from archie_shared.config import home_dir
from archie_shared.config_errors import ConfigValidationError, FieldError
from archie_shared.models import ModelEntry, load_models, provider_name
from archie_shared.schemas import KIRO_EFFORT_LEVELS, SUBAGENT_TIERS, CoreConfig
from starlette.datastructures import FormData
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route

from archie_orchestrator import access, config_store, forms
from archie_orchestrator.store import db_path
from archie_orchestrator.web import _viewer_response

TEMPLATE: Final = "settings/settings.html"
BASE: Final = "/settings"

TABS: Final = (
    ("general", "General"),
    ("agents", "Agents"),
    ("providers", "Providers"),
    ("plugins", "Plugins"),
    ("host", "Host"),
    ("history", "History"),
)
TAB_LABELS: Final = dict(TABS)

CONFLICT_NOTICE: Final = (
    "These settings changed since you opened the page. Reload it and make your change again."
)


# --- what each tab edits ---------------------------------------------------


@dataclass(frozen=True)
class Field:
    """One setting on a tab.

    Attributes:
        path: The dotted path in the ``core`` document, also the input's ``name``.
        label: The visible label.
        input: The control: ``text``, ``number``, ``select`` or ``textarea``.
        kind: How the submitted value is read (``forms.FieldKind``).
        hint: A line under the control.
        options: For a select, ``(page, value) -> (options, groups)``: ``(value, label)``
            pairs and ``(group label, options)`` pairs.
        code: Whether the value is code or an ID (monospace, no autocorrect).
    """

    path: str
    label: str
    input: str = "text"
    kind: forms.FieldKind = "text"
    hint: str | None = None
    options: Callable[[dict[str, Any], Any], tuple[list, list]] | None = None
    code: bool = False


@dataclass(frozen=True)
class Section:
    """One settings row: a heading and description beside its fields.

    Attributes:
        key: The row's id.
        title: Its heading.
        fields: Its settings, in order.
        description: A line under the heading.
        layout: ``stack`` (one per line) or ``row`` (side by side).
        hint: A line under the fields, for admins.
    """

    key: str
    title: str
    fields: tuple[Field, ...]
    description: str | None = None
    layout: str = "stack"
    hint: str | None = None


GENERAL: Final = (
    Section(
        "scratch",
        "Scratch workspace",
        (
            Field(
                "global.scratch_workspace",
                "Workspace name",
                kind="optional",
                hint="A directory under the workspace root. Empty turns it off.",
                code=True,
            ),
        ),
        description="Sessions in this workspace each start in a fresh, empty directory.",
    ),
    Section(
        "login",
        "Login",
        (Field("orchestrator.user_session_days", "A login lasts (days)", input="number"),),
        description="Applies to new logins in the browser, CLI and TUI.",
    ),
)

# --- select options ---------------------------------------------------------

PROVIDER_GROUPS: Final = {
    "bedrock": "Bedrock",
    "bedrock-openai": "Bedrock",
    "openai": "OpenAI",
    "ollama": "Ollama",
}
"""The option group of each catalogue provider, in the order the groups are shown."""


def _not_listed(value: Any, listed: set[str], suffix: str) -> list[tuple[str, str]]:
    """An option for a value missing from a list, so the page still shows it."""
    if isinstance(value, str) and value and value not in listed:
        return [(value, f"{value} ({suffix})")]
    return []


def native_model_groups(catalog: dict[str, ModelEntry]) -> list[tuple[str, list]]:
    """Catalogue models as ``(group, [(key, "Name (Group)")])``, each group by name (D7)."""
    grouped: dict[str, list[tuple[str, str]]] = {label: [] for label in PROVIDER_GROUPS.values()}
    for key, entry in catalog.items():
        group = PROVIDER_GROUPS.get(provider_name(entry.provider), "Other")
        name = entry.name.removesuffix(f" ({group})")
        grouped.setdefault(group, []).append((key, f"{name} ({group})"))
    return [
        (group, sorted(options, key=lambda option: option[1].lower()))
        for group, options in grouped.items()
        if options
    ]


def _native_models(page: dict[str, Any], value: Any) -> tuple[list, list]:
    catalog = load_models()
    return _not_listed(value, set(catalog), "not in the catalogue"), native_model_groups(catalog)


def _kiro_models(page: dict[str, Any], value: Any) -> tuple[list, list]:
    models = sorted({str(m) for m in page["effective"]["kiro"]["models"]}, key=str.lower)
    options = [(m, m) for m in models]
    return options + _not_listed(value, set(models), "not in the Kiro models"), []


def _choices(choices: list[tuple[str, str]]):
    def options(page: dict[str, Any], value: Any) -> tuple[list, list]:
        return choices, []

    return options


_BACKENDS = _choices([("native", "Native"), ("kiro", "Kiro")])
_EFFORTS = _choices([("", "Model default")] + [(e, e.capitalize()) for e in KIRO_EFFORT_LEVELS])

TIER_LABELS: Final = {"light": "Light", "standard": "Standard", "deep": "Deep"}


def _tier_fields() -> tuple[Field, ...]:
    """The tier grid's selects, row by row: native then Kiro for each tier."""
    fields = []
    for tier in SUBAGENT_TIERS:
        label = TIER_LABELS[tier]
        fields.append(
            Field(
                f"agent.subagents.native.{tier}",
                f"{label} tier, native",
                input="select",
                options=_native_models,
            )
        )
        fields.append(
            Field(
                f"agent.subagents.kiro.{tier}",
                f"{label} tier, Kiro",
                input="select",
                options=_kiro_models,
            )
        )
    return tuple(fields)


AGENTS: Final = (
    Section(
        "defaults",
        "Defaults",
        (
            Field("global.backend", "Default backend", input="select", options=_BACKENDS),
            Field("global.model", "Native default model", input="select", options=_native_models),
            Field("kiro.default_model", "Kiro default model", input="select", options=_kiro_models),
        ),
        description="New sessions start on this backend and its model unless the user picks "
        "another.",
    ),
    Section(
        "tiers",
        "Agent tiers",
        _tier_fields(),
        description="Each backend's model for each tier. Agents delegate by tier; session "
        "titles and compaction use Light.",
        layout="tiers",
    ),
    Section(
        "kiro",
        "Kiro",
        (
            Field(
                "kiro.models",
                "Models sessions may switch to",
                input="textarea",
                kind="lines",
                hint="One per line.",
            ),
            Field(
                "kiro.effort", "Reasoning effort", input="select", kind="optional", options=_EFFORTS
            ),
        ),
    ),
    Section(
        "credits",
        "Kiro credits",
        (
            Field("kiro.credits.included", "Credits per period", input="number"),
            Field("kiro.credits.resets_on", "Period starts (day)", input="number"),
            Field("kiro.credits.rate_usd", "USD per credit", input="number"),
            Field("kiro.credits.overage_rate_usd", "USD per overage credit", input="number"),
        ),
        description="Used to price Kiro turns in Insights. The period starts at 00:00 UTC.",
        layout="row",
    ),
    Section(
        "limits",
        "Limits",
        (
            Field("agent.turn_cost_limit", "Cost limit per turn (USD)", input="number"),
            Field("agent.subagents.max_concurrent", "Concurrent subagents", input="number"),
        ),
        layout="row",
    ),
    Section(
        "compaction",
        "Compaction",
        (
            Field("agent.compaction.percent", "At % of context", input="number"),
            Field("agent.compaction.tokens", "Or at tokens", input="number", kind="optional"),
            Field(
                "agent.compaction.cold_cost_threshold", "Cold-cache threshold (USD)", input="number"
            ),
        ),
        description="Summarises a native session's transcript when its context fills up, "
        "with the native Light tier.",
        layout="row",
        hint="A token count overrides the percentage. Empty uses the percentage.",
    ),
)

FORM_SECTIONS: Final[dict[str, tuple[Section, ...]]] = {"general": GENERAL, "agents": AGENTS}
"""The editable tabs and what each one saves into ``core``."""


def _tab_fields(tab: str) -> list[Field]:
    return [f for section in FORM_SECTIONS[tab] for f in section.fields]


def _all_fields() -> dict[str, tuple[str, Field]]:
    """Every editable field by path, with the tab it is on."""
    return {f.path: (tab, f) for tab in FORM_SECTIONS for f in _tab_fields(tab)}


# --- reading and writing values -------------------------------------------

_MISSING = object()


def _get(value: Any, path: str) -> Any:
    """The item at a dotted ``path`` in nested mappings, or ``_MISSING``."""
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return _MISSING
        value = value[part]
    return value


def _remove(value: dict[str, Any], path: str) -> None:
    """Delete the item at ``path`` and any mapping it leaves empty."""
    head, _, rest = path.partition(".")
    if head not in value:
        return
    if not rest:
        del value[head]
        return
    child = value[head]
    if isinstance(child, dict):
        _remove(child, rest)
        if not child:
            del value[head]


def _overlay(base: dict[str, Any], update: dict[str, Any]) -> dict[str, Any]:
    """``base`` with ``update``'s leaves written over it, recursively; neither changes."""
    merged = dict(base)
    for key, item in update.items():
        if isinstance(item, dict) and isinstance(merged.get(key), dict):
            merged[key] = _overlay(merged[key], item)
        else:
            merged[key] = item
    return merged


def tab_value(stored: dict[str, Any], submitted: dict[str, Any], paths: list[str]) -> dict:
    """The ``core`` value to save for one tab: ``submitted`` over ``stored``.

    A path that wasn't stored before and whose submitted value equals the code default
    is left out, so saving a tab doesn't pin the defaults it shows (plan 125 D4).

    Args:
        stored: The stored (sparse) ``core`` value.
        submitted: The tab's fields, already normalised by ``validate_document``.
        paths: The tab's field paths.
    """
    value = _overlay(stored, submitted)
    defaults = config_store.core_defaults()
    for path in paths:
        if _get(stored, path) is _MISSING and _get(value, path) == _get(defaults, path):
            _remove(value, path)
    return value


def _place_errors(errors: list[FieldError], tab: str) -> list[FieldError]:
    """Errors for the summary: another tab's field names its tab, unlinked (D21)."""
    fields = _all_fields()
    placed = []
    for error in errors:
        owner = fields.get(error.path)
        if owner is not None and owner[0] != tab:
            other, f = owner
            placed.append(FieldError("", f"{TAB_LABELS[other]} › {f.label}: {error.message}"))
        else:
            placed.append(error)
    return placed


# --- the page context ------------------------------------------------------


def _input_value(f: Field, value: Any) -> Any:
    """A stored value as its control shows it."""
    if value is None or value is _MISSING:
        return None
    if f.kind == "lines" and isinstance(value, list | tuple):
        return "\n".join(str(item) for item in value)
    return value


def _display(f: Field, value: Any, options: list, groups: list) -> str:
    """A value as read-only text, for members."""
    if f.input == "select":
        wanted = "" if value is None or value is _MISSING else str(value)
        for option_value, label in [*options, *(o for _, group in groups for o in group)]:
            if str(option_value) == wanted:
                return label
    if value is None or value is _MISSING or value == "" or value == []:
        return "—"
    if isinstance(value, list | tuple):
        return ", ".join(str(item) for item in value)
    return str(value)


def _field_view(page: dict[str, Any], f: Field, value: Any, *, submitted: bool) -> dict:
    """What the template needs to render one field."""
    options, groups = f.options(page, value) if f.options else ([], [])
    attrs: dict[str, str] = {}
    if f.input == "number":
        attrs = {**forms.constraint_attrs(CoreConfig, f.path), "inputmode": "decimal"}
    elif f.input in ("text", "textarea"):
        attrs = {"autocomplete": "off", "autocapitalize": "none", "spellcheck": "false"}
        if f.code or f.input == "textarea":
            attrs["class"] = "mono"
    return {
        "name": f.path,
        "label": f.label,
        "type": f.input,
        "value": value if submitted else _input_value(f, value),
        "hint": f.hint,
        "attrs": attrs,
        "options": options,
        "groups": groups,
        "display": _display(f, value, options, groups),
        "mask": None,
        "code": f.code,
    }


def _sections(
    page: dict[str, Any], sections: tuple[Section, ...], form: FormData | None
) -> list[dict]:
    """The tab's rows, showing ``form``'s values when given, else the effective ones."""
    views = []
    for section in sections:
        fields = []
        for f in section.fields:
            if form is not None and f.path in form:
                raw = form.get(f.path)
                fields.append(
                    _field_view(page, f, raw if isinstance(raw, str) else "", submitted=True)
                )
            else:
                fields.append(
                    _field_view(page, f, _get(page["effective"], f.path), submitted=False)
                )
        view = {
            "key": section.key,
            "title": section.title,
            "description": section.description,
            "layout": section.layout,
            "hint": section.hint,
            "fields": fields,
        }
        if section.layout == "tiers":
            # (tier label, native field, Kiro field), as _tier_fields orders them.
            view["tiers"] = [
                (TIER_LABELS[tier], fields[2 * i], fields[2 * i + 1])
                for i, tier in enumerate(SUBAGENT_TIERS)
            ]
        views.append(view)
    return views


def _db():
    return db_path(home_dir())


async def _context(
    request: Request, tab: str, *, form: FormData | None = None, revision: int | None = None
) -> dict[str, Any]:
    """The page context for ``tab``.

    Args:
        request: The request.
        tab: The tab shown.
        form: A submitted form whose values to show (a failed save), or None.
        revision: The ``core`` revision the form carries; None for the stored one.
    """
    stored = await asyncio.to_thread(config_store.read_document, _db(), config_store.CORE)
    effective = config_store.effective_value(config_store.CORE, stored.value)
    user = access.current_user(request)
    page: dict[str, Any] = {
        "user": user,
        "tab": tab,
        "tab_label": TAB_LABELS[tab],
        "tabs": [(label, f"{BASE}/{key}") for key, label in TABS],
        "current": f"{BASE}/{tab}",
        "action": f"{BASE}/{tab}",
        "editable": user is not None and user.role == "ADMIN",
        "effective": effective if effective is not None else config_store.core_defaults(),
        "revision": stored.revision if revision is None else revision,
        "notice": None,
        "errors": [],
        "saved": False,
        "sections": [],
        "labels": {},
    }
    if tab in FORM_SECTIONS:
        page["sections"] = _sections(page, FORM_SECTIONS[tab], form)
        page["labels"] = {f.path: f.label for f in _tab_fields(tab)}
    return page


# --- handlers -------------------------------------------------------------


async def settings_root(request: Request) -> Response:
    """GET /settings — the General tab."""
    return RedirectResponse(f"{BASE}/general", status_code=303)


async def not_found(request: Request) -> Response:
    """GET /settings/{anything else} — 404."""
    return _viewer_response(
        request,
        "settings/not_found.html",
        {"user": access.current_user(request)},
        status_code=404,
    )


def _page(tab: str):
    async def page(request: Request) -> Response:
        context = await _context(request, tab)
        context["saved"] = forms.just_saved(request)
        response = _viewer_response(request, TEMPLATE, context)
        response.headers["Cache-Control"] = "no-store"
        return response

    page.__doc__ = f"GET /settings/{tab}"
    return page


def _revision(form: FormData) -> int:
    """The ``core`` revision the form was rendered from; -1 (always stale) if unreadable."""
    raw = form.get("revision")
    try:
        return int(raw) if isinstance(raw, str) else -1
    except ValueError:
        return -1


def _save(tab: str):
    async def save(request: Request) -> Response:
        if (refused := access.require_admin(request)) is not None:
            return refused
        form = await request.form()
        revision = _revision(form)
        db = _db()
        fields = _tab_fields(tab)
        submitted = forms.form_value(form, [(f.path, f.kind) for f in fields])
        stored = await asyncio.to_thread(config_store.read_document, db, config_store.CORE)
        try:
            normalized = await asyncio.to_thread(
                config_store.validate_document,
                config_store.CORE,
                _overlay(stored.value, submitted),
            )
        except ConfigValidationError as exc:
            context = await _context(request, tab, form=form, revision=revision)
            return forms.save_response(
                request,
                TEMPLATE,
                context,
                errors=_place_errors(exc.errors, tab),
                redirect=f"{BASE}/{tab}",
            )
        normalized_tab = {}
        for f in fields:
            item = _get(normalized, f.path)
            if item is not _MISSING:
                forms.set_path(normalized_tab, f.path, item)
        value = tab_value(stored.value, normalized_tab, [f.path for f in fields])
        user = access.current_user(request)
        try:
            await asyncio.to_thread(
                config_store.save_document,
                db,
                config_store.CORE,
                value,
                revision=revision,
                user_id=user.user_id if user is not None else None,
                username=user.username if user is not None else None,
            )
        except config_store.ConfigConflict:
            context = await _context(request, tab)
            context["notice"] = CONFLICT_NOTICE
            return _viewer_response(request, TEMPLATE, context, status_code=409)
        except ConfigValidationError as exc:  # not expected: the value was just validated
            context = await _context(request, tab, form=form, revision=revision)
            return forms.save_response(
                request,
                TEMPLATE,
                context,
                errors=_place_errors(exc.errors, tab),
                redirect=f"{BASE}/{tab}",
            )
        return forms.save_response(
            request, TEMPLATE, await _context(request, tab), errors=[], redirect=f"{BASE}/{tab}"
        )

    save.__doc__ = f"POST /settings/{tab} — save the tab (admins)."
    return save


routes = [
    Route(BASE, settings_root, methods=["GET"]),
    *(Route(f"{BASE}/{tab}", _page(tab), methods=["GET"]) for tab, _ in TABS),
    *(Route(f"{BASE}/{tab}", _save(tab), methods=["POST"]) for tab in FORM_SECTIONS),
    Route(BASE + "/{rest:path}", not_found, methods=["GET"]),
]
