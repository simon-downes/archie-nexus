"""TUI pending-question panel: display, keys, free text, Esc and state from session_status.

Question and turn state are asserted on ``SessionController`` with a recording
listener; the panel, keys and input on the on-screen session's pane of the app over the
fake client. The double-Esc draft clear is here too: it is the Esc path once there is no
question or turn to cancel.
"""

import asyncio
from unittest.mock import AsyncMock

import archie_cli.tui.pane as pane_module
import pytest
from archie_cli.tui.input import MessageInput
from archie_cli.tui.question import QuestionPanel
from archie_shared.commands import AnswerCommand
from archie_shared.events import Handshake, PendingQuestion, QuestionOption, SessionStatus
from archie_shared.transcript import ToolNode
from textual.widgets import Static

from tests.tui_fakes import (
    FakeOrchestrator,
    attached,
    local_texts,
    make_app,
    make_controller,
    make_record,
    settle,
)

QUESTION = PendingQuestion(
    id="tu_q",
    question="Which database?",
    options=[
        QuestionOption(label="Postgres"),
        QuestionOption(label="SQLite", description="Zero setup"),
        QuestionOption(label="MySQL"),
    ],
    recommended=0,
)


def _status(
    state: str, question: PendingQuestion | None = None, event_id: str = "s"
) -> SessionStatus:
    return SessionStatus(
        id=event_id, model_key="m", git_branch="main", state=state, question=question
    )


def _handshake(version: int = 4) -> Handshake:
    return Handshake(id=f"h{version}", protocol_version=version, session_id="s")


# --- Controller -------------------------------------------------------------------


def test_blocked_status_sets_question_and_joins_the_turn():
    controller, listener = make_controller()
    controller.apply(_handshake())
    controller.apply(_status("blocked", QUESTION, "s1"))

    assert controller.question == QUESTION
    assert controller.turn_active
    assert not controller.input_locked  # the input takes the answer
    assert not controller.thinking
    assert listener.names()[-2:] == ["turn", "question"]


def test_status_without_question_clears_it_and_idle_ends_the_turn():
    controller, listener = make_controller()
    controller.apply(_handshake())
    controller.apply(_status("blocked", QUESTION, "s1"))
    controller.apply(_status("working", None, "s2"))
    assert controller.question is None
    assert controller.turn_active and controller.input_locked

    controller.apply(_status("idle", None, "s3"))
    assert not controller.turn_active and not controller.input_locked
    assert controller.turns_ended == 1
    assert listener.names().count("question") == 2


def test_working_status_marks_turn_active_after_reconnect():
    controller, _ = make_controller()
    controller.apply(_handshake())
    controller.apply(_status("working", None, "s1"))
    assert controller.turn_active and controller.input_locked


def test_old_agent_status_does_not_end_the_turn():
    """A protocol-3 agent sends session_status without state; it decodes as idle."""
    controller, _ = make_controller()
    controller.apply(_handshake(version=3))
    controller.turn_active = True
    controller.apply(SessionStatus(id="old", model_key="m", git_branch="main"))
    assert controller.turn_active
    assert controller.model_key == "m"


@pytest.mark.asyncio
async def test_answer_is_sent_once_and_clears_the_question():
    client = FakeOrchestrator()
    controller, _ = make_controller(client)
    await controller.start()
    controller.apply(_handshake())
    controller.apply(_status("blocked", QUESTION, "s1"))

    command = AnswerCommand(question_id="tu_q", option=1)
    controller.answer(command)
    controller.answer(command)  # in flight: not sent twice
    assert controller.answer_in_flight == "tu_q"
    for _ in range(5):
        await asyncio.sleep(0)

    assert client.latest.sent == [("command", command)]
    assert controller.question is None and controller.answer_in_flight is None
    await controller.close()


