"""Web task pages: the board, every task, one task, Start, Resume and Delete (plan 131 M7)."""

from __future__ import annotations

import re
import sqlite3

import pytest
from archie_orchestrator import access, agent_api
from archie_orchestrator.app import app
from archie_orchestrator.users import User
from archie_orchestrator.web import VIEWER_CSP
from starlette.testclient import TestClient

from tests.session_fakes import record, serve

LIVE = "proj-01live00001"
GONE = "gone-01k0000001"


@pytest.fixture
def service():
    with serve(app, {LIVE: None}):
        yield agent_api.task_service(app)
    if hasattr(app.state, "task_service"):
        del app.state.task_service


def _task(service, n: int, *, status: str = "pending", **fields):
    values = {
        "title": f"Task {n}",
        "skill": "build",
        "request": f"do {n}",
        "brief": f"## Ask {n}\n\nBrief for {n}",
        "created_at": f"2026-07-01T10:00:{n:02d}+00:00",
        "updated_at": f"2026-07-01T10:00:{n:02d}+00:00",
    }
    values.update(fields)
    return service.store.create(status=status, **values)


def _get(path: str, **kwargs):
    return TestClient(app).get(path, **kwargs)


def _post(path: str, data: dict | None = None, **kwargs):
    return TestClient(app).post(path, data=data or {}, follow_redirects=False, **kwargs)


ROW = re.compile(r'<td class="task-id"><a class="mono" href="/tasks/(\d+)"')
CARD = re.compile(r'<article class="task-card" aria-labelledby="task-(\d+)-title"')


def _rows(html: str) -> list[int]:
    return [int(n) for n in ROW.findall(html)]


def _section(html: str, key: str) -> str:
    """The board section whose heading id is ``tasks-<key>``."""
    start = html.index(f'<h2 id="tasks-{key}">')
    end = html.find('<section class="task-section"', start)
    return html[start : end if end != -1 else len(html)]


# --- board ------------------------------------------------------------------


def test_the_board_shows_each_section_in_order(service):
    p1 = _task(service, 1)
    p2 = _task(service, 2)
    stalled = _task(service, 3, status="in_progress", session_id=GONE)
    live = _task(service, 4, status="in_progress", session_id=LIVE)
    r1 = _task(service, 5, status="ready")
    r2 = _task(service, 6, status="ready")
    old_done = _task(service, 7, status="done", updated_at="2026-07-03T00:00:00+00:00")
    new_done = _task(service, 8, status="done", updated_at="2026-07-02T00:00:00+00:00")

    reply = _get("/tasks")

    html = reply.text
    assert reply.status_code == 200
    assert reply.headers["content-security-policy"] == VIEWER_CSP
    headings = re.findall(r'<h2 id="tasks-([a-z-]+)">', html)
    assert headings == ["pending", "stalled", "in-progress", "ready", "done"]
    pending = _section(html, "pending")
    assert [int(n) for n in CARD.findall(pending)] == [p1.id, p2.id]  # oldest first
    assert "<h2>Ask 1</h2>" in pending and "Brief for 2</p>" in pending  # Briefs rendered
    for item in (p1, p2):
        assert f'action="/tasks/{item.id}/start"' in pending
        assert f'action="/tasks/{item.id}/delete"' in pending
    stalled_html = _section(html, "stalled")
    assert _rows(stalled_html) == [stalled.id]
    assert f'action="/tasks/{stalled.id}/resume"' in stalled_html
    assert f'action="/tasks/{stalled.id}/delete"' in stalled_html
    working = _section(html, "in-progress")
    assert _rows(working) == [live.id]
    assert f'href="/sessions/{LIVE}"' in working
    assert _rows(_section(html, "ready")) == [r1.id, r2.id]  # start order: oldest first
    assert _rows(_section(html, "done")) == [old_done.id, new_done.id]  # latest to end first
    assert 'href="/tasks/all"' in html


def test_the_board_shows_only_the_last_twenty_done(service):
    ids = [
        _task(service, n, status="done", updated_at=f"2026-07-02T00:00:{n:02d}+00:00").id
        for n in range(25)
    ]
    assert _rows(_section(_get("/tasks").text, "done")) == ids[::-1][:20]


