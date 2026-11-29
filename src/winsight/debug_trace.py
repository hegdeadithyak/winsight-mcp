"""Opt-in JSONL tracing. Never writes to the MCP stdout stream or calls UIA to inspect values."""

from __future__ import annotations

import argparse
import atexit
import contextvars
import dis
import functools
import inspect
import itertools
import json
import os
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

_request = contextvars.ContextVar("winsight_debug_request", default=None)
_active = None


def value(data, *, full=False, depth=0, seen=None):
    """JSON-safe data; object references and explicit limits replace unsafe/large structures."""
    seen = set() if seen is None else seen
    if data is None or type(data) in (bool, int, float):
        return data
    if type(data) is str:
        if full or len(data) <= 12000:
            return data
        return {"preview": data[:12000], "truncated_chars": len(data) - 12000}
    if isinstance(data, (bytes, bytearray, memoryview)):
        return {"type": "binary", "bytes": len(data), "omitted": True}
    kind = f"{type(data).__module__}.{type(data).__qualname__}"
    if id(data) in seen:
        return {"ref": hex(id(data)), "type": kind}
    if depth >= (20 if full else 5):
        return {"type": kind, "omitted": "depth limit"}
    seen = seen | {id(data)}

    def child(item):
        return value(item, full=full, depth=depth + 1, seen=seen)

    if type(data) is dict:
        items = list(data.items())
        result = {str(k): child(v) for k, v in items[: len(items) if full else 100]}
        if not full and len(items) > 100:
            result["__omitted_items__"] = len(items) - 100
        return result
    if type(data) in (list, tuple, set, frozenset):
        items = list(data)
        result = [child(item) for item in items[: len(items) if full else 100]]
        if not full and len(items) > 100:
            result.append({"omitted_items": len(items) - 100})
        return result
    # Do not repr() COM controls: repr/properties can make another blocking UIA call.
    if type(data).__module__.startswith("winsight."):
        try:
            attrs = object.__getattribute__(data, "__dict__")
        except (AttributeError, TypeError):
            attrs = None
        if type(attrs) is dict:
            return {"type": kind, "fields": child(attrs)}
    return {"type": kind, "ref": hex(id(data))}


@functools.lru_cache(maxsize=4096)
def _instructions(code) -> dict:
    """A code object's instructions by offset (cached: the same functions are traced many times)."""
    return {ins.offset: ins for ins in dis.get_instructions(code)}


def _suspended_at(code, offset: int) -> bool:
    """Is a 'return' trace event at this offset a suspension (a yield or an await) rather than a real return?

    Up to Python 3.11 the frame stops on YIELD_VALUE / YIELD_FROM. From 3.12 it stops on the RESUME that
    follows, whose argument says why it resumes: 1 after a yield, 2 after yield from, 3 after an await,
    0 at the function's own start (the low two bits; 3.13 may set higher bits)."""
    ins = _instructions(code).get(offset)
    if ins is None:
        return False
    if ins.opname in ("YIELD_VALUE", "YIELD_FROM"):
        return True
    return ins.opname == "RESUME" and (ins.arg or 0) & 3 != 0


def _returns_normally(code, offset: int) -> bool:
    """Is the frame leaving through a return instruction (rather than unwinding because of an exception)?"""
    ins = _instructions(code).get(offset)
    return ins is not None and ins.opname.startswith("RETURN_")


