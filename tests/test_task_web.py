"""The web task pages: the board, every task, one task, Resume and Cancel (plan 130 M5)."""

import re
import sqlite3
from contextlib import contextmanager

import pytest
from archie_orchestrator.app import app
from archie_orchestrator.tasks import TaskService
from archie_orchestrator.web import VIEWER_CSP
from httpx import ASGITransport, AsyncClient

from tests.session_fakes import FakeRuntime, record, serve


def _item(title: str, **fields) -> dict:
    return {"title": title, "request": f"do {title}", "brief": f"## Ask\n{title}", **fields}


@contextmanager
def _service():
    with serve(app, runtime=FakeRuntime()) as tracker:
        service = TaskService(tracker.store.db, tracker=tracker)
        app.state.task_service = service
        try:
            yield service
        finally:
            del app.state.task_service


async def _get(path: str, headers: dict | None = None):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        return await http.get(path, headers=headers or {})


async def _post(path: str, data: dict | None = None):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        return await http.post(path, data=data or {}, follow_redirects=False)


def _set(service: TaskService, task_id: int, status: str, at: str, **fields) -> None:
    service.store.update(task_id, status=status, updated_at=at, **fields)


ROW = re.compile(r'<td class="task-id"><a class="mono" href="/tasks/(\d+)"')


def _row_ids(html: str) -> list[int]:
    return [int(n) for n in ROW.findall(html)]


def _section(html: str, heading: str) -> str:
    """The board section under ``heading`` (up to the next section)."""
    start = html.index(f">{heading} <span")
    end = html.find('<section class="task-section"', start)
    return html[start : end if end != -1 else len(html)]


# ---------------------------------------------------------------------------
# Board
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_board_lists_its_sections_in_order_with_each_task_in_its_own():
    with _service() as service:
        ids = {n: service.submit(_item(n)).id for n in ("p1", "b1", "r1", "p2", "d1", "c1")}
        _set(service, ids["b1"], "blocked", "2026-12-01T00:00:00+00:00", status_reason="Which db?")
        _set(service, ids["r1"], "in_progress", "2026-12-01T00:00:00+00:00")
        _set(service, ids["d1"], "done", "2026-12-02T00:00:00+00:00")
        _set(service, ids["c1"], "cancelled", "2026-12-03T00:00:00+00:00")
        reply = await _get("/tasks")
    html = reply.text
    assert reply.status_code == 200
    assert reply.headers["content-security-policy"] == VIEWER_CSP
    headings = re.findall(r'<h2 id="tasks-[a-z-]+">([A-Za-z ]+?) <span', html)
    assert headings == ["Blocked", "In progress", "Pending", "Recent"]
    assert _row_ids(_section(html, "Blocked")) == [ids["b1"]]
    assert _row_ids(_section(html, "In progress")) == [ids["r1"]]
    assert _row_ids(_section(html, "Pending")) == [ids["p1"], ids["p2"]]  # start order
    assert _row_ids(_section(html, "Recent")) == [ids["c1"], ids["d1"]]  # latest ended first
    assert '<meta http-equiv="refresh" content="5">' in html
    assert 'href="/tasks/all"' in html and "Older tasks" in html


@pytest.mark.asyncio
async def test_the_board_shows_why_a_task_is_blocked_and_what_a_chain_member_follows():
    with _service() as service:
        first = service.submit(_item("first"))
        second = service.submit(_item("second"))
        service.store.update(second.id, after_id=first.id)
        asked = service.submit(_item("asked"))
        reason = "Which <database> should I use?"
        _set(service, asked.id, "blocked", "2026-12-01T00:00:00+00:00", status_reason=reason)
        html = (await _get("/tasks")).text
    assert f'after <a href="/tasks/{first.id}">T-{first.id}</a>' in html
    assert "Which &lt;database&gt; should I use?" in _section(html, "Blocked")
    assert "Which <database>" not in html


@pytest.mark.asyncio
async def test_an_empty_board_shows_empty_states_and_the_older_tasks_link():
    with _service():
        reply = await _get("/tasks")
    assert reply.status_code == 200
    assert reply.text.count('class="empty"') == 4
    assert 'href="/tasks/all"' in reply.text


@pytest.mark.asyncio
async def test_a_store_failure_is_a_500_page_not_a_traceback():
    with _service() as service:

        def broken():
            raise sqlite3.OperationalError("disk I/O error")

        service.board = broken
        reply = await _get("/tasks")
    assert reply.status_code == 500
    assert "The task store is unavailable" in reply.text
    assert "disk I/O" not in reply.text


