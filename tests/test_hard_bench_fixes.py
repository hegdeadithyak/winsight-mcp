"""Regressions from the long-task benchmark (bench/FINDINGS-hard.md): each test is one bug that run found."""

from types import SimpleNamespace

import pytest

from winsight import core, engine, flows
from winsight.engine import WinsightError


def node(role, name, rid, children=(), rect=(0, 0, 100, 30), offscreen=False, aid="", real=None):
    n = engine.Node(core.CoreEl(rid, 1), role, name, rect, offscreen)
    n._p = dict(
        rid=(rid,),
        aid=aid,
        enabled=True,
        focused=False,
        password=False,
        pats=frozenset(),
        value=None,
        readonly=None,
        toggle=None,
        expand=None,
        selected=None,
        lm="",
        level=None,
        pos=None,
        setsize=None,
        desc="",
    )
    n.real = real
    for child in children:
        child.parent = n
        n.children.append(child)
    return n


def registered(monkeypatch, old, live):
    e = engine.Engine()
    e.reg.windows[1] = "w1"
    node("window", "App", 1, [old])
    eid = e.reg.assign(old, 1)
    monkeypatch.setattr(engine, "refresh", lambda _: live)
    monkeypatch.setattr(engine, "user32", SimpleNamespace(IsWindow=lambda _: True))
    return e, eid


def test_an_element_recycled_for_another_control_is_refused(monkeypatch):
    # Notepad's dialog "OK" became the tab's "Close Tab" under the same runtime id: clicking the id
    # closed a tab. Same id, new name: a different control.
    old = node("button", "OK", 7)
    e, eid = registered(monkeypatch, old, node("button", "Close Tab", 7))
    monkeypatch.setattr(
        engine, "read_window", lambda _: node("window", "App", 1, [node("button", "Close Tab", 7)])
    )
    with pytest.raises(WinsightError, match="reused it for another control"):
        e._live(eid)


def test_a_text_that_updates_its_name_is_still_the_same_element(monkeypatch):
    old = node("text", "Display is 0", 5)
    e, eid = registered(monkeypatch, old, node("text", "Display is 42", 5))
    assert e._live(eid).name == "Display is 42"


def test_a_hidden_tabs_editor_hands_over_to_the_visible_one(monkeypatch):
    # Notepad keeps every tab's editor alive; after a tab switch the old one has no size. A read of the
    # id must give the showing tab's text, not the hidden tab's.
    old = node("document", "Text editor", 3)
    hidden = node("document", "Text editor", 3, rect=(0, 0, 0, 0), offscreen=True)
    showing = node("document", "Text editor", 4)
    e, eid = registered(monkeypatch, old, hidden)
    monkeypatch.setattr(engine, "read_window", lambda _: node("window", "App", 1, [showing]))
    assert e._live(eid).rid == (4,)


def test_a_scrolled_out_element_keeps_its_id(monkeypatch):
    old = node("button", "Delete", 6)
    e, eid = registered(
        monkeypatch, old, node("button", "Delete", 6, rect=(0, 900, 100, 930), offscreen=True)
    )
    assert e._live(eid).rid == (6,)


def test_the_apps_own_content_window_is_not_a_blocking_dialog(monkeypatch):
    # Settings and Calculator draw inside an ApplicationFrameHost frame: an inner window named like the app.
    e = engine.Engine()
    monkeypatch.setattr(
        engine, "user32", SimpleNamespace(IsWindow=lambda _: True, IsWindowEnabled=lambda _: True)
    )
    monkeypatch.setattr(engine, "_window_text", lambda _: "Settings")
    monkeypatch.setattr(engine, "process_windows", lambda _: {})
    monkeypatch.setattr(engine, "_pid_of", lambda _: 1)
    lines = [
        engine.Line(0, "e4", 'e4 window "Settings"'),
        engine.Line(0, "e741", 'e741 window "Settings" [focused]'),
        engine.Line(1, "e699", 'e699 button "Back"'),
    ]
    assert e.blockers(engine.View(1, lines, 0)) == []