class Recorder:
    def __init__(self, path):
        self.path = Path(path).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = self.path.open("a", encoding="utf-8", buffering=1)
        self.session = uuid.uuid4().hex
        self.lock = threading.Lock()
        self.ids = itertools.count(1)
        self.frames = {}
        self.previous = None
        self.previous_threads = None
        self.enabled = True

    def emit(self, event, **fields):
        if not self.enabled:
            return
        try:
            record = {
                "time": datetime.now(timezone.utc).isoformat(),
                "event": event,
                "session": self.session,
                "pid": os.getpid(),
                "thread": threading.current_thread().name,
                "thread_id": threading.get_ident(),
                "request_id": _request.get(),
                **fields,
            }
            with self.lock:
                self.file.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception as error:
            self.enabled = False
            print(f"winsight debug disabled: {type(error).__name__}: {error}", file=sys.stderr)

    def trace(self, frame, event, arg):
        if not self.enabled:
            return None
        module = frame.f_globals.get("__name__", "")
        if not module.startswith("winsight.") or module == __name__:
            return None
        if frame.f_code.co_name == "<module>":
            return None
        frame.f_trace_lines = False
        key = (threading.get_ident(), id(frame))
        try:
            if event == "call":
                state = self.frames.get(key)
                if state:
                    state["exception_offset"] = None
                    self.emit("function.resume", call_id=state["id"], function=state["name"])
                else:
                    parent = frame.f_back
                    parent_id = None
                    while parent:
                        state = self.frames.get((threading.get_ident(), id(parent)))
                        if state:
                            parent_id = state["id"]
                            break
                        parent = parent.f_back
                    code = frame.f_code
                    count = code.co_argcount + code.co_kwonlyargcount
                    if code.co_flags & inspect.CO_VARARGS:
                        count += 1
                    if code.co_flags & inspect.CO_VARKEYWORDS:
                        count += 1
                    arguments = {
                        name: value(frame.f_locals.get(name))
                        for name in code.co_varnames[:count]
                        if name not in ("self", "cls")
                    }
                    name = getattr(code, "co_qualname", code.co_name)
                    receiver = frame.f_locals.get("self")
                    if receiver is not None and not hasattr(code, "co_qualname"):
                        name = type(receiver).__qualname__ + "." + name
                    state = {"id": next(self.ids), "name": module + "." + name, "start": time.perf_counter()}
                    self.frames[key] = state
                    self.emit(
                        "function.call",
                        call_id=state["id"],
                        parent_id=parent_id,
                        function=state["name"],
                        file=code.co_filename,
                        line=code.co_firstlineno,
                        arguments=arguments,
                    )
            elif event == "exception":
                state = self.frames.get(key)
                if state:
                    state["exception_offset"] = frame.f_lasti
                    self.emit(
                        "function.exception",
                        call_id=state["id"],
                        function=state["name"],
                        exception={"type": arg[0].__name__, "message": str(arg[1])},
                        line=frame.f_lineno,
                    )
            elif event == "return":
                state = self.frames.get(key)
                if state:
                    suspended = _suspended_at(frame.f_code, frame.f_lasti)
                    # 3.10 reports the instruction BEFORE YIELD_FROM while an await is suspended.
                    if sys.version_info < (3, 11) and frame.f_code.co_flags & inspect.CO_COROUTINE:
                        offset = frame.f_lasti + 2
                        suspended |= offset < len(frame.f_code.co_code) and (
                            dis.opname[frame.f_code.co_code[offset]] == "YIELD_FROM"
                        )
                    # Cancellation thrown into an await/yield unwinds at that instruction;
                    # it must not masquerade as another suspension.
                    # An exception this frame saw and didn't catch makes it unwind. Up to 3.12 the frame
                    # leaves at the instruction that raised; 3.13 can leave elsewhere (CLEANUP_THROW after
                    # a cancelled await), so leaving by anything but a return instruction counts too.
                    seen = state.get("exception_offset")
                    unwound = seen is not None and (
                        seen == frame.f_lasti
                        or (not suspended and not _returns_normally(frame.f_code, frame.f_lasti))
                    )
                    if unwound:
                        suspended = False
                    self.emit(
                        "function.suspend"
                        if suspended
                        else "function.raise"
                        if unwound
                        else "function.return",
                        call_id=state["id"],
                        function=state["name"],
                        result=value(arg),
                        duration_ms=round((time.perf_counter() - state["start"]) * 1000, 3),
                    )
                    if not suspended:
                        self.frames.pop(key, None)
        except Exception:
            # A debug formatting failure must never change the real tool's result.
            pass
        return self.trace

    def start(self):
        self.previous = sys.gettrace()
        self.previous_threads = threading.gettrace() if hasattr(threading, "gettrace") else None
        self.emit(
            "session.start",
            python=sys.version,
            argv=sys.argv,
            settings={k: v for k, v in os.environ.items() if k.startswith("WINSIGHT_")},
            coverage="Python winsight functions in this process and threads created after tracing starts; "
            "native/COM calls are visible at their Python boundary; no model reasoning",
        )
        threading.settrace(self.trace)
        sys.settrace(self.trace)

    def stop(self):
        sys.settrace(self.previous)
        threading.settrace(self.previous_threads)
        self.emit("session.stop")
        self.enabled = False
        self.frames.clear()
        self.file.close()


