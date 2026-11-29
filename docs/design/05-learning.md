# 5. Learning

An agent that has done a task before should not have to explore again. Winsight keeps three kinds of local
memory. All of them store **structure** (which control, what it revealed), never content (what was typed or read).

```mermaid
flowchart LR
    act["Actions that ran"] --> tmap["Transition map<br/>action → what it revealed"]
    act --> sgraph["Screen graph<br/>screens and the actions between them"]
    runs["Runs that succeeded"] --> routes["Route graph<br/>templated flows with a track record"]
    tmap --> map_tool["map()"]
    sgraph --> paths_tool["paths(goal)"]
    routes --> routes_tool["routes() / run_route()"]
```

## Templates, not recordings

A memory is only useful if it transfers. "Like this video, liked by 1,204 people" and the same button on another
video are one action. Winsight stores templates:

- **Element ids become role and name,** because ids do not survive sessions.
- **Numbers in labels become `#`,** so counters and dates do not split one control into many.
- **Request-specific values become `$parameters`.** Free text, file paths and the values of `set_value`, `type` and
  `select` steps are replaced by parameters. The values seen are kept only as local examples.
- **Browsers are keyed by the kind of page** (the active tab's site and route), not the window title.

## The route graph (`experience.py`)

A run with an `intent` ("send a file to a chat") that succeeds is stored as a **route**: its templated steps, its
parameters, the app and window it ran in, and its record. Routes are ranked by strength:

```text
strength    = reliability × confidence × recency × failing_now
reliability = (ok + 1) / (ok + fail + 2)        success rate, smoothed so one run proves little
confidence  = 1 − 1 / (2 + ok)                  more successes, more trust
recency     = 0.5 ^ (days since last success / 21)
failing_now = 0.5 if the last failure is newer than the last success, else 1
```

`routes(query)` ranks stored routes by how well their intent and steps match the request, then by strength.
`run_route(id, params)` fills the parameters and runs the steps through `run()`, so every check and recovery rule
still applies. The outcome feeds back: success strengthens a route, a failure records why and weakens it. The
second time an agent does a task, it is usually one call.

## The transition map (`learn.py`)

For each action Winsight performs, it records what the window looked like before and what appeared, disappeared,
opened or closed after, under the action's template. `map(app)` shows this to the agent ("clicking `menuitem
"File"` reveals New, Open, Save As…"), so it can plan a `run` before touching anything. Hover, focus and scroll are
not recorded: they rarely reveal anything worth planning around.

## The screen graph (`screens.py`)

The transition map knows single hops. The screen graph connects them into paths.

- **A screen** is the set of its stable labels: buttons, tabs, menu items, fields. List rows and text are left
  out, because they change and hold people's content.
- **Two observations are the same screen** when their label sets overlap by at least 60% (Jaccard similarity) and
  the second does not add five or more controls, which would mean a menu or pane opened over it.
- **Edges** are actions between screens, with how often each was seen and who did it.

`paths(goal)` searches breadth-first from the current screen and ranks the screens it reaches by how much of the
goal's wording their labels cover. It returns the steps to get there, with the evidence for each.

## Optional learning

Two sources of learning are off unless the user turns them on:

- **Watching the user** (`WINSIGHT_WATCH=1`) records which control the user clicked and what appeared. It never
  records typed characters or password fields, and skips denied apps.
- **Background peeking** opens menus and dropdowns to see what they contain, then closes them. It never presses
  buttons, toggles, selects or types. It runs only while the user is idle, preferably on a hidden second desktop
  with a separate copy of the app, and stops the moment the user touches the mouse or keyboard.

Next: [Safety and trust](06-safety.md).
