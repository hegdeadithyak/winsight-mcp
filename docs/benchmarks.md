# Benchmarks and token measurements

These are historical local trials, not a leaderboard or a controlled comparison of GPT and Claude. Task completion, time, tool calls, images and tokens measure different things. No chat run below exposes actual billed model usage. The results include failures, regressions and cases where screenshots performed better.

| Study | Scope | Outcome verification | Token evidence |
|---|---|---|---|
| GPT Calculator pilot | 2 tasks, both arms, one continuing chat | UIA expectations / visual inspection | Local tokenizer proxy |
| Complex desktop tasks | 10 multi-stage jobs, both arms | Script checks against final state | Not recorded per task |
| Earlier Claude session | 10 tasks, both arms | Script checks and requested replies | Not recorded per task |
| VS Code folder task | Original and post-fix Winsight runs; one screenshot run | Observed result | Historical heuristic estimates |
| Messaging exchange | 10 Winsight calls | UI observation; not a delivery receipt | Text payloads counted locally |

Task families span Calculator, Notepad, Settings, File Explorer, a browser and Task Manager. Different studies used different versions and permissions. Do not combine their pass rates or infer a model-wide speedup.

## GPT Calculator pilot

A real Windows Calculator pilot ran in one GPT chat on 2026-11-29. Two addition tasks were performed once with each tool workflow in ABBA arm order.

| Task | Winsight time | Screenshot time | Both correct |
|---|---:|---:|---|
| 3 + 7 | 7.791 s | 38.060 s | Yes |
| 4 + 8 | 5.962 s | 41.650 s | Yes |

Each task used five button clicks, including Clear. Winsight used a snapshot and one batched run with a final UIA expectation: two UI API calls. Screenshot mode used an initial screenshot and five click/screenshot pairs: eleven UI API calls and six images. GPT visually inspected the screenshot result. There was no independent scripted outcome verifier.

These are workflow measurements, not an isolated vision-versus-accessibility experiment. The screenshot tooling required an observation after every action. Both arms shared conversation history and a growing Calculator history. The first Winsight time also includes unrelated window-discovery work. The exact deployed model identifier and billed usage were unavailable. No statistical confidence interval or general speedup claim is justified.

A text tokenizer proxy counted 748 and 792 tokens for each Winsight snapshot plus result, and 55 tokens for each run's arguments. These exclude tool schemas, system instructions, conversation replay, reasoning and wrappers. Image token usage was unavailable. They cannot establish billed-token or dollar savings.

## Complex multi-stage desktop tasks

Run on 2026-11-28/29 by the same session agent, once per task per arm. The retained task rows do not record an exact model identifier; this is not a GPT-specific result. Scripts checked end states through files, window titles, process state or system APIs. Seconds were measured by the runner from setup to verification and include agent deliberation. Calls and images were agent tallies, including retries and cleanup, rather than automatically instrumented API counters.

**Common** means both arms were permitted to perform the task. **Restricted** means the screenshot tool configuration limited Explorer to clicks, the browser to reading, or prevented control of elevated Task Manager. Those are conditions of this run, not universal limits of screenshot agents or Windows apps.

| Task | Group | Winsight: result · seconds · calls | Screenshots: result · seconds · calls · images |
|---|---|---|---|
| Calculate budget, save report in Notepad | Common | Pass · 37.6 · 5 | Pass · 34.7 · 4 · 7 |
| Find/replace 54 occurrences and record count | Common | Pass · 22.1 · 4 | Pass · 56.1 · 9 · 10 |
| Read Settings and save a system report | Common | Pass · 39.7 · 6 | Pass · 21.4 · 3 · 3 |
| Combine release notes from five logs | Restricted | Pass · 56.7 · 12 | Pass · 53.5 · 3 · 7 |
| Sort nine files into named folders | Restricted | Pass · 183.1 · 12 | Blocked: Explorer input restriction |
| Rename six images while preserving order | Restricted | Pass · 18.7 · 1 | Blocked: Explorer input restriction |
| End the higher-PID scratch process | Restricted | Pass · 42.1 · 6 | Blocked: elevated-window input; 3 calls / 3 images |
| Fill, submit, edit and resubmit a local form | Restricted | Pass · 15.2 · 1 | Blocked: browser read-only |
| Count lines in four files and save results | Restricted | Pass · 119.3 · 21 | Pass · 97.2 · 8 · 12 |
| Compute values and create matching folders | Restricted | Pass · 107.1 · 11 | Blocked: Explorer input restriction |

