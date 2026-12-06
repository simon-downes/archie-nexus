"""PROTOTYPE ONLY: mock settings pages for config-in-the-database.

GET /design/mock/settings[/{section}] and /design/mock/settings/plugins/{plugin_id}
render the proposed pages from hardcoded sample data with the real design-system
macros. Forms POST back to their page, through htmx when it's loaded and as plain
forms when it isn't. Nothing is read from or written to config or the credential
store: saves are kept in memory, so they show on the next render and are lost when the
process restarts. Delete this module, its templates and ``static/mock/`` once the real pages
exist.
"""

from __future__ import annotations

from typing import Any

from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from archie_orchestrator import access
from archie_orchestrator.design_web import SCHEMES
from archie_orchestrator.web import _viewer_response

BASE = "/design/mock/settings"

# Every model by provider, as the catalogue would list them: (key, name). Providers
# without a working credential are listed but can't be picked.
MODELS_BY_PROVIDER: list[dict[str, Any]] = [
    {
        "provider": "Amazon Bedrock",
        "short": "Bedrock",
        "backend": "native",
        "usable": True,
        "models": [
            ("bedrock-claude-opus-5-5", "Claude Opus 5.5"),
            ("bedrock-claude-sonnet-5-5", "Claude Sonnet 5.5"),
            ("bedrock-openai-gpt-5-6-luna", "GPT-5.6 Luna"),
            ("bedrock-openai-gpt-6-luna", "GPT-6 Luna"),
        ],
    },
    {
        "provider": "Kiro",
        "short": "Kiro",
        "backend": "kiro",
        "usable": True,
        "models": [
            ("kiro/claude-haiku-5.5", "Claude Haiku 5.5"),
            ("kiro/claude-opus-5.5", "Claude Opus 5.5"),
            ("kiro/claude-sonnet-5.5", "Claude Sonnet 5.5"),
            ("kiro/gpt-5.6-luna", "GPT-5.6 Luna"),
            ("kiro/gpt-5.6-sol", "GPT-5.6 Sol"),
            ("kiro/gpt-5.6-terra", "GPT-5.6 Terra"),
        ],
    },
    {
        "provider": "OpenAI",
        "short": "OpenAI",
        "backend": "native",
        "usable": False,
        "models": [
            ("openai-gpt-5-6-sol", "GPT-5.6 Sol"),
            ("openai-gpt-6-luna", "GPT-6 Luna"),
        ],
    },
]
NATIVE_GROUPS = [g for g in MODELS_BY_PROVIDER if g["backend"] == "native"]
KIRO_GROUPS = [g for g in MODELS_BY_PROVIDER if g["backend"] == "kiro"]
KIRO_MODELS = [key.removeprefix("kiro/") for key, _ in KIRO_GROUPS[0]["models"]]
KIRO_OPTIONS = [(m, m) for m in KIRO_MODELS]


def _f(name: str, label: str, type: str = "text", **extra: Any) -> dict[str, Any]:
    """One form field of sample data.

    ``type``: text, number, select, toggle, list (one per line), map (key = value per
    line) or secret. A secret's ``mask`` is the stored value's hint (``…a1b2``), or None
    when nothing is stored; the value itself is never sent to the page.
    """
    return {"name": name, "label": label, "type": type, **extra}


# ── Providers tab: model backends are core config, not plugins ───────────────────────────