def test_an_empty_board_says_so_and_has_no_stalled_section(service):
    html = _get("/tasks").text
    assert "No pending tasks" in html and "No task in progress" in html
    assert "No task waiting to start" in html and "No task done yet" in html
    assert 'id="tasks-stalled"' not in html


def test_a_task_being_started_is_not_stalled(service):
    claimed = _task(service, 1, status="in_progress")
    service.starting.add(claimed.id)
    html = _get("/tasks").text
    assert 'id="tasks-stalled"' not in html
    assert _rows(_section(html, "in-progress")) == [claimed.id]


def test_a_store_failure_is_a_500_page(service, monkeypatch):
    def broken(**kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(service.store, "list", broken)
    reply = _get("/tasks")
    assert reply.status_code == 500
    assert "The task store is unavailable" in reply.text and "disk I/O" not in reply.text


# --- every task ---------------------------------------------------------------


def test_all_tasks_are_newest_first_fifty_a_page(service):
    ids = [_task(service, n).id for n in range(55)]
    first = _get("/tasks/all")
    second = _get("/tasks/all?page=2")
    assert first.status_code == 200
    assert _rows(first.text) == ids[::-1][:50]
    assert _rows(second.text) == ids[::-1][50:]
    assert 'href="/tasks/all?page=2" rel="next"' in first.text and 'rel="prev"' not in first.text
    assert 'href="/tasks/all" rel="prev"' in second.text and 'rel="next"' not in second.text


def test_all_tasks_filter_by_status_including_stalled(service):
    pending = _task(service, 1)
    ready = _task(service, 2, status="ready")
    live = _task(service, 3, status="in_progress", session_id=LIVE)
    stalled = _task(service, 4, status="in_progress", session_id=GONE)
    done = _task(service, 5, status="done")

    def ids(query: str) -> list[int]:
        reply = _get(f"/tasks/all?{query}")
        assert reply.status_code == 200, reply.text
        return _rows(reply.text)

    assert ids("status=pending") == [pending.id]
    assert ids("status=ready") == [ready.id]
    assert ids("status=in_progress") == [live.id]
    assert ids("status=stalled") == [stalled.id]
    assert ids("status=done") == [done.id]
    everything = [done.id, stalled.id, live.id, ready.id, pending.id]
    assert ids("status=all") == everything and ids("") == everything
    html = _get("/tasks/all?status=stalled").text
    assert '<option value="stalled" selected>' in html and "Stalled</span>" in html


def test_the_stalled_filter_pages_too(service):
    ids = [_task(service, n, status="in_progress", session_id=GONE).id for n in range(51)]
    first = _get("/tasks/all?status=stalled")
    second = _get("/tasks/all?status=stalled&page=2")
    assert _rows(first.text) == ids[::-1][:50]
    assert 'href="/tasks/all?status=stalled&amp;page=2" rel="next"' in first.text
    assert _rows(second.text) == ids[:1]


@pytest.mark.parametrize("query", ["page=abc", "page=0", "page=-1", "page=" + "9" * 40])
def test_a_bad_page_is_400(service, query):
    reply = _get(f"/tasks/all?{query}")
    assert reply.status_code == 400
    assert "The page must be a whole number from 1" in reply.text


def test_an_unknown_status_is_400_and_escaped(service):
    reply = _get("/tasks/all", params={"status": "<b>x</b>"})
    assert reply.status_code == 400
    assert "Unknown status" in reply.text and "<b>x</b>" not in reply.text


def test_an_htmx_request_gets_only_the_results_fragment(service):
    item = _task(service, 1)
    hx = {"HX-Request": "true"}
    partial = _get("/tasks/all", headers=hx)
    restore = _get("/tasks/all", headers={**hx, "HX-History-Restore-Request": "true"})
    assert partial.text.lstrip().startswith('<section id="results"')
    assert "<html" not in partial.text and _rows(partial.text) == [item.id]
    assert "<html" in restore.text
    assert partial.headers["vary"] == "HX-Request, HX-History-Restore-Request"


def test_all_tasks_with_none_shows_an_empty_state(service):
    assert "No tasks yet" in _get("/tasks/all").text
    assert "No tasks match" in _get("/tasks/all?status=done").text


# --- one task -----------------------------------------------------------------


def test_the_task_page_shows_facts_request_and_artefacts(service):
    item = _task(
        service,
        1,
        status="in_progress",
        session_id=LIVE,
        sources=["github:org/repo#12"],
        workspace="proj",
        backend="kiro",
        model="kiro/claude",
        plan="1. one\n2. two",
        review="*fine*",
    )
    reply = _get(f"/tasks/{item.id}")
    html = reply.text
    assert reply.status_code == 200
    assert reply.headers["content-security-policy"] == VIEWER_CSP
    assert f'<span class="mono">T-{item.id}</span> Task 1' in html
    assert "In progress</span>" in html
    for fact in ("build", "github:org/repo#12", "proj", "kiro", "kiro/claude"):
        assert fact in html
    assert f'href="/sessions/{LIVE}"' in html
    assert "2026-07-01 10:00:01 UTC" in html
    assert '<pre class="task-request">do 1</pre>' in html
    assert "<h2>Ask 1</h2>" in html and "<ol>" in html and "<em>fine</em>" in html
    for heading in ("Request", "Brief", "Plan", "Review"):
        assert f'id="task-{heading.lower()}">{heading}</h2>' in html
    assert 'id="task-result"' not in html  # empty sections are left out
    # A live task offers Delete only.
    assert f'action="/tasks/{item.id}/delete"' in html
    assert "/start" not in html and "/resume" not in html


@pytest.mark.parametrize(
    ("status", "bound_to", "offered"),
    [
        ("pending", None, "start"),
        ("ready", None, None),
        ("in_progress", GONE, "resume"),
        ("done", LIVE, None),
    ],
)
def test_each_status_offers_its_actions_and_always_delete(service, status, bound_to, offered):
    item = _task(service, 1, status=status, session_id=bound_to)
    html = _get(f"/tasks/{item.id}").text
    assert f'action="/tasks/{item.id}/delete"' in html
    for action in ("start", "resume"):
        assert (f'action="/tasks/{item.id}/{action}"' in html) == (action == offered)
    if status == "in_progress":
        assert "Stalled</span>" in html and "No session is working on this task" in html


def test_task_text_is_escaped_and_markdown_html_is_not_run(service):
    item = _task(
        service,
        1,
        title="Hostile <script>alert(1)</script>",
        request="<script>alert(2)</script> & <img src=x onerror=alert(3)>",
        brief="## Goal\n\nDo **this** <script>alert(4)</script>",
        plan="<iframe src=//evil></iframe>",
        result="[link](javascript:alert(5))",
        sources=["<b>src</b>"],
        status="done",
    )
    pages = [
        _get(f"/tasks/{item.id}").text,
        _get("/tasks").text,
        _get("/tasks/all").text,
    ]
    _task(service, 2, title="<script>alert(6)</script>", brief="<script>alert(7)</script>")
    pages.append(_get("/tasks").text)
    for html in pages:
        assert "<script>alert" not in html
        assert "<iframe" not in html and "<img src=x" not in html and "<b>src" not in html
        assert 'href="javascript:' not in html
    detail = pages[0]
    assert "Hostile &lt;script&gt;alert(1)&lt;/script&gt;" in detail
    assert "&lt;script&gt;alert(2)&lt;/script&gt; &amp; &lt;img" in detail
    assert "<strong>this</strong>" in detail and "&lt;script&gt;alert(4)" in detail
    assert "&lt;script&gt;alert(7)" in pages[3]


@pytest.mark.parametrize(
    "path",
    [
        "/tasks/999",
        "/tasks/abc",
        "/tasks/0",
        "/tasks/-1",
        "/tasks/T-%C2%B2",
        "/tasks/%C2%B2",
        "/tasks/" + "1" * 20,
    ],
)
def test_an_unknown_or_non_numeric_task_is_a_404_page(service, path):
    _task(service, 1)
    reply = _get(path)
    assert reply.status_code == 404
    assert "Task not found" in reply.text


def test_a_t_id_opens_the_task(service):
    item = _task(service, 1)
    assert _get(f"/tasks/T-{item.id}").status_code == 200


def test_actions_on_an_unknown_task_are_404(service):
    for action in ("start", "resume", "delete"):
        assert _post(f"/tasks/999/{action}").status_code == 404
        assert _post(f"/tasks/abc/{action}").status_code == 404
    assert _post("/tasks/" + "9" * 30 + "/delete").status_code == 404
    assert _post("/tasks/T-%C2%B2/start").status_code == 404


def test_every_task_page_marks_tasks_in_the_nav(service):
    item = _task(service, 1, status="in_progress", session_id=GONE)
    pages = ["/tasks", "/tasks/all", f"/tasks/{item.id}", "/tasks/999", "/tasks/all?page=x"]
    for path in pages:
        html = _get(path).text
        assert '<li><a href="/tasks" aria-current="page">Tasks</a></li>' in html, path
    html = _post(f"/tasks/{item.id}/delete").text
    assert '<li><a href="/tasks" aria-current="page">Tasks</a></li>' in html


# --- Start and Resume ---------------------------------------------------------


def test_start_makes_a_pending_task_ready_and_redirects_to_it(service):
    woken = []
    service.on_ready = lambda: woken.append(True)
    item = _task(service, 1)
    reply = _post(f"/tasks/{item.id}/start")
    assert reply.status_code == 303 and reply.headers["location"] == f"/tasks/{item.id}"
    assert service.store.get(item.id).status == "ready" and woken == [True]


def test_start_of_a_task_that_is_not_pending_shows_the_conflict(service):
    item = _task(service, 1, status="done")
    reply = _post(f"/tasks/{item.id}/start")
    assert reply.status_code == 409
    assert f"T-{item.id} is not pending (done)" in reply.text and 'role="alert"' in reply.text
    assert service.store.get(item.id).status == "done"


def test_resume_starts_a_session_and_redirects_to_the_task(service, monkeypatch):
    tracker = service.tracker
    seen = []

    async def create(workspace, **kwargs):
        seen.append(workspace)
        made = record("proj-01knew00001", status="starting")
        tracker._records[made.session_id] = made
        return made

    monkeypatch.setattr(tracker, "create", create)
    item = _task(service, 1, status="in_progress", session_id=GONE, workspace="proj")
    reply = _post(f"/tasks/{item.id}/resume")
    assert reply.status_code == 303 and reply.headers["location"] == f"/tasks/{item.id}"
    assert seen == ["proj"]
    assert service.store.get(item.id).session_id == "proj-01knew00001"


def test_a_failed_resume_shows_a_502_on_the_task_page(service, monkeypatch):
    async def refuse(workspace, **kwargs):
        raise RuntimeError("image missing")

    monkeypatch.setattr(service.tracker, "create", refuse)
    item = _task(service, 1, status="in_progress", session_id=GONE, workspace="proj")
    reply = _post(f"/tasks/{item.id}/resume")
    assert reply.status_code == 502
    assert f"T-{item.id} not resumed: image missing" in reply.text
    assert f'<span class="mono">T-{item.id}</span>' in reply.text  # the task's page
    assert service.store.get(item.id).session_id == GONE


def test_resume_of_a_live_task_is_409(service):
    item = _task(service, 1, status="in_progress", session_id=LIVE)
    reply = _post(f"/tasks/{item.id}/resume")
    assert reply.status_code == 409
    assert f"is being worked in session {LIVE}" in reply.text


# --- Delete -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "bound_to"), [("pending", None), ("ready", None), ("done", LIVE)]
)
def test_delete_removes_other_statuses_in_one_click(service, status, bound_to):
    item = _task(service, 1, status=status, session_id=bound_to)
    reply = _post(f"/tasks/{item.id}/delete")
    assert reply.status_code == 303 and reply.headers["location"] == "/tasks"
    assert service.store.get(item.id) is None
    assert service.tracker.runtime.stops == []


