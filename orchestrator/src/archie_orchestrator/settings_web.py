"""The Settings pages: core config in ``archie.db``, edited in the browser (plan 126).

  GET  /settings                    — 303 to the General tab
  GET  /settings/{tab}              — one tab: general, agents, providers, plugins,
                                      schedules, host, history
  POST /settings/{general|agents|providers} — save that tab's form; admins
  GET  /settings/providers/{provider}/status — run its credential check (a fragment)
  POST /settings/providers/{provider}/remove — delete a provider's credential; admins
  GET  /settings/schedules/_new     — the new-schedule form; admins
  POST /settings/schedules/_new     — create a schedule; admins
  GET  /settings/schedules/{name}   — one schedule's page
  POST /settings/schedules/{name}   — save it; admins

General, Agents and Providers are each one form (``templates/settings/settings.html``)
that saves into the ``core`` document by the form conventions in ``forms.py``: a 422 page
with the errors, or the saved page (htmx) or a 303 (plain). A tab writes only its own
fields, overlaid on the stored value, and leaves out a field that still has its code
default and wasn't stored before, so later default changes keep applying (plan 125 D4).
The form carries the ``core`` revision it was rendered from; a save against a newer one
is a 409 asking the user to reload. Providers also sets the Bedrock, Kiro and OpenAI
credentials (``CORE_PROVIDERS``) through ``AuthService``: secrets show only their stored
hints, an empty secret keeps the stored value, and nothing is written unless the region
and every changed credential validate. Members see every tab read-only, and every POST
needs ``ADMIN``. Host is read-only for everyone (``config.yaml``); History lists
``config_history``.

Schedules (plan 130) lists the stored ``schedule:<name>`` documents with their last run
(``meta``), and each schedule has its own page and form (``templates/settings/schedule.html``,
fields in ``schedule_forms.py``), saved by the same conventions into its own document at
the revision the form carries. A schedule is never deleted here; ``enabled`` off turns it
off. ``_new`` can't be a schedule name, so its page never shadows one.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

import msgspec
from archie_shared.config import home_dir
from archie_shared.config_errors import ConfigValidationError, FieldError
from archie_shared.credentials.providers import CORE_PROVIDERS, PROVIDERS, is_secret_field
from archie_shared.models import ModelEntry, load_models, provider_name
from archie_shared.schemas import KIRO_EFFORT_LEVELS, SUBAGENT_TIERS, CoreConfig
from starlette.datastructures import FormData
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route

from archie_orchestrator import (
    access,
    config_store,
    forms,
    provider_checks,
    schedule_forms,
    schedules,
)
from archie_orchestrator.auth import AuthError
from archie_orchestrator.config_source import config_source
from archie_orchestrator.credential_store import CredentialsLocked, CredentialStore
from archie_orchestrator.crypto import DecryptError
from archie_orchestrator.store import TaskStore, db_path
from archie_orchestrator.web import _viewer_response

log = logging.getLogger(__name__)

TEMPLATE: Final = "settings/settings.html"
BASE: Final = "/settings"

TABS: Final = (
    ("general", "General"),
    ("agents", "Agents"),
    ("providers", "Providers"),
    ("plugins", "Plugins"),
    ("schedules", "Schedules"),
    ("host", "Host"),
    ("history", "History"),
)
TAB_LABELS: Final = dict(TABS)
OWN_ROUTE_TABS: Final = ("plugins", "schedules")
"""Tabs whose GET isn't ``_page``'s: Plugins is ``plugins_web``'s, Schedules is below."""

SCHEDULE_TEMPLATE: Final = "settings/schedule.html"
SCHEDULES_BASE: Final = schedule_forms.BASE

