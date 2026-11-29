# 2. Architecture

## Overview

```mermaid
flowchart LR
    agent["AI agent<br/>(Claude, Codex, Cursor, ...)"] -- "MCP tool calls (JSON)" --> server
    server -- "text observations and reports" --> agent
    subgraph winsight["Winsight (local process, the user's account)"]
        server["server.py<br/>24 MCP tools"] --> worker["UIA worker thread<br/>one at a time, with a deadline"]
        worker --> flows["flows.py<br/>run(): steps, checks, recovery"]
        worker --> engine["engine.py<br/>read, identify, act, settle"]
        flows --> engine
        engine --> truth["truth.py<br/>sources of truth"]
        engine --> watch["watch.py<br/>change events"]
        engine --> memory["learn / screens / experience<br/>local JSON memory"]
    end
    engine -- "UI Automation, SendInput" --> apps["Windows apps"]
    engine -- "named pipe, one client" --> core["winsight-core.exe<br/>(uiAccess, optional)"]
    core --> admin["Administrator windows"]
```

An MCP client starts Winsight as a local process and sends tool calls over standard input and output. Every
call becomes text: an observation, a report of what a step did, or an `error:` line. Winsight never returns raw
accessibility objects or screenshots unless the agent asks for one.

## Components

| Component | Module | Responsibility |
|---|---|---|
| MCP server | `server.py` | Defines the tools, validates arguments, gives each request a deadline, and turns every failure into text |
| Worker | `server.py` (`_Worker`) | Runs all UI Automation work on one thread, so COM objects never cross threads |
| Request control | `execution.py` | A per-request cancellation flag and deadline, checked immediately before any input is dispatched |
| Engine | `engine.py` | Reads windows, assigns element ids, renders observations, performs actions, waits for the app to settle |
| Flows | `flows.py` | Multi-step `run()`: selectors, waits, expectations, dialog handlers, recovery, saved recipes |
| Sources of truth | `truth.py` | Maps what an app displays to what an item really is, where the display can mislead |
| Change watcher | `watch.py` | Subscribes to Windows change events, so waiting costs nothing while an app is quiet |
| Input | `inputs.py` | Keys, text and mouse through `SendInput` |
| Memory | `learn.py`, `screens.py`, `experience.py` | What actions reveal, which screens connect, and which flows worked, stored as JSON |
| Native core | `core.py`, `native/core` (C#) | Optional helper with uiAccess that reaches administrator windows |
| Fallbacks | `ocr.py`, screenshot tool | Text from pixels, for apps with no accessible controls |

## Processes and threads

| Runs as | Does | Why it is separate |
|---|---|---|
| MCP event loop | Receives requests, enforces deadlines | It must stay responsive even when an app hangs |
| UIA worker (one thread) | Every read and action | UI Automation objects are bound to the thread that created them. One worker also means two requests never act on the desktop at once |
| Change watcher | One WinEvent hook, counting change events per process | Hooks need their own message loop |
| `winsight-core.exe` (optional) | Reads and acts on windows that ordinary processes cannot reach | Windows grants this ability (uiAccess) only to a signed program in a protected folder |

**When an app hangs.** A UI Automation call into a frozen app can block for a long time, and a blocked COM call
cannot be killed safely. Winsight therefore gives each request a deadline. When it passes, the request is
cancelled, which stops any further input from being dispatched (`execution.dispatch` checks the flag right before
each action). The stuck call is quarantined until it returns, and no second worker is started to race it. The
agent is told plainly that earlier input may already have been sent.

## A request, end to end

```mermaid
sequenceDiagram
    participant A as Agent
    participant S as server.py
    participant F as flows.py
    participant E as engine.py
    participant W as Windows app
    A->>S: run(steps, window)
    S->>F: on the worker, with a deadline
    loop each step
        F->>E: locate selector in the step's window
        E->>W: read (one batched request)
        F->>E: perform action
        E->>W: Invoke / SetValue / SendInput
        E->>W: wait for change events to go quiet, read once
        F->>E: check the step's expectation
    end
    F-->>S: report: done / FAILED at step k, sent?, verified?
    S-->>A: text
```

## Reaching administrator windows

Windows' User Interface Privilege Isolation stops a normal process from reading or sending input to a
higher-integrity window. The accessibility tree comes back empty and input is dropped without an error.

Winsight decides per window (`core.routes`). A window it can reach is handled in Python. A window whose process
runs at a higher integrity level is routed to `winsight-core.exe`, a small C# program with the uiAccess flag. The
core returns the same element fields the Python reader produces, so ids, flows, checks and learning work the same
for both. The core still runs as the normal user, never as administrator. Its protections are in
[Safety and trust](06-safety.md).

## Where data lives

All state is local, in `%LOCALAPPDATA%\winsight\`: an audit log of actions, the learned maps and routes, saved
recipes. Nothing is uploaded by Winsight. The MCP client does send tool output to its model provider; see
[privacy](../privacy.md).

Next: [Observing apps](03-observing.md).