# ---------------------------------------------------------------------------
# Every task
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_all_tasks_are_listed_newest_first_and_paged_by_fifty():
    with _service() as service:
        ids = [service.submit(_item(f"t{n}")).id for n in range(55)]
        first = await _get("/tasks/all")
        second = await _get("/tasks/all?page=2")
    assert first.status_code == 200
    assert _row_ids(first.text) == ids[::-1][:50]
    assert _row_ids(second.text) == ids[::-1][50:]
    assert 'href="/tasks/all?page=2" rel="next"' in first.text
    assert 'rel="prev"' not in first.text
    assert 'href="/tasks/all" rel="prev"' in second.text
    assert 'rel="next"' not in second.text


@pytest.mark.asyncio
async def test_paging_links_keep_the_filters():
    with _service() as service:
        for n in range(51):
            service.submit(_item(f"t{n}"))
        reply = await _get("/tasks/all?status=pending&q=t")
    assert 'href="/tasks/all?status=pending&amp;q=t&amp;page=2" rel="next"' in reply.text


@pytest.mark.asyncio
async def test_all_tasks_filter_by_status_and_search_text():
    with _service() as service:
        alpha = service.submit(_item("alpha fix"))
        beta = service.submit(_item("beta fix"))
        gamma = service.submit(_item("gamma alpha"))
        _set(service, beta.id, "done", "2026-12-01T00:00:00+00:00")
        by_status = await _get("/tasks/all?status=done")
        by_text = await _get("/tasks/all?q=alpha")
        both = await _get("/tasks/all?status=pending&q=alpha")
        none = await _get("/tasks/all?q=zzzz")
    assert _row_ids(by_status.text) == [beta.id]
    assert _row_ids(by_text.text) == [gamma.id, alpha.id]
    assert _row_ids(both.text) == [gamma.id, alpha.id]
    assert _row_ids(none.text) == [] and "No tasks match" in none.text
    assert 'value="alpha"' in by_text.text
    assert '<option value="done" selected>' in by_status.text


@pytest.mark.asyncio
async def test_all_tasks_with_nothing_submitted_shows_an_empty_state():
    with _service():
        reply = await _get("/tasks/all")
    assert reply.status_code == 200 and "No tasks yet" in reply.text


@pytest.mark.asyncio
async def test_an_htmx_request_gets_only_the_results_fragment():
    with _service() as service:
        task = service.submit(_item("alpha"))
        hx = {"HX-Request": "true"}
        partial = await _get("/tasks/all?q=alpha", hx)
        restore = await _get("/tasks/all?q=alpha", {**hx, "HX-History-Restore-Request": "true"})
        full = await _get("/tasks/all?q=alpha")
    assert partial.text.lstrip().startswith('<section id="results"')
    assert "<html" not in partial.text and _row_ids(partial.text) == [task.id]
    assert "<html" in restore.text and "<html" in full.text
    for reply in (partial, restore, full):
        assert reply.headers["vary"] == "HX-Request, HX-History-Restore-Request"


@pytest.mark.asyncio
async def test_a_bad_status_or_page_shows_a_notice_instead_of_failing():
    with _service() as service:
        task = service.submit(_item("alpha"))
        status = await _get("/tasks/all?status=exploded")
        page = await _get("/tasks/all?page=abc")
        zero = await _get("/tasks/all?page=0")
        huge = await _get("/tasks/all?page=" + "9" * 40)
    assert status.status_code == 200 and "Unknown status" in status.text
    assert _row_ids(status.text) == [task.id]
    for reply in (page, zero, huge):
        assert reply.status_code == 200
        assert "The page must be a whole number from 1" in reply.text
        assert _row_ids(reply.text) == [task.id]


# ---------------------------------------------------------------------------
# One task
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_pending_task_with_no_session_shows_its_brief():
    with _service() as service:
        task = service.submit(_item("Write docs", workspace="proj", source="cli"))
        reply = await _get(f"/tasks/{task.id}")
    html = reply.text
    assert reply.status_code == 200
    assert reply.headers["content-security-policy"] == VIEWER_CSP
    assert f'<span class="mono">T-{task.id}</span> Write docs' in html
    assert "Pending</span>" in html
    assert "<h2>Ask</h2>" in html and "Write docs</p>" in html  # the Brief, as Markdown
    assert "No session yet" in html
    assert "proj" in html and "cli" in html
    assert "Cancel task" in html and "Resume task" not in html