def test_deleting_a_live_task_asks_first_then_stops_its_session(service):
    item = _task(
        service, 1, status="in_progress", session_id=LIVE, sources=["github:o/r#1", "jira:AB-2"]
    )

    asked = _post(f"/tasks/{item.id}/delete")

    assert asked.status_code == 200
    html = asked.text
    assert f"Delete T-{item.id}?" in html
    assert f'Session <a class="mono" href="/sessions/{LIVE}">{LIVE}</a> is working' in html
    assert "stops that session first" in html
    assert 'The Brief comment on <span class="mono">github:o/r#1</span>' in html
    assert 'The Brief comment on <span class="mono">jira:AB-2</span>' in html
    assert f"task/{item.id}-" in html and "pull request" in html
    assert re.search(
        rf'<form[^>]*action="/tasks/{item.id}/delete">\s*<input type="hidden" name="confirm" value="1">',
        html,
    )
    assert service.store.get(item.id) is not None  # nothing deleted yet
    assert service.tracker.runtime.stops == []

    done = _post(f"/tasks/{item.id}/delete", {"confirm": "1"})

    assert done.status_code == 303 and done.headers["location"] == "/tasks"
    assert service.store.get(item.id) is None
    assert service.tracker.runtime.stops == [LIVE]
    assert service.tracker.live(LIVE) is None


