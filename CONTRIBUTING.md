# Contributing

Windows 10/11 and Python 3.10+ are required. Read [AGENTS.md](AGENTS.md) before changing the engine and [INSTALL.md](INSTALL.md) before installing for someone else.

```powershell
py -3 -m venv .venv
& .venv/Scripts/python.exe -m pip install -e '.[dev]'
& .venv/Scripts/python.exe -m pytest -q
& .venv/Scripts/python.exe -m ruff check .
```

Keep pull requests focused. Explain the triggering problem, resulting behavior, tests, and compatibility implications. Preserve compact observation formats and existing MCP clients. Add regression tests for stale targets, scope resolution, cancellation and outcome verification. Never automatically retry an action whose side effects are uncertain.

For bug reports, include Windows/Python/client versions, the smallest reproduction, expected and actual behavior, and sanitized tool exchanges. Use fake text and scratch files. Debug logs can contain desktop text, paths and messages: review them locally before sharing. Do not attach credentials, private conversations or raw personal screenshots.

Useful first contributions: reproduce an accessibility issue in a scratch app, improve an installation error message, or document a tested client configuration. Discuss changes to tool schemas or action semantics in an issue first.

Benchmarks must record the model, task, tool permissions, order, failures and verification method. Distinguish measured API tokens from estimates, and separate policy blocks from task failures. Start with [the GPT pilot](docs/benchmarks.md) and its limitations. Desktop benchmarks need an interactive session and may send input; they are separate from unit tests.

## Releases

A release is a tag. Set the same version in `pyproject.toml`, `manifest.json` and `server.json` (`py -3 scripts/release_bundle.py --check` confirms they agree), commit, then push a tag such as `v0.2.0`. The release workflow packs the MCPB bundle, attaches it to a GitHub release, writes the bundle's URL and SHA-256 into `server.json`, and publishes that entry to the MCP Registry as `io.github.hegdeadithyak/winsight-mcp`. The bundle installs its Python dependencies with uv on the user's machine. It does not include the optional native core for administrator windows.

`py -3 scripts/download_counts.py` shows how often each bundle was downloaded. These are GitHub's aggregate counts of downloads, not of users. Winsight has no telemetry.

Contributions use the repository's MIT license. Be respectful, keep feedback about the work, and help others reproduce your findings.