Winsight used zero screenshots in these ten final trials. On the three common tasks, both arms passed: **99.4 s / 15 calls** for Winsight versus **112.2 s / 16 calls / 20 images** for screenshots. Winsight passed all ten final trials; screenshots passed five and were blocked on five. The blocked results are a permissions/reach observation, not five model reasoning failures.

Screenshots were faster on the budget, system-report, release-note and line-count tasks. They also used fewer calls on release notes and line counts. Winsight retries around historical bugs inflated some counts. This is evidence about tradeoffs, not a consistent speed advantage.

An initial Winsight round used an already-running stale server and was excluded from the final ten-trial table. The local-form fixture also needed a fix and rerun. The desktop was used concurrently, causing focus interference. Neither the discarded round nor these final trials establish current-version reliability across all apps. No new desktop mutation benchmark was run for this report.

The [sanitized summary data](data/historical-summary.json) contains numeric rows, including the blocked attempts' timings. It omits device properties, paths, process ids, app text and raw replies.

## Earlier ten-task Claude session

The recorded model was Claude Opus 5.5. One agent performed both arms in the same desktop session. This earlier study is retained to show failures rather than presenting only later successes.

| Task | Winsight | Screenshots |
|---|---|---|
| Multiply 1234 by 5678 | Pass | Pass, after a correction |
| Save three lines in Notepad | Fail: newlines dropped | Pass |
| Rename five files | Fail: incorrect names reported verified | Blocked |
| Read Windows version in Settings | Pass | Pass |
| Count a process group in Task Manager | Fail: no exact count | Blocked |
| Read a browser heading | Pass | Pass |
| Calculate and save a Notepad result | Pass | Fail: saved wrong value |
| Launch Notepad from Start, close without saving | Fail: old session reopened | Blocked |
| Extract an archive into a folder | Pass | Blocked |
| Convert 10 km to miles | Pass | Pass |
| Total | 6 passed / 4 failed | 5 passed / 1 failed / 4 blocked |

The screenshot blocks were tool-policy or elevated-input restrictions. Winsight's false verification and dropped newlines were implementation failures. Its 27-call total was self-counted and excluded verification; screenshot call counts were rough estimates. Prior Notepad sessions contaminated the launch task. These results are not directly comparable with the later complex-task study and are not a current-version score.

## Historical VS Code folder task

This click-only task opened a folder in VS Code from the same intended starting state on 2026-11-22.

| Run | Seconds | Calls | Estimated observation tokens | Failed/retried steps |
|---|---:|---:|---:|---:|
| Winsight before fixes | 143.8 | 7 | ~4,000 | 3 |
| Screenshot workflow | 76.6 | 13 | ~13,100 | 0 |
| Winsight rerun after fixes | 36.7 | 1 | ~540 | 0 |

The original Winsight run lost on time. The rerun followed fixes to menu expansion and visibility handling. Its planning turn was excluded from its timer, while the screenshot timer included its multiple planning turns; the screenshot run was reused rather than repeated after the fixes. Winsight's local test-client overhead and app startup were also included. These timing differences prevent treating the ratio as a controlled speedup.

The token estimates used text characters / 3.5 and an image-area / 750 heuristic from the historical tool. These are neither GPT image-token measurements nor current model pricing rules. They count observations, not full requests, reasoning, tool schemas or conversation replay.

## Token measurements

### Ten-call messaging exchange

