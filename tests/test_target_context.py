"""Context isolation, stale native handles and outcome checks must not select a look-alike control."""

from types import SimpleNamespace

import pytest

from winsight import core, engine, flows
from winsight.engine import WinsightError


def node(role, name, rid, children=(), aid=""):
    n = engine.Node(core.CoreEl(rid, 1), role, name, (0, 0, 100, 30), False)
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
        selected=False,
        landmark="",
    )
    n.children = list(children)
    for child in n.children:
        child.parent = n
    return n


def test_within_selects_only_descendants_and_indexes_inside_that_scope():
    toolbar = node("group", "Toolbar", 2, [node("button", "Send", 3)])
    compose = node("group", "Compose", 4, [node("button", "Send", 5), node("button", "Send", 6)])
    tree = node("window", "App", 1, [toolbar, compose])
    assert flows.match(tree, flows.scoped_selector('button "Send"', 'group "Compose"')) == compose.children
    assert flows.match(tree, flows.scoped_selector('button "Send" [2]', 'group "Compose"')) == [
        compose.children[1]
    ]
    assert not flows.match(tree, flows.scoped_selector('button "Send"', 'group "Missing"'))


def test_scoped_root_and_automation_id_work_without_name_guessing():
    send = node("button", "Send", 2)
    tree = node("group", "Compose", 1, [send], aid="compose")
    assert flows.match(tree, flows.scoped_selector('button "Send"', "#compose")) == [send]


def test_ready_target_wins_over_an_equally_named_disabled_control(monkeypatch):
    first, second = node("button", "Send", 2), node("button", "Send", 3)
    first._p["enabled"] = False
    tree = node("window", "App", 1, [first, second])
    f = flows.Flows(SimpleNamespace())
    f._scopes = lambda _: [1]
    f._read = lambda *args, **kwargs: tree
    monkeypatch.setattr(flows, "watcher", lambda: None)
    monkeypatch.setattr(flows, "_pid_of", lambda _: 1)
    monkeypatch.setattr(flows, "_proc_of", lambda _: "example.exe")
    assert f.locate(flows.parse_selector('button "Send"'), "w1", "ready", 0) == (1, second)


def test_cached_target_from_another_window_is_not_reused(monkeypatch):
    f = flows.Flows(SimpleNamespace(resolve_window=lambda _: 1))
    f._fresh = (1, node("window", "Old app", 1, [node("button", "Send", 2)]), 0)
    f._scopes = lambda window: [2]
    monkeypatch.setattr(flows, "refresh", lambda _: pytest.fail("wrong-window target must not be refreshed"))
    assert f._reuse(flows.parse_selector('button "Send"'), "ready") is None


def test_verification_never_reuses_a_previous_read(monkeypatch):
    f = flows.Flows(SimpleNamespace(resolve_window=lambda _: 1))
    f._fresh = (1, node("window", "App", 1, [node("text", "hi", 2)]), 0)
    monkeypatch.setattr(flows, "refresh", lambda _: pytest.fail("verification must read the current tree"))
    assert f._reuse(flows.checking(flows.parse_selector('text "hi"')), "visible") is None


def test_cached_native_handle_with_same_name_but_new_identity_is_not_reused(monkeypatch):
    f = flows.Flows(SimpleNamespace())
    f._fresh = (1, node("window", "App", 1, [node("button", "Send", 2)]), 0)
    f._scopes = lambda _: [1]
    monkeypatch.setattr(flows, "refresh", lambda _: node("button", "Send", 99))
    assert f._reuse(flows.parse_selector('button "Send"'), "ready") is None


def test_unopened_named_window_does_not_search_the_foreground(monkeypatch):
    def missing(window):
        raise WinsightError("window not found")

    f = flows.Flows(SimpleNamespace(resolve_window=missing))
    monkeypatch.setattr(flows, "_foreground", lambda: 99)
    assert f._scopes("Notepad") == []


def test_element_id_cannot_escape_an_explicit_window():
    f = flows.Flows(SimpleNamespace(_live=lambda _: SimpleNamespace(hwnd=2), resolve_window=lambda _: 1))
    with pytest.raises(WinsightError, match="belongs to another window"):
        f.locate(flows.parse_selector("e12"), "w1", "ready", 0)


def stale_engine(monkeypatch):
    e = engine.Engine()
    e.reg.windows[1] = "w1"
    old = node("button", "Send", 2, aid="send")
    node("group", "Compose", 1, [old])
    eid = e.reg.assign(old, 1)
    # A recycled helper handle now describes another element, not the old button.
    monkeypatch.setattr(engine, "refresh", lambda _: node("button", "Close Tab", 99))
    monkeypatch.setattr(engine, "user32", SimpleNamespace(IsWindow=lambda _: True))
    return e, eid


