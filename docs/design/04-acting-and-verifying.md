# 4. Acting and verifying

This chapter covers R2 (confirmed only when checked), R3 (never repeat a sent action blindly) and R5 (input
never lands in the wrong window).

## Selectors: finding is lenient, checking is strict

A step names its target by role and name rather than by id, because names survive between sessions and ids do
not.

| Form | Matches |
|---|---|
| `button "Save"` | role `button`, name `Save` |
| `button ~"Continue as"` / `menuitem ^"Log"` | name contains / starts with |
| `#SearchBox` | automation id |
| `text ~"minutes" [2]` | the second visible match in reading order |
| `e42` | an id from the last observation |

`within` limits a target to a named container (one document, one chat), so a common label like "Send" cannot be
found in the wrong panel. Text inside an input never matches a button: a typed word is not a control.

The same selector is used in two different ways, and the rules differ on purpose:

- **To find something to act on,** an exact name beats a prefix, which beats a substring. Being lenient here helps,
  because the agent sees the candidates and the action reports what it hit.
- **To check a result** (`expect`), the name must match exactly unless the step asks for `~` or `^`, and a [source
  of truth](03-observing.md#when-the-display-is-not-the-truth) is used where there is one. An expectation of
  `item-05.txt` is not met by `item-05.txt.txt`. A check that passes for the wrong thing is worse than no check.
  When an exact check fails only because the display differs from the real name, the error says so
  (`listitem "a" is the file "a.jpg": check for that name`).

## Which window a step may touch

A step that names a window looks in that window first. Flows sometimes hop between apps (an app opens a browser to
sign in), so the focused window is searched too, but only if it belongs to the same app or opened during this run.
A window the user was already using, a video or a chat, is never searched. A look-alike button there can never be
clicked by a step meant for another app. When a step fails, the error names the window it was aimed at.

## How actions are performed

UI Automation offers *patterns*: Invoke, Toggle, Select, Value, ExpandCollapse. They act on a control directly,
without the mouse. Physical input (`SendInput`) imitates the user. Each action uses whichever one reproduces what
the user would cause, and checks it:

| Action | Mechanism | The rule behind it |
|---|---|---|
| `click` on a button | Invoke, on its own thread, bounded to 1.5 s | Invoke can block until a dialog it opened closes; the worker must not block with it |
| `click` on a list, tree or data item | a real single click | An item's Invoke is its *default action*, which in File Explorer opens the file. A click must do what a click does in that app: select in Explorer, launch in a Start-menu result |
| `click` on web content | a real click | Pages listen for mouse events; pattern calls change accessibility state without running the page's handlers |
| `click` when Invoke fails | a real click, only if the control is still there and enabled | An error from Invoke often means it worked and the dialog closed. Never click twice |
| `set_value` | ValuePattern, read back; otherwise select-all and type, read back | Web fields, and fields inside a combo box (a Save dialog's file name), hear about edits only when typed. A programmatic value would show, read back as set, and be ignored |
| `type` | focus confirmed first, newlines as Enter, read back | Typing into a control that does not have focus types somewhere else |
| `toggle`, `select`, `expand` | the pattern; a menu that ignores Expand is checked by what opened | An app's reported state is not trusted on its own |

**Physical input is guarded.** Before a click, the target is brought into view and must stop moving, its window is
brought to the front, and the click point must hit that window (`WindowFromPoint`), not one covering it. Typing
checks before each part that its window is still in front. If focus moved, typing stops and the error says how
many characters were sent.

**Typed text is checked.** After typing, the field is read back. If the text is not there (a dropped character, a
newline the app ignored), the step fails instead of passing.

## `run()`: a flow in one call

```mermaid
flowchart TD
    start([step]) --> pre{"on-handler trigger showing?<br/>(an expected dialog)"}
    pre -- yes --> handle["run its handler steps"] --> same{"handler already<br/>did this step?"}
    same -- yes --> done
    same -- no --> locate
    pre -- no --> locate["locate the target<br/>wait until ready"]
    locate --> act["act (sent = true once dispatched)"]
    act --> expect{"expect given?"}
    expect -- no --> done([step done: sent])
    expect -- holds --> verified([step done: verified])
    expect -- fails --> failed([FAILED: sent, not verified])
    locate -- "failed before sending" --> retry{"retries left?"}
    retry -- yes --> locate
    retry -- no --> failed2([FAILED: nothing was sent])
```

A run takes a list of steps (`click`, `set_value`, `type`, `key`, `wait`, `extract`, `launch`, ...), each with
optional `expect`, `timeout`, `window` and `within`. It runs on the server, so the agent pays one round trip for
the whole flow instead of one per click.

**Two different outcomes per step.** Every step records whether its input reached the app (`sent`) and whether
its expectation held (`verified`). A keystroke that changed nothing is *sent, not verified*, and the report says
so. `expect_new` goes further: it needs more matching results than before the step, so an old message or a draft
cannot satisfy it.

**Recovery that cannot duplicate.**
- A step that failed **before** sending anything (the window was recreated, the tree could not be read) is retried
  up to twice, after re-binding the window.
- A step that **already sent** is never repeated automatically. The report names the step and says that it was
  sent, so the agent can inspect the result before deciding anything.
- `on` handlers answer expected dialogs whenever they appear, at most 4 times per run. If a handler already did
  exactly the next step, that step is marked done rather than repeated against whatever replaced the dialog.

**Deadlines.** The whole run gets a time budget derived from its step timeouts, capped at 900 s. When it runs out,
no further input is dispatched; work already in progress is quarantined, as described in
[Architecture](02-architecture.md#processes-and-threads).

**The report.** `status: done` or `FAILED at step k`, how long it took, how many steps were verified, retries,
the steps done, what changed in the window, and for a failure, whether its action was sent:

```text
status: FAILED at step 3 of 5 after 7.2s · verified 1 · retries 0
resume: steps 1-2 done (do not send again); step 3 failed, its action WAS sent but the expected result did not appear
```

Next: [Learning](05-learning.md).