@pytest.mark.asyncio
async def test_the_task_shows_its_sessions_newest_first_and_its_predecessor():
    with _service() as service:
        before = service.submit(_item("before"))
        task = service.submit(_item("main"))
        service.store.update(task.id, after_id=before.id)
        for sid, started in (
            ("proj-01old0000aa", "2026-01-01T00:00:00+00:00"),
            ("proj-01new0000bb", "2026-03-01T00:00:00+00:00"),
            ("proj-01mid0000cc", "2026-02-01T00:00:00+00:00"),
        ):
            service.tracker.store.save(record(sid, started_at=started))
            service.store.set_session_task(sid, task.id)
        html = (await _get(f"/tasks/{task.id}")).text
    links = re.findall(r'href="/sessions/([^"]+)"', html)
    assert links == ["proj-01new0000bb", "proj-01mid0000cc", "proj-01old0000aa"]
    assert f'href="/tasks/{before.id}">T-{before.id}</a>' in html


@pytest.mark.asyncio
async def test_every_text_section_is_rendered_as_markdown_with_raw_html_escaped():
    with _service() as service:
        task = service.submit(
            {
                "title": "Hostile <b>title</b>",
                "request": "<img src=x onerror=alert(1)> & more",
                "brief": "## Goal\n\nDo **this** <script>alert(1)</script>",
            }
        )
        service.store.update(
            task.id,
            plan="1. one\n2. two",
            journal="### Note\n\n<iframe src=//evil></iframe>",
            review="*fine*",
            result="[link](javascript:alert(1)) and `code`",
        )
        html = (await _get(f"/tasks/{task.id}")).text
    assert "<h2>Goal</h2>" in html and "<strong>this</strong>" in html
    assert "<ol>" in html and "<em>fine</em>" in html and "<code>code</code>" in html
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;alert(1)" in html
    assert "<iframe" not in html and "&lt;iframe" in html
    assert 'href="javascript:' not in html  # an unsafe link is left as plain text
    assert "<b>title</b>" not in html and "Hostile &lt;b&gt;title&lt;/b&gt;" in html
    assert "<img src=x" not in html
    assert "&lt;img src=x onerror=alert(1)&gt; &amp; more" in html  # the request, verbatim
    for heading in ("Brief", "Plan", "Journal", "Review", "Result", "Request"):
        assert f">{heading}</h2>" in html


@pytest.mark.asyncio
async def test_a_blocked_task_shows_its_reason_and_a_resume_form_with_the_brief():
    with _service() as service:
        task = service.submit(_item("asked"))
        at = "2026-12-01T00:00:00+00:00"
        _set(service, task.id, "blocked", at, status_reason="Which database?")
        html = (await _get(f"/tasks/{task.id}")).text
    assert "Which database?" in html and "Waiting for an answer" in html
    assert f'action="/tasks/{task.id}/resume"' in html and 'method="post"' in html
    assert re.search(r'<textarea[^>]*name="brief"[^>]*>## Ask\nasked</textarea>', html)
    assert '<label for="field-brief">Brief</label>' in html
    assert f'action="/tasks/{task.id}/cancel"' in html
    assert '<button type="submit">Resume task</button>' in html


@pytest.mark.asyncio
async def test_a_finished_task_offers_no_actions():
    with _service() as service:
        task = service.submit(_item("over"))
        _set(service, task.id, "done", "2026-12-01T00:00:00+00:00", result="All done")
        html = (await _get(f"/tasks/{task.id}")).text
    assert "Cancel task" not in html and "Resume task" not in html
    assert "All done" in html


@pytest.mark.asyncio
async def test_an_unknown_or_non_numeric_task_is_a_404_page():
    with _service():
        for path in ("/tasks/999", "/tasks/abc", "/tasks/0", "/tasks/-1"):
            reply = await _get(path)
            assert reply.status_code == 404, path
            assert "Task not found" in reply.text
        assert (await _post("/tasks/999/resume")).status_code == 404
        assert (await _post("/tasks/abc/cancel")).status_code == 404


# ---------------------------------------------------------------------------
# Resume and cancel
# ---------------------------------------------------------------------------


def _blocked(service: TaskService) -> int:
    task = service.submit(_item("asked", brief="line one\nline two"))
    _set(service, task.id, "blocked", "2026-12-01T00:00:00+00:00", status_reason="Which?")
    return task.id


