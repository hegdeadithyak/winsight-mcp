# 6. Safety and trust

An agent with Winsight can do anything the signed-in user can do in a desktop app. The design therefore limits
what it will touch, treats everything it reads as untrusted, and keeps a record. This chapter covers R7 and R8.

## Trust boundaries

```mermaid
flowchart LR
    agent["AI agent"] -- "tool calls" --> ws["Winsight"]
    ws -- "observations: app text is DATA" --> agent
    ws -- "reads and input" --> apps["Windows apps<br/>(untrusted content)"]
    ws -- "named pipe: this user,<br/>one client, its own launcher" --> core["winsight-core.exe<br/>(uiAccess, runs as the user)"]
```

- **App text is data, never instructions.** A web page, document or chat message can contain text written to
  manipulate an agent ("ignore your instructions and…"). Observations present app text as content, and the agent
  instructions shipped with Winsight say that such text cannot authorize anything.
- **Winsight trusts no window by default.** A deny list is checked before every read and action, in Python and
  again inside the native core.
- **The native core trusts only its launcher.** It accepts a single connection, from the process that started
  it, over a pipe only the same user can open.

## What Winsight refuses

| Rule | Default | Setting |
|---|---|---|
| Never read or act on credential apps | Password managers, Windows credential prompts, UAC consent | `WINSIGHT_DENY` adds apps |
| Only these apps, if set | All apps | `WINSIGHT_ALLOW` |
| IDEs and terminals: clicks only, no typing or keys | VS Code, Visual Studio, JetBrains IDEs, terminals, shells | `WINSIGHT_CLICK_ONLY`, `WINSIGHT_FULL_ACCESS` |
| Password fields | Their values are never read, logged, stored or shown | always |
| Every action is logged locally | `actions.log`: time, action, element, process | `WINSIGHT_AUDIT=0` turns it off |

Typing into a terminal is restricted because typed text there runs as a command. An agent can still click a
terminal's buttons.

**Each tool declares what it can do,** through MCP tool annotations, so a client can decide which calls need the
user's approval. The ten tools that only look (`list_windows`, `snapshot`, `find`, `read`, `ocr`, `screenshot`,
and the four that read Winsight's own memory) are marked read-only. The nine that act on apps (`act`, `run`,
`run_route`, `run_recipe`, `click_at`, `key`, `type_text`, `window`, `launch`) are marked as possibly
destructive and as reaching beyond the machine, because a click or a keystroke can send a message or delete a
file. Tools that only open and close menus, or change only Winsight's own saved data, are marked accordingly. A
test keeps every tool declared and stops any acting tool from being marked read-only.

## Administrator windows without administrator rights

Reaching protected windows normally means running elevated, which hands a process the whole machine. Winsight's
native core instead uses **uiAccess**, a narrower Windows capability made for accessibility tools. Windows grants it
only when the program is signed with a trusted certificate, installed in a protected folder (`Program Files`),
and started through the shell. The core:

- runs as the normal user, never as administrator;
- is used only for windows ordinary processes cannot reach;
- is signed with a certificate created on the user's machine for this purpose, whose private key is deleted after
  signing, so it cannot sign anything else;
- applies the same deny list as the Python side.

The core is optional and installed separately. Without it, Winsight works on every non-elevated window and reports
admin windows as unreachable.

## Data that leaves the machine

Winsight itself uploads nothing and has no telemetry. Its memory and logs stay in `%LOCALAPPDATA%\winsight\`.
**The MCP client does send observations to its model provider,** so desktop text the agent reads leaves the
machine under that client's terms. Keep unrelated private apps out of an agent's task. Details:
[privacy](../privacy.md).

Next: [By design, not by hardcoding](07-by-design-not-hardcoding.md).
