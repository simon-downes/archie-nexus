"""Web task pages (tasks_web.py): the Tasks list, New task, the task page and its actions."""

from __future__ import annotations

import re
import tempfile
from pathlib import Path

import pytest
from archie_orchestrator.app import app
from archie_orchestrator.store import db_path, migrate
from archie_orchestrator.tasks import TaskService
from archie_orchestrator.web import VIEWER_CSP
from archie_shared.config import home_dir
from httpx import ASGITransport, AsyncClient

from tests.credential_fakes import TEST_ADMIN_ID
from tests.session_fakes import record

NOW = "2026-12-02T00:10:00+00:00"
HTMX = {"HX-Request": "true"}
CREATOR = "proj-01abc99999"
SCRIPT = "<script>alert(1)</script>"


def _at(second: int) -> str:
    """A time ``second`` seconds into the minute before NOW, within 120 s of it."""
    return f"2026-12-02T00:09:{second:02d}+00:00"


class FakeTracker:
    """Session records by id, as ``SessionTracker.get`` returns them."""

    def __init__(self) -> None:
        self.records = {}

    async def get(self, session_id):
        return self.records.get(session_id)

    def live_ids(self):
        return {sid for sid, session in self.records.items() if not session.ended}

    def has_pending_first_messages(self, session_id):
        return False


@pytest.fixture(autouse=True)
def _workspaces(monkeypatch, per_test_dirs):
    """Workspaces ``proj`` and ``w`` under the default ``workspace_root`` (``~/dev``)."""
    home = Path(tempfile.mkdtemp(prefix="user-", dir=per_test_dirs))
    for name in ("proj", "w"):
        (home / "dev" / name).mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))


@pytest.fixture
def wired(session_logs, monkeypatch):
    """A task service over the test home's archie.db with a fixed clock, on the app."""
    db = db_path(home_dir())
    migrate(db)
    tracker = FakeTracker()
    service = TaskService(db, tracker, now=lambda: NOW)
    monkeypatch.setattr(app.state, "task_service", service, raising=False)
    return service, tracker, session_logs


async def _request(method: str, path: str, **kwargs):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


def _pending(service, title="Fix it", prompt="Fix the build.", **fields) -> int:
    created = service.store.insert(
        title=title, prompt=prompt, workspace="proj", created_at=fields.pop("at", NOW), **fields
    )
    return created.id


def _started(service, tracker, title, status, *, second=0, unseen=False, started_at=None):
    """A task started in its own session; ``status`` None leaves the session with no row."""
    at = started_at or _at(second)
    created = service.store.insert(
        title=title, prompt="p", workspace="proj", created_at=at, approved_at=at
    )
    session_id = f"proj-01abc{created.id:05d}"
    assert service.store.claim(
        created.id,
        session_id=session_id,
        started_at=at,
        expected_updated_at=created.updated_at,
        now=at,
    )
    if status is not None:
        tracker.records[session_id] = record(session_id, status=status, unseen=unseen)
    return created.id, session_id


def _section_titles(html: str) -> list[str]:
    return re.findall(r'<section class="task-section" id="tasks-([a-z]+)"', html)


def _section(html: str, key: str) -> str:
    start = html.index(f'id="tasks-{key}"')
    return html[start : html.index("</section>", start)]


def _input(html: str, name: str) -> str:
    return re.search(rf'<(?:input|select|textarea)\b[^>]*\bname="{re.escape(name)}"[^>]*>', html)[0]


# ---------------------------------------------------------------------------
# The list
# ---------------------------------------------------------------------------


async def test_list_buckets_in_order_with_each_state_in_its_bucket(wired):
    service, tracker, _ = wired
    _pending(service, "pending-old", at=_at(1))
    _pending(service, "pending-new", at=_at(2))
    _pending(service, "queued-one", approved_at=NOW)
    _started(service, tracker, "blocked-one", "blocked", second=10)
    _started(service, tracker, "error-one", "error", second=11)
    _started(service, tracker, "unseen-one", "idle", second=12, unseen=True)
    _started(service, tracker, "lost-one", "idle", started_at="2026-12-01T00:00:00+00:00")
    _started(service, tracker, "working-one", "working", second=20)
    _started(service, tracker, "seen-one", "idle", second=21)
    _started(service, tracker, "starting-one", "starting", second=22)
    _started(service, tracker, "stopping-one", "stopping", second=23)
    _started(service, tracker, "stopped-one", "stopped", second=30)
    _started(service, tracker, "missing-one", None, second=31)

    response = await _request("GET", "/tasks")
    assert response.status_code == 200
    assert response.headers["content-security-policy"] == VIEWER_CSP
    html = response.text
    assert '<a href="/tasks" aria-current="page">Tasks</a>' in html
    assert _section_titles(html) == ["pending", "queued", "attention", "running", "ended"]

    def titles(key):
        return re.findall(
            r'<td class="task-title"><a href="[^"]+">([^<]+)</a>', _section(html, key)
        )

    assert titles("pending") == ["pending-old", "pending-new"]  # oldest first
    assert titles("queued") == ["queued-one"]
    assert titles("attention") == ["unseen-one", "error-one", "blocked-one", "lost-one"]
    assert titles("running") == ["stopping-one", "starting-one", "seen-one", "working-one"]
    assert titles("ended") == ["missing-one", "stopped-one"]  # latest started first


