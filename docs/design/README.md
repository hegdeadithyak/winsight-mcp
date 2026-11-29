# Winsight system design

Winsight lets an AI agent operate Windows desktop apps. This guide explains how it is built and why: which
problem each part solves, the rules behind it, and what it deliberately does not do.

One idea runs through the whole design. **An agent should act on what an app *is*, not on what it looks like,
and a result counts only when the system can confirm it.** Winsight reads apps through Windows UI Automation
(the accessibility interface screen readers use), addresses controls by identity, and checks the outcome of each
step. Where the screen is not the truth (a hidden file extension, a recycled control), the system asks a better
source instead of trusting the display.

The second idea is how problems get fixed. **Winsight fixes a class of failure with a rule, not a special case.**
When a Save dialog ignored a file name, the fix was not "special-case Notepad's Save dialog". It was a rule
about every field that sits inside a combo box. [Chapter 7](07-by-design-not-hardcoding.md) walks through these
decisions.

## Chapters

| # | Chapter | Answers |
|---|---|---|
| 1 | [The problem](01-the-problem.md) | Why desktop agents fail, and what Winsight must guarantee |
| 2 | [Architecture](02-architecture.md) | The components, the processes and threads, and how a request flows |
| 3 | [Observing apps](03-observing.md) | How a window becomes compact text, and how controls keep their identity |
| 4 | [Acting and verifying](04-acting-and-verifying.md) | How actions are dispatched, checked, and never silently repeated |
| 5 | [Learning](05-learning.md) | How flows that worked become reusable routes and maps |
| 6 | [Safety and trust](06-safety.md) | What Winsight refuses to do, and where its trust boundaries are |
| 7 | [By design, not by hardcoding](07-by-design-not-hardcoding.md) | Real failures and the general rules that fixed them |
| 8 | [Tradeoffs and evidence](08-tradeoffs-and-evidence.md) | Where it is better, where it is not, and how that was measured |

## Reading paths

- **Evaluating Winsight:** 1, 7, 8.
- **Building an agent on it:** 1, 3, 4, then the [usage guide](../usage.md).
- **Contributing to it:** 2 through 7, then [CONTRIBUTING](../../CONTRIBUTING.md).

Module names in this guide (`engine.py`, `flows.py`, ...) refer to `src/winsight/`. Values quoted here, such as
timeouts and thresholds, are the defaults in the current source.
