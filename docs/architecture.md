# Architecture and failure handling

This page is a summary. The [system design guide](design/README.md) covers each part in depth.

The MCP client starts a local Python server. The model sends tool arguments; the server resolves a target window, reads its UI Automation tree and returns a compact observation. Actions use supported accessibility patterns where possible, with physical input paths when appropriate. The application remains responsible for its own behavior.

```text
AI model ↔ MCP client ↔ server/worker ↔ UI Automation / input ↔ Windows app
                            ↓
                  compact observations and changes
```

`server.py` defines tools and serializes worker execution. `engine.py` reads controls, maintains identities and resolves selectors. `flows.py` validates and executes multi-step plans and expectations. `execution.py` supplies request-local cancellation/deadlines. `inputs.py` sends physical input. Optional native helpers accelerate supported observation paths; screenshots/OCR cover weak accessibility.

## Target identity

Controls can disappear, be recreated or share a label. Resolution considers the target window, runtime identity, role/name, automation id and named ancestor context. `within` narrows a search. A stale element must not silently transfer to a different conversation or panel. Ambiguous context requires a fresh observation.

## Observations and caching

Runtime-id deduplication avoids listing the same accessible control twice while retaining distinct controls with equal labels. Batched property reads reduce cross-process work. Caches reduce redundant observations, subject to invalidation, change events and age limits. Outcome verification obtains current state. Changes are rendered compactly to reduce repeated model input.

## Side effects and deadlines

Flow validation happens before dispatch. Expectations distinguish an accepted action from its visible outcome. A failed Invoke after dispatch is uncertain and must not trigger an automatic second physical click.

Queueing and execution share a deadline. Cancellation blocks later guarded dispatch, and unfinished worker calls are quarantined so a replacement does not race them. An in-progress COM call cannot be forcibly recalled safely. If it never returns, a server restart may be necessary. Already sent input is not undone.

These choices favor avoiding duplicate side effects over automatically completing every task. They impose real limits: conservative target recovery can fail, count-based new-result checks can miss virtualized changes, and inaccessible apps still require visual interaction.

## Engineering validation

Regression tests cover target scope, stale recovery, cancellation, uncertain outcomes, deduplication and observation caches. Tests using fake UIA objects establish engine behavior; they do not establish compatibility with every real Windows app. Real-desktop trials and repeatable profiles are separate evidence.