async def test_list_shows_only_the_20_most_recently_started_ended_tasks(wired):
    service, tracker, _ = wired
    for minute in range(22):
        _started(
            service,
            tracker,
            f"ended-{minute}",
            "exited",
            started_at=f"2026-12-01T10:{minute:02d}:00+00:00",
        )
    html = (await _request("GET", "/tasks")).text
    ended = _section(html, "ended")
    assert "ended-21" in ended and "ended-2<" in ended
    assert "ended-1<" not in ended and "ended-0<" not in ended
    assert ended.count('<td class="task-id">') == 20


async def test_list_keeps_every_live_task_however_old_beside_20_ended(wired):
    service, tracker, logs = wired
    _pending(service, "pending-old", at="2026-11-01T00:00:00+00:00")
    _, old = _started(
        service, tracker, "working-old", "working", started_at="2026-11-01T00:00:00+00:00"
    )
    logs.write(old, [logs.user("p")])
    _started(service, tracker, "gone-old", None, started_at="2026-11-01T00:00:01+00:00")
    for minute in range(25):
        _started(
            service,
            tracker,
            f"ended-{minute}",
            "exited",
            started_at=f"2026-12-01T10:{minute:02d}:00+00:00",
        )
    assert len(await service.unended_and_recent(20)) == 22  # read from the table: no more
    html = (await _request("GET", "/tasks")).text
    assert "pending-old" in _section(html, "pending")
    assert "working-old" in _section(html, "running")
    ended = _section(html, "ended")
    assert ended.count('<td class="task-id">') == 20
    assert "ended-24" in ended and "ended-5<" in ended and "ended-4<" not in ended
    assert "gone-old" not in html


async def test_list_rows_show_reply_error_notice_creator_and_link(wired):
    service, tracker, logs = wired
    failed = _pending(service, "failed-one", created_from=CREATOR, created_by=TEST_ADMIN_ID)
    service.store.clear_approval(failed, last_error="no workspace named 'gone'", now=NOW)
    replied, session_id = _started(service, tracker, "replied", "working", second=5)
    logs.write(
        session_id,
        [
            logs.user("p"),
            logs.assistant("first"),
            logs.assistant("x" * 600),
            logs.assistant("a subagent's", scope="tu1", index=0),
        ],
    )
    _started(service, tracker, "lost", "idle", started_at="2026-12-01T00:00:00+00:00")

    html = (await _request("GET", "/tasks")).text
    pending = _section(html, "pending")
    assert "failed to start: no workspace named &#39;gone&#39;" in pending
    assert f'href="/tasks/{failed}"' in pending  # opens its approval card
    assert f'href="/sessions/{CREATOR}"' in pending
    assert re.search(
        r'<td class="task-creator">test-admin\s*<span class="muted">from</span>', pending
    )
    running = _section(html, "running")
    reply = re.search(r'<span class="task-reply">([^<]*)</span>', running)[1]
    assert reply == "x" * 499 + "…"  # the last root reply, trimmed to 500
    attention = _section(html, "attention")
    assert "prompt not delivered; Run again or send it in the session" in attention


async def test_list_empty(wired):
    html = (await _request("GET", "/tasks")).text
    assert "No tasks yet" in html and _section_titles(html) == []
    assert 'href="/tasks/new"' in html


# ---------------------------------------------------------------------------
# New task
# ---------------------------------------------------------------------------


async def test_new_form_has_every_field_and_both_buttons(wired):
    response = await _request("GET", "/tasks/new")
    assert response.status_code == 200
    html = response.text
    for name in ("title", "prompt", "workspace", "backend", "tier", "model"):
        assert _input(html, name)
    assert '<option value="proj">proj</option>' in html
    assert ">Create</button>" in html
    assert 'name="approve" value="1">Create &amp; approve</button>' in html
    assert 'maxlength="80"' in _input(html, "title")