def test_deleting_a_stalled_task_asks_first_without_a_session_to_stop(service):
    item = _task(service, 1, status="in_progress", session_id=GONE)
    asked = _post(f"/tasks/{item.id}/delete", {"confirm": "0"})
    assert asked.status_code == 200 and f"Delete T-{item.id}?" in asked.text
    assert "stops that session" not in asked.text and "Brief comment" not in asked.text
    assert service.store.get(item.id) is not None
    done = _post(f"/tasks/{item.id}/delete", {"confirm": "1"})
    assert done.status_code == 303 and service.store.get(item.id) is None
    assert service.tracker.runtime.stops == []


def test_a_failed_stop_keeps_the_task_and_shows_why(service):
    service.tracker.runtime.stop_error = RuntimeError("docker hung")
    item = _task(service, 1, status="in_progress", session_id=LIVE)
    reply = _post(f"/tasks/{item.id}/delete", {"confirm": "1"})
    assert reply.status_code == 502
    assert "can&#39;t be stopped: docker hung" in reply.text and 'role="alert"' in reply.text
    assert service.store.get(item.id) is not None


# --- access -------------------------------------------------------------------


MEMBER = User(
    user_id="member-1",
    username="member",
    password_hash="",
    totp_secret=None,
    role="MEMBER",
    state="ACTIVE",
    created_at="2026-01-01T00:00:00+00:00",
)