A separate real messaging workflow produced ten Winsight calls. Only sanitized tool names and numeric counts are published; contact information, message content and screenshots remain internal. `o200k_base` was applied locally to captured text, once per payload.

| Call | Tool | Argument tokens, model-output proxy | Reply-text tokens, model-input proxy |
|---:|---|---:|---:|
| 1 | list_windows | 10 | 185 |
| 2 | snapshot | 12 | 2,199 |
| 3 | run | 25 | 399 |
| 4 | window | 16 | 409 |
| 5 | run | 35 | 175 |
| 6 | find | 16 | 107 |
| 7 | key | 16 | 287 |
| 8 | run | 60 | 1,024 |
| 9 | find | 21 | 545 |
| 10 | screenshot | 19 | 0 text; image excluded |
| Total | | 230 | 5,330 |

The **5,560 unique text tokens** exclude screenshot image tokens, prompts, full model responses, reasoning, wrappers and repeated history. Tool definitions separately counted 1,957 tokens, server instructions 93 and the skill 3,442 at that revision. They are not added once to imply a bill: clients may load or replay them differently. There is no matched screenshot-only run for this messaging task and no measured debug-on versus debug-off API cost comparison.

### Observation and tool-schema size

| Artifact / method | Before | After | Interpretation |
|---|---:|---:|---|
| Historical tool metadata / character count | 12,235 chars | 5,634 chars | Older 18-tool revision; characters, not tokens |
| Compact tool definitions / `o200k_base` | 1,957 tokens | 1,979 tokens | +22 tokens documenting optional reliability keys |
| Synthetic 2,101-node observation / `o200k_base` | 17,901 tokens | 17,901 tokens | Text unchanged; deliberately uncapped CPU fixture |

Different rows describe different revisions and cannot be combined into one reduction percentage. A larger observation is not necessarily cheaper than an image. The earlier per-window survey demonstrates that:

| Window type | Text tokens, chars / 3.5 | Image tokens, legacy area heuristic |
|---|---:|---:|
| Notepad | 353 | 965 |
| File Explorer | 386 | 973 |
| Browser page | ~350–400 | 1,531 |
| Dense Electron app A | 1,626 | 1,532 |
| Dense Electron app B | 2,196 | 1,531 |

The survey measured different live windows, not equivalent semantic information or end-to-end tasks. Dense trees exceeded the image estimate. Change reports and batching must be evaluated separately from the size of one full snapshot. No actual billed input/output or dollar totals are available for any of the historical chat runs above; per-task complex-workflow token figures cannot be reconstructed from call counts alone.

## Modeled per-task token budgets

The complex-task logs retained agent-tallied calls and images, not the observation payloads or full model exchanges. **The following numbers are sensitivity scenarios, not reconstructed token measurements, statistical confidence intervals, or model bills. Actual usage may fall outside these ranges.**

Assumptions are explicit and adjustable:

- Winsight reply text: **107 / 592 / 2,199 tokens per reported call** (low / middle / high). The low and high are the observed extremes among nine non-image replies in the separate messaging sample; the middle is its mean rounded from 5,330 / 9. That sample is not representative of every task or app.
- Winsight argument text: **10 / 23 / 60 tokens per reported call**, based on the minimum, mean and maximum in the ten-call sample. This is only the tool-argument component of model output.
- Screenshot images: **900 / 1,250 / 1,600 legacy image-proxy units per reported image**, a rounded sensitivity range around the earlier window survey. This is not a verified GPT/Claude image tokenizer or current billing formula; crops and resolution can change the result substantially.
- Every reported Winsight call is assumed to yield one text observation. The tallies also include retries, setup or cleanup calls that may not return an observation, and a batched call can contain many actions. This simplification can overestimate or underestimate task input. There is no inferred one-to-one mapping between calls, actions and model turns.

Each cell is **middle (low-high)**, rounded to 0.1k; `k` means 1,000. The columns cover different payload components and should not be divided to advertise token or dollar savings.

