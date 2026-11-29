# winsight-core

The native (C#) half of winsight. Windows keeps a normal process away from apps running as administrator
(Task Manager, installers, regedit): Python's UI Automation sees an empty window and its keys and clicks are
dropped. winsight-core is a small program with **uiAccess**, which Windows lets reach those windows. It runs
as the normal user, never as admin.

The Python engine routes a window to the core only when it can't reach that window itself (`winsight/core.py`,
`routes()`). Ids, flows, learning and everything else above reading and acting stay in Python.

`WINSIGHT_CORE`: `auto` (default), `always` (every window through the core; used to compare the two), `off`.

## Protocol

JSON lines over a named pipe, one request then one reply.

| op | args | reply |
|---|---|---|
| `ping` | | `uiaccess`, `elevated`, `pid` |
| `read` | `hwnd` or `h`, `onscreen` | `tree`: nodes `{h, role, name, aid, rect, off, en, foc, pw, fw, rid, lm, pats, val, ro, tog, exp, sel, kids}` |
| `refresh` | `h` | `node` (no kids), or null if it is gone |
| `act` | `h`, `action`, `value` | `how` |
| `front` / `keys` / `type` / `click_at` | `hwnd`, ... | `how` |
| `forget` | | |

The actions are `invoke`, `toggle`, `select`, `expand`, `collapse`, `set_value`, `scroll_into_view`, `focus`,
`text`, `scroll`, `click`, `double_click` and `right_click`.

The core reads through COM UIA (`IUIAutomation`), the same API, properties, filter and piecewise fallback as
the Python engine. Rendered snapshots of the same windows match line for line.

## Security

A uiAccess program can drive admin windows, so the core is locked down:

- **Pipe:** only this user's account can open it. It has a random name and allows one instance.
- **Client:** the core serves exactly one client, the process id it was started for. It checks this with
  `GetNamedPipeClientProcessId` and exits if anyone else connects.
- **Deny list:** winsight's deny list (password managers, consent.exe, ...) is passed in and enforced by the
  core itself.
- **Limitation:** another program running as the same user can still start its own copy of the core. That is
  no more power than that user's own processes already have over their non-admin windows, plus the admin
  windows on their screen. Don't install the core on machines where that matters.

## Build and install (dev)

```powershell
dotnet build -c Release -o out-dev        # dev build: no uiAccess, no signing; used for WINSIGHT_CORE=always
.\release.ps1                             # uiAccess build, signed with a new this-PC-only certificate (key deleted after)
# then, elevated (one UAC prompt):
.\install.ps1 -Replace <old thumbprint>   # trust the certificate, install to Program Files\winsight-core
.\install.ps1 -Uninstall                  # remove it and its certificate
```

Windows grants uiAccess only to a signed exe in a protected folder that was started through ShellExecute.
For a real release, sign with a CA code-signing certificate instead of the dev one.