@pytest.mark.parametrize("approve", [False, True])
async def test_create_stores_the_task_and_redirects_to_it(wired, approve):
    service = wired[0]
    form = {
        "title": " Fix it ",
        "prompt": "Line one\r\nLine two ",
        "workspace": "w",
        "backend": "kiro",
        "tier": "deep",
        "model": "",
    }
    if approve:
        form["approve"] = "1"
    response = await _request("POST", "/tasks/new", data=form)
    assert response.status_code == 303
    (task,) = service.store.list()
    assert response.headers["location"] == f"/tasks/{task.id}"
    assert (task.title, task.prompt, task.workspace) == ("Fix it", "Line one\nLine two ", "w")
    assert (task.backend, task.tier, task.model) == ("kiro", "deep", None)
    assert task.created_by == TEST_ADMIN_ID and task.created_from is None
    assert (task.approved_by == TEST_ADMIN_ID) is approve
    assert (task.approved_at is not None) is approve


async def test_create_with_invalid_fields_is_422_with_each_error_and_stores_nothing(wired):
    service = wired[0]
    form = {"title": "x" * 81, "prompt": "   ", "workspace": "w", "tier": "huge"}
    response = await _request("POST", "/tasks/new", data=form)
    assert response.status_code == 422
    html = response.text
    assert "Nothing was saved" in html
    for path in ("title", "prompt", "tier"):
        assert f'href="#field-{path}"' in html
        assert 'aria-invalid="true"' in _input(html, path)
    assert 'value="' + "x" * 81 + '"' in _input(html, "title")  # what was submitted
    assert service.store.list() == []


async def test_create_with_an_unknown_workspace_or_model_is_422(wired):
    service = wired[0]
    base = {"title": "t", "prompt": "p"}
    missing = await _request("POST", "/tasks/new", data={**base, "workspace": "gone"})
    assert missing.status_code == 422
    assert "No workspace named &#39;gone&#39;." in missing.text
    assert '<option value="gone" selected>gone</option>' in missing.text
    model = await _request("POST", "/tasks/new", data={**base, "workspace": "w", "model": "nope"})
    assert model.status_code == 422
    assert 'href="#field-model"' in model.text
    assert service.store.list() == []


# ---------------------------------------------------------------------------
# The approval card
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("untrusted", [False, True])
async def test_approval_card_shows_prompt_settings_creator_and_warning_iff_untrusted(
    wired, untrusted
):
    service = wired[0]
    task_id = _pending(
        service,
        prompt="\nStarts with a newline",
        created_from=CREATOR,
        created_by=TEST_ADMIN_ID,
        untrusted=untrusted,
        tier="light",
    )
    response = await _request("GET", f"/tasks/T-{task_id}")
    assert response.status_code == 200
    html = response.text
    assert "Pending approval" in html
    assert re.search(r"<textarea[^>]*>\n\nStarts with a newline</textarea>", html)
    assert '<option value="light" selected>' in html
    assert f'href="/sessions/{CREATOR}"' in html
    assert ">Save</button>" in html and ">Save &amp; approve</button>" in html
    assert f'action="/tasks/{task_id}/approve"' in html
    assert f'hx-post="/tasks/{task_id}"' in html
    assert ("may carry instructions injected" in html) is untrusted


async def test_approval_card_of_a_queued_task_has_no_approve_button(wired):
    service = wired[0]
    task_id = _pending(service, approved_at=NOW, approved_by=TEST_ADMIN_ID)
    html = (await _request("GET", f"/tasks/{task_id}")).text
    assert "Queued" in html and f'action="/tasks/{task_id}/approve"' not in html
    assert ">Save &amp; approve</button>" in html


def _card(task, **changes) -> dict[str, str]:
    form = {
        "title": task.title,
        "prompt": task.prompt.replace("\n", "\r\n"),  # as a browser sends it
        "workspace": task.workspace,
        "backend": task.backend or "",
        "tier": task.tier or "",
        "model": task.model or "",
    }
    form.update(changes)
    return form


async def test_save_a_change_clears_approval_and_redirects_back_saved(wired):
    service = wired[0]
    task_id = _pending(service, prompt="one\ntwo", approved_at=NOW, approved_by=TEST_ADMIN_ID)
    task = service.store.get(task_id)
    response = await _request("POST", f"/tasks/{task_id}", data=_card(task, prompt="three"))
    assert response.status_code == 303
    assert response.headers["location"] == f"/tasks/{task_id}?saved=1"
    after = service.store.get(task_id)
    assert after.prompt == "three" and after.approved_at is None
    page = await _request("GET", response.headers["location"])
    assert "✓</span> Saved" in page.text


