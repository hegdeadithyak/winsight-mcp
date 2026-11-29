# 1. The problem

## How desktop agents usually work

Most agents that operate a desktop work from pictures. They take a screenshot, ask a vision model where a button
is, click at those coordinates, take another screenshot, and decide whether it worked. This loop is general (it
works on anything visible), but each part of it has a cost:

| Step of the loop | What goes wrong |
|---|---|
| Find the target in an image | Small or similar controls are confused; a moved window or a scaled display moves the target |
| Click at coordinates | Another window can be on top; the control can move between the screenshot and the click |
| Look again to see what happened | Every check is another image; long tasks send dozens of them |
| Decide it worked | The agent judges a picture. A dialog that looks right can hide a wrong file name, a dropped line or an unsent message |

Two further limits are structural. **Some windows cannot be reached at all.** Windows protects administrator
windows (Task Manager, installers) from ordinary processes, so their input is dropped. **And some apps show
something other than the truth.** File Explorer hides known file extensions by default, so a file named
`report.txt.txt` is displayed as `report.txt`. An agent that trusts the display reports the wrong rename as
success.

## What Winsight is

Winsight is a local MCP server. An AI client starts it as a process on the user's Windows machine. The agent
calls its tools (`list_windows`, `snapshot`, `run`, ...) and gets text back:

```text
w1 "Calculator" CalculatorApp.exe
e1 button "Clear"
e2 button "Seven"
e3 text "Display is 0"
```

The agent addresses `e2` or `button "Seven"`, not a pixel. A multi-step job is sent as one `run` with checks, and
the reply says what was done, what changed and what was confirmed.

## Requirements

These are the properties the design must provide. Later chapters refer back to them.

| Id | Requirement | Why |
|---|---|---|
| R1 | **Observations are compact text with stable identities** | An agent reads text cheaply and precisely; ids let it refer to a control across turns |
| R2 | **A result is reported as confirmed only when it was checked** | "The key was sent" and "the field now says this" are different claims |
| R3 | **No action is repeated without knowing the first one failed** | Sending a message or a payment twice cannot be undone |
| R4 | **The system checks a source of truth when the display can mislead** | The screen is a rendering, not the data |
| R5 | **Input never lands in an unintended window** | Another window can take focus at any moment, often the user's own |
| R6 | **Fixes are general rules, not app-specific patches** | Patches pile up and break on the next app or version; rules carry over |
| R7 | **Everything runs locally, and app content is untrusted** | Desktop text can contain instructions aimed at the agent |
| R8 | **Reach every window the user can, without running as administrator** | Elevated helpers should not have to be trusted with the whole machine |

## Non-goals

- **Not a test framework or an RPA recorder.** Winsight serves an AI agent deciding step by step, not a fixed
  script. (It can save and replay flows; see [Learning](05-learning.md).)
- **Not a replacement for screenshots everywhere.** Apps that expose no accessibility tree (many games and
  canvases) still need pixels. Winsight provides OCR and screenshots as a fallback, and says when it needs them.
- **Not transactional.** An action that reached an app cannot be undone by Winsight. The design makes such
  actions visible and avoids repeating them; it cannot roll them back.
- **Not cross-platform.** It is built on Windows UI Automation, Win32 and WinEvents.

Next: [Architecture](02-architecture.md).
