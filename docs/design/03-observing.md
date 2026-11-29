# 3. Observing apps

This chapter covers requirement R1 (compact text with stable identities) and R4 (a source of truth where the
display can mislead).

## From a window to text

```mermaid
flowchart LR
    win["Window"] --> read["One batched UIA read<br/>of the whole subtree"]
    read --> tree["Element tree<br/>(role, name, state, rect, runtime id)"]
    tree --> truth["Sources of truth<br/>add real identities"]
    truth --> render["Renderer<br/>drop noise, assign ids"]
    render --> obs["Observation text<br/>or a diff since the last one"]
```

**One cross-process request per window.** Asking an app about its controls one property at a time costs a
round trip per property, and a window can have thousands. Winsight builds one UI Automation cache request that
fetches every property it needs for the whole subtree in a single call. Properties most elements never need are
converted from COM values only when something asks for them.

**Reading around broken branches.** Some hosting layers (for example WinUI apps that embed web content) fail a
whole batched read because one branch errors. Winsight then reads that window one child at a time and remembers
which window classes need this, so only the broken branch is lost. Chromium builds its accessibility tree lazily,
so a browser window that is nearly empty on the first read is read again briefly.

**Rendering.** Hidden elements, decorative roles (scrollbars, separators, tooltips) and repeated text are dropped.
Long navigation areas are shortened, and a collapsed part says how to open it (`… +40 more: snapshot(root=e12)`).
A control that the tree reports twice under one runtime id is listed once; two different controls with the same
label are both kept.

## The observation format

```text
w3 "data.txt - Notepad" Notepad.exe [focused] rev 4 · 25 elements
situation: focus e99 document "Text editor" · BLOCKING dialog e103 "Save changes?" [e104 Save] [e105 Don't save]
e115 list #TabListView [scrollable]
 e105 tabitem "data.txt. Modified." [selected]
e99 document "Text editor" [1401 chars; read(e99) for text] [focused]
```

- **Header:** window id, title, process, flags, and a revision number that increases with each look.
- **Situation line:** what has keyboard focus, and anything that blocks the window: an owned dialog window, or a
  dialog drawn inside it, with its buttons. A dialog counts only while it is actually on screen, and an app's own
  content window (Settings and Calculator draw inside a frame window of the same name) is not a dialog.
- **Element lines:** `id role "name" [states]`, indented by depth. Long values are summarised with how to read them
  in full.
- **Diffs:** after an action, the agent gets what changed (`+` added, `-` removed, `~` changed) rather than the
  whole window again.

## Identity: ids that stay meaningful

An id is only useful if it means the same control later. Three things break that naive assumption: apps rebuild
controls, apps reuse controls, and apps hide controls. The registry (`engine.Registry`) handles each.

| Situation | Rule |
|---|---|
| The same control is read again | It is keyed by its UI Automation runtime id, so it keeps its id |
| A web app rebuilds a control (new runtime id) | A semantic key (window, role, label, occurrence) hands the new element the old id, but only if the old element is really gone |
| An id is used after its element vanished | It is re-bound only if exactly **one** live element has the same role, name, automation id and named-ancestor context. Two candidates means the id is refused, never guessed |
| An app reuses an element for a different control | The same runtime id now has a different name, such as a dialog's "OK" becoming a tab's "Close Tab". For named controls (buttons, tabs, items, links) that is a different control, and the id is refused |
| A control is hidden, not gone | A tabbed app keeps every tab's editor alive with no size on screen. An element with no area hands over to its visible twin; a scrolled-out element keeps its size and its id |

The asymmetry is deliberate. When unsure, Winsight refuses and asks for a fresh look. A wrong guess would act on
the wrong control, which costs far more than one extra observation.

## When the display is not the truth

UI Automation reports what an app displays. Usually that is the item's identity, but not always. **Sources of
truth** (`truth.py`) are providers that map a window's displayed items to their real identities. The engine
stores the answer on each element, and providers must be cheap and must never break a read: a failure simply
means "no truth here".

The first provider covers File Explorer. The Windows shell reports which folder an Explorer window shows, and the
folder's real names come from disk. With extensions hidden, the real name is the display plus exactly one
extension, when exactly one file fits. If two fit (`a` could be `a.txt` or `a.log`), there is no answer, not a
guess. The observation shows the difference:

```text
situation: file extensions are hidden: [file ...] is a file's real name; a rename box shows the name without its extension
e418 listitem "app" [file "app.log"] · Type · Text Document
```

Checks use the real name (see [Acting and verifying](04-acting-and-verifying.md)), so renaming `report.txt` to
`report.txt.txt` by mistake is reported as a failure instead of a success. The provider is a general mechanism,
not a fix for one dialog: any app whose display can diverge from its data can get a provider of its own.

## Waiting without guessing

After an action, the engine must know when the window has finished reacting. Fixed sleeps are either too short
(the agent reads a half-drawn window) or too long (every step is slow). Winsight listens instead:

- **Change events.** A WinEvent hook counts change events per process. Once a process has been quiet for 0.1 s,
  the window is read once; if a change arrives during that read, it is read again.
- **Untrusted processes are polled.** A process that has never raised events is read until two consecutive
  observations match, for at most 2.5 s by default.
- **Reuse.** While a window's processes stay quiet, the last read is reused for up to 8 s. A repeated look then
  costs microseconds. A read made to check a result is always fresh.

Next: [Acting and verifying](04-acting-and-verifying.md).
