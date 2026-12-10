"""The Settings › Schedules form: what it edits, how it reads a submission, how it shows it.

The pages themselves are in ``settings_web.py``; this module has no web handlers. A
schedule is one ``schedule:<name>`` config document (``schedules.ScheduleConfig``). The
form's fields are the document's keys, so a field's ``name`` is its path and a validation
error lands on the field it names (``forms.py``).

A save writes the submitted fields over the stored value. An empty optional field
(workspace, backend, model) removes its key, so the code default applies again; a
field that wasn't stored and still has its default (``timezone``, ``enabled``) isn't
written, so later default changes keep applying (plan 125 D4).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from archie_shared.config_errors import FieldError
from starlette.datastructures import FormData

from archie_orchestrator import config_store, forms, schedules
from archie_orchestrator.store import TaskStore

BASE: Final = "/settings/schedules"
NEW: Final = "_new"
"""The path segment of the new-schedule page. A schedule name can't start with ``_``, so
it never collides with one."""

NAME: Final = "name"
NAME_MESSAGE: Final = (
    "Use lower-case letters, digits, '-' and '_', starting with a letter or digit "
    "(at most 63 characters)."
)

DEFAULTS: Final[dict[str, Any]] = {"timezone": "UTC", "enabled": True}
"""The code defaults of the fields that have one, as ``ScheduleConfig`` declares them."""

_BACKENDS: Final = [("", "Default backend"), ("native", "Native"), ("kiro", "Kiro")]


@dataclass(frozen=True)
class Field:
    """One field of a schedule document on its page.

    Attributes:
        path: The key in the document, also the input's ``name``.
        label: The visible label.
        input: The control: ``text``, ``textarea``, ``select`` or ``toggle``.
        kind: How the submitted value is read (``forms.FieldKind``).
        hint: A line under the control.
        code: Whether the value is code or an ID (monospace).
    """

    path: str
    label: str
    input: str = "text"
    kind: forms.FieldKind = "text"
    hint: str | None = None
    code: bool = False


FIELDS: Final = (
    Field("title", "Title", hint="The title of each run's task."),
    Field(
        "cron",
        "Cron expression",
        hint="Minute, hour, day of month, month and day of week, in the time zone below. "
        "For example 0 9 * * 1-5 is 09:00 on weekdays.",
        code=True,
    ),
    Field(
        "timezone",
        "Time zone",
        hint="An IANA zone name, such as UTC or Europe/London.",
        code=True,
    ),
    Field(
        "enabled",
        "Enabled",
        input="toggle",
        kind="toggle",
        hint="Off stops new runs. A run already started carries on.",
    ),
    Field(
        "workspace",
        "Workspace",
        kind="optional",
        hint="A directory under the workspace root. Empty uses the scratch workspace.",
        code=True,
    ),
    Field("backend", "Backend", input="select", kind="optional"),
    Field(
        "model",
        "Model",
        kind="optional",
        hint="Empty uses the backend's default model.",
        code=True,
    ),
    Field("brief", "Brief", input="textarea", hint="Every run works from this."),
)
_BY_PATH: Final = {f.path: f for f in FIELDS}

SECTIONS: Final = (
    (
        "schedule",
        "Schedule",
        "When it runs, and what each run's task is called.",
        ("title", "cron", "timezone", "enabled"),
    ),
    (
        "run",
        "Run",
        "Where and how each run works. Empty fields use the defaults.",
        ("workspace", "backend", "model"),
    ),
    (
        "brief",
        "Brief",
        "What each run is asked to do. It should say how to use earlier runs.",
        ("brief",),
    ),
)

LABELS: Final = {NAME: "Name", **{f.path: f.label for f in FIELDS}}
"""The error summary's label for each field name on the page."""


def name_errors(name: str) -> list[FieldError]:
    """The errors of a new schedule's name: none when it can name a schedule."""
    if not name:
        return [FieldError(NAME, "Enter a name for the schedule.")]
    if not schedules.valid_name(name):
        return [FieldError(NAME, NAME_MESSAGE)]
    return []


def submitted_name(form: FormData) -> str:
    """The name typed on the new-schedule form, stripped."""
    raw = form.get(NAME)
    return raw.strip() if isinstance(raw, str) else ""


