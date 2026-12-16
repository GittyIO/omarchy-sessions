# Agent Sessions for Omarchy

A unified searchable dashboard and bar widget for **Claude Code**, **Codex CLI** and **Antigravity (`agy`)** conversations in the Omarchy shell.

Browse your local sessions across workspaces, see which ones are currently running, jump straight to their Hyprland window or resume them in a new terminal, and declutter with pins, custom nicknames, tags, and bulk archive.

![Agent Sessions overlay](preview.png)

![Bar widget with active session badge and tooltip](preview-bar.png)

## Features

- **Bar widget** with a live badge showing how many Claude / Codex / Antigravity sessions are currently running (left-click to open the overlay, right-click to refresh).
- **Unified search & filters** across titles, nicknames, recent prompts, workspaces, and tags, with quick filters for All, Claude, Codex, Antigravity, Running, Pinned, Archived, and session age.
- **Live window focus & one-click resume**: jump straight to a running session's Hyprland window, resume any past session in its original workspace, or launch a new Claude, Codex or Antigravity session in a chosen workspace.
- **Decluttering tools**: pin important sessions, give them custom nicknames, organize with tags, and archive individually or in bulk.
- **Read-only on agent stores**: never modifies Claude, Codex or Antigravity databases; user metadata (pins, nicknames, tags, archive) is stored separately in `~/.local/state/omarchy/gittyio-sessions.json`.

## Keyboard shortcuts (inside the overlay)

| Shortcut | Action |
|---|---|
| `↑` / `↓` | Navigate sessions |
| `Enter` | Focus running window, or resume session |
| `Space` | Toggle selection for bulk archive |
| `Ctrl+P` | Pin / unpin |
| `Ctrl+R` | Rename (set custom nickname) |
| `Ctrl+E` | Archive / unarchive |
| `Ctrl+F` | Focus search |
| `Esc` | Close overlay |

## Requirements

- Omarchy shell (4.6+)
- `python3` (included in Omarchy)
- [Claude Code](https://docs.anthropic.com/en/docs/claude-code) (`claude`), Codex CLI (`codex`) and/or Antigravity CLI (`agy`)

## Install

```bash
omarchy plugin add https://github.com/GittyIO/omarchy-sessions.git --enable
```

### Optional keybinding

Add a shortcut to `~/.config/hypr/bindings.lua` to toggle the overlay from anywhere:

```lua
o.bind("SUPER + SHIFT + R", "Agent sessions", { panel = "gittyio.sessions" })
```

Then run `hyprctl reload`.

## Update

```bash
omarchy plugin update gittyio.sessions
```

## Remove

```bash
omarchy plugin remove gittyio.sessions
```

This removes only the plugin. Your Claude/Codex/Antigravity conversations and your metadata file (`~/.local/state/omarchy/gittyio-sessions.json`) are left untouched.

## Settings

In the widget settings, or on the widget's entry in `~/.config/omarchy/shell.json`:

| Setting | Default | What it does |
|---|---|---|
| `claudePermissionMode` | `default` | `default` uses your normal Claude Code config; `auto` passes `--permission-mode auto` when starting or resuming sessions |
| `agySkipPermissions` | `false` | Opt-in: passes `--dangerously-skip-permissions` when starting or resuming Antigravity sessions |

## Choosing a workspace

Click the folder beside search. Type an absolute path or a path like `~/Work/My Project` and press **Enter** to select it. **Browse** opens the typed folder so you can explore subfolders. **Up**, **Home** and **Recent & defaults** provide shortcuts. Hidden directories can be entered directly.

Click **Use folder** and then **+ Codex**, **+ Claude** or **+ Antigravity**. The choice lasts until you change it or the plugin reloads. **Esc** cancels the picker. Resuming a session still uses its original workspace.

## How launching works

By default, sessions launch with plain `claude` (plus `--resume <id>` when resuming), `codex` (or `codex resume <id>`) or `agy` (plus `--conversation <id>` when resuming) — no permission flags are bypassed unless you explicitly opt in via the widget settings above.

Resumed sessions open via `omarchy-launch-tui` in the session's original workspace directory (falling back to `~/Work` if it exists, or `$HOME`). The plugin never makes network requests and only reads local Claude/Codex/Antigravity conversation stores read-only.

### Codex CLI

The dashboard uses `CODEX_HOME`, the active Omarchy Codex account or `~/.codex`. It reads CLI threads from `state_*.sqlite` and recent messages from the last 512 KiB of each matching session log. Native archives and subagents are excluded. Dashboard pins and archives stay local to the plugin.

Live detection uses open thread locks or session logs. Window focus requires Hyprland to identify the terminal. Codex keeps its normal approval and sandbox settings.

## Development

Run the unit and security regression tests:

```bash
python3 tests/test_sessions.py
```

Validate the plugin manifest:

```bash
omarchy plugin validate .
```

Translations live in `i18n/` (`en.json` currently; other languages fall back to English).

## License

MIT