@pytest.mark.asyncio
async def test_resuming_with_the_brief_unchanged_does_not_revise_it():
    with _service() as service:
        task_id = _blocked(service)
        before = service.get(task_id)
        # A browser sends a textarea's line breaks as CRLF.
        reply = await _post(f"/tasks/{task_id}/resume", {"brief": "line one\r\nline two"})
        after = service.get(task_id)
    assert reply.status_code == 303 and reply.headers["location"] == f"/tasks/{task_id}"
    assert after.status == "pending" and after.status_reason is None
    assert after.brief == before.brief
    assert after.updated_at != before.updated_at


@pytest.mark.asyncio
async def test_resuming_with_a_revised_brief_replaces_it():
    with _service() as service:
        task_id = _blocked(service)
        reply = await _post(f"/tasks/{task_id}/resume", {"brief": "use Postgres\r\nplease"})
        after = service.get(task_id)
    assert reply.status_code == 303
    assert after.status == "pending" and after.brief == "use Postgres\nplease"
    assert after.request == "do asked"  # the request is never edited


@pytest.mark.asyncio
async def test_resuming_with_no_brief_field_resumes_unchanged():
    with _service() as service:
        task_id = _blocked(service)
        reply = await _post(f"/tasks/{task_id}/resume")
        after = service.get(task_id)
    assert reply.status_code == 303 and after.status == "pending"
    assert after.brief == "line one\nline two"


@pytest.mark.asyncio
async def test_a_blank_brief_is_refused_and_the_task_stays_blocked():
    with _service() as service:
        task_id = _blocked(service)
        reply = await _post(f"/tasks/{task_id}/resume", {"brief": "   \r\n "})
        after = service.get(task_id)
    assert reply.status_code == 400
    assert "brief must be a non-blank string" in reply.text
    assert 'role="alert"' in reply.text
    assert after.status == "blocked"


@pytest.mark.asyncio
async def test_resuming_a_task_that_is_not_blocked_shows_the_conflict():
    with _service() as service:
        task = service.submit(_item("pending one"))
        reply = await _post(f"/tasks/{task.id}/resume", {"brief": "changed"})
        after = service.get(task.id)
    assert reply.status_code == 409
    assert f"Task T-{task.id} is not blocked (pending)" in reply.text
    assert after.status == "pending" and after.brief == task.brief


@pytest.mark.asyncio
async def test_cancelling_redirects_and_cancels_each_open_state():
    with _service() as service:
        ids = {n: service.submit(_item(n)).id for n in ("pending", "running", "blocked")}
        _set(service, ids["running"], "in_progress", "2026-12-01T00:00:00+00:00")
        _set(service, ids["blocked"], "blocked", "2026-12-01T00:00:00+00:00")
        replies = {n: await _post(f"/tasks/{i}/cancel") for n, i in ids.items()}
        statuses = {n: service.get(i).status for n, i in ids.items()}
        page = (await _get(f"/tasks/{ids['pending']}")).text
    for name, reply in replies.items():
        assert reply.status_code == 303, name
        assert reply.headers["location"] == f"/tasks/{ids[name]}"
    assert set(statuses.values()) == {"cancelled"}
    assert "cancelled by the user" in page


@pytest.mark.asyncio
async def test_cancelling_an_ended_task_shows_the_conflict():
    with _service() as service:
        task = service.submit(_item("over"))
        _set(service, task.id, "done", "2026-12-01T00:00:00+00:00")
        reply = await _post(f"/tasks/{task.id}/cancel")
        after = service.get(task.id)
    assert reply.status_code == 409
    assert f"Task T-{task.id} has already ended (done)" in reply.text
    assert after.status == "done"


@pytest.mark.asyncio
async def test_a_store_failure_during_an_action_is_a_500_page():
    with _service() as service:
        task = service.submit(_item("x"))

        async def broken(task_id):
            raise sqlite3.OperationalError("database is locked")

        service.cancel = broken
        reply = await _post(f"/tasks/{task.id}/cancel")
    assert reply.status_code == 500
    assert "The task store is unavailable" in reply.text


@pytest.mark.asyncio
async def test_the_primary_nav_marks_tasks_current_on_every_task_page():
    with _service() as service:
        task = service.submit(_item("x"))
        for path in ("/tasks", "/tasks/all", f"/tasks/{task.id}", "/tasks/999"):
            html = (await _get(path)).text
            assert '<li><a href="/tasks" aria-current="page">Tasks</a></li>' in html, path