def document_value(form: FormData, stored: dict[str, Any]) -> dict[str, Any]:
    """The document to save: the submitted fields over ``stored``.

    A field missing from the form keeps its stored value; an empty optional field and an
    unstored field at its default are left out.
    """
    submitted = forms.form_value(form, [(f.path, f.kind) for f in FIELDS])
    value = dict(stored)
    for path, item in submitted.items():
        if item is None or (path not in stored and item == DEFAULTS.get(path, object())):
            value.pop(path, None)
        else:
            value[path] = item
    brief = value.get("brief")
    if isinstance(brief, str):
        # Browsers submit a textarea's line breaks as CRLF.
        value["brief"] = brief.replace("\r\n", "\n")
    return value


# --- what the page shows -------------------------------------------------------

_TEXT_ATTRS: Final = {"autocomplete": "off", "autocapitalize": "none", "spellcheck": "false"}


def _shown(f: Field, value: Any) -> str:
    """A value as read-only text, for members."""
    if f.input == "toggle":
        return "On" if value else "Off"
    if f.input == "select":
        wanted = "" if value is None else str(value)
        return next((label for option, label in _BACKENDS if option == wanted), wanted)
    return "—" if value is None or value == "" else str(value)


def _view(f: Field, effective: dict[str, Any], form: FormData | None) -> dict[str, Any]:
    """What ``settings/_fields.html`` needs to render one field (``form``'s value if given)."""
    stored = effective.get(f.path, DEFAULTS.get(f.path))
    checked = False
    value: Any
    if f.input == "toggle":
        checked = (f.path in form) if form is not None else bool(stored)
        value = None
    elif form is not None and f.path in form:
        raw = form.get(f.path)
        value = raw if isinstance(raw, str) else ""
    else:
        value = "" if stored is None and f.input == "select" else stored
    attrs: dict[str, str] = {}
    options = []
    if f.input == "select":
        options = list(_BACKENDS)
    elif f.input == "textarea":
        attrs = {**_TEXT_ATTRS, "class": "mono"}
    elif f.input == "text":
        attrs = {**_TEXT_ATTRS, **({"class": "mono"} if f.code else {})}
    return {
        "name": f.path,
        "label": f.label,
        "type": f.input,
        "value": value,
        "checked": checked,
        "hint": f.hint,
        "attrs": attrs,
        "options": options,
        "groups": [],
        "mask": None,
        "display": _shown(f, checked if f.input == "toggle" else stored),
        "code": f.code,
    }


def _name_view(form: FormData | None) -> dict[str, Any]:
    """The new schedule's name field."""
    return {
        "name": NAME,
        "label": "Name",
        "type": "text",
        "value": submitted_name(form) if form is not None else None,
        "checked": False,
        "hint": "Lower-case letters, digits, '-' and '_'. It can't change later.",
        "attrs": {
            **_TEXT_ATTRS,
            "class": "mono",
            "maxlength": "63",
            "pattern": "[a-z0-9][a-z0-9_\\-]*",
            "required": "required",
        },
        "options": [],
        "groups": [],
        "mask": None,
        "display": "—",
        "code": True,
    }


def sections(
    effective: dict[str, Any], form: FormData | None, *, creating: bool
) -> list[dict[str, Any]]:
    """The page's rows with their field views; a new schedule's name leads the first."""
    rows = []
    for key, title, description, paths in SECTIONS:
        fields = [_view(_BY_PATH[path], effective, form) for path in paths]
        if creating and key == "schedule":
            fields.insert(0, _name_view(form))
        rows.append({"key": key, "title": title, "description": description, "fields": fields})
    return rows


# --- the list ----------------------------------------------------------------


def rows(db: Path) -> list[dict[str, Any]]:
    """One row per stored schedule, by name. Blocking.

    ``last_run`` is the ``meta`` value (an ISO time) or None. A stored document that no
    longer validates has ``valid`` False and only its name.
    """
    store = TaskStore(db)
    found = []
    for document, stored in config_store.read_documents(db).items():
        name = schedules.document_schedule(document)
        if name is None:
            continue
        effective = config_store.effective_value(document, stored.value)
        found.append(
            {
                "name": name,
                "url": f"{BASE}/{name}",
                "valid": effective is not None,
                "title": (effective or {}).get("title"),
                "cron": (effective or {}).get("cron"),
                "timezone": (effective or {}).get("timezone"),
                "enabled": bool((effective or {}).get("enabled")),
                "last_run": store.get_meta(schedules.last_run_key(name)),
            }
        )
    return sorted(found, key=lambda row: row["name"])