@pytest.mark.asyncio
async def test_answer_send_failure_keeps_the_question_for_a_retry():
    client = FakeOrchestrator()
    controller, _ = make_controller(client)
    await controller.start()
    client.latest.send_command = AsyncMock(side_effect=RuntimeError("socket closed"))
    controller.apply(_handshake())
    controller.apply(_status("blocked", QUESTION, "s1"))

    controller.answer(AnswerCommand(question_id="tu_q", option=0))
    for _ in range(5):
        await asyncio.sleep(0)

    assert controller.question == QUESTION
    assert controller.answer_in_flight is None
    assert local_texts(controller) == ["Send failed: socket closed"]
    await controller.close()


@pytest.mark.asyncio
async def test_esc_dismisses_the_question_before_interrupting():
    client = FakeOrchestrator()
    controller, _ = make_controller(client)
    await controller.start()
    controller.apply(_handshake())
    controller.apply(_status("blocked", QUESTION, "s1"))
    assert controller.cancel() == "dismiss"
    assert controller.answer_in_flight == "tu_q"
    for _ in range(5):
        await asyncio.sleep(0)
    assert client.latest.sent == [("command", AnswerCommand(question_id="tu_q", dismiss=True))]
    assert controller.cancel() == "interrupt"  # the turn is still running
    await asyncio.sleep(0)
    assert client.latest.sent[-1] == ("interrupt", None)
    await controller.close()


# --- App ------------------------------------------------------------------------------

SIZE = (150, 30)


def _app():
    return make_app(FakeOrchestrator(sessions=[make_record("s")]), focus="s")


async def _ready(app, pilot) -> None:
    await attached(app, pilot, "s")


async def _blocked(app, pilot, question: PendingQuestion = QUESTION):
    await _ready(app, pilot)
    app.controller.apply(_handshake())
    app.controller.apply(_status("blocked", question, "s1"))
    panel = app.pane.query_one(QuestionPanel)
    await settle(pilot, lambda: len(panel.query(".option-label")) == len(question.options))
    return panel


def _option_lines(panel: QuestionPanel) -> list[str]:
    return [str(static.render()) for static in panel.query(".option-label")]


@pytest.mark.asyncio
async def test_panel_shows_question_with_recommended_selected():
    app = _app()
    async with app.run_test(size=SIZE) as pilot:
        panel = await _blocked(app, pilot)
        assert panel.display
        assert panel.selected == 0
        text = "\n".join(str(static.render()) for static in panel.query(Static))
        assert "Which database?" in text
        assert "❯ 1. Postgres (recommended)" in text
        assert "  2. SQLite" in text
        assert "Zero setup" in text
        inp = app.pane.query_one(MessageInput)
        assert not inp.disabled
        assert app.controller.turn_active


@pytest.mark.asyncio
async def test_digit_picks_option_and_hides_panel():
    app = _app()
    async with app.run_test(size=SIZE) as pilot:
        panel = await _blocked(app, pilot)
        await pilot.press("3")
        await pilot.pause()
        app.controller.ws.send_command.assert_awaited_once_with(
            AnswerCommand(question_id="tu_q", option=2)
        )
        assert not panel.display
        assert app.pane.query_one(MessageInput).text == ""


@pytest.mark.asyncio
async def test_arrows_and_enter_pick_selected_option():
    app = _app()
    async with app.run_test(size=SIZE) as pilot:
        await _blocked(app, pilot)
        await pilot.press("down", "down", "enter")
        await pilot.pause()
        # Recommended is 0; two downs select 2.
        app.controller.ws.send_command.assert_awaited_once_with(
            AnswerCommand(question_id="tu_q", option=2)
        )


@pytest.mark.asyncio
async def test_typed_text_is_sent_as_answer():
    app = _app()
    async with app.run_test(size=SIZE) as pilot:
        await _blocked(app, pilot)
        await pilot.press("C", "o", "c", "k", "r", "o", "a", "c", "h", "1", "enter")
        await pilot.pause()
        app.controller.ws.send_command.assert_awaited_once_with(
            AnswerCommand(question_id="tu_q", text="Cockroach1")
        )


