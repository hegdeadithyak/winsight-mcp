"""Debugging must observe real execution without changing tool results or MCP stdout."""

import asyncio
import contextvars
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from types import ModuleType

import pytest

from winsight import debug_trace as debug


@pytest.fixture(autouse=True)
def clean_debug(monkeypatch):
    debug.stop()
    monkeypatch.delenv("WINSIGHT_DEBUG", raising=False)
    monkeypatch.delenv("WINSIGHT_DEBUG_LOG", raising=False)
    yield
    debug.stop()


def synthetic_module():
    module = ModuleType("winsight._debug_test")
    exec(
        compile(
            """
import asyncio
def inner(text):
    if text == 'fail':
        raise ValueError('expected failure')
    return {'message': text}
def outer(text):
    return inner(text)
async def pause(text):
    await asyncio.sleep(.001)
    return outer(text)
def caught():
    try:
        inner('fail')
    except ValueError:
        return 'recovered'
def generate():
    yield 'one'
    yield 'two'
""",
            "debug_fixture.py",
            "exec",
        ),
        module.__dict__,
    )
    return module


def events(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_disabled_has_no_files_hooks_or_output(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    before = sys.gettrace()
    assert debug.configure([]) is None
    assert sys.gettrace() is before
    assert not list(tmp_path.iterdir())
    assert asyncio.run(debug.tool(synthetic_module().pause)("hi")) == {"message": "hi"}
    assert capsys.readouterr() == ("", "")


def test_nested_functions_errors_and_generator(tmp_path, capsys):
    path = tmp_path / "trace.jsonl"
    module = synthetic_module()
    before = sys.gettrace()
    debug.configure(["--debug", "--debug-log", str(path)])
    assert module.outer("hi") == {"message": "hi"}
    assert module.caught() == "recovered"
    assert list(module.generate()) == ["one", "two"]
    debug.stop()
    assert sys.gettrace() is before
    rows = events(path)
    calls = [r for r in rows if r["event"] == "function.call"]
    outer = next(r for r in calls if r["function"].endswith(".outer"))
    inner = next(r for r in calls if r["function"].endswith(".inner"))
    assert inner["parent_id"] == outer["call_id"]
    assert inner["arguments"] == {"text": "hi"}
    assert any(r["event"] == "function.raise" and r["function"].endswith(".inner") for r in rows)
    assert any(r["event"] == "function.return" and r["result"] == "recovered" for r in rows)
    assert sum(r["event"] == "function.suspend" for r in rows) == 2
    assert sum(r["event"] == "function.call" and r["function"].endswith(".generate") for r in rows) == 1
    assert capsys.readouterr().out == ""


def test_tool_full_results_async_and_worker_correlation(tmp_path):
    path = tmp_path / "trace.jsonl"
    module = synthetic_module()
    debug.configure(["--debug", "--debug-log", str(path)])
    text = "hi" * 15000

    @debug.tool
    async def send(message):
        await module.pause("ready")
        context = contextvars.copy_context()
        with ThreadPoolExecutor(1, thread_name_prefix="test-uia") as pool:
            result = await asyncio.get_running_loop().run_in_executor(
                pool, lambda: context.run(module.outer, message)
            )
        return result["message"]

    assert asyncio.run(send(text)) == text
    debug.stop()
    rows = events(path)
    request = next(r for r in rows if r["event"] == "tool.input")
    assert request["arguments"]["message"] == text
    output = next(r for r in rows if r["event"] == "tool.output")
    assert output["result"] == text
    assert output["request_id"] == request["request_id"]
    internal = [r for r in rows if r["event"].startswith("function.")]
    assert internal and all(r["request_id"] == request["request_id"] for r in internal)
    assert any(r["thread"].startswith("test-uia") for r in internal)
    assert any(r["event"] == "function.resume" for r in internal)


def test_tool_errors_still_raise(tmp_path):
    path = tmp_path / "trace.jsonl"
    debug.configure(["--debug", "--debug-log", str(path)])

    @debug.tool
    async def broken():
        raise ValueError("bad selector")

    with pytest.raises(ValueError, match="bad selector"):
        asyncio.run(broken())
    debug.stop()
    error = next(r for r in events(path) if r["event"] == "tool.error")
    assert error["exception"] == {"type": "ValueError", "message": "bad selector"}


def test_cancelled_coroutine_unwinds_instead_of_suspending(tmp_path):
    path = tmp_path / "trace.jsonl"
    module = synthetic_module()
    debug.configure(["--debug", "--debug-log", str(path)])

    async def cancel():
        task = asyncio.create_task(debug.tool(module.pause)("cancelled"))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel())
    debug.stop()
    rows = events(path)
    assert any(r["event"] == "tool.error" and r["exception"]["type"] == "CancelledError" for r in rows)
    assert any(r["event"] == "function.raise" and r["function"].endswith(".pause") for r in rows)


def test_env_flag_and_safe_serialization(tmp_path, monkeypatch):
    path = tmp_path / "trace.jsonl"
    monkeypatch.setenv("WINSIGHT_DEBUG", "1")
    monkeypatch.setenv("WINSIGHT_DEBUG_LOG", str(path))
    assert debug.configure([]).path == path.resolve()
    assert debug.configure([]) is debug._active
    cycle = []
    cycle.append(cycle)
    assert "ref" in debug.value(cycle)[0]

    class Unsafe:
        def __repr__(self):
            raise AssertionError("must not call app/COM objects")

    assert debug.value(Unsafe())["type"].endswith("Unsafe")
    assert debug.value(b"png") == {"type": "binary", "bytes": 3, "omitted": True}
    assert debug.value("x" * 13000)["truncated_chars"] == 1000


def test_log_failure_does_not_break_tool(tmp_path):
    path = tmp_path / "trace.jsonl"
    recorder = debug.configure(["--debug", "--debug-log", str(path)])
    recorder.file.close()
    assert asyncio.run(debug.tool(synthetic_module().pause)("still works")) == {"message": "still works"}
    assert not recorder.enabled


def test_viewer_filters_raw_events(tmp_path, monkeypatch, capsys):
    path = tmp_path / "trace.jsonl"
    rows = [
        {"event": "function.call", "request_id": "a"},
        {"event": "tool.output", "request_id": "a", "result": "hi"},
        {"event": "tool.output", "request_id": "b", "result": "other"},
    ]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["winsight-debug", str(path), "--tools-only", "--request", "a"])
    debug.main()
    assert json.loads(capsys.readouterr().out) == rows[1]


def test_all_mcp_tools_are_instrumented():
    from winsight import server

    tools = server.mcp._tool_manager.list_tools()
    assert tools
    assert all(hasattr(tool.fn, "__wrapped__") for tool in tools)
