# Install Winsight

## Requirements

- Windows 10/11 with a signed-in interactive desktop.
- Python 3.10 or newer, preferably 64-bit. x64 is tested; ARM64 is unverified.
- Git and a local-process MCP client.
- A normal user account. Basic setup does not need administrator rights.

## Install from source

Run in PowerShell:

```powershell
git clone https://github.com/hegdeadithyak/winsight-mcp.git
cd winsight-mcp
py -3 scripts/setup_agent.py --client codex
```

If you already have a checkout, run only the last command from its root. The helper creates `~/.venvs/winsight`, installs this checkout, runs `--check` and prints client configuration. It stops if checks fail. Use `--venv C:/path/to/environment` to choose another environment.

Other clients: `claude-code`, `claude-desktop`, `cursor`, `vscode`, `copilot-cli`, `gemini`, `grok`, `cline`, `windsurf`, `zed`, `continue`, `lmstudio`, `json` and `http`.

Merge the printed server entry into your existing client configuration. Back up the file first and preserve unrelated entries. Review any printed approval setting before applying it. Restart the client's MCP connection. Give your agent [AGENTS.md](AGENTS.md) and [skills/winsight/SKILL.md](skills/winsight/SKILL.md); skill installation locations depend on the client.

Verify through the client by asking for `list_windows`, then a read-only `snapshot` of a chosen app. A successful doctor check alone does not prove that the client is connected.

## Install the bundle

Each release attaches an MCPB bundle (`winsight-mcp-<version>.mcpb`), also listed in the MCP Registry as `io.github.hegdeadithyak/winsight-mcp`. A client that installs MCPB bundles starts it with `uv run`, so [uv](https://docs.astral.sh/uv/) must be on your PATH. uv installs the Python dependencies the first time, which can take a few seconds. The bundle does not include the optional native core for administrator windows.

## Manual installation

From the checkout:

```powershell
py -3 -m venv "$HOME/.venvs/winsight"
& "$HOME/.venvs/winsight/Scripts/python.exe" -m pip install -e .
& "$HOME/.venvs/winsight/Scripts/winsight.exe" --check
& "$HOME/.venvs/winsight/Scripts/winsight.exe" --config json
```

Use the full executable path shown by the doctor in your client. No environment activation is necessary. The server uses stdio by default; the client starts it. Do not send terminal text into its stdio connection.

## Update

Stop the Winsight MCP connection before updating: Windows locks a running server executable. Pull the reviewed changes, rerun the setup command, then restart the connection. Do not terminate unrelated apps to update Winsight. An editable install still needs a server restart to load changed code.

## Troubleshooting

| Symptom | What to check |
|---|---|
| Python opens the Microsoft Store | Use `py -3`; install Python if the launcher is unavailable. |
| Clone denied | Check the repository URL and access. Complete authentication yourself. |
| Client cannot start the server | Use the full executable path, then run `--check`. |
| Setup says executable is busy | Stop its MCP connection or choose a separate `--venv`. |
| No interactive session | Run from your signed-in desktop rather than a service. |
| Controls missing | Inspect a narrower root or use screenshot/OCR fallback. |
| Timed-out action | Inspect the app before resending; the action may have happened. |
| Worker remains busy | Wait for the existing operation; restart the server if it is permanently hung. |

Native helpers and background exploration are optional. Basic setup does not install elevated components, change certificates or enable scheduled jobs. See source-level native helper instructions only if you deliberately need those features.

## Remove

Remove the Winsight entry from your client configuration and stop its connection. You can then remove the dedicated environment and checkout if you no longer need them. Review local traces and learned data separately; do not delete unrelated environments or app data.
