# Early benchmark evidence

A real Windows Calculator pilot ran in one GPT chat on 2026-11-29. Two addition tasks were performed once with each tool workflow in ABBA arm order.

| Task | Winsight time | Screenshot time | Both correct |
|---|---:|---:|---|
| 3 + 7 | 7.791 s | 38.060 s | Yes |
| 4 + 8 | 5.962 s | 41.650 s | Yes |

Each task used five button clicks, including Clear. Winsight used a snapshot and one batched run with a final UIA expectation: two UI API calls. Screenshot mode used an initial screenshot and five click/screenshot pairs: eleven UI API calls and six images. GPT visually inspected the screenshot result. There was no independent scripted outcome verifier.

These are workflow measurements, not an isolated vision-versus-accessibility experiment. The screenshot tooling required an observation after every action. Both arms shared conversation history and a growing Calculator history. The first Winsight time also includes unrelated window-discovery work. The exact deployed model identifier and billed usage were unavailable. No statistical confidence interval or general speedup claim is justified.

A text tokenizer proxy counted 748 and 792 tokens for each Winsight snapshot plus result, and 55 tokens for each run's arguments. These exclude tool schemas, system instructions, conversation replay, reasoning and wrappers. Image token usage was unavailable. They cannot establish billed-token or dollar savings.

Raw desktop transcripts remain internal to avoid distributing incidental personal information. This means the pilot is a summarized observation rather than a fully reproducible public dataset. To establish stronger results, use fresh model sessions, a named model, equal permissions, multiple apps, repeated randomized trials, an independent outcome verifier and actual API usage. Include failures and compare keyboard/batched screenshot baselines as well.