# A provider has no toggle: its state comes from its credential, checked when the
# Providers tab loads (no background checks). ``state`` is enabled (the check call
# succeeded), expired (values stored but the check failed) or disabled (nothing stored).
PROVIDERS: list[dict[str, Any]] = [
    {
        "id": "bedrock",
        "title": "Amazon Bedrock",
        "summary": "Runs the bedrock-* models.",
        "state": "expired",
        "check": "sts get-caller-identity failed: ExpiredToken.",
        "cli": "archie auth login bedrock",
        "fields": [
            _f("aws_access_key_id", "Access key ID", value="ASIAEXAMPLE4RT2K9Q1Z", code=True),
            _f("aws_secret_access_key", "Secret access key", "secret", mask="…Ky9Q"),
            _f(
                "aws_session_token",
                "Session token",
                "secret",
                mask="…wQ==",
                hint="Only for temporary credentials.",
                optional=True,
            ),
            _f(
                "region",
                "Region",
                value="eu-west-1",
                hint="For models whose catalogue entry has no region.",
            ),
        ],
    },
    {
        "id": "kiro",
        "title": "Kiro",
        "summary": "Runs Kiro sessions on Kiro CLI.",
        "state": "enabled",
        "cli": "archie auth login kiro",
        "fields": [
            _f("kiro_api_key", "API key", "secret", mask="ksk_…f3c9"),
            _f(
                "kiro_models",
                "Models sessions may switch to",
                "list",
                value=KIRO_MODELS,
                hint="One per line.",
            ),
            _f(
                "kiro_effort",
                "Reasoning effort",
                "select",
                value="",
                options=[("", "Model default")]
                + [(e, e.capitalize()) for e in ("low", "medium", "high", "xhigh", "max")],
            ),
        ],
        "row": [
            _f("included", "Credits per period", "number", value=2000),
            _f("resets_on", "Period starts (day)", "number", value=1),
            _f("rate_usd", "USD per credit", "number", value=0.02),
            _f("overage_rate_usd", "USD per overage credit", "number", value=0.04),
        ],
        "row_hint": "Used to price Kiro turns in Insights. The period starts at 00:00 UTC.",
    },
    {
        "id": "openai",
        "title": "OpenAI",
        "summary": "Runs the openai-* models. Requests leave AWS and are subject to OpenAI's "
        "data handling.",
        "state": "disabled",
        "cli": "archie auth login openai",
        "fields": [
            _f(
                "openai_api_key",
                "API key",
                "secret",
                mask=None,
                hint="From platform.openai.com → API keys.",
            )
        ],
    },
]

# ── Agents tab ─────────────────────────────────────────────────────────────────────────

DEFAULT_MODEL = "bedrock-openai-gpt-5-6-luna"

# (tier, native catalogue key, Kiro model id)
TIERS = [
    ("Light", "bedrock-openai-gpt-6-luna", "gpt-5.6-luna"),
    ("Standard", "bedrock-claude-sonnet-5-5", "claude-sonnet-5.5"),
    ("Deep", "bedrock-claude-opus-5-5", "claude-opus-5.5"),
]

AGENT_SECTIONS: list[dict[str, Any]] = [
    {
        "key": "limits",
        "title": "Limits",
        "row": [
            _f(
                "turn_cost_limit",
                "Cost limit per turn (USD)",
                "number",
                value=50.0,
                min=0.01,
                step=0.01,
            ),
            _f("max_concurrent", "Concurrent subagents", "number", value=5, min=1, max=10, step=1),
        ],
    },
    {
        "key": "compaction",
        "title": "Compaction",
        "description": "Summarises a native session's transcript when its context fills up, "
        "with the native Light tier.",
        "row": [
            _f("compaction_percent", "At % of context", "number", value=80, min=50, max=95, step=1),
            _f("compaction_tokens", "Or at tokens", "number", value=None, min=64000, step=1000),
            _f(
                "cold_cost_threshold",
                "Cold-cache threshold (USD)",
                "number",
                value=0.5,
                min=0,
                step=0.01,
            ),
        ],
        "row_hint": "Percent is 50 to 95. A token count (at least 64,000) overrides it.",
    },
]

GENERAL_SECTIONS: list[dict[str, Any]] = [
    {
        "key": "scratch",
        "title": "Scratch workspace",
        "description": "Sessions in this workspace each start in a fresh, empty directory.",
        "fields": [
            _f(
                "scratch_workspace",
                "Workspace name",
                value="chat",
                hint="A directory under the workspace root. Empty turns it off.",
            ),
        ],
    },
    {
        "key": "login",
        "title": "Login",
        "description": "Applies to new logins in the browser, CLI and TUI.",
        "fields": [_f("user_session_days", "A login lasts (days)", "number", value=30)],
    },
]

# ── Plugins tab ────────────────────────────────────────────────────────────────────────