async def test_save_unchanged_keeps_the_approval(wired):
    service = wired[0]
    task_id = _pending(service, prompt="one\ntwo", approved_at=NOW, approved_by=TEST_ADMIN_ID)
    task = service.store.get(task_id)
    response = await _request("POST", f"/tasks/{task_id}", data=_card(task))
    assert response.status_code == 303
    assert service.store.get(task_id) == task


@pytest.mark.parametrize("approve", [False, True])
async def test_save_untouched_keeps_a_stored_crlf_prompt_exactly(wired, approve):
    service = wired[0]
    prompt = "one\r\ntwo\r\n"  # created through the API or by a session
    task_id = _pending(service, prompt=prompt, approved_at=NOW, approved_by=TEST_ADMIN_ID)
    task = service.store.get(task_id)
    form = _card(task, prompt="one\r\ntwo\r\n")  # what the browser sends back
    if approve:
        form["approve"] = "1"
    response = await _request("POST", f"/tasks/{task_id}", data=form)
    assert response.status_code == 303
    assert service.store.get(task_id) == task  # no change: approval and bytes kept


async def test_save_an_edited_crlf_prompt_stores_lf(wired):
    service = wired[0]
    task_id = _pending(service, prompt="one\r\ntwo", approved_at=NOW, approved_by=TEST_ADMIN_ID)
    task = service.store.get(task_id)
    response = await _request("POST", f"/tasks/{task_id}", data=_card(task, prompt="one\r\nthree"))
    assert response.status_code == 303
    after = service.store.get(task_id)
    assert after.prompt == "one\nthree" and after.approved_at is None


async def test_save_and_approve_is_one_action(wired):
    service = wired[0]
    task_id = _pending(service)
    task = service.store.get(task_id)
    form = _card(task, title="Better", approve="1")
    response = await _request("POST", f"/tasks/{task_id}", data=form)
    assert response.status_code == 303
    after = service.store.get(task_id)
    assert after.title == "Better" and after.approved_by == TEST_ADMIN_ID
    assert after.approved_at is not None


async def test_save_with_htmx_answers_the_page_with_saved(wired):
    service = wired[0]
    task_id = _pending(service)
    task = service.store.get(task_id)
    response = await _request(
        "POST", f"/tasks/{task_id}", data=_card(task, title="New"), headers=HTMX
    )
    assert response.status_code == 200
    assert 'id="task-main"' in response.text and "✓</span> Saved" in response.text
    assert service.store.get(task_id).title == "New"


async def test_save_with_invalid_fields_is_422_showing_the_submission(wired):
    service = wired[0]
    task_id = _pending(service, approved_at=NOW, approved_by=TEST_ADMIN_ID)
    task = service.store.get(task_id)
    form = _card(task, title="", prompt="edited", backend="other")
    response = await _request("POST", f"/tasks/{task_id}", data=form, headers=HTMX)
    assert response.status_code == 422
    html = response.text
    assert 'href="#field-title"' in html and 'href="#field-backend"' in html
    assert re.search(r"<textarea[^>]*>edited</textarea>", html)
    assert 'data-dirty="true"' in html
    assert service.store.get(task_id) == task  # nothing saved, still approved


async def test_save_a_started_task_is_409(wired):
    service, tracker, _ = wired
    task_id, _ = _started(service, tracker, "t", "working", second=1)
    task = service.store.get(task_id)
    response = await _request("POST", f"/tasks/{task_id}", data=_card(task, title="x"))
    assert response.status_code == 409
    assert "has already started" in response.text
    assert service.store.get(task_id).title == "t"


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------


async def test_approve_approves_and_redirects_to_the_task(wired):
    service = wired[0]
    woken = []
    service.on_approved = lambda: woken.append(True)
    task_id = _pending(service)
    response = await _request("POST", f"/tasks/t-{task_id}/approve")
    assert response.status_code == 303
    assert response.headers["location"] == f"/tasks/{task_id}"
    assert service.store.get(task_id).approved_by == TEST_ADMIN_ID
    assert woken == [True]


async def test_approve_a_started_task_is_409_on_its_page(wired):
    service, tracker, _ = wired
    task_id, _ = _started(service, tracker, "t", "working", second=1)
    response = await _request("POST", f"/tasks/{task_id}/approve")
    assert response.status_code == 409
    assert 'role="alert"' in response.text and "has already started" in response.text


