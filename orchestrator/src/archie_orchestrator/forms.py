"""Server side of the editing-page form conventions (docs/web-ui.md, "Forms and saving").

An editing page's form POSTs to the page's own URL. The handler validates the whole
submission, saves it only if there are no errors, and answers with :func:`save_response`:

- errors: the re-rendered page with status 422, showing the error summary and each
  field's messages (htmx swaps a 422; ``templates/ui/base.html``);
- saved, htmx request: the re-rendered page with status 200 and "Saved" in the save bar;
  htmx swaps the page's ``swap_region`` from it with ``hx-select``;
- saved, plain request: a 303 back to the page with ``saved=1``, which the page's GET
  reads to show "Saved".

Errors are ``(path, message)`` pairs: ``path`` is the dotted field path within the
document, the same string as the form field's ``name``.

:func:`constraint_attrs` gives a field the browser-side form of a struct field's
constraints, so the browser and the server enforce the same limits. :func:`form_value`
turns the submitted fields into the document value they name.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import msgspec
import msgspec.inspect as mi
from archie_shared.config_errors import FieldError
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

from archie_orchestrator.web import _viewer_response, templates


def is_htmx(request: Request) -> bool:
    """Whether htmx sent the request (``HX-Request: true``)."""
    return request.headers.get("hx-request") == "true"


def just_saved(request: Request) -> bool:
    """Whether a page's GET follows a plain save's 303 (``?saved=1``)."""
    return request.query_params.get("saved") == "1"


def saved_url(url: str) -> str:
    """``url`` with ``saved=1`` in its query, keeping its other parameters and fragment."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "saved"]
    query.append(("saved", "1"))
    return urlunsplit(parts._replace(query=urlencode(query)))


def save_response(
    request: Request,
    template: str,
    context: dict,
    *,
    errors: Sequence[FieldError],
    redirect: str,
) -> Response:
    """Answer a form save by the conventions in the module docstring.

    Args:
        request: The POST.
        template: The page's template, rendered for a 422 and for an htmx success.
        context: The page's context. With errors it should show the submitted values;
            without, the saved ones. ``errors`` and ``saved`` are set here.
        errors: The validation errors; empty when the save went through.
        redirect: Where a plain (non-htmx) success goes, normally the page's own URL.

    Returns:
        A 422 page, a 200 page (htmx), or a 303 to ``redirect`` with ``saved=1``. Pages
        render through ``_viewer_response``, so they carry the viewer CSP.
    """
    if errors:
        page = {**context, "errors": list(errors), "saved": False}
        return _viewer_response(request, template, page, status_code=422)
    if is_htmx(request):
        return _viewer_response(request, template, {**context, "errors": [], "saved": True})
    return RedirectResponse(saved_url(redirect), status_code=303)


FieldKind = Literal["text", "optional", "lines", "toggle"]
"""How :func:`form_value` reads one submitted field:

- ``text``: the stripped string (numbers too: the document's struct converts them);
- ``optional``: the stripped string, or None when it is empty;
- ``lines``: one item per non-empty line, each stripped;
- ``toggle``: True when the field was submitted (a checked checkbox), else False.
"""


def set_path(value: dict[str, Any], path: str, item: Any) -> None:
    """Write ``item`` at a dotted ``path`` in ``value``, creating the mappings above it."""
    *parents, leaf = path.split(".")
    for part in parents:
        value = value.setdefault(part, {})
    value[leaf] = item


def form_value(form: Mapping[str, Any], fields: Iterable[tuple[str, FieldKind]]) -> dict[str, Any]:
    """The submitted fields as a nested document value: dotted names nest.

    ``{"agent.compaction.percent": "80"}`` becomes ``{"agent": {"compaction":
    {"percent": "80"}}}``. Validating and converting the value is the document's job
    (``config_store.validate_document``), so type errors carry the field's path.

    Args:
        form: The submitted form.
        fields: Each field's dotted path (its ``name``) and :data:`FieldKind`. A field
            missing from ``form`` is left out of the value, except a toggle, which reads
            False; an uploaded file reads as empty.

    Returns:
        The value, with only the fields that were given.
    """
    value: dict[str, Any] = {}
    for path, kind in fields:
        if kind == "toggle":
            set_path(value, path, path in form)
            continue
        if path not in form:
            continue
        raw = form.get(path)
        text = raw.strip() if isinstance(raw, str) else ""
        if kind == "optional":
            set_path(value, path, text or None)
        elif kind == "lines":
            set_path(value, path, [line.strip() for line in text.splitlines() if line.strip()])
        else:
            set_path(value, path, text)
    return value


def _unwrap_optional(info: mi.Type) -> mi.Type:
    """``X | None`` as ``X``; any other type unchanged."""
    if isinstance(info, mi.UnionType):
        types = [t for t in info.types if not isinstance(t, mi.NoneType)]
        if len(types) == 1:
            return types[0]
    return info


def constraint_attrs(struct_type: type[msgspec.Struct], path: str) -> dict[str, str]:
    """The input attributes for a struct field's ``msgspec.Meta`` constraints.

    Pass the result as a field's ``attrs``. Rules that depend on context stay
    server-only.

    - int: ``ge``/``le`` as ``min``/``max`` (``gt``/``lt`` as one more or less), and
      ``step`` (``multiple_of``, else 1);
    - float: ``ge``/``le`` as ``min``/``max``, and ``step`` (``multiple_of``, else
      ``any``); ``gt``/``lt`` have no HTML form and stay server-only;
    - str: ``min_length``/``max_length`` as ``minlength``/``maxlength``.

    Args:
        struct_type: The document's struct, such as ``NexusConfig``.
        path: The dotted field path, as in the form field's ``name``
            (``agent.compaction.percent``). ``X | None`` fields are followed as ``X``.

    Returns:
        Attribute names and values; empty for a field with no constraints.

    Raises:
        KeyError: ``path`` doesn't name a field of ``struct_type``.
    """
    info: mi.Type = mi.type_info(struct_type)
    for part in path.split("."):
        info = _unwrap_optional(info)
        fields = info.fields if isinstance(info, mi.StructType) else ()
        field = next((f for f in fields if f.encode_name == part), None)
        if field is None:
            raise KeyError(path)
        info = field.type
    info = _unwrap_optional(info)
    if isinstance(info, mi.IntType):
        low = info.ge if info.ge is not None else None if info.gt is None else info.gt + 1
        high = info.le if info.le is not None else None if info.lt is None else info.lt - 1
        step = info.multiple_of or 1
    elif isinstance(info, mi.FloatType):
        low, high, step = info.ge, info.le, info.multiple_of or "any"
    elif isinstance(info, mi.StrType):
        lengths = {"minlength": info.min_length, "maxlength": info.max_length}
        return {name: str(value) for name, value in lengths.items() if value is not None}
    else:
        return {}
    attrs = {"min": low, "max": high, "step": step}
    return {name: str(value) for name, value in attrs.items() if value is not None}


templates.env.globals["constraint_attrs"] = constraint_attrs