# Title, summary, field labels and hints are proposed manifest additions. ``missing``
# lists what must be saved before the plugin can be enabled.
PLUGINS: list[dict[str, Any]] = [
    {
        "id": "jira",
        "title": "Jira",
        "summary": "Search, read, create and update Jira issues.",
        "enabled": True,
        "credential": {
            "kind": "static",
            "cli": "archie auth login jira",
            "fields": [
                _f("email", "Atlassian account email", value="simon@example.com"),
                _f(
                    "token",
                    "API token",
                    "secret",
                    mask="ATATT…Q8vk",
                    hint="From id.atlassian.com → Security → API tokens.",
                ),
                _f(
                    "cloud_id",
                    "Cloud ID",
                    value="0a1b2c3d-1111-2222-3333-444455556666",
                    code=True,
                    hint="Shown at <site>.atlassian.net/_edge/tenant_info.",
                ),
            ],
        },
        "settings": [],
        "policy": {
            "read": True,
            "write": False,
            "read_hint": "Search issues and read issues, comments and links.",
            "write_hint": "Create and update issues, transitions, comments and links.",
            "scope": [
                _f(
                    "projects",
                    "Projects",
                    "list",
                    value=["OPS", "PLAT"],
                    hint="Project keys the tools may touch, one per line. Empty allows all.",
                )
            ],
        },
    },
    {
        "id": "google",
        "title": "Google Workspace",
        "summary": "Gmail, Calendar, Drive and Meet.",
        "enabled": True,
        "credential": {
            "kind": "oauth",
            "account": "simon@example.com",
            "refreshed": "12 minutes ago",
            "client": {
                "client_id": "123456-abc.apps.googleusercontent.com",
                "secret_mask": "GOCSPX…w2Lm",
                "redirect_uri": "https://archie.example/auth/callback/google",
                "hint": "A Web application OAuth client from Google Cloud → APIs & Services → "
                "Credentials, with this redirect URI.",
            },
        },
        "settings": [
            _f(
                "timezone",
                "Time zone",
                value="Europe/London",
                default="Europe/London",
                hint="Day boundaries for calendar.today() and calendar.upcoming().",
            ),
        ],
        "policy": {
            "read": True,
            "write": False,
            "read_hint": "Read mail, calendars, Drive files and Meet artifacts.",
            "write_hint": "Change Gmail labels and archive messages.",
            "scope": [],
        },
    },
    {
        "id": "slack",
        "title": "Slack",
        "summary": "Search, read and send Slack messages as you.",
        "enabled": True,
        "credential": {
            "kind": "oauth",
            "account": "@simon in Example Ltd",
            "problem": "The refresh token was revoked. Reconnect to restore access.",
            "client": {
                "client_id": "111.222",
                "secret_mask": "…3e7d",
                "redirect_uri": "https://archie.example/auth/callback/slack",
                "hint": "From your Slack app's Basic Information page, with this redirect URI.",
            },
        },
        "settings": [],
        "policy": {
            "read": True,
            "write": True,
            "read_hint": "Search and read conversations, threads and users.",
            "write_hint": "Send messages and add or remove reactions.",
            "scope": [
                _f(
                    "deny",
                    "Never read or post in",
                    "list",
                    value=["C0123456789", "#hr-private"],
                    hint="Conversation IDs or #channel names, one per line.",
                )
            ],
        },
    },
    {
        "id": "notion",
        "title": "Notion",
        "summary": "Search and read Notion, and write to pages you allow.",
        "enabled": False,
        "credential": {"kind": "oauth", "account": None, "dynamic": True},
        "settings": [],
        "policy": {
            "read": True,
            "write": True,
            "read_hint": "Search, read pages and query databases.",
            "write_hint": "Create and update pages, and comment.",
            "scope": [
                _f(
                    "pages",
                    "Writable pages",
                    "list",
                    value=["a1b2c3d4e5f6"],
                    hint="Root page IDs, one per line. Pages under them are included.",
                ),
                _f(
                    "databases",
                    "Writable databases",
                    "list",
                    value=[],
                    hint="Database IDs, one per line.",
                ),
            ],
        },
    },
    {
        "id": "datadog",
        "title": "Datadog",
        "summary": "Query metrics, logs, spans and monitors.",
        "enabled": True,
        "credential": {
            "kind": "static",
            "cli": "archie auth login datadog",
            "fields": [
                _f("api_key", "API key", "secret", mask="…9f2e"),
                _f(
                    "app_key",
                    "Application key",
                    "secret",
                    mask="…c41a",
                    hint="Scope it to read access unless you allow writes.",
                ),
            ],
        },
        "settings": [
            _f(
                "site",
                "Site",
                "select",
                value="app.datadoghq.eu",
                options=[
                    ("app.datadoghq.eu", "EU (app.datadoghq.eu)"),
                    ("datadoghq.com", "US1 (datadoghq.com)"),
                    ("us3.datadoghq.com", "US3"),
                    ("us5.datadoghq.com", "US5"),
                ],
            ),
        ],
        "policy": {
            "read": True,
            "write": False,
            "read_hint": "Metrics, logs, spans, events, monitors, dashboards and the catalog.",
            "write_hint": "Create and update monitors tagged managedby:archie.",
            "scope": [],
        },
    },
    {
        "id": "incident_io",
        "title": "incident.io",
        "summary": "Read incidents, alerts, follow-ups and on-call.",
        "enabled": True,
        "credential": {
            "kind": "static",
            "cli": "archie auth login incident_io",
            "fields": [_f("api_key", "API key", "secret", mask="inc_…7d1b")],
        },
        "settings": [],
        "policy": {
            "read": True,
            "write": None,
            "read_hint": "Incidents, timelines, alerts, schedules and the catalog.",
            "scope": [],
        },
    },
    {
        "id": "github",
        "title": "GitHub",
        "summary": "Tokens for the gh CLI, picked per repository owner.",
        "enabled": True,
        "credential": {
            "kind": "static",
            "cli": "archie auth login github",
            "fields": [
                _f(
                    "personal_token",
                    "Personal token",
                    "secret",
                    mask="github_pat_…Xq2p",
                    hint="For repositories outside your work organisations.",
                ),
                _f(
                    "work_token",
                    "Work token",
                    "secret",
                    mask="github_pat_…8Lr0",
                    hint="For the work organisations below.",
                ),
            ],
        },
        "settings": [
            _f(
                "work_orgs",
                "Work organisations",
                "list",
                value=["tillo"],
                hint="Owners whose repositories use the work token, one per line.",
            ),
        ],
        "policy": None,
    },
    {
        "id": "aws",
        "title": "AWS",
        "summary": "Read-only AWS CLI profiles in every session.",
        "enabled": True,
        "credential": {
            "kind": "static",
            "cli": "archie auth login aws",
            "fields": [
                _f("access_key_id", "Access key ID", value="ASIAEXAMPLE7QXZ2N4KD", code=True),
                _f("secret_access_key", "Secret access key", "secret", mask="…p0Ze"),
                _f(
                    "session_token",
                    "Session token",
                    "secret",
                    mask="…Rw==",
                    hint="Only for temporary credentials.",
                    optional=True,
                ),
            ],
        },
        "settings": [
            _f("region", "Default region", value="eu-west-1", default="eu-west-1"),
            _f(
                "profiles",
                "Profiles",
                "map",
                value={
                    "agent-staging": "arn:aws:iam::111111111111:role/agent-access",
                    "agent-production": "arn:aws:iam::222222222222:role/agent-access",
                },
                hint="One per line: profile name = role ARN. Read when a session starts.",
            ),
        ],
        "policy": None,
    },
    {
        "id": "scalr",
        "title": "Scalr",
        "summary": "The scalr CLI in every session.",
        "enabled": True,
        "exported": "SCALR_TOKEN, SCALR_HOSTNAME and SCALR_ACCOUNT",
        "credential": {
            "kind": "static",
            "cli": "archie auth login scalr",
            "fields": [_f("token", "API token", "secret", mask="…aB3d")],
        },
        "settings": [
            _f("hostname", "Hostname", value="example.scalr.io", code=True),
            _f("account", "Account", value="example"),
        ],
        "policy": None,
    },
    {
        "id": "cloudflare",
        "title": "Cloudflare",
        "summary": "The cf CLI in every session, with a read-only token.",
        "enabled": False,
        "exported": "CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID",
        "credential": {
            "kind": "static",
            "cli": "archie auth login cloudflare",
            "fields": [
                _f(
                    "api_token",
                    "API token",
                    "secret",
                    mask=None,
                    hint="Use a dedicated read-only token: its permissions are the only limit "
                    "on what the agent can do.",
                )
            ],
        },
        "settings": [_f("account_id", "Account ID", value="", code=True)],
        "policy": None,
    },
]
BY_ID = {plugin["id"]: plugin for plugin in PLUGINS}