| Complex task | Winsight reply-text input proxy | Winsight argument-output proxy | Screenshot image-input proxy |
|---|---:|---:|---:|
| Budget report | 3.0k (0.5-11.0k) | 115 (50-300) | 8.8k (6.3-11.2k) |
| 54 replacements | 2.4k (0.4-8.8k) | 92 (40-240) | 12.5k (9.0-16.0k) |
| System report | 3.6k (0.6-13.2k) | 138 (60-360) | 3.8k (2.7-4.8k) |
| Release notes | 7.1k (1.3-26.4k) | 276 (120-720) | 8.8k (6.3-11.2k) |
| Organize files | 7.1k (1.3-26.4k) | 276 (120-720) | Blocked; no completed-task estimate |
| Rename image series | 0.6k (0.1-2.2k) | 23 (10-60) | Blocked; no completed-task estimate |
| Scratch process control | 3.6k (0.6-13.2k) | 138 (60-360) | Blocked; no completed-task estimate |
| Local form twice | 0.6k (0.1-2.2k) | 23 (10-60) | Blocked; no completed-task estimate |
| Four-file line counts | 12.4k (2.2-46.2k) | 483 (210-1260) | 15.0k (10.8-19.2k) |
| Calculated folder names | 6.5k (1.2-24.2k) | 253 (110-660) | Blocked; no completed-task estimate |

For the three tasks permitted in both arms, these assumptions yield 8,880 Winsight reply-text proxy tokens (1,605-32,985), plus 345 argument-output proxy tokens (150-900). The screenshot arm's 20 images yield 25,000 legacy image-proxy units (18,000-32,000). **These are assumption-driven payload budgets, not an apples-to-apples token saving.**

Excluded from every task total: user/system prompts, tool schemas, the skill, history replay, reasoning, full final answers and wrapper code. Screenshot text replies and tool arguments are also unavailable. Consequently we cannot estimate full model input/output or dollars from these artifacts. The earlier ten-task session has insufficient per-task image/call data for a comparable table; its missing values remain unknown.

The exact arithmetic and assumptions are in [token-scenarios.json](data/token-scenarios.json). Recalculate without model API calls or desktop input:

```powershell
python bench/estimate_tokens.py --output token-scenarios.json
```

For a different scenario, adjust `--reply-low`, `--reply-mid`, `--reply-high`, `--image-low`, `--image-mid` and `--image-high`. A real token benchmark must instead retain sanitized per-turn payloads, image dimensions/detail settings and model-reported usage.

## Engine CPU profile

Historical alternating in-process samples on a synthetic 2,101-node tree, 100 samples per operation, compared engine revisions before and after the reliability work. These measure Python work, not UIA transport or AI latency.

| Operation | Baseline median | Updated median | Change |
|---|---:|---:|---:|
| Decode | 9.5200 ms | 8.5909 ms | -9.8% |
| Render cached tree | 17.0046 ms | 14.4632 ms | -14.9% |
| Cold observation | 28.4134 ms | 29.6085 ms | +4.2% |
| Selector matching | 4.0129 ms | 4.0416 ms | +0.7% |

Negative is faster. Cold observations regressed because safer targeting retains ancestor context. The output text was identical. This does not show an end-to-end agent speedup. The old internal baseline history and captured desktop fixture are not distributed with this clean public repository.

## Reproducibility and next steps

Raw desktop transcripts remain internal to avoid distributing incidental personal information. Public numeric summaries are derived from recorded local artifacts; they are not a replayable trace or independently audited dataset. This documentation update publishes existing measurements and does not claim a new run.

To establish stronger results, use fresh model sessions, an exact model identifier, equal permissions, multiple apps, repeated randomized trials, independent outcome checks and actual API usage. Include failures and compare keyboard/batched screenshot baselines. Report model input, cached input, output and reasoning usage separately where available, alongside tool-schema and observation size. Do not translate a tokenizer proxy or character heuristic into billed cost.