@pytest.mark.asyncio
async def test_first_esc_dismisses_second_interrupts():
    app = _app()
    async with app.run_test(size=SIZE) as pilot:
        panel = await _blocked(app, pilot)
        await pilot.press("escape")
        await pilot.pause()
        app.controller.ws.send_command.assert_awaited_once_with(
            AnswerCommand(question_id="tu_q", dismiss=True)
        )
        app.controller.ws.send_interrupt.assert_not_awaited()
        assert not panel.display

        await pilot.press("escape")
        await pilot.pause()
        app.controller.ws.send_interrupt.assert_awaited_once()


@pytest.mark.asyncio
async def test_send_failure_keeps_panel():
    app = _app()
    async with app.run_test(size=SIZE) as pilot:
        panel = await _blocked(app, pilot)
        app.controller.ws.send_command = AsyncMock(side_effect=RuntimeError("socket closed"))
        await pilot.press("1")
        await pilot.pause()
        assert panel.display
        assert app.controller.question is not None
        # The user can retry after a failure.
        await pilot.press("1")
        await pilot.pause()
        assert app.controller.ws.send_command.await_count == 2


@pytest.mark.asyncio
async def test_status_without_question_hides_panel_and_idle_ends_turn():
    app = _app()
    async with app.run_test(size=SIZE) as pilot:
        panel = await _blocked(app, pilot)
        app.controller.apply(_status("working", None, "s2"))
        await pilot.pause()
        assert not panel.display
        assert app.pane.query_one(MessageInput).disabled
        app.controller.apply(_status("idle", None, "s3"))
        await pilot.pause()
        assert not app.pane.query_one(MessageInput).disabled


@pytest.mark.asyncio
async def test_working_status_lets_esc_interrupt():
    app = _app()
    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        app.controller.apply(_handshake())
        app.controller.apply(_status("working", None, "s1"))
        await pilot.pause()
        assert app.pane.query_one(MessageInput).disabled
        await pilot.press("escape")
        await pilot.pause()
        app.controller.ws.send_interrupt.assert_awaited_once()


@pytest.mark.asyncio
async def test_history_keys_work_again_after_question():
    app = _app()
    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        inp = app.pane.query_one(MessageInput)
        inp.set_sent_history(["earlier message"])
        panel = await _blocked(app, pilot)
        await pilot.press("up")
        assert inp.text == ""
        assert panel.selected == 2
        await pilot.press("2")
        await pilot.pause()
        app.controller.apply(_status("idle", None, "s2"))
        await pilot.pause()
        await pilot.press("up")
        assert inp.text == "earlier message"


@pytest.mark.asyncio
async def test_long_descriptions_wrap_at_120_columns():
    long = " ".join(["word"] * 80)
    question = PendingQuestion(
        id="tu_long",
        question=long,
        options=[QuestionOption(label="A", description=long), QuestionOption(label="B")],
        recommended=0,
    )
    app = _app()
    async with app.run_test(size=(250, 60)) as pilot:
        await _ready(app, pilot)
        app.controller.apply(_handshake())
        app.controller.apply(_status("blocked", question, "s1"))
        await pilot.pause()
        panel = app.pane.query_one(QuestionPanel)
        for static in panel.query(Static):
            assert static.size.width <= 120
        description = panel.query_one(".option-description", Static)
        assert description.size.height > 1


@pytest.mark.asyncio
async def test_a_recommended_option_other_than_the_first_is_selected_and_badged():
    question = PendingQuestion(
        id="tu_q2", question="Which database?", options=QUESTION.options, recommended=1
    )
    app = _app()
    async with app.run_test(size=SIZE) as pilot:
        panel = await _blocked(app, pilot, question)
        assert panel.selected == 1
        assert _option_lines(panel) == ["  1. Postgres", "❯ 2. SQLite (recommended)", "  3. MySQL"]
        await pilot.press("enter")
        await settle(pilot, lambda: app.controller.ws.send_command.await_count == 1)
        assert app.controller.ws.sent == [("command", AnswerCommand(question_id="tu_q2", option=1))]