def test_stale_recovery_uses_ancestor_context_and_automation_id(monkeypatch):
    e, eid = stale_engine(monkeypatch)
    correct = node("button", "Send", 3, aid="send")
    wrong = node("button", "Send", 4, aid="send")
    tree = node(
        "window", "", 10, [node("group", "Compose", 1, [correct]), node("group", "Other chat", 11, [wrong])]
    )
    monkeypatch.setattr(engine, "read_window", lambda _: tree)
    result = e._live(eid)
    assert result.el is correct.el and result.eid == eid


def test_stale_recovery_refuses_another_context_even_if_name_is_unique(monkeypatch):
    e, eid = stale_engine(monkeypatch)
    tree = node("window", "", 10, [node("group", "Other chat", 11, [node("button", "Send", 4, aid="send")])])
    monkeypatch.setattr(engine, "read_window", lambda _: tree)
    with pytest.raises(WinsightError, match="stale"):
        e._live(eid)


def test_registry_does_not_share_runtime_ids_between_windows():
    registry = engine.Registry()
    assert registry.assign(node("button", "Send", 2), 1) != registry.assign(node("button", "Send", 2), 2)


def test_semantic_id_cannot_move_to_another_conversation():
    registry = engine.Registry()
    before, after = node("button", "Send", 2), node("button", "Send", 3)
    node("group", "Chat Alice", 10, [before])
    node("group", "Chat Bob", 11, [after])
    semantic = ("w1", "button", "Send", 0)
    old_id = registry.assign(before, 1, sem=semantic, live={(2,)})
    assert registry.assign(after, 1, sem=semantic, live={(3,)}) != old_id
    assert registry.entry(old_id).el is before.el


def test_identityless_same_position_controls_in_different_contexts_have_distinct_ids():
    registry = engine.Registry()
    before, after = node("button", "Send", 2), node("button", "Send", 3)
    before._p["rid"] = after._p["rid"] = None
    node("group", "Chat Alice", 10, [before])
    node("group", "Chat Bob", 11, [after])
    assert registry.assign(before, 1) != registry.assign(after, 1)


def test_root_snapshot_cannot_silently_switch_to_another_window():
    e = engine.Engine()
    e._live = lambda _: SimpleNamespace(hwnd=2)
    e.resolve_window = lambda _: 1
    with pytest.raises(WinsightError, match="belongs to another window"):
        e.snapshot(window="w1", root="e12")


def verifier(monkeypatch, before, after):
    e = SimpleNamespace(
        describe_window=lambda _: "w1 App",
        resolve_window=lambda _: 1,
        reg=SimpleNamespace(wid=lambda _: "w1"),
    )
    f = flows.Flows(e)
    f._scopes = lambda _: [1]
    f._read = lambda *args, **kwargs: before
    monkeypatch.setattr(flows, "watcher", lambda: None)
    monkeypatch.setattr(flows, "_pid_of", lambda _: 1)
    monkeypatch.setattr(flows, "_proc_of", lambda _: "app.exe")
    step = {"key": "enter", "expect": 'text "hi"', "expect_new": True, "expect_timeout": 0}
    f._expect_count = f._expect_baseline(step, "w1")
    f._read = lambda *args, **kwargs: after
    return f, step


def test_new_outcome_rejects_old_text_even_when_it_was_rerendered(monkeypatch):
    before = node("window", "App", 1, [node("text", "hi", 2)])
    after = node("window", "App", 3, [node("text", "hi", 4)])
    f, step = verifier(monkeypatch, before, after)
    with pytest.raises(flows._NotVerified):
        f._verify(step, "w1")


def test_new_outcome_requires_an_additional_result_outside_inputs(monkeypatch):
    before = node("window", "App", 1, [node("text", "hi", 2)])
    draft = node("edit", "Message", 5, [node("text", "hi", 6)])
    after = node("window", "App", 1, [node("text", "hi", 2), draft])
    f, step = verifier(monkeypatch, before, after)
    with pytest.raises(flows._NotVerified):
        f._verify(step, "w1")
    after.children.append(node("text", "hi", 7))
    after.children[-1].parent = after
    assert f._verify(step, "w1") is True


def test_failure_after_send_is_never_retried_even_when_optional():
    f = flows.Flows(SimpleNamespace(resolve_window=lambda _: 1))
    f._on, f._ledger = [], []
    calls = []

    def send(*_):
        f._sending = f._sent = True
        calls.append("send")
        return "sent", 1

    f._step = send
    f._verify = lambda *_: (_ for _ in ()).throw(flows._NotVerified("not verified"))
    assert f._run_once([{"key": "enter", "optional": True}], "w1", 0, [], "") == 1
    assert calls == ["send"]
    assert f._ledger[0]["sent"] is True and f._ledger[0]["verified"] is False