TABS = [
    ("general", "General"),
    ("providers", "Providers"),
    ("agents", "Agents"),
    ("plugins", "Plugins"),
    ("host", "Host"),
    ("history", "History"),
]
FORM_TABS = {"general", "providers", "agents"}

HOST_FACTS = {
    "file": "~/.nexus/config.yaml",
    "listen": "127.0.0.1:7600",
    "public_url": "https://archie.example",
    "workspace_root": "~/dev",
    "mounts": [
        "~/.gitconfig → /home/archie/.gitconfig (rw)",
        "~/.ssh/id_ed25519 → /home/archie/.ssh/id_ed25519 (ro)",
        "~/.ssh/id_ed25519.pub → /home/archie/.ssh/id_ed25519.pub (ro)",
    ],
}

HISTORY = [
    ("14 Jan, 16:10", "simon", "Jira", "Writes allowed; projects OPS, PLAT"),
    ("14 Jan, 15:58", "simon", "Jira", "API token replaced (…Q8vk)"),
    ("13 Jan, 09:12", "simon", "Agents", "Deep tier (native) → Claude Opus 5.5"),
    ("12 Jan, 18:40", "alex", "Cloudflare", "Disabled; credential deleted"),
    (
        "10 Jan, 11:03",
        "—",
        "All",
        "Imported from config.yaml (backup config.yaml.bak-20270110T110301Z)",
    ),
]