@pytest.mark.asyncio
async def test_a_status_repeating_the_question_keeps_the_selection():
    """Every session_status while blocked carries the question; it must not reset the pick."""
    app = _app()
    async with app.run_test(size=SIZE) as pilot:
        panel = await _blocked(app, pilot)
        await pilot.press("down", "down")
        assert panel.selected == 2
        app.controller.apply(_status("blocked", QUESTION, "s2"))
        await pilot.pause()
        assert panel.selected == 2
        assert _option_lines(panel)[2] == "❯ 3. MySQL"
        await pilot.press("enter")
        await settle(pilot, lambda: app.controller.ws.send_command.await_count == 1)
        assert app.controller.ws.sent == [("command", AnswerCommand(question_id="tu_q", option=2))]


@pytest.mark.asyncio
async def test_compact_while_a_question_waits_warns_and_leaves_the_question():
    """The palette offers Compact while blocked; it must not answer the question."""
    app = _app()
    async with app.run_test(size=SIZE) as pilot:
        panel = await _blocked(app, pilot)
        app.action_compact()
        await pilot.pause()
        assert [(n.title, n.text) for n in app.sidebar.notices.notices] == [
            ("Not compacted", "Wait for the turn to finish.")
        ]
        assert panel.display and app.controller.question == QUESTION
        # The question still takes its answer, and that is the only command sent.
        await pilot.press("1")
        await settle(pilot, lambda: app.controller.ws.send_command.await_count == 1)
        assert app.controller.ws.sent == [("command", AnswerCommand(question_id="tu_q", option=0))]


# --- Double Esc clears the draft (pane.cancel) ------------------------------------------


class _Clock:
    """Stands in for ``pane.time``: ``monotonic`` returns ``now``."""

    def __init__(self) -> None:
        self.now = 100.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def esc_clock(monkeypatch) -> _Clock:
    """Control the double-Esc clock without touching ``time.monotonic`` for Textual."""
    clock = _Clock()
    monkeypatch.setattr(pane_module, "time", clock)
    return clock


async def _idle_with_draft(app, pilot) -> MessageInput:
    await _ready(app, pilot)
    inp = app.pane.query_one(MessageInput)
    await pilot.press(*"draft")
    assert inp.text == "draft"
    return inp


@pytest.mark.asyncio
async def test_a_quick_double_esc_on_an_idle_session_clears_the_draft(esc_clock):
    app = _app()
    async with app.run_test(size=SIZE) as pilot:
        inp = await _idle_with_draft(app, pilot)
        await pilot.press("escape")
        assert inp.text == "draft"
        esc_clock.now = 100.2
        await pilot.press("escape")
        assert inp.text == ""
        assert app.controller.ws.sent == []  # nothing to interrupt
        app.controller.ws.send_interrupt.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_slow_double_esc_keeps_the_draft(esc_clock):
    app = _app()
    async with app.run_test(size=SIZE) as pilot:
        inp = await _idle_with_draft(app, pilot)
        await pilot.press("escape")
        esc_clock.now = 101.0
        await pilot.press("escape")
        assert inp.text == "draft"
        # That Esc starts a new window: a quick one after it clears.
        esc_clock.now = 101.3
        await pilot.press("escape")
        assert inp.text == ""


@pytest.mark.asyncio
async def test_an_esc_that_closes_a_view_restarts_the_double_esc(esc_clock):
    app = _app()
    async with app.run_test(size=SIZE) as pilot:
        inp = await _idle_with_draft(app, pilot)
        pane = app.pane
        await pilot.press("escape")
        pane.open_tool(ToolNode(id="t1", tool_use_id="t1", name="read", input={"path": "a.py"}))
        await settle(pilot, lambda: pane.top_view is not None)
        esc_clock.now = 100.1
        await pilot.press("escape")  # closes the view
        await settle(pilot, lambda: pane.top_view is None)
        esc_clock.now = 100.2
        await pilot.press("escape")
        assert inp.text == "draft"