def test_a_real_dialog_inside_the_window_still_blocks(monkeypatch):
    e = engine.Engine()
    monkeypatch.setattr(
        engine, "user32", SimpleNamespace(IsWindow=lambda _: True, IsWindowEnabled=lambda _: True)
    )
    monkeypatch.setattr(engine, "_window_text", lambda _: "data.txt - Notepad")
    monkeypatch.setattr(engine, "process_windows", lambda _: {})
    monkeypatch.setattr(engine, "_pid_of", lambda _: 1)
    lines = [
        engine.Line(0, "e1", 'e1 document "Text editor"'),
        engine.Line(0, "e103", 'e103 window "Notepad"'),
        engine.Line(1, "e102", 'e102 button "OK"'),
    ]
    assert e.blockers(engine.View(1, lines, 0)) == ['dialog e103 "Notepad" [e102 OK]']


def test_a_save_dialogs_file_name_box_counts_as_inside_a_combo_box():
    # Through the native core a control can't walk to its parent, so the check uses winsight's own tree:
    # the box's nearest named ancestor is the "File name:" combo box.
    entry = SimpleNamespace(role="edit", context=(("combobox", "File name:"), ("window", "Save as")))
    assert engine.Engine._in_combo(object(), entry)
    plain = SimpleNamespace(role="edit", context=(("group", "Address"),))
    assert not engine.Engine._in_combo(object(), plain)


def test_an_exact_check_failure_names_the_real_file():
    tree = node("list", "Items View", 1, [node("listitem", "a", 2, real="a.jpg")])
    hints = flows._closest(tree, flows.checking(flows.parse_selector('listitem "a"')))
    assert hints[0] == 'listitem "a" is the file "a.jpg": check for that name'


def test_a_named_window_never_searches_an_unrelated_window_the_user_is_in(monkeypatch):
    f = flows.Flows(
        SimpleNamespace(resolve_window=lambda _: 10, policy=SimpleNamespace(blocked=lambda _: False))
    )
    f._windows_at_start = {10, 20}
    monkeypatch.setattr(flows, "_foreground", lambda: 20)  # the user's video, open before the run
    monkeypatch.setattr(flows, "_pid_of", lambda h: h)
    monkeypatch.setattr(flows, "_proc_of", lambda h: f"p{h}")
    monkeypatch.setattr(flows, "process_windows", lambda _: {})
    assert f._scopes("w1") == [10]


def test_a_window_that_opened_during_the_run_is_searched(monkeypatch):
    f = flows.Flows(
        SimpleNamespace(resolve_window=lambda _: 10, policy=SimpleNamespace(blocked=lambda _: False))
    )
    f._windows_at_start = {10}
    monkeypatch.setattr(flows, "_foreground", lambda: 30)  # a sign-in browser the app just opened
    monkeypatch.setattr(flows, "_pid_of", lambda h: h)
    monkeypatch.setattr(flows, "_proc_of", lambda h: f"p{h}")
    monkeypatch.setattr(flows, "process_windows", lambda _: {})
    assert f._scopes("w1") == [10, 30]


def test_a_step_the_on_handler_already_did_is_not_repeated():
    same = flows.Flows._same_step
    assert same({"click": 'button "Just once"', "window": "w36"}, {"click": 'button "Just once"'})
    assert not same({"click": 'button "Just once"'}, {"click": 'button "Always"'})
    assert not same({"key": "enter"}, {"key": "enter"})  # keys aren't targets: never skipped


def test_typing_stops_when_focus_moves_away(monkeypatch):
    sent = []
    monkeypatch.setattr(engine.core, "routes", lambda _: False)
    monkeypatch.setattr(engine.Engine, "in_front", staticmethod(lambda _: len(sent) < 1))
    monkeypatch.setattr(engine, "_type", lambda _, t: sent.append(t))
    monkeypatch.setattr(engine, "_press", lambda _, k: sent.append(k))
    monkeypatch.setattr(engine, "_foreground", lambda: 5)
    monkeypatch.setattr(engine, "_proc_of", lambda _: "chrome.exe")
    monkeypatch.setattr(engine, "_window_text", lambda _: "Video player")
    with pytest.raises(WinsightError, match="1 of 3 characters"):
        engine._type_lines(1, "a\nb")
    assert sent == ["a"]  # nothing after focus moved
