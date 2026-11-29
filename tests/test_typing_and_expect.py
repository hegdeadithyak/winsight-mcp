"""Typed text is read back, expectations match exactly, and newlines are sent as Enter presses."""

from unittest import mock

from winsight import engine, flows


def test_read_back_accepts_what_was_typed():
    assert engine.typed_ok("alpha\nbeta", "alpha\r\nbeta")
    assert engine.typed_ok("alpha\nbeta", "x\nalpha\nbeta\ny")  # text inside a longer field


def test_read_back_refuses_a_field_missing_the_newline():
    assert not engine.typed_ok("alpha\nbeta", "alphabeta")


def test_read_back_refuses_a_renamed_file_without_its_extension():
    # Explorer shows the rename box without ".txt": typing "item-03.txt" must not count as done.
    assert not engine.typed_ok("item-03.txt", "item-03")


def _node(name: str, role: str = "listitem") -> engine.Node:
    n = engine.Node(None, role, name, (0, 0, 100, 20), False)
    n._p = {
        "rid": None,
        "aid": "",
        "enabled": True,
        "focused": False,
        "password": False,
        "pats": frozenset(),
        "value": None,
        "readonly": None,
        "toggle": None,
        "expand": None,
        "selected": None,
        "landmark": "",
    }
    return n


def test_expectation_is_exact_by_default():
    sel = flows.checking(flows.parse_selector('listitem "item-05.txt"'))
    assert sel.op == "="
    assert flows._score(_node("item-05.txt.txt"), sel) == 0  # a longer name is not the expected one
    assert flows._score(_node("item-05.txt"), sel) > 0


def test_expectation_keeps_a_looser_match_when_asked_for():
    sel = flows.checking(flows.parse_selector('listitem ~"item-05"'))
    assert sel.op == "~"
    assert flows._score(_node("item-05.txt.txt"), sel) > 0


def test_expectation_still_ignores_text_inside_inputs():
    sel = flows.checking(flows.parse_selector('text "hello"'))
    assert sel.outside_inputs is True
    sel_input = flows.checking(flows.parse_selector('edit "hello"'))
    assert sel_input.outside_inputs is False


def test_newlines_are_sent_as_enter_presses():
    calls = []
    with (
        mock.patch.object(engine, "_still_in_front", lambda *args: None),
        mock.patch.object(engine, "_type", lambda hwnd, t: calls.append(("type", t))),
        mock.patch.object(engine, "_press", lambda hwnd, k, repeat=1: calls.append(("key", k))),
    ):
        engine._type_lines(0, "alpha\nbeta\n\ngamma")
    assert calls == [
        ("type", "alpha"),
        ("key", "enter"),
        ("type", "beta"),
        ("key", "enter"),
        ("key", "enter"),
        ("type", "gamma"),
    ]