# ── In-memory state, so saves show up on the next render (lost on restart) ───────────

# page key ("agents", "plugin:jira", …) -> field name -> submitted value; a secret's
# entry is its new mask. "enabled" -> plugin id -> bool.
STATE: dict[str, dict[str, Any]] = {}
ENABLED: dict[str, bool] = {}


def _mask(value: str) -> str:
    """The hint stored for a secret: its last 4 characters."""
    return "…" + value[-4:]


def _apply(fields: list[dict[str, Any]], saved: dict[str, Any]) -> list[dict[str, Any]]:
    """Copies of ``fields`` with any saved values (and secret masks) applied."""
    out = []
    for f in fields:
        f = dict(f)
        if f["name"] in saved:
            f["mask" if f["type"] == "secret" else "value"] = saved[f["name"]]
        out.append(f)
    return out


def _sections(sections: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    saved = STATE.get(key, {})
    out = []
    for s in sections:
        s = dict(s)
        for part in ("fields", "row"):
            if part in s:
                s[part] = _apply(s[part], saved)
        out.append(s)
    return out


def _secrets_complete(fields: list[dict[str, Any]]) -> bool:
    secrets = [f for f in fields if f["type"] == "secret" and not f.get("optional")]
    return all(f.get("mask") for f in secrets)


def _provider(p: dict[str, Any]) -> dict[str, Any]:
    p = dict(p)
    p["fields"] = _apply(p["fields"], STATE.get("providers", {}))
    p["row"] = _apply(p.get("row", []), STATE.get("providers", {}))
    saved = STATE.get("providers", {})
    if not any(f.get("mask") for f in p["fields"] if f["type"] == "secret"):
        p["state"] = "disabled"
    elif p["state"] == "disabled" or any(
        f["name"] in saved for f in p["fields"] if f["type"] == "secret"
    ):
        p["state"] = "enabled"  # a newly saved credential passes its check, in the mock
    return p


def _plugin(base: dict[str, Any]) -> dict[str, Any]:
    """A plugin with saved state applied, its status pill and what blocks enabling it."""
    saved = STATE.get(f"plugin:{base['id']}", {})
    p = dict(base)
    p["enabled"] = ENABLED.get(p["id"], base["enabled"])
    c = dict(base["credential"])
    if c["kind"] == "static":
        c["fields"] = _apply(c["fields"], saved)
        complete = _secrets_complete(c["fields"])
    else:
        if "client" in c:
            client = dict(c["client"])
            client["client_id"] = saved.get("client_id", client["client_id"])
            client["secret_mask"] = saved.get("client_secret", client["secret_mask"])
            c["client"] = client
        complete = bool(c.get("account"))
    if p["id"] in ENABLED and not p["enabled"]:
        # Disabled here: the credential was deleted.
        if c["kind"] == "static" and not saved.get("_credential_saved"):
            c["fields"] = [{**f, "mask": None} if f["type"] == "secret" else f for f in c["fields"]]
            complete = False
        elif c["kind"] == "oauth":
            c["account"], c["problem"], complete = None, None, False
    p["credential"] = c
    p["settings"] = _apply(base["settings"], saved)
    if base["policy"]:
        policy = dict(base["policy"])
        policy["scope"] = _apply(policy["scope"], saved)
        for block in ("read", "write"):
            if block in saved and policy.get(block) is not None:
                policy[block] = saved[block]
        p["policy"] = policy
    if p["enabled"]:
        p["missing"] = None
        p["status"] = ("Expired", "warn") if c.get("problem") else ("Enabled", "ok")
    else:
        p["status"] = ("Disabled", "neutral")
        p["missing"] = (
            None
            if complete
            else (
                "Connect an account to enable it"
                if c["kind"] == "oauth"
                else "Save the credential to enable it"
            )
        )
    return p


# ── Validation ──────────────────────────────────────────────────────────────────────────────

# The smallest context window among the native models a Light tier can pick; a
# compaction threshold above it would never fire. Only the server knows this.
SMALLEST_NATIVE_CONTEXT = ("GPT-6 Luna", 272_000)


def _number(raw: str) -> float | None:
    try:
        return float(raw) if raw.strip() else None
    except ValueError:
        return float("nan")


def _validate_agents(form: Any) -> dict[str, str]:
    """Field name -> error for a submitted Agents form, as the real save would check it.

    The schema rules (ranges, types) mirror the msgspec constraints the browser also
    gets as min/max attributes; the context-window rule is server-only.
    """
    errors: dict[str, str] = {}
    rules = {
        "turn_cost_limit": (0.01, None, "Enter a cost above 0."),
        "max_concurrent": (1, 10, "Enter a whole number from 1 to 10."),
        "compaction_percent": (50, 95, "Enter a whole number from 50 to 95."),
        "cold_cost_threshold": (0, None, "Enter 0 or more."),
    }
    for name, (low, high, message) in rules.items():
        value = _number(form.get(name, ""))
        if value is None or value != value or value < low or (high is not None and value > high):
            errors[name] = message
    tokens = _number(form.get("compaction_tokens", ""))
    if tokens is not None:
        model, window = SMALLEST_NATIVE_CONTEXT
        if tokens != tokens or tokens < 64_000:
            errors["compaction_tokens"] = "Enter at least 64,000, or leave it empty."
        elif tokens >= window:
            errors["compaction_tokens"] = (
                f"{tokens:,.0f} is more than {model}'s {window:,}-token context, so "
                "compaction would never run. Enter less, or leave it empty."
            )
    return errors


def _validate_plugin(plugin_id: str, form: Any) -> dict[str, str]:
    """Field name -> error for a submitted plugin form (Jira project keys, for the demo)."""
    if plugin_id != "jira":
        return {}
    bad = [
        key
        for key in form.get("projects", "").split()
        if not (key.isupper() and key[0].isalpha() and key.isalnum())
    ]
    if bad:
        return {
            "projects": f"{', '.join(bad)}: project keys are capital letters and digits, "
            "such as OPS."
        }
    return {}


def _with_errors(fields: list[dict[str, Any]], form: Any, errors: dict[str, str]):
    """Copies of ``fields`` showing the submitted values (never secrets) and errors."""
    out = []
    for f in fields:
        f = dict(f)
        if f["type"] == "list" and f["name"] in form:
            f["value"] = form[f["name"]].split()
        elif f["type"] == "toggle":
            f["value"] = f["name"] in form
        elif f["type"] != "secret" and f["name"] in form:
            f["value"] = form[f["name"]]
        f["error"] = errors.get(f["name"])
        out.append(f)
    return out


def _summary(groups: list[tuple[str, list[dict[str, Any]]]], errors: dict[str, str]):
    """(label, field id, message) per error in page order, for the summary notice."""
    return [
        (f["label"], f"{prefix}-{f['name']}", errors[f["name"]])
        for prefix, fields in groups
        for f in fields
        if f["name"] in errors
    ]


def _store(key: str, form: Any, fields: list[dict[str, Any]]) -> None:
    """Keep a valid submission: values as typed, secrets as their new mask."""
    saved = STATE.setdefault(key, {})
    for f in fields:
        name = f["name"]
        if f["type"] == "secret":
            if form.get(name):
                saved[name] = _mask(form[name])
        elif f["type"] == "toggle":
            saved[name] = name in form
        elif f["type"] == "list":
            saved[name] = form.get(name, "").split()
        elif f["type"] == "map":
            pairs = (line.partition("=") for line in form.get(name, "").splitlines())
            saved[name] = {k.strip(): v.strip() for k, _, v in pairs if k.strip()}
        elif name in form:
            saved[name] = form[name]


# ── Contexts ──────────────────────────────────────────────────────────────────────────


def _common(request: Request, tab: str) -> dict[str, Any]:
    scheme = request.query_params.get("scheme")
    member = request.query_params.get("as") == "member"
    suffix = "?as=member" if member else ""
    return {
        "user": access.current_user(request),
        "scheme": scheme if scheme in SCHEMES else None,
        "just_saved": request.query_params.get("saved") == "1",
        "notice": None,
        "errors": [],
        "member": member,
        "suffix": suffix,
        "tab": tab,
        "tabs": [(label, f"{BASE}/{key}{suffix}") for key, label in TABS],
        "current": f"{BASE}/{tab}{suffix}",
    }


def _tiers() -> list[tuple[str, str, str]]:
    saved = STATE.get("agents", {})
    return [
        (
            tier,
            saved.get(f"native_{tier.lower()}", native),
            saved.get(f"kiro_{tier.lower()}", kiro),
        )
        for tier, native, kiro in TIERS
    ]


def _model_groups() -> list[dict[str, Any]]:
    configured = {p["title"]: p["state"] != "disabled" for p in map(_provider, PROVIDERS)}
    return [{**g, "usable": configured.get(g["provider"], g["usable"])} for g in MODELS_BY_PROVIDER]


def _settings_context(request: Request, tab: str) -> dict[str, Any]:
    groups = _model_groups()
    context = _common(request, tab)
    context.update(
        title=dict(TABS)[tab],
        general=_sections(GENERAL_SECTIONS, "general"),
        providers=[_provider(p) for p in PROVIDERS],
        agent_sections=_sections(AGENT_SECTIONS, "agents"),
        model_groups=groups,
        native_groups=[g for g in groups if g["backend"] == "native"],
        kiro_groups=[g for g in groups if g["backend"] == "kiro"],
        default_model=STATE.get("agents", {}).get("model", DEFAULT_MODEL),
        tiers=_tiers(),
        plugins=sorted(map(_plugin, PLUGINS), key=lambda p: (not p["enabled"], p["title"].lower())),
        host=HOST_FACTS,
        history=HISTORY,
    )
    return context


def _tab_fields(context: dict[str, Any], tab: str) -> list[tuple[str, list[dict[str, Any]]]]:
    """(id prefix, fields) for every field on a settings tab, in page order."""
    if tab == "providers":
        return [
            group
            for p in context["providers"]
            for group in ((p["id"], p["fields"]), (p["id"] + "-row", p["row"]))
        ]
    sections = context["general" if tab == "general" else "agent_sections"]
    return [
        group
        for s in sections
        for group in ((s["key"], s.get("fields", [])), (s["key"] + "-row", s.get("row", [])))
    ]


def _plugin_fields(p: dict[str, Any]) -> list[tuple[str, list[dict[str, Any]]]]:
    groups = [("set", p["settings"])]
    if p["credential"]["kind"] == "static":
        groups.insert(0, ("cred", p["credential"]["fields"]))
    if p["policy"]:
        groups.append(("scope", p["policy"]["scope"]))
    return groups


# ── Handlers ───────────────────────────────────────────────────────────────────────────


def _is_htmx(request: Request) -> bool:
    return request.headers.get("HX-Request") == "true"


def _not_found() -> HTMLResponse:
    return HTMLResponse("<h1>Not found</h1>", status_code=404)


async def settings_page(request: Request) -> Response:
    """GET /design/mock/settings[/{section}]."""
    tab = request.path_params.get("section")
    if tab is None:
        return RedirectResponse(f"{BASE}/general")
    if tab not in dict(TABS):
        return _not_found()
    return _viewer_response(request, "mock/settings.html", _settings_context(request, tab))


async def settings_save(request: Request) -> Response:
    """POST /design/mock/settings/{section}: save one tab's form.

    htmx swaps the form from the response: 200 with "Saved" in the save bar, or 422
    with the errors (ui/base.html lets htmx swap a 422). Without htmx, success is a
    303 back to the page and an error is the same 422 page.
    """
    tab = request.path_params["section"]
    if tab not in FORM_TABS:
        return _not_found()
    form = await request.form()
    context = _settings_context(request, tab)
    groups = _tab_fields(context, tab)
    errors = _validate_agents(form) if tab == "agents" else {}
    if errors:
        if tab == "agents":
            context["agent_sections"] = [
                {
                    **s,
                    **{
                        part: _with_errors(s[part], form, errors)
                        for part in ("fields", "row")
                        if part in s
                    },
                }
                for s in context["agent_sections"]
            ]
        context["errors"] = _summary(_tab_fields(context, tab), errors)
        return _viewer_response(request, "mock/settings.html", context, status_code=422)
    _store(tab, form, [f for _, fields in groups for f in fields])
    if tab == "agents":
        _store(
            "agents",
            form,
            [_f("model", "", "select")]
            + [_f(f"{b}_{t[0].lower()}", "", "select") for t in TIERS for b in ("native", "kiro")],
        )
    if not _is_htmx(request):
        return RedirectResponse(f"{BASE}/{tab}?saved=1", status_code=303)
    context = _settings_context(request, tab)
    context["just_saved"] = True
    return _viewer_response(request, "mock/settings.html", context)


async def provider_status(request: Request) -> Response:
    """GET /design/mock/settings/providers/{provider_id}/status: the check, run on load."""
    import asyncio

    provider = next((p for p in PROVIDERS if p["id"] == request.path_params["provider_id"]), None)
    if provider is None:
        return _not_found()
    await asyncio.sleep(0.8)  # the provider's check call
    return _viewer_response(request, "mock/_provider_status.html", {"p": _provider(provider)})


async def plugin_page(request: Request) -> Response:
    """GET /design/mock/settings/plugins/{plugin_id}."""
    base = BY_ID.get(request.path_params["plugin_id"])
    if base is None:
        return _not_found()
    context = _common(request, "plugins")
    context["plugin"] = _plugin(base)
    return _viewer_response(request, "mock/plugin.html", context)


async def plugin_save(request: Request) -> Response:
    """POST /design/mock/settings/plugins/{plugin_id}: save the plugin's form."""
    base = BY_ID.get(request.path_params["plugin_id"])
    if base is None:
        return _not_found()
    form = await request.form()
    context = _common(request, "plugins")
    plugin = _plugin(base)
    errors = _validate_plugin(base["id"], form)
    if errors:
        plugin["settings"] = _with_errors(plugin["settings"], form, errors)
        if plugin["credential"]["kind"] == "static":
            plugin["credential"] = {
                **plugin["credential"],
                "fields": _with_errors(plugin["credential"]["fields"], form, errors),
            }
        if plugin["policy"]:
            plugin["policy"] = {
                **plugin["policy"],
                "scope": _with_errors(plugin["policy"]["scope"], form, errors),
                "read": "read" in form,
                "write": ("write" in form) if plugin["policy"]["write"] is not None else None,
            }
        context.update(plugin=plugin, errors=_summary(_plugin_fields(plugin), errors))
        return _viewer_response(request, "mock/plugin.html", context, status_code=422)
    key = f"plugin:{base['id']}"
    fields = [f for _, group in _plugin_fields(plugin) for f in group]
    if plugin["credential"]["kind"] == "oauth" and plugin["credential"].get("client"):
        fields += [_f("client_id", "", "text"), _f("client_secret", "", "secret")]
    if plugin["policy"]:
        fields.append(_f("read", "", "toggle"))
        if plugin["policy"]["write"] is not None:
            fields.append(_f("write", "", "toggle"))
    _store(key, form, fields)
    if any(form.get(f["name"]) for f in fields if f["type"] == "secret"):
        STATE[key]["_credential_saved"] = True
    if not _is_htmx(request):
        return RedirectResponse(f"{BASE}/plugins/{base['id']}?saved=1", status_code=303)
    context["plugin"] = _plugin(base)
    context["just_saved"] = True
    return _viewer_response(request, "mock/plugin.html", context)


async def plugin_enabled(request: Request) -> Response:
    """POST /design/mock/settings/plugins/{plugin_id}/{enable|disable}: a direct action."""
    base = BY_ID.get(request.path_params["plugin_id"])
    action = request.path_params["action"]
    if base is None or action not in ("enable", "disable"):
        return _not_found()
    if action == "enable" and _plugin(base)["missing"]:
        return HTMLResponse("Can't enable yet", status_code=409)
    ENABLED[base["id"]] = action == "enable"
    if action == "disable":
        STATE.get(f"plugin:{base['id']}", {}).pop("_credential_saved", None)
    if not _is_htmx(request):
        return RedirectResponse(f"{BASE}/plugins/{base['id']}", status_code=303)
    context = _common(request, "plugins")
    context["plugin"] = _plugin(base)
    context["notice"] = (
        f"{base['title']} is enabled. New sessions get it; running sessions get its tools "
        "within 5 minutes."
        if action == "enable"
        else f"{base['title']} is disabled and its credential deleted. Its settings are kept."
    )
    return _viewer_response(request, "mock/plugin.html", context)
