"""MessageInput: Enter sends, and Up/Down at the input's edges cycle the sent history.

The tests mount a real ``MessageInput`` in a small host app and drive it with key
presses. Up recalls a message only from the very start of the input (or an empty one),
and Down only from the very end; elsewhere they move the cursor as in any text area.
A recalled message puts the cursor at its end, so stepping further back is Up twice:
once to the start, once to recall.
"""

import pytest
from archie_cli.tui.input import MessageInput
from textual.app import App


class _Host(App):
    """One focused ``MessageInput``; records the messages it submits."""

    def __init__(self) -> None:
        super().__init__()
        self.submitted: list[str] = []

    def compose(self):
        yield MessageInput()

    def on_mount(self) -> None:
        self.query_one(MessageInput).focus()

    def on_message_input_submitted(self, event: MessageInput.Submitted) -> None:
        self.submitted.append(event.content)


async def _send(pilot, *messages: str) -> None:
    """Type each message and press Enter."""
    for message in messages:
        await pilot.press(*message, "enter")


def _input(app: _Host) -> MessageInput:
    return app.query_one(MessageInput)


# --- Sending ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_enter_sends_the_text_keeps_it_in_history_and_clears_the_input():
    app = _Host()
    async with app.run_test() as pilot:
        inp = _input(app)
        await _send(pilot, "first", "second")
        await pilot.pause()
        assert app.submitted == ["first", "second"]
        assert inp.sent_history == ["first", "second"]
        assert inp.text == ""
        # Blank input sends nothing.
        await pilot.press("space", "enter")
        await pilot.pause()
        assert app.submitted == ["first", "second"] and inp.sent_history == ["first", "second"]


# --- Up and Down through history -----------------------------------------------------


@pytest.mark.asyncio
async def test_up_steps_back_through_history_and_stops_at_the_oldest():
    app = _Host()
    async with app.run_test() as pilot:
        inp = _input(app)
        await _send(pilot, "first", "second", "third")
        await pilot.press("up")  # an empty input is at its start: recall at once
        assert (inp.text, inp.cursor_location) == ("third", (0, 5))
        await pilot.press("up")  # to the start of the recalled message
        assert (inp.text, inp.cursor_location) == ("third", (0, 0))
        await pilot.press("up")
        assert inp.text == "second"
        await pilot.press("up", "up")
        assert inp.text == "first"
        await pilot.press("up", "up")  # nothing older
        assert inp.text == "first"


@pytest.mark.asyncio
async def test_down_steps_forward_and_past_the_newest_restores_the_draft():
    app = _Host()
    async with app.run_test() as pilot:
        inp = _input(app)
        await _send(pilot, "one", "two")
        await pilot.press(*"mydraft")
        await pilot.press("up", "up")  # start of the draft, then recall
        assert inp.text == "two"
        await pilot.press("down")  # a recalled message ends at the cursor
        assert inp.text == "mydraft"


@pytest.mark.asyncio
async def test_the_draft_survives_cycling_back_and_forth():
    app = _Host()
    async with app.run_test() as pilot:
        inp = _input(app)
        await _send(pilot, "msg1", "msg2")
        await pilot.press(*"hello")
        await pilot.press("up", "up")
        assert inp.text == "msg2"
        await pilot.press("up", "up")
        assert inp.text == "msg1"
        await pilot.press("down")
        assert inp.text == "msg2"
        await pilot.press("down")
        assert inp.text == "hello"
        await pilot.press("down")  # past the draft: nothing changes
        assert inp.text == "hello"


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["up", "down"])
async def test_with_no_history_up_and_down_leave_the_text(key):
    app = _Host()
    async with app.run_test() as pilot:
        inp = _input(app)
        await pilot.press(*"text", "home", key)
        assert inp.text == "text"


@pytest.mark.asyncio
async def test_a_single_entry_recalls_and_down_returns_to_the_empty_draft():
    app = _Host()
    async with app.run_test() as pilot:
        inp = _input(app)
        await _send(pilot, "only")
        await pilot.press("up")
        assert inp.text == "only"
        await pilot.press("down")
        assert inp.text == ""


@pytest.mark.asyncio
async def test_sending_starts_the_next_up_from_the_newest_message():
    app = _Host()
    async with app.run_test() as pilot:
        inp = _input(app)
        await _send(pilot, "first", "second")
        await pilot.press("up")
        assert inp.text == "second"
        await pilot.press(*"x", "enter")  # send an edited recall
        await pilot.pause()
        assert inp.sent_history == ["first", "second", "secondx"]
        assert inp.text == ""
        await pilot.press("up")
        assert inp.text == "secondx"