LOCKED_NOTICE: Final = "The credentials key isn't set up yet, so credentials can't change."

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
    Section(
        "tasks",
        "Tasks",
        (Field("tasks.max_running", "Task sessions at once", input="number"),),
        description="Autonomous tasks start while fewer than this many task sessions run. "
        "Interactive sessions don't count.",
        hint="0 stops new task sessions from starting.",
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
"""The tabs laid out as settings rows, and what each one saves into ``core``."""

REGION: Final = Field(
    "global.region",
    "Region",
    hint="For Bedrock models whose catalogue entry has no region.",
    code=True,
)
"""The one ``core`` key on the Providers tab, shown under Bedrock."""

FORM_TABS: Final = ("general", "agents", "providers")


def _tab_fields(tab: str) -> list[Field]:
    """The ``core`` fields a form tab saves."""
    if tab == "providers":
        return [REGION]
    return [f for section in FORM_SECTIONS[tab] for f in section.fields]


# --- providers ----------------------------------------------------------------


@dataclass(frozen=True)
class ProviderInfo:
    """How the Providers tab shows a core provider.

    Attributes:
        title: Its name.
        summary: What it runs.
        labels: Each credential field's label.
        hints: A line under a field, by field name.
    """

    title: str
    summary: str
    labels: dict[str, str]
    hints: dict[str, str]


PROVIDER_INFO: Final = {
    "bedrock": ProviderInfo(
        "Amazon Bedrock",
        "Runs the bedrock-* models.",
        {
            "aws_access_key_id": "Access key ID",
            "aws_secret_access_key": "Secret access key",
            "aws_session_token": "Session token",
        },
        {},
    ),
    "kiro": ProviderInfo(
        "Kiro",
        "Runs Kiro sessions and their titles.",
        {"api_key": "API key"},
        {"api_key": "From app.kiro.dev → API Keys."},
    ),
    "openai": ProviderInfo(
        "OpenAI",
        "Runs the openai-* models. Requests leave AWS and are subject to OpenAI's data handling.",
        {"api_key": "API key"},
        {"api_key": "From platform.openai.com → API keys."},
    ),
}
"""The Providers tab's copy, for each of ``CORE_PROVIDERS``."""


def credential_path(provider: str, field: str) -> str:
    """A credential field's form name: ``credentials.<provider>.<field>``."""
    return f"credentials.{provider}.{field}"


def _submitted(form: FormData, name: str) -> str:
    raw = form.get(name)
    return raw.strip() if isinstance(raw, str) else ""


def _credential_labels() -> dict[str, str]:
    return {
        credential_path(name, field): f"{PROVIDER_INFO[name].title} {label.lower()}"
        for name in CORE_PROVIDERS
        for field, label in PROVIDER_INFO[name].labels.items()
    }


def credential_changes(
    credentials: CredentialStore,
    form: FormData,
    hints: dict[str, dict[str, str]],
    names: tuple[str, ...] = CORE_PROVIDERS,
    copy: dict[str, tuple[str, dict[str, str]]] | None = None,
) -> tuple[list[tuple[str, dict[str, str]]], list[FieldError]]:
    """The static credentials a save writes, and what stops it (D10, D11).

    A provider changes when a secret field was typed, or a non-secret field differs from
    its stored hint (which is the full value). Its new credential is the stored one with
    the typed fields replaced; every field must then have a value. Blocking: reads
    (decrypts) the stored rows of the providers that change.

    Args:
        credentials: The store.
        form: The submitted form; fields are named ``credentials.<provider>.<field>``.
        hints: :meth:`CredentialStore.hints`.
        names: The static providers on the page, in page order (the Providers tab's
            core providers by default; a plugin page passes its plugin, plan 127).
        copy: ``{provider: (title, {field: label})}`` for the error messages;
            :data:`PROVIDER_INFO` by default.

    Returns:
        ``(provider, fields)`` to save, in page order, and the errors; the changes are
        only valid when there are no errors.
    """
    changes: list[tuple[str, dict[str, str]]] = []
    errors: list[FieldError] = []
    for name in names:
        provider = PROVIDERS[name]
        stored_hints = hints.get(name, {})
        typed: dict[str, str] = {}
        for field in provider.fields:
            path = credential_path(name, field)
            text = _submitted(form, path)
            if is_secret_field(provider, field):
                if text:
                    typed[field] = text
            elif path in form and text != stored_hints.get(field, ""):
                typed[field] = text
        if not typed:
            continue
        try:
            current = credentials.get(name) or {}
        except CredentialsLocked:
            errors.append(FieldError("", LOCKED_NOTICE))
            break
        except DecryptError:
            current = {}
        merged = {field: current.get(field) for field in provider.fields} | typed
        missing = [field for field in provider.fields if not merged.get(field)]
        title, labels = (
            copy[name]
            if copy is not None
            else (PROVIDER_INFO[name].title, PROVIDER_INFO[name].labels)
        )
        for field in missing:
            errors.append(
                FieldError(
                    credential_path(name, field),
                    f"Enter the {_lower_first(labels[field])}: {title} needs every field.",
                )
            )
        if not missing:
            changes.append((name, {field: str(merged[field]) for field in provider.fields}))
    return changes, errors


def _lower_first(label: str) -> str:
    """``label`` for the middle of a sentence: lower-case unless it starts with an acronym."""
    first = label.split(" ", 1)[0]
    return label if first.isupper() and len(first) > 1 else label[:1].lower() + label[1:]


def _provider_views(
    page: dict[str, Any], hints: dict[str, dict[str, str]], form: FormData | None
) -> list[dict[str, Any]]:
    """Each core provider: copy, stored state and field views (secrets as their hints)."""
    views = []
    for name in CORE_PROVIDERS:
        provider = PROVIDERS[name]
        info = PROVIDER_INFO[name]
        stored = hints.get(name)
        fields = []
        for field in provider.fields:
            path = credential_path(name, field)
            hint = (stored or {}).get(field)
            label = info.labels[field]
            if is_secret_field(provider, field):
                fields.append(
                    {
                        "name": path,
                        "label": label,
                        "type": "secret",
                        "value": None,
                        "hint": info.hints.get(field),
                        "attrs": {"class": "mono"},
                        "options": [],
                        "groups": [],
                        "mask": hint,
                        "display": hint or "Not set",
                        "code": True,
                    }
                )
            else:
                value = _submitted(form, path) if form is not None and path in form else hint
                fields.append(
                    {
                        "name": path,
                        "label": label,
                        "type": "text",
                        "value": value,
                        "hint": info.hints.get(field),
                        "attrs": {
                            "class": "mono",
                            "autocomplete": "off",
                            "autocapitalize": "none",
                            "spellcheck": "false",
                        },
                        "options": [],
                        "groups": [],
                        "mask": None,
                        "display": hint or "Not set",
                        "code": True,
                    }
                )
        if name == "bedrock":
            if form is not None and REGION.path in form:
                fields.append(
                    _field_view(page, REGION, _submitted(form, REGION.path), submitted=True)
                )
            else:
                region = _get(page["effective"], REGION.path)
                fields.append(_field_view(page, REGION, region, submitted=False))
        views.append(
            {
                "id": name,
                "title": info.title,
                "summary": info.summary,
                "stored": stored is not None,
                "fields": fields,
                "cli": f"archie auth login {name}",
            }
        )
    return views


def _all_fields() -> dict[str, tuple[str, Field]]:
    """Every editable ``core`` field by path, with the tab it is on."""
    return {f.path: (tab, f) for tab in FORM_TABS for f in _tab_fields(tab)}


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


# --- Host and History ---------------------------------------------------------

CHANGE_WIDTH: Final = 80
"""A changed value is cut to this many characters in History."""


def _host_view() -> dict[str, Any]:
    """The host keys sessions use, from the assembled config (D17)."""
    config = config_source.latest()
    mounts = [m if isinstance(m, str) else f"{m[0]} → {m[1]}" for m in config.mounts]
    profiles = [
        {
            "name": name,
            "address": f"{profile.host}:{profile.port}",
            "public_url": profile.public_url or "—",
        }
        for name, profile in sorted(config.orchestrator.profiles.items())
    ]
    return {
        "file": str(home_dir() / config_store.CONFIG_FILE),
        "workspace_root": config.global_.workspace_root,
        "mounts": mounts,
        "profiles": profiles,
    }


def _leaves(value: Any, prefix: str = "") -> dict[str, Any]:
    """Every non-mapping item of nested mappings by dotted path; lists are leaves."""
    if not isinstance(value, dict):
        return {prefix: value}
    leaves: dict[str, Any] = {}
    for key, item in value.items():
        leaves |= _leaves(item, f"{prefix}.{key}" if prefix else str(key))
    return leaves


def _shown(value: Any) -> str:
    if value is _MISSING:
        return "default"
    text = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    return text if len(text) <= CHANGE_WIDTH else text[: CHANGE_WIDTH - 1] + "…"


def history_changes(entry: config_store.HistoryEntry) -> list[str]:
    """What one save changed, one line per changed setting (D16).

    A side with no stored value reads ``default``. The import's rows (no user, no username
    and no earlier value) read as the import instead; a migration's rows (username
    ``Upgrade``, plan 127) read as their change.
    """
    if entry.old_value is None and entry.user_id is None and entry.username is None:
        if not entry.new_value:
            return ["Started with the default settings"]
        return ["Imported from config.yaml"]
    old = _leaves(entry.old_value or {})
    new = _leaves(entry.new_value)
    return [
        f"{path}: {_shown(old.get(path, _MISSING))} → {_shown(new.get(path, _MISSING))}"
        for path in sorted(set(old) | set(new))
        if old.get(path, _MISSING) != new.get(path, _MISSING)
    ] or ["No change"]


def _when(changed_at: str) -> str:
    try:
        moment = datetime.fromisoformat(changed_at)
    except ValueError:
        return changed_at
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def _document_label(document: str) -> str:
    """How the history names a document: the plugin, ``Schedule <name>`` or ``Core``."""
    schedule = schedules.document_schedule(document)
    if schedule is not None:
        return f"Schedule {schedule}"
    return config_store.document_plugin(document) or "Core"


def _history_view(entries: list[config_store.HistoryEntry]) -> list[dict[str, Any]]:
    return [
        {
            "when": _when(entry.changed_at),
            "who": entry.username or "—",
            "document": _document_label(entry.document),
            "changes": history_changes(entry),
        }
        for entry in entries
    ]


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
    if tab in FORM_TABS:
        page["labels"] = {f.path: f.label for f in _tab_fields(tab)}
    if tab == "host":
        page["host"] = _host_view()
    if tab == "history":
        entries = await asyncio.to_thread(config_store.read_history, _db())
        page["history"] = _history_view(entries)
        page["history_limit"] = config_store.HISTORY_LIMIT
    if tab == "schedules":
        page["schedules"] = await asyncio.to_thread(_schedule_rows)
    if tab == "providers":
        hints = await asyncio.to_thread(_credentials(request).hints)
        page["providers"] = _provider_views(page, hints, form)
        page["labels"] |= {REGION.path: "Bedrock region"} | _credential_labels()
    return page


def _credentials(request: Request) -> CredentialStore:
    return request.app.state.auth_service.credentials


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


def _user_fields(request: Request) -> dict[str, str | None]:
    user = access.current_user(request)
    return {
        "user_id": user.user_id if user is not None else None,
        "username": user.username if user is not None else None,
    }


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
        errors: list[FieldError] = []
        normalized: dict[str, Any] = {}
        try:
            normalized = await asyncio.to_thread(
                config_store.validate_document,
                config_store.CORE,
                _overlay(stored.value, submitted),
            )
        except ConfigValidationError as exc:
            errors += _place_errors(exc.errors, tab)
        changes: list[tuple[str, dict[str, str]]] = []
        if tab == "providers":
            credentials = _credentials(request)
            hints = await asyncio.to_thread(credentials.hints)
            changes, credential_errors = await asyncio.to_thread(
                credential_changes, credentials, form, hints
            )
            errors += credential_errors

        async def failed(found: list[FieldError]) -> Response:
            context = await _context(request, tab, form=form, revision=revision)
            return forms.save_response(
                request, TEMPLATE, context, errors=found, redirect=f"{BASE}/{tab}"
            )

        if errors:
            return await failed(errors)
        normalized_tab: dict[str, Any] = {}
        for f in fields:
            item = _get(normalized, f.path)
            if item is not _MISSING:
                forms.set_path(normalized_tab, f.path, item)
        value = tab_value(stored.value, normalized_tab, [f.path for f in fields])
        try:
            await asyncio.to_thread(
                config_store.save_document,
                db,
                config_store.CORE,
                value,
                revision=revision,
                **_user_fields(request),
            )
        except config_store.ConfigConflict:
            context = await _context(request, tab)
            context["notice"] = CONFLICT_NOTICE
            return _viewer_response(request, TEMPLATE, context, status_code=409)
        except ConfigValidationError as exc:  # not expected: the value was just validated
            return await failed(_place_errors(exc.errors, tab))
        service = request.app.state.auth_service
        for name, fields_to_save in changes:
            try:
                await asyncio.to_thread(
                    service.replace_static, name, msgspec.json.encode(fields_to_save)
                )
            except (AuthError, CredentialsLocked) as exc:
                # Only a write failure gets here (everything was validated first), after
                # the core save: say what was kept.
                log.error("Saving the %s credential failed: %s", name, exc)
                context = await _context(request, tab)
                context["notice"] = (
                    f"The {PROVIDER_INFO[name].title} credential wasn't saved: {exc}. "
                    "Other changes on this page were saved."
                )
                # 422, so htmx swaps it in and the admin sees what was kept.
                return _viewer_response(request, TEMPLATE, context, status_code=422)
            log.info("Saved the %s credential from Settings", name)
        return forms.save_response(
            request, TEMPLATE, await _context(request, tab), errors=[], redirect=f"{BASE}/{tab}"
        )

    save.__doc__ = f"POST /settings/{tab} — save the tab (admins)."
    return save


STATUS_TEMPLATE: Final = "settings/_provider_status.html"
UNREADABLE: Final = "The stored credential can't be read. Enter it again."


async def provider_status(request: Request) -> Response:
    """GET /settings/providers/{provider}/status — run its check; an HTML fragment.

    The Providers tab asks for it when it loads (``hx-trigger="load"``). The state is
    Enabled (the check passed), Expired (it failed, with the reason), Disabled (nothing
    stored) or Unavailable (the credentials store is locked). Always 200, so htmx swaps
    it; never cached.
    """
    name = request.path_params["provider"]
    if name not in CORE_PROVIDERS:
        return await not_found(request)
    state, reason = "disabled", None
    try:
        credential = await asyncio.to_thread(_credentials(request).typed, name)
    except CredentialsLocked:
        state, reason, credential = "unavailable", LOCKED_NOTICE, None
    except (DecryptError, ValueError, TypeError):
        state, reason, credential = "expired", UNREADABLE, None
    if credential is not None:
        result = await provider_checks.run_check(name, credential, config_source.latest())
        state, reason = ("enabled", None) if result.ok else ("expired", result.reason)
    response = _viewer_response(request, STATUS_TEMPLATE, {"state": state, "reason": reason})
    response.headers["Cache-Control"] = "no-store"
    return response


async def provider_remove(request: Request) -> Response:
    """POST /settings/providers/{provider}/remove — delete its stored credential (admins).

    The page's confirmation dialog posts here. htmx gets the re-rendered Providers tab;
    a plain POST a 303 back to it. With the credentials store locked, nothing is deleted
    and the tab comes back with a notice (503).
    """
    if (refused := access.require_admin(request)) is not None:
        return refused
    name = request.path_params["provider"]
    if name not in CORE_PROVIDERS:
        return await not_found(request)
    try:
        await asyncio.to_thread(request.app.state.auth_service.delete, name)
    except CredentialsLocked:
        context = await _context(request, "providers")
        context["notice"] = LOCKED_NOTICE
        return _viewer_response(request, TEMPLATE, context, status_code=503)
    log.info("Removed the %s credential from Settings", name)
    if forms.is_htmx(request):
        return _viewer_response(request, TEMPLATE, await _context(request, "providers"))
    return RedirectResponse(f"{BASE}/providers", status_code=303)


# --- Schedules -----------------------------------------------------------------


def _schedule_rows() -> list[dict[str, Any]]:
    """The Schedules tab's rows, each last run as a time in UTC or None. Blocking."""
    rows = schedule_forms.rows(_db())
    for row in rows:
        row["last_run"] = _when(row["last_run"]) if row["last_run"] else None
    return rows


async def _schedule_context(
    request: Request,
    name: str | None,
    stored: config_store.StoredDocument,
    *,
    form: FormData | None = None,
    revision: int | None = None,
    notice: str | None = None,
) -> dict[str, Any]:
    """The context of one schedule's page; ``name`` None is the new-schedule form.

    Args:
        request: The request.
        name: The schedule, or None for a new one.
        stored: The document as stored (revision 0 and ``{}`` for a new one).
        form: A submitted form whose values to show (a failed save), or None.
        revision: The revision the form carries; None for the stored one.
        notice: A message for the top of the page (an error).
    """
    user = access.current_user(request)
    creating = name is None
    effective = {} if creating else config_store.effective_value(stored.document, stored.value)
    if effective is None:  # a stored value that no longer validates: show what is there
        effective = stored.value
    last_run = None
    if not creating:
        raw = await asyncio.to_thread(_last_run, name)
        last_run = _when(raw) if raw else None
    return {
        "user": user,
        "tab": "schedules",
        "editable": user is not None and user.role == "ADMIN",
        "schedule": {
            "name": name,
            "creating": creating,
            "enabled": bool(effective.get("enabled", schedule_forms.DEFAULTS["enabled"])),
            "last_run": last_run,
            "sections": schedule_forms.sections(effective, form, creating=creating),
        },
        "action": f"{SCHEDULES_BASE}/{schedule_forms.NEW if creating else name}",
        "revision": stored.revision if revision is None else revision,
        "labels": schedule_forms.LABELS,
        "notice": notice,
        "errors": [],
        "saved": False,
    }


def _last_run(name: str) -> str | None:
    """The ``meta`` last-run time of a schedule, or None. Blocking."""
    return TaskStore(_db()).get_meta(schedules.last_run_key(name))


def _schedule_name(request: Request) -> str | None:
    """The schedule a route names, or None for an invalid name."""
    name = request.path_params["name"]
    return name if schedules.valid_name(name) else None


async def _schedule_response(request: Request, context: dict[str, Any], status: int = 200):
    response = _viewer_response(request, SCHEDULE_TEMPLATE, context, status_code=status)
    response.headers["Cache-Control"] = "no-store"
    return response


async def schedules_tab(request: Request) -> Response:
    """GET /settings/schedules — every stored schedule, with its last run."""
    context = await _context(request, "schedules")
    response = _viewer_response(request, TEMPLATE, context)
    response.headers["Cache-Control"] = "no-store"
    return response


async def schedule_new_page(request: Request) -> Response:
    """GET /settings/schedules/_new — the empty form (admins)."""
    if (refused := access.require_admin(request)) is not None:
        return refused
    blank = config_store.StoredDocument("", 0, {})
    return await _schedule_response(request, await _schedule_context(request, None, blank))


async def schedule_page(request: Request) -> Response:
    """GET /settings/schedules/{name} — the schedule's page; 404 if it isn't stored."""
    name = _schedule_name(request)
    stored = None
    if name is not None:
        document = schedules.schedule_document(name)
        stored = await asyncio.to_thread(config_store.read_document, _db(), document)
    if stored is None or stored.revision == 0:
        return await not_found(request)
    context = await _schedule_context(request, name, stored)
    context["saved"] = forms.just_saved(request)
    return await _schedule_response(request, context)


async def _schedule_save(request: Request, name: str | None) -> Response:
    """Save the posted schedule form: ``name`` None creates the schedule the form names."""
    form = await request.form()
    creating = name is None
    if creating:
        name = schedule_forms.submitted_name(form)
        errors = schedule_forms.name_errors(name)
        revision = 0
    else:
        errors = []
        revision = _revision(form)
    valid = schedules.valid_name(name)
    document = schedules.schedule_document(name if valid else "check")
    db = _db()
    stored = (
        await asyncio.to_thread(config_store.read_document, db, document)
        if valid
        else config_store.StoredDocument(document, 0, {})
    )
    if creating and valid and stored.revision > 0:
        errors.append(FieldError(schedule_forms.NAME, f"A schedule named '{name}' already exists."))
    elif not creating and stored.revision == 0:
        return await not_found(request)
    value = schedule_forms.document_value(form, stored.value)
    try:
        await asyncio.to_thread(config_store.validate_document, document, value)
    except ConfigValidationError as exc:
        errors += exc.errors
    url = f"{SCHEDULES_BASE}/{name}"

    async def failed(found: list[FieldError]) -> Response:
        context = await _schedule_context(
            request, None if creating else name, stored, form=form, revision=revision
        )
        return forms.save_response(request, SCHEDULE_TEMPLATE, context, errors=found, redirect=url)

    if errors:
        return await failed(errors)
    try:
        saved = await asyncio.to_thread(
            config_store.save_document,
            db,
            document,
            value,
            revision=revision,
            **_user_fields(request),
        )
    except config_store.ConfigConflict:
        if creating:  # someone created it between the check and the save
            exists = FieldError(schedule_forms.NAME, f"A schedule named '{name}' already exists.")
            return await failed([exists])
        context = await _schedule_context(
            request,
            name,
            await asyncio.to_thread(config_store.read_document, db, document),
            notice=CONFLICT_NOTICE,
        )
        return await _schedule_response(request, context, status=409)
    except ConfigValidationError as exc:  # not expected: the value was just validated
        return await failed(exc.errors)
    log.info("Saved the %s schedule from Settings", name)
    response = forms.save_response(
        request,
        SCHEDULE_TEMPLATE,
        await _schedule_context(request, name, saved),
        errors=[],
        redirect=url,
    )
    if creating and forms.is_htmx(request):
        # The page now shows the saved schedule, so the address follows it.
        response.headers["HX-Push-Url"] = url
    return response


async def schedule_create(request: Request) -> Response:
    """POST /settings/schedules/_new — create the schedule the form names (admins)."""
    if (refused := access.require_admin(request)) is not None:
        return refused
    return await _schedule_save(request, None)


async def schedule_save(request: Request) -> Response:
    """POST /settings/schedules/{name} — save the schedule's form (admins)."""
    if (refused := access.require_admin(request)) is not None:
        return refused
    name = _schedule_name(request)
    if name is None:
        return await not_found(request)
    return await _schedule_save(request, name)


routes = [
    Route(BASE, settings_root, methods=["GET"]),
    # The Plugins tab and the plugin pages are plugins_web's (plan 127).
    *(
        Route(f"{BASE}/{tab}", _page(tab), methods=["GET"])
        for tab, _ in TABS
        if tab not in OWN_ROUTE_TABS
    ),
    *(Route(f"{BASE}/{tab}", _save(tab), methods=["POST"]) for tab in FORM_TABS),
    Route(BASE + "/providers/{provider}/status", provider_status, methods=["GET"]),
    Route(BASE + "/providers/{provider}/remove", provider_remove, methods=["POST"]),
    Route(SCHEDULES_BASE, schedules_tab, methods=["GET"]),
    Route(f"{SCHEDULES_BASE}/{schedule_forms.NEW}", schedule_new_page, methods=["GET"]),
    Route(f"{SCHEDULES_BASE}/{schedule_forms.NEW}", schedule_create, methods=["POST"]),
    Route(SCHEDULES_BASE + "/{name}", schedule_page, methods=["GET"]),
    Route(SCHEDULES_BASE + "/{name}", schedule_save, methods=["POST"]),
    Route(BASE + "/{rest:path}", not_found, methods=["GET"]),
]
