# 7. By design, not by hardcoding

Desktop automation has a familiar failure mode. Something breaks in one app, someone adds a special case for that
app, and the special cases pile up until nobody knows which ones still matter. Each patch fixes one symptom in one
version of one app, and the next app with the same underlying problem breaks again.

Winsight follows the opposite rule (R6): **when something fails, find the property of the situation that caused
it, and write the rule for every situation with that property.** The test of a fix is whether it would have
handled an app nobody has tried yet.

## The principles

1. **Model the cause, not the symptom.** Ask why the action failed in general terms (the field only hears typed
   edits; the item's default action opens it) rather than where it failed (Notepad, File Explorer).
2. **Key rules on properties every app has.** Role, pattern support, runtime id, parent role, on-screen area,
   process, window ownership. Never on an app's name, window title or a label's wording.
3. **When the evidence is ambiguous, refuse.** Two candidates for a stale id, two files that could match a display
   name: the answer is "unknown" and a fresh look, never a guess.
4. **Check outcomes against independent evidence.** The read-back of a field, the files on disk, the state after
   the action, not the fact that the call returned.
5. **Test the rule, not the app.** Each fix has a regression test built from generic fake elements, so the rule is
   pinned down independently of any one app version.

## Case studies

Each case below is a real failure found in long, multi-step desktop trials. The "patch" column is the fix you could
have written in five minutes. The "rule" column is what Winsight does instead.

| Failure | The patch | The rule |
|---|---|---|
| A rename was reported verified, but the file on disk was `item-03.txt.txt` | Strip `.txt` before comparing in File Explorer | **Sources of truth.** A provider maps displayed items to real identities; checks compare against the real identity. Explorer is the first provider, and any app whose display can differ from its data can have one |
| A Save dialog saved under its old name although the file-name box showed the new one and read back as set | Special-case the Save dialog: type into it | **Fields inside a combo box report edits to their owner only when typed.** Every such field is typed and read back, as web fields are, in any app. The check uses the field's role and its nearest named ancestor in Winsight's own element tree, so it works through both the Python reader and the native core |
| Clicking a file in File Explorer opened it in another app | Never Invoke in Explorer | **An item's Invoke is its default action, not a click.** Items that offer both Invoke and Select get a real single click, so they do what a click does in their app: select in Explorer, launch in a Start-menu result |
| Clicking a dialog's "OK" closed a tab instead | Re-read Notepad after dialogs | **A named control whose name changes under the same runtime id is a different control.** Frameworks recycle element objects; the id is refused instead of following the object |
| Reading an editor after a tab switch returned the previous tab's text | Re-snapshot after switching tabs | **Hidden is not gone.** An element with no area on screen hands over to its visible twin; an element that is merely scrolled away keeps its size and its id |
| Settings and Calculator were reported as blocked by a dialog that did not exist | Ignore "Settings" and "Calculator" windows | **An app's inner window named like the app is its content, not a dialog,** and a dialog counts only while it is on screen with an area |
| A step aimed at one app found its target in the window the user was watching | Exclude the browser | **A step searches its own app and windows opened during the run,** never an unrelated window the user had open |
| Typing continued into another window after focus moved | Re-focus before typing | **Typing checks before each part that its window is in front,** and stops with an exact account of what was sent |
| Typed newlines vanished; the step still passed | Add a delay in Notepad | **Newlines are sent as the Enter key they stand for, and typed text is read back.** Missing text fails the step |
| An expectation of `item-05.txt` was met by `item-05.txt.txt` | Compare file names case by case | **Lookups are lenient, checks are exact.** A check matches the whole name unless the step asks for a looser match |
| A dialog handler clicked a button, then the same step tried to click it again | Make that step optional | **A step the handler already did is marked done,** compared by action, target, value and window |

## Where names do appear, and why

Some lists do name apps: the deny list (password managers, credential prompts), the click-only list (IDEs and
terminals), and the set of browsers whose page Winsight reads separately from their toolbar. These are **policy
and classification**, not behavior patches. They say which apps a rule applies to, they are configurable, and none
of them changes how an action works or how a result is judged. A new browser or terminal is added to a list; no
code path changes.

Sources of truth are per application by nature: only File Explorer knows a folder's real file names. The
**mechanism** is general (a provider interface, real identities on elements, exact checks against them), and the
provider for one app is the data it plugs in.

## What this buys

- **Fixes carry over.** The combo-box rule fixes every Open and Save dialog in every app, and any other control
  built the same way.
- **Failures are honest.** When a rule cannot decide, the agent hears "unknown" or "refused", with the reason,
  instead of a confident wrong answer.
- **The code stays small.** No growing table of app quirks to maintain, and each rule has one test that explains it.

Next: [Tradeoffs and evidence](08-tradeoffs-and-evidence.md).