async def test_run_again_creates_an_approved_copy_and_redirects_to_it(wired):
    service, tracker, _ = wired
    task_id, _ = _started(service, tracker, "Again", "stopped", second=1)
    response = await _request("POST", f"/tasks/{task_id}/run-again")
    assert response.status_code == 303
    copy = max(service.store.list(), key=lambda task: task.id)
    assert copy.id != task_id
    assert response.headers["location"] == f"/tasks/{copy.id}"
    assert (copy.title, copy.prompt, copy.session_id) == ("Again", "p", None)
    assert copy.approved_by == TEST_ADMIN_ID


@pytest.mark.parametrize("status", [None, "stopped"])
async def test_delete_an_unstarted_or_ended_task_goes_at_once(wired, status):
    service, tracker, _ = wired
    if status is None:
        task_id = _pending(service)
    else:
        task_id, _ = _started(service, tracker, "t", status, second=1)
    page = (await _request("GET", f"/tasks/{task_id}")).text
    assert f'action="/tasks/{task_id}/delete"' in page and 'id="delete-task"' not in page
    response = await _request("POST", f"/tasks/{task_id}/delete")
    assert response.status_code == 303 and response.headers["location"] == "/tasks"
    assert service.store.get(task_id) is None


async def test_delete_a_task_whose_session_is_live_asks_first(wired):
    service, tracker, _ = wired
    task_id, session_id = _started(service, tracker, "t", "working", second=1)
    page = (await _request("GET", f"/tasks/{task_id}")).text
    dialog = page[page.index('<dialog id="delete-task"') :]
    assert f'action="/tasks/{task_id}/delete"' in dialog
    assert 'name="confirm" value="1"' in dialog and "keeps running" in dialog

    asked = await _request("POST", f"/tasks/{task_id}/delete")
    assert asked.status_code == 200
    assert "keeps running" in asked.text and f'href="/sessions/{session_id}"' in asked.text
    assert service.store.get(task_id) is not None  # not yet

    confirmed = await _request("POST", f"/tasks/{task_id}/delete", data={"confirm": "1"})
    assert confirmed.status_code == 303 and confirmed.headers["location"] == "/tasks"
    assert service.store.get(task_id) is None
    assert session_id in tracker.records  # the session is untouched


@pytest.mark.parametrize("path", ["/tasks/999", "/tasks/nope"])
@pytest.mark.parametrize("method", ["GET", "POST"])
async def test_unknown_task_is_a_404_page(wired, path, method):
    response = await _request(method, path, data={"title": "t"} if method == "POST" else None)
    assert response.status_code == 404 and "Task not found" in response.text
    for action in ("approve", "run-again", "delete"):
        assert (await _request("POST", f"{path}/{action}")).status_code == 404


# ---------------------------------------------------------------------------
# A started task
# ---------------------------------------------------------------------------


async def test_started_task_page_shows_facts_full_reply_and_session_link(wired):
    service, tracker, logs = wired
    task_id, session_id = _started(service, tracker, "t", "idle", second=1, unseen=True)
    logs.write(session_id, [logs.user("p"), logs.assistant("**Done.** " + "y" * 600)])
    html = (await _request("GET", f"/tasks/{task_id}")).text
    assert "Finished, unseen" in html
    assert f'href="/sessions/{session_id}"' in html
    assert "<strong>Done.</strong> " + "y" * 600 in html  # the whole reply, rendered
    assert "data-save-form" not in html  # no approval card once started
    assert f'action="/tasks/{task_id}/run-again"' in html


async def test_undelivered_task_page_says_so(wired):
    service, tracker, _ = wired
    task_id, _ = _started(service, tracker, "t", "idle", started_at="2026-12-01T00:00:00+00:00")
    html = (await _request("GET", f"/tasks/{task_id}")).text
    assert "Prompt not delivered; Run again or send it in the session." in html


# ---------------------------------------------------------------------------
# Escaping
# ---------------------------------------------------------------------------


async def test_task_text_is_escaped_everywhere(wired):
    service, tracker, logs = wired
    pending = _pending(service, title=f"T {SCRIPT}", prompt=f"Do {SCRIPT}")
    service.store.clear_approval(pending, last_error=f"bad {SCRIPT}", now=NOW)
    started, session_id = _started(service, tracker, f"S {SCRIPT}", "working", second=1)
    logs.write(session_id, [logs.user("p"), logs.assistant(f"Reply {SCRIPT}")])
    pages = [
        await _request("GET", "/tasks"),
        await _request("GET", f"/tasks/{pending}"),
        await _request("GET", f"/tasks/{started}"),
    ]
    for page in pages:
        assert page.status_code == 200
        assert SCRIPT not in page.text
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page.text
