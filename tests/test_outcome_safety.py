"""No replay after an uncertain dispatch; preflight and handlers must not manufacture successful outcomes."""

import asyncio
import contextlib
import time
from types import SimpleNamespace

import pytest

from winsight import engine, execution, flows, server


def test_invoke_error_after_dispatch_never_falls_back_to_another_click(monkeypatch):
    effects = []

    def invoke(**kwargs):
        effects.append("invoke delivered")
        raise RuntimeError("provider failed after dispatch")

    c = SimpleNamespace(FrameworkId="XAML", GetPattern=lambda _: SimpleNamespace(Invoke=invoke))
    e = engine.Engine()
    e._check = lambda _: "example.exe"
    e.top_hwnd = lambda _: 1
    e._physical_click = lambda *_: effects.append("duplicate click")
    monkeypatch.setattr(engine, "control", lambda _: c)
    monkeypatch.setattr(engine, "audit", lambda *args, **kwargs: None)
    monkeypatch.setattr(engine.auto, "UIAutomationInitializerInThread", contextlib.nullcontext)
    entry = engine.Entry(
        "e1", object(), (1,), 1, "button", "Send", (0, 0, 10, 10), frozenset({"invoke"}), False
    )
    with pytest.raises(engine.ActionUncertainError, match="no click fallback"):
        e.perform(entry, "click")
    assert effects == ["invoke delivered"]


def test_dispatch_rechecks_cancellation_after_pattern_acquisition():
    operation = execution.Operation(time.monotonic() + 10)
    token = execution.current.set(operation)
    effects = []
    try:
        operation.cancelled.set()  # a property/pattern lookup finished after the caller cancelled
        with pytest.raises(engine.WinsightError, match="no further input"):
            execution.dispatch(effects.append, "late click")
    finally:
        execution.current.reset(token)
    assert effects == []


def test_typing_stops_before_enter_if_focus_changes_between_parts(monkeypatch):
    effects = []
    states = iter([True, False])
    monkeypatch.setattr(engine.core, "routes", lambda _: False)
    monkeypatch.setattr(engine.Engine, "in_front", staticmethod(lambda _: next(states)))
    monkeypatch.setattr(engine, "_foreground", lambda: 99)
    monkeypatch.setattr(engine, "_proc_of", lambda _: "other.exe")
    monkeypatch.setattr(engine, "_window_text", lambda _: "Other app")
    monkeypatch.setattr(engine, "_type", lambda hwnd, text: effects.append(("type", text)))
    monkeypatch.setattr(engine, "_press", lambda hwnd, key: effects.append(("key", key)))
    with pytest.raises(engine.WinsightError, match="5 of 10 characters"):
        engine._type_lines(1, "alpha\nbeta")
    assert effects == [("type", "alpha")]


@pytest.mark.parametrize(
    "bad",
    [
        {"click": 'button "Send"', "key": "enter"},
        {"key": "enter", "timeout": float("nan")},
        {"key": "enter", "expect_timeout": -1},
        {"click": ""},
        {"key": "enter", "expect_new": True},
        {"key": "enter", "expect": 'text "hi"', "expect_until": "typo"},
    ],
)
def test_invalid_later_step_is_rejected_before_any_flow_execution(bad):
    f = flows.Flows(SimpleNamespace(resolve_window=lambda _: 1))
    calls = []
    f._run = lambda *args: calls.append("executed")
    with pytest.raises(engine.WinsightError):
        f.run([{"key": "enter"}, bad])
    assert calls == []


def test_handler_that_completed_current_step_still_checks_its_expectation():
    f = flows.Flows(SimpleNamespace(resolve_window=lambda _: 1))
    f._on, f._ledger, f._handled = [(None, [])], [], 0
    step = {"click": 'button "OK"', "expect": 'text "Saved"'}
    effects = []

    def handler(*args):
        effects.append("handler click")
        f._last_handler = [{"click": 'button "OK"'}]
        return True

    f._handle_surprises = handler
    f._step = lambda *args: pytest.fail("handler action must not be repeated")
    f._verify = lambda *args: (_ for _ in ()).throw(flows._NotVerified("not saved"))
    assert f._run_once([step], "w1", 0, [], "") == 1
    assert effects == ["handler click"]
    assert f._ledger[-1]["sent"] is True
    assert f._ledger[-1]["verified"] is False


def test_handlers_with_different_context_are_not_treated_as_the_same_step():
    assert not flows.Flows._same_step(
        {"click": 'button "OK"', "within": 'group "Compose"'},
        {"click": 'button "OK"', "within": 'group "Other chat"'},
    )


def test_run_worker_budget_includes_expectation_waits(monkeypatch):
    seen = []

    async def call(fn, *args, **kwargs):
        seen.append(kwargs["timeout"])
        return "status: done"

    monkeypatch.setattr(server, "_call", call)
    asyncio.run(server.run([{"key": "enter", "expect": 'text "hi"', "timeout": 2, "expect_timeout": 40}]))
    assert seen == [60.0]  # 15 overhead + 2 locate + 40 verification + 3 dispatch/settle


def test_bad_run_input_never_reaches_the_worker(monkeypatch):
    async def call(*args, **kwargs):
        pytest.fail("invalid flow must be rejected before scheduling")

    monkeypatch.setattr(server, "_call", call)
    assert asyncio.run(server.run([{"key": "enter", "timeout": -1}])).startswith("error:")


def test_flow_report_reads_the_target_instead_of_an_unrelated_foreground(monkeypatch):
    observed = []
    e = SimpleNamespace(
        policy=SimpleNamespace(blocked=lambda _: False),
        settle=lambda hwnd, timeout: observed.append(hwnd) or object(),
        _diff=lambda view, limit: "target changed",
        describe_window=lambda hwnd: f"window {hwnd}",
    )
    f = flows.Flows(e)
    f._report_hwnd = 2
    f._summary = lambda *args: ["status: done"]
    monkeypatch.setattr(flows, "_foreground", lambda: 1)
    monkeypatch.setattr(flows, "_proc_of", lambda _: "example.exe")
    monkeypatch.setattr(flows, "user32", SimpleNamespace(IsIconic=lambda _: False))
    result = f._finish([], time.time(), False)
    assert observed == [2]
    assert "changes: target changed" in result and "focused: window 1" in result