@pytest.mark.asyncio
async def test_history_set_from_outside_starts_from_its_newest_entry():
    app = _Host()
    async with app.run_test() as pilot:
        inp = _input(app)
        await _send(pilot, "local")
        inp.set_sent_history(["older", "newer"])
        await pilot.press("up")
        assert inp.text == "newer"


# --- Inside a multi-line draft the keys move the cursor ------------------------------


@pytest.mark.asyncio
async def test_up_below_the_first_line_moves_the_cursor_not_history():
    app = _Host()
    async with app.run_test() as pilot:
        inp = _input(app)
        await _send(pilot, "prev")
        await pilot.press(*"ab", "shift+enter", *"cd")
        assert (inp.text, inp.cursor_location) == ("ab\ncd", (1, 2))
        await pilot.press("up")
        assert (inp.text, inp.cursor_location) == ("ab\ncd", (0, 2))


@pytest.mark.asyncio
async def test_up_inside_the_first_line_moves_to_its_start_before_recalling():
    app = _Host()
    async with app.run_test() as pilot:
        inp = _input(app)
        await _send(pilot, "prev")
        await pilot.press(*"abc", "left")
        await pilot.press("up")
        assert (inp.text, inp.cursor_location) == ("abc", (0, 0))
        await pilot.press("up")
        assert inp.text == "prev"


@pytest.mark.asyncio
async def test_down_above_the_last_line_moves_the_cursor_not_history():
    app = _Host()
    async with app.run_test() as pilot:
        inp = _input(app)
        await _send(pilot, "one", "two")
        await pilot.press("up")
        await pilot.press("up", "up")
        assert inp.text == "one"
        await pilot.press(*"x", "shift+enter", *"y")
        inp.move_cursor((0, 1))
        await pilot.press("down")
        assert inp.text == "onex\ny" and inp.cursor_location[0] == 1


@pytest.mark.asyncio
async def test_down_inside_the_last_line_moves_to_its_end_before_stepping():
    app = _Host()
    async with app.run_test() as pilot:
        inp = _input(app)
        await _send(pilot, "one", "two")
        await pilot.press("up", "up", "up")
        assert inp.text == "one"
        inp.move_cursor((0, 1))
        await pilot.press("down")
        assert (inp.text, inp.cursor_location) == ("one", (0, 3))
        await pilot.press("down")
        assert inp.text == "two"


@pytest.mark.asyncio
async def test_a_recalled_multi_line_message_steps_from_its_last_line():
    app = _Host()
    async with app.run_test() as pilot:
        inp = _input(app)
        await pilot.press(*"l1", "shift+enter", *"l2", "enter")
        await pilot.pause()
        assert inp.sent_history == ["l1\nl2"]
        await pilot.press("up")
        assert (inp.text, inp.cursor_location) == ("l1\nl2", (1, 2))
        await pilot.press("down")  # at the very end: back to the (empty) draft
        assert inp.text == ""


# --- Numpad keys ------------------------------------------------------------------


class TestNumpadMap:
    """Regression (Bug 1): numpad keys use Textual's real functional-key names.

    Textual 8.x reports numpad keys via the Kitty keyboard protocol as bare
    names (divide/multiply/subtract/add/decimal/separator) with NO 'kp_' prefix.
    A stale 'kp_'-prefixed map silently never matched, so numpad symbols did not
    insert. These tests pin the map to the names Textual actually emits.
    """

    def test_map_uses_textual_functional_key_names(self):
        assert MessageInput._NUMPAD_MAP == {
            "divide": "/",
            "multiply": "*",
            "subtract": "-",
            "add": "+",
            "decimal": ".",
            "separator": ".",
        }

    def test_no_stale_kp_prefixed_keys(self):
        assert not any(k.startswith("kp_") for k in MessageInput._NUMPAD_MAP)

    def test_map_names_are_real_textual_keys(self):
        """Guard against Textual renaming these keys in a future version."""
        from textual._keyboard_protocol import FUNCTIONAL_KEYS

        valid = set(FUNCTIONAL_KEYS.values())
        for key in MessageInput._NUMPAD_MAP:
            assert key in valid, f"{key!r} is not a real Textual functional key"
