# 8. Tradeoffs and evidence

## Compared with screenshot-driven agents

| | Screenshot and click | Winsight |
|---|---|---|
| What the agent reads | Images of the screen | Compact text: roles, names, states, ids |
| How it targets | Pixel coordinates guessed from an image | Controls by identity or role and name |
| What a check means | The agent judges a picture | A state read from the app, or a source of truth such as the file system |
| Multi-step work | One screenshot and one action per round trip | Many steps in one call, with a check per step |
| Repeated attempts | Up to the agent's judgment | A step that already sent is never repeated automatically |
| Administrator windows | Input is dropped by Windows | Reached through the optional uiAccess core |
| Apps without accessibility (games, canvases) | Works | Needs the OCR and screenshot fallback |
| Cost of a look | An image per observation | Text; unchanged windows are reused from cache |

Neither approach wins everywhere. Pixels cover anything visible; accessibility gives identity, state and certainty
where an app exposes them. Winsight uses accessibility first and falls back to OCR and screenshots.

## What was measured

Ten multi-stage desktop tasks were run with both approaches, each result checked by a script against the end
state (files on disk, window titles, processes, system APIs). The full tables, methods and caveats are in
[benchmarks](../benchmarks.md). In short:

- **Where both could do the task** (Notepad, Calculator, Settings), both passed, in similar time and number of
  calls. The screenshot approach needed 20 images; Winsight needed none.
- **Where the tasks needed File Explorer input, a browser form or an administrator window,** Winsight passed all
  seven. The screenshot tooling in that setup could not type in Explorer, could only read the browser, and could
  not control the administrator window, so it completed two of them. That is a measure of reach in that setup,
  not of reasoning.
- **Screenshots were faster on some tasks,** and used fewer calls on two. Winsight's counts were inflated by
  retries around bugs the same trials uncovered. Those bugs became the rules in
  [chapter 7](07-by-design-not-hardcoding.md).

One agent, one run per task per approach, and a desktop that was in use at the time: this is directional evidence,
not a benchmark score.

## Costs of this design

- **Accessibility coverage varies by app.** Apps that expose little or nothing need the visual fallback.
- **Caution costs completions.** Refusing an ambiguous id, or not repeating a step whose effect is unknown, sometimes
  stops a task that a bolder system would have finished, and occasionally finished wrongly.
- **Physical input needs the foreground.** Real clicks and typing need the target window in front, so a user
  working at the same time can interrupt them. Winsight stops rather than typing into the wrong window.
- **Sent input cannot be recalled.** A deadline stops further input; it cannot undo what already reached an app.
- **Learning is per machine.** Routes and maps are local; nothing is shared between users.
- **The native core needs a one-time elevated install** to get the uiAccess signature and protected folder.

## Verifying the claims yourself

- Unit tests (`python -m pytest -q`) pin each rule with generic fake elements, independent of app versions.
- The [usage guide](../usage.md) shows how to read observations and reports, including whether each step was sent
  and verified.
- `actions.log` in `%LOCALAPPDATA%\winsight\` records every action Winsight took.

Back to the [design overview](README.md).