def configure(argv=None):
    """Enable only with --debug or WINSIGHT_DEBUG=1. Start before creating worker threads."""
    global _active
    args = sys.argv[1:] if argv is None else argv
    if _active or not (
        "--debug" in args or os.environ.get("WINSIGHT_DEBUG", "").lower() in ("1", "true", "yes")
    ):
        return _active
    path = os.environ.get("WINSIGHT_DEBUG_LOG")
    if "--debug-log" in args:
        index = args.index("--debug-log")
        if index + 1 >= len(args) or args[index + 1].startswith("--"):
            raise SystemExit("--debug-log requires a file path")
        path = args[index + 1]
    if not path:
        folder = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "winsight" / "debug"
        path = folder / f"trace-{datetime.now():%Y%m%d-%H%M%S}-{os.getpid()}.jsonl"
    try:
        recorder = Recorder(path)
        recorder.start()
    except OSError as error:
        print(f"winsight debug unavailable: {error}", file=sys.stderr)
        return None
    _active = recorder
    atexit.register(stop)
    print(f"winsight debug log: {recorder.path}", file=sys.stderr)
    return recorder


def stop():
    global _active
    if _active:
        recorder, _active = _active, None
        recorder.stop()


def tool(fn):
    """Record the complete decoded MCP tool input and returned text, with a request correlation id."""

    @functools.wraps(fn)
    async def wrapped(*args, **kwargs):
        recorder = _active
        if recorder is None or not recorder.enabled:
            return await fn(*args, **kwargs)
        token = _request.set(uuid.uuid4().hex)
        start = time.perf_counter()
        try:
            bound = inspect.signature(fn).bind(*args, **kwargs)
            recorder.emit("tool.input", tool=fn.__name__, arguments=value(dict(bound.arguments), full=True))
            result = await fn(*args, **kwargs)
            recorder.emit(
                "tool.output",
                tool=fn.__name__,
                result=value(result, full=True),
                duration_ms=round((time.perf_counter() - start) * 1000, 3),
            )
            return result
        except BaseException as error:
            recorder.emit(
                "tool.error",
                tool=fn.__name__,
                exception={"type": type(error).__name__, "message": str(error)},
                duration_ms=round((time.perf_counter() - start) * 1000, 3),
            )
            raise
        finally:
            _request.reset(token)

    return wrapped


def main():
    """A separate live raw log viewer; does not import/start the automation server."""
    parser = argparse.ArgumentParser(description="Read winsight debug JSONL (latest session by default).")
    parser.add_argument(
        "path", nargs="?", help="trace file; defaults to newest in LOCALAPPDATA/winsight/debug"
    )
    parser.add_argument(
        "--follow", action="store_true", help="keep showing new events live; Ctrl+C stops the viewer"
    )
    parser.add_argument("--tools-only", action="store_true", help="show only tool inputs, outputs and errors")
    parser.add_argument("--request", help="show events for one request_id")
    args = parser.parse_args()
    path = Path(args.path) if args.path else None
    if path is None:
        folder = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "winsight" / "debug"
        files = list(folder.glob("trace-*.jsonl"))
        if not files:
            parser.error("No trace found. Enable --debug in the MCP server config and restart it first.")
        path = max(files, key=lambda p: p.stat().st_mtime_ns)
    try:
        with path.open(encoding="utf-8") as stream:
            pending = ""
            while True:
                line = stream.readline()
                if not line:
                    if not args.follow:
                        break
                    time.sleep(0.1)
                    continue
                pending += line
                if not pending.endswith("\n"):
                    continue
                event = json.loads(pending)
                if (not args.tools_only or event["event"].startswith("tool.")) and (
                    not args.request or event.get("request_id") == args.request
                ):
                    print(pending, end="", flush=True)
                pending = ""
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError) as error:
        parser.exit(1, f"Cannot read debug log: {error}\n")


if __name__ == "__main__":
    main()
