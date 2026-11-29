# Using Winsight

## Observe before acting

`list_windows()` returns window ids, titles and processes. `snapshot(window=...)` returns visible controls such as `e12 button "Save" [disabled]`. Use `find` for a control in a large window, `snapshot(root=...)` for one section, and `read` for long text.

Ids refer to observed controls. For reusable flows prefer semantic selectors: `button "Save"` for an exact name, `button ~"Save"` for a substring, `button ^"Save"` for a prefix, and `#automationId` when available. Selectors and names must come from the actual app, not from a guessed example.

## Run and verify

`act` performs one action. `run` accepts a list of steps and returns what completed, what changed, and where execution stopped. Common steps include `click`, `set_value`, `type`, `key`, `wait` and `extract`. Consult the MCP tool schema and skill for the current complete arguments.

Use `within` to restrict a target to a named container. `expect_within` scopes the result check. `expect_new` requires an increased count of matching visible results relative to the pre-action baseline; it can conservatively fail when a virtualized app removes old items.

```json
{
  "wait": "button \"Save\"",
  "within": "document",
  "until": "enabled"
}
```

The example is illustrative: not every app puts Save inside a document. Inspect the app's structure first.

An expectation proves that the specified UI state was observed. It is not a server-side delivery receipt, a saved-file integrity check, or proof of business success. Choose verification appropriate to the task.

## Recover carefully

After a stale target, re-observe its context. Do not choose another same-named button in an unrelated panel. After a flow failure, read which steps were sent and resume only the remaining work. If an action may already have happened, inspect its effect before trying again. Timeout does not roll back input.

Physical keyboard and mouse actions may need foreground focus. Avoid using the computer concurrently with an agent performing input. Use read-only observations for an initial connection test.

## Debugging

Start the server with `--debug` only when tracing is needed. Traces can contain function arguments, results, desktop text and paths. They are local diagnostics and can be large. They do not include the model's private reasoning or necessarily its full conversation. Keep them out of public bug reports unless reviewed and sanitized.