def _as(monkeypatch, user: User | None, login_via: str = "bearer") -> None:
    async def _resolve_user(scope, policy):
        scope.setdefault("state", {})["login_via"] = login_via
        return user

    monkeypatch.setattr(access, "resolve_user", _resolve_user)


def test_without_login_pages_go_to_login_and_actions_change_nothing(service, monkeypatch):
    item = _task(service, 1)
    _as(monkeypatch, None)
    for path in ("/tasks", "/tasks/all", f"/tasks/{item.id}"):
        reply = _get(path, follow_redirects=False)
        assert reply.status_code == 303, path
        assert reply.headers["location"].startswith("/login")
    for action in ("start", "delete"):
        reply = _post(f"/tasks/{item.id}/{action}", headers={"Origin": "http://testserver"})
        assert reply.status_code in (303, 401), action
        assert reply.headers.get("location", "/login").startswith("/login")
    assert service.store.get(item.id).status == "pending"


def test_any_logged_in_member_may_act_with_a_browser_origin(service, monkeypatch):
    item = _task(service, 1)
    _as(monkeypatch, MEMBER, login_via="cookie")
    assert _get("/tasks").status_code == 200
    assert _post(f"/tasks/{item.id}/start").status_code == 403  # no Origin: refused
    assert service.store.get(item.id).status == "pending"
    reply = _post(f"/tasks/{item.id}/start", headers={"Origin": "http://testserver"})
    assert reply.status_code == 303
    assert service.store.get(item.id).status == "ready"
