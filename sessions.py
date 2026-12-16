#!/usr/bin/env python3
"""Collector and local metadata store for the gittyio.sessions Omarchy shell plugin.

Reads Claude Code, Codex and Antigravity local conversation stores (read-only),
detects currently running sessions and maps them to Hyprland windows,
and persists user decluttering metadata (pins, nicknames, tags, archive)
outside the plugin directory so edits never trigger shell hot-reloads.
"""

from __future__ import annotations

import argparse
import fcntl
import glob
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
TAG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
WINDOW_ADDR_RE = re.compile(r"^0x[0-9a-fA-F]{1,32}$")
SPECIAL_WS_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
VALID_PROVIDERS = ("claude", "agy", "codex")

MAX_SESSIONS_PER_PROVIDER = 120
MAX_TOTAL_SESSIONS = 200
MAX_TITLE_LEN = 160
MAX_NICKNAME_LEN = 120
MAX_SNIPPET_LEN = 240
MAX_MSG_LEN = 480
MAX_RECENT_MESSAGES = 6
MAX_TAGS_PER_SESSION = 8
MAX_BULK_KEYS = 500
MAX_HISTORY_BYTES = 2 * 1024 * 1024
MAX_CLAUDE_FULL_READ = 1024 * 1024
CLAUDE_HEAD_BYTES = 256 * 1024
CLAUDE_TAIL_BYTES = 512 * 1024

SKIP_CLAUDE_PREFIXES = (
    "<local-command-caveat>",
    "<command-name>",
    "<command-message>",
    "<local-command-stdout>",
    "<system-reminder>",
    "<user-prompt-submit-hook>",
)


def default_paths() -> dict[str, Path]:
    home = Path(os.environ.get("HOME") or str(Path.home()))
    return {
        "home": home,
        "codex_dir": codex_home(home).resolve(),
        "agy_dir": Path(os.environ.get("AGY_DATA_DIR") or (home / ".gemini" / "antigravity-cli")),
        "claude_dir": Path(os.environ.get("CLAUDE_CONFIG_DIR") or (home / ".claude")),
        "meta_file": Path(
            os.environ.get("GITTYIO_SESSIONS_META")
            or (home / ".local" / "state" / "omarchy" / "gittyio-sessions.json")
        ),
        "shell_json": Path(
            os.environ.get("OMARCHY_SHELL_JSON")
            or (home / ".config" / "omarchy" / "shell.json")
        ),
    }


def sanitize_text(value: Any, max_len: int) -> str:
    if value is None:
        return ""
    s = str(value)
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > max_len:
        s = s[: max_len - 1].rstrip() + "…"
    return s


def sanitize_multiline(value: Any, max_len: int) -> str:
    if value is None:
        return ""
    s = str(value)
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", s)
    s = "\n".join(line.rstrip() for line in s.splitlines()).strip()
    if len(s) > max_len:
        s = s[: max_len - 1].rstrip() + "…"
    return s


def validate_session_id(session_id: Any) -> str:
    s = str(session_id or "").strip()
    return s if SESSION_ID_RE.match(s) else ""


def validate_provider(provider: Any) -> str:
    p = str(provider or "").strip().lower()
    return p if p in VALID_PROVIDERS else ""


def validate_session_key(raw: Any) -> str:
    if not isinstance(raw, str) or ":" not in raw:
        return ""
    prov_raw, sid_raw = raw.split(":", 1)
    prov = validate_provider(prov_raw)
    sid = validate_session_id(sid_raw)
    return f"{prov}:{sid}" if (prov and sid) else ""


def normalize_tag(raw: Any) -> str:
    t = str(raw or "").strip().lower()
    t = re.sub(r"\s+", "-", t)
    t = re.sub(r"[^a-z0-9._-]", "", t)[:32]
    return t if TAG_RE.match(t) else ""


def validate_window_addr(addr: Any) -> str:
    s = str(addr or "").strip()
    return s if WINDOW_ADDR_RE.match(s) else ""


def clamp_timestamp_ms(val: Any) -> int:
    try:
        n = int(val)
    except (TypeError, ValueError):
        return 0
    if n < 0 or n > 4_102_444_800_000:  # year 2100 sanity bound
        return 0
    return n


def parse_iso_timestamp_ms(raw: Any) -> int:
    if raw is None:
        return 0
    if isinstance(raw, (int, float)):
        n = int(raw)
        if n > 10_000_000_000:
            return clamp_timestamp_ms(n)
        return clamp_timestamp_ms(n * 1000)
    s = str(raw).strip()
    if not s or s.startswith("0001-01-01"):
        return 0
    try:
        # Normalize Go/RFC3339 nanosecond timestamps like "2026-11-21 08:51:39.303002449+00:00"
        s = s.replace(" ", "T")
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(.*)$", s)
        if m:
            base, frac, tz = m.groups()
            if frac:
                frac = (frac + "000000")[:6]
                s = f"{base}.{frac}{tz or '+00:00'}"
            else:
                s = f"{base}{tz or '+00:00'}"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return clamp_timestamp_ms(int(dt.timestamp() * 1000))
    except Exception:
        return 0


def uri_to_path(uri: str) -> str:
    s = str(uri or "").strip()
    if s.startswith("file://"):
        parsed = urllib.parse.urlparse(s)
        return urllib.parse.unquote(parsed.path)
    return s


def read_tail_lines(path: Path, max_bytes: int) -> list[str]:
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
                fh.readline()  # discard partial line
            data = fh.read()
        return data.decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []


def read_head_and_tail_lines(path: Path) -> list[str]:
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            if size <= MAX_CLAUDE_FULL_READ:
                return fh.read().decode("utf-8", errors="replace").splitlines()
            head = fh.read(CLAUDE_HEAD_BYTES).decode("utf-8", errors="replace").splitlines()
            if head:
                head = head[:-1]  # drop possibly truncated last line
            fh.seek(max(0, size - CLAUDE_TAIL_BYTES))
            fh.readline()  # discard partial first line
            tail = fh.read().decode("utf-8", errors="replace").splitlines()
            return head + tail
    except OSError:
        return []


def get_parent_pid(pid: int) -> int:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        rparen = stat.rfind(")")
        if rparen == -1:
            return 0
        fields = stat[rparen + 2 :].split()
        return int(fields[1]) if len(fields) > 1 else 0
    except Exception:
        return 0


def hypr_query_json(args: list[str], timeout: float = 1.5) -> Any:
    try:
        res = subprocess.run(
            ["hyprctl", *args, "-j"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if res.returncode != 0 or not res.stdout:
            return None
        return json.loads(res.stdout)
    except Exception:
        return None


def hypr_dispatch(lua_expr: str, legacy_args: list[str], timeout: float = 2.0) -> bool:
    """Issue a Hyprland dispatcher using Hyprland 0.57+ Lua syntax with legacy fallback."""
    try:
        res = subprocess.run(
            ["hyprctl", "dispatch", lua_expr],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        out = (res.stdout or "").strip()
        if res.returncode == 0 and not out.startswith("error:"):
            return True
    except Exception:
        pass

    try:
        res = subprocess.run(
            ["hyprctl", "dispatch", *legacy_args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        out = (res.stdout or "").strip()
        return res.returncode == 0 and not out.startswith("error:")
    except Exception:
        return False


def format_regular_workspace_target(ws: Any) -> str:
    if not isinstance(ws, dict):
        return ""
    ws_name = str(ws.get("name") or "").strip()
    if ws_name.startswith("special:") or ws.get("type") == "special":
        return ""
    ws_id = ws.get("id")
    if isinstance(ws_id, int) and ws_id >= 1:
        return str(ws_id)
    if ws_name and SPECIAL_WS_NAME_RE.match(ws_name):
        return f"name:{ws_name}"
    return ""


def focus_window(address: str) -> dict[str, Any]:
    addr = validate_window_addr(address)
    if not addr:
        raise ValueError("invalid window address")

    clients = hypr_query_json(["clients"])
    if not isinstance(clients, list):
        raise RuntimeError("could not query Hyprland clients")

    addr_lower = addr.lower()
    target_client: dict[str, Any] | None = None
    for c in clients:
        if not isinstance(c, dict):
            continue
        c_addr = validate_window_addr(c.get("address"))
        if c_addr and c_addr.lower() == addr_lower:
            target_client = c
            addr = c_addr
            break

    if target_client is None:
        raise RuntimeError(f"window not found: {addr}")

    monitors_raw = hypr_query_json(["monitors"])
    monitors = [m for m in monitors_raw if isinstance(m, dict)] if isinstance(monitors_raw, list) else []

    focused_mon: dict[str, Any] | None = None
    for m in monitors:
        if m.get("focused"):
            focused_mon = m
            break
    if focused_mon is None and monitors:
        focused_mon = monitors[0]

    target_mon: dict[str, Any] | None = None
    c_mon = target_client.get("monitor")
    for m in monitors:
        if c_mon is not None and (m.get("id") == c_mon or m.get("name") == c_mon):
            target_mon = m
            break
    if target_mon is None:
        target_mon = focused_mon

    ws = target_client.get("workspace") if isinstance(target_client.get("workspace"), dict) else {}
    ws_name = str(ws.get("name") or "").strip()
    ws_type = str(ws.get("type") or "").strip()
    is_special = ws_name.startswith("special:") or ws_type == "special"

    actions: list[str] = []

    if ws_name == "special:minimized":
        # Restore minimized window to the focused monitor's active regular workspace
        # (matches Omarchy's dock bringForward behavior).
        dest_ws = format_regular_workspace_target(focused_mon.get("activeWorkspace") if focused_mon else None)
        if not dest_ws:
            dest_ws = format_regular_workspace_target(hypr_query_json(["activeworkspace"]))
        if not dest_ws:
            dest_ws = "1"

        # If the focused monitor currently has another special workspace open on top, close it.
        if focused_mon:
            open_sp = str((focused_mon.get("specialWorkspace") or {}).get("name") or "").strip()
            if open_sp.startswith("special:"):
                open_sname = open_sp[len("special:") :]
                if SPECIAL_WS_NAME_RE.match(open_sname):
                    hypr_dispatch(
                        f'hl.dsp.workspace.toggle_special("{open_sname}")',
                        ["togglespecialworkspace", open_sname],
                    )
                    actions.append(f"close_special:{open_sname}")

        ok_move = hypr_dispatch(
            f'hl.dsp.window.move({{ workspace = "{dest_ws}", window = "address:{addr}" }})',
            ["movetoworkspace", f"{dest_ws},address:{addr}"],
        )
        if not ok_move:
            raise RuntimeError(f"failed to restore minimized window {addr} to workspace {dest_ws}")
        actions.append(f"restore_minimized:{dest_ws}")
    elif is_special and ws_name.startswith("special:"):
        sname = ws_name[len("special:") :]
        if SPECIAL_WS_NAME_RE.match(sname):
            already_shown = any(
                str((m.get("specialWorkspace") or {}).get("name") or "").strip() == ws_name
                for m in monitors
            )
            if not already_shown:
                hypr_dispatch(
                    f'hl.dsp.workspace.toggle_special("{sname}")',
                    ["togglespecialworkspace", sname],
                )
                actions.append(f"open_special:{sname}")
    else:
        # Regular workspace: switch to target workspace first so target_mon is focused
        # before closing any special workspace obscuring it on that monitor.
        target_ws = format_regular_workspace_target(ws)
        focused_ws = format_regular_workspace_target(focused_mon.get("activeWorkspace") if focused_mon else None)
        if target_ws and target_ws != focused_ws:
            hypr_dispatch(
                f'hl.dsp.focus({{ workspace = "{target_ws}" }})',
                ["workspace", target_ws],
            )
            actions.append(f"switch_workspace:{target_ws}")

        if target_mon:
            open_sp = str((target_mon.get("specialWorkspace") or {}).get("name") or "").strip()
            if open_sp.startswith("special:"):
                open_sname = open_sp[len("special:") :]
                if SPECIAL_WS_NAME_RE.match(open_sname):
                    hypr_dispatch(
                        f'hl.dsp.workspace.toggle_special("{open_sname}")',
                        ["togglespecialworkspace", open_sname],
                    )
                    actions.append(f"close_special:{open_sname}")

    ok_focus = hypr_dispatch(
        f'hl.dsp.focus({{ window = "address:{addr}" }})',
        ["focuswindow", f"address:{addr}"],
    )
    if not ok_focus:
        raise RuntimeError(f"failed to focus window {addr}")
    actions.append("focus")

    hypr_dispatch(
        f'hl.dsp.window.alter_zorder({{ mode = "top", window = "address:{addr}" }})',
        ["alterzorder", f"top,address:{addr}"],
    )
    actions.append("raise")

    return {"ok": True, "address": addr, "workspace": ws_name, "actions": actions}


def load_hyprland_clients() -> dict[int, dict[str, Any]]:
    by_pid: dict[int, dict[str, Any]] = {}
    clients = hypr_query_json(["clients"])
    if not isinstance(clients, list):
        return by_pid
    for c in clients:
        if not isinstance(c, dict):
            continue
        try:
            pid = int(c.get("pid") or 0)
        except (TypeError, ValueError):
            continue
        addr = validate_window_addr(c.get("address"))
        if pid <= 0 or not addr:
            continue
        ws = c.get("workspace") if isinstance(c.get("workspace"), dict) else {}
        ws_name = sanitize_text(ws.get("name") or ws.get("id") or "", 24)
        mapped = bool(c.get("mapped", True))
        hidden = bool(c.get("hidden", False))
        entry = {
            "address": addr,
            "workspace": ws_name,
            "class": sanitize_text(c.get("class") or "", 64),
            "title": sanitize_text(c.get("title") or "", 120),
            "_score": (1 if mapped else 0, 0 if hidden else 1),
        }
        prev = by_pid.get(pid)
        if prev is None or entry["_score"] >= prev["_score"]:
            by_pid[pid] = entry
    for entry in by_pid.values():
        entry.pop("_score", None)
    return by_pid


def map_pid_to_window(pid: int, clients_by_pid: dict[int, dict[str, Any]]) -> dict[str, Any] | None:
    cur = pid
    visited: set[int] = set()
    for _ in range(12):
        if cur <= 1 or cur in visited:
            return None
        visited.add(cur)
        if cur in clients_by_pid:
            return clients_by_pid[cur]
        cur = get_parent_pid(cur)
    return None


def is_claude_pid(pid: int) -> bool:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return False
    argv = [a for a in raw.split("\x00") if a]
    if not argv:
        return False
    exe = os.path.basename(argv[0])
    if exe == "claude" and "--chrome-native-host" not in argv:
        return True
    # Node-wrapped claude invocations (e.g., node .../claude)
    if exe in ("node", "bun") and any(os.path.basename(a) == "claude" for a in argv[1:3]):
        return "--chrome-native-host" not in argv
    return False


def codex_home(home: Path) -> Path:
    if os.environ.get("CODEX_HOME"):
        return Path(os.environ["CODEX_HOME"])
    try:
        account = subprocess.check_output(
            ["omarchy-agent-account-home", "codex"], text=True, timeout=1
        ).strip()
        if account:
            return Path(account)
    except (OSError, subprocess.SubprocessError):
        pass
    return home / ".codex"


def codex_open_ids(proc: Path, home: Path) -> set[str]:
    ids = set()
    for fd in (proc / "fd").glob("*"):
        try:
            path = fd.readlink()
        except OSError:
            continue
        if path.parent == home / "thread-writer-locks" and path.suffix == ".lock":
            sid = path.stem
        elif path.is_relative_to(home / "sessions") and path.match("rollout-*.jsonl"):
            sid = path.stem[-36:]
        else:
            continue
        if validate_session_id(sid):
            ids.add(sid)
    return ids


def codex_rows(home: Path, active: set[str]) -> list[sqlite3.Row]:
    databases = sorted(
        (p for p in home.glob("state_*.sqlite") if re.fullmatch(r"state_[0-9]{1,6}", p.stem)),
        key=lambda p: int(p.stem[6:]), reverse=True,
    )
    for database in databases:
        try:
            db = sqlite3.connect(database.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.2)
            try:
                db.row_factory = sqlite3.Row
                columns = {r[1] for r in db.execute("PRAGMA table_info(threads)")}
                name = "name" if "name" in columns else "NULL"
                marks = ",".join("?" for _ in active) or "NULL"
                return db.execute(f"""
                    SELECT id, cwd, git_branch, updated_at, rollout_path, title,
                           first_user_message, {name} AS display_name
                    FROM threads WHERE archived = 0 AND source = 'cli'
                    ORDER BY id IN ({marks}) DESC, updated_at DESC LIMIT ?
                """, (*active, MAX_SESSIONS_PER_PROVIDER)).fetchall()
            finally:
                db.close()
        except sqlite3.Error:
            continue
    return []


def codex_messages(home: Path, path: Path, sid: str) -> list[dict[str, str]]:
    try:
        path = path.resolve()
        if not (path.is_relative_to((home / "sessions").resolve())
                and path.name.endswith(f"-{sid}.jsonl") and path.is_file()):
            return []
        with path.open("rb") as stream:
            stream.seek(max(0, stream.seek(0, 2) - 512 * 1024))
            lines = stream.read(512 * 1024).splitlines()
    except (OSError, RuntimeError, ValueError):
        return []

    messages = []
    for line in reversed(lines):
        if b'event_msg' not in line:
            continue
        try:
            event = json.loads(line)
            payload = event["payload"]
            if event["type"] != "event_msg":
                continue
            if payload["type"] == "item_completed":
                item = payload["item"]
                role = {"UserMessage": "user", "AgentMessage": "assistant"}[item["type"]]
                body = " ".join(part.get("text", "") for part in item["content"])
            else:
                role = {"user_message": "user", "agent_message": "assistant"}[payload["type"]]
                body = payload["message"]
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            continue
        text = sanitize_multiline(body, MAX_MSG_LEN)
        if text:
            messages.append({"role": role, "text": text})
            if len(messages) == MAX_RECENT_MESSAGES:
                break
    return messages[::-1]


def codex_turn_counts(home: Path, ids: list[str]) -> dict[str, int]:
    history = home / "thread_history_1.sqlite"
    if not ids or not history.is_file():
        return {}
    try:
        db = sqlite3.connect(history.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.2)
        try:
            marks = ",".join("?" for _ in ids)
            return dict(db.execute(
                f"SELECT thread_id, COUNT(*) FROM thread_turns WHERE thread_id IN ({marks}) GROUP BY thread_id",
                ids,
            ))
        finally:
            db.close()
    except sqlite3.Error:
        return {}


def collect_codex_sessions(paths: dict[str, Path], live: dict) -> list[dict[str, Any]]:
    home = paths["codex_dir"]
    sessions = []
    rows = codex_rows(home, {sid for provider, sid in live if provider == "codex"})
    counts = codex_turn_counts(home, [row["id"] for row in rows])
    for row in rows:
        sid = validate_session_id(row["id"])
        if not sid:
            continue
        info = live.get(("codex", sid), {})
        recent = codex_messages(home, Path(str(row["rollout_path"])), sid)
        title = sanitize_text(row["display_name"] or row["title"] or row["first_user_message"] or sid, MAX_TITLE_LEN)
        prompt = next((m["text"] for m in reversed(recent) if m["role"] == "user"), row["first_user_message"])
        snippet = sanitize_text(prompt, MAX_SNIPPET_LEN)
        sessions.append({
            "provider": "codex", "id": sid, "title": title,
            "snippet": snippet if snippet != title else "",
            "workspace": str(row["cwd"] or "")[:4096],
            "gitBranch": sanitize_text(row["git_branch"], 120),
            "updatedAtMs": clamp_timestamp_ms(row["updated_at"] * 1000 if isinstance(row["updated_at"], int) else 0),
            "count": counts.get(sid, 0), "countKind": "turns", "recentMessages": recent,
            "running": bool(info), "windowAddress": info.get("windowAddress", ""),
            "hyprWorkspace": info.get("hyprWorkspace", ""),
        })
    return sessions


def detect_live_sessions(paths: dict[str, Path], include_windows: bool = True) -> dict[tuple[str, str], dict[str, Any]]:
    """Return {(provider, session_id): {pid, windowAddress, hyprWorkspace}} for running sessions."""
    live: dict[tuple[str, str], dict[str, Any]] = {}
    clients_by_pid = load_hyprland_clients() if include_windows else {}

    # 1. Antigravity via lslocks on presence/<conv-id>.lock (or conversations/<conv-id>.db)
    agy_presence = str(paths["agy_dir"] / "presence") + "/"
    agy_convs = str(paths["agy_dir"] / "conversations") + "/"
    try:
        res = subprocess.run(
            ["lslocks", "--json"],
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
        if res.returncode == 0 and res.stdout:
            data = json.loads(res.stdout)
            for lock in data.get("locks", []):
                if not isinstance(lock, dict):
                    continue
                lock_path = str(lock.get("path") or "")
                pid = int(lock.get("pid") or 0)
                if pid <= 0:
                    continue
                conv_id = ""
                if lock_path.startswith(agy_presence) and lock_path.endswith(".lock"):
                    conv_id = validate_session_id(os.path.basename(lock_path)[:-5])
                elif lock_path.startswith(agy_convs) and lock_path.endswith(".db"):
                    conv_id = validate_session_id(os.path.basename(lock_path)[:-3])
                if conv_id:
                    key = ("agy", conv_id)
                    if key not in live or not live[key].get("windowAddress"):
                        win = map_pid_to_window(pid, clients_by_pid) if include_windows else None
                        live[key] = {
                            "pid": pid,
                            "windowAddress": win["address"] if win else "",
                            "hyprWorkspace": win["workspace"] if win else "",
                        }
    except Exception:
        pass

    # 2. Claude Code via ~/.claude/sessions/*.json (newest first, verify PID is still claude)
    sessions_dir = paths["claude_dir"] / "sessions"
    if sessions_dir.is_dir():
        session_entries: list[tuple[float, Path]] = []
        for entry in sessions_dir.iterdir():
            if not entry.name.endswith(".json"):
                continue
            try:
                session_entries.append((entry.stat().st_mtime, entry))
            except OSError:
                continue
        session_entries.sort(key=lambda item: item[0], reverse=True)
        for _, entry in session_entries[:128]:
            try:
                raw = json.loads(entry.read_text(encoding="utf-8", errors="replace"))
                if not isinstance(raw, dict):
                    continue
                pid = int(raw.get("pid") or 0)
                sid = validate_session_id(raw.get("sessionId") or raw.get("id"))
                if pid > 0 and sid and is_claude_pid(pid):
                    win = map_pid_to_window(pid, clients_by_pid) if include_windows else None
                    live[("claude", sid)] = {
                        "pid": pid,
                        "windowAddress": win["address"] if win else "",
                        "hyprWorkspace": win["workspace"] if win else "",
                    }
            except Exception:
                continue

    # 3. Open Codex threads and Claude processes invoked with --resume <id>.
    try:
        for proc_dir in glob.glob("/proc/[0-9]*"):
            pid = int(os.path.basename(proc_dir))
            try:
                cmdline = Path(proc_dir, "cmdline").read_bytes().decode("utf-8", errors="replace")
            except OSError:
                continue
            if not cmdline:
                continue
            argv = [a for a in cmdline.split("\x00") if a]
            if not argv:
                continue
            exe = os.path.basename(argv[0])
            if exe == "codex":
                for sid in codex_open_ids(Path(proc_dir), paths["codex_dir"]):
                    win = map_pid_to_window(pid, clients_by_pid) if include_windows else None
                    live[("codex", sid)] = {
                        "pid": pid,
                        "windowAddress": win["address"] if win else "",
                        "hyprWorkspace": win["workspace"] if win else "",
                    }
            if exe == "claude" and "--chrome-native-host" not in argv:
                for idx, arg in enumerate(argv):
                    if arg in ("--resume", "-r") and idx + 1 < len(argv):
                        sid = validate_session_id(argv[idx + 1])
                        if sid and ("claude", sid) not in live:
                            win = map_pid_to_window(pid, clients_by_pid) if include_windows else None
                            live[("claude", sid)] = {
                                "pid": pid,
                                "windowAddress": win["address"] if win else "",
                                "hyprWorkspace": win["workspace"] if win else "",
                            }
                        break
    except Exception:
        pass

    return live


def collect_agy_history(agy_dir: Path) -> dict[str, list[dict[str, str]]]:
    history_file = agy_dir / "history.jsonl"
    by_conv: dict[str, list[dict[str, str]]] = {}
    if not history_file.is_file():
        return by_conv
    for line in read_tail_lines(history_file, MAX_HISTORY_BYTES):
        if not line.strip():
            continue
        try:
            d = json.loads(line)
        except Exception:
            continue
        if not isinstance(d, dict):
            continue
        cid = validate_session_id(d.get("conversationId"))
        if not cid:
            continue
        if d.get("type") == "slash_command":
            continue
        text = sanitize_multiline(d.get("display"), MAX_MSG_LEN)
        if not text:
            continue
        lst = by_conv.setdefault(cid, [])
        if not lst or lst[-1]["text"] != text:
            lst.append({"role": "user", "text": text})
    for cid in list(by_conv.keys()):
        by_conv[cid] = by_conv[cid][-MAX_RECENT_MESSAGES:]
    return by_conv


def collect_agy_sessions(paths: dict[str, Path], live: dict[tuple[str, str], dict[str, Any]]) -> list[dict[str, Any]]:
    db_path = paths["agy_dir"] / "conversation_summaries.db"
    if not db_path.is_file():
        return []
    history_map = collect_agy_history(paths["agy_dir"])
    out: list[dict[str, Any]] = []
    con = None
    try:
        uri = f"file:{urllib.parse.quote(str(db_path))}?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=1.5)
        con.row_factory = sqlite3.Row
        rows = con.execute(
            """
            SELECT conversation_id, title, preview, step_count,
                   last_modified_time, last_user_input_time,
                   workspace_uris, status, parent_conversation_id,
                   not_fully_idle, killed
            FROM conversation_summaries
            WHERE (parent_conversation_id = '' OR parent_conversation_id IS NULL)
              AND (killed = 0 OR killed IS NULL)
            ORDER BY last_modified_time DESC
            LIMIT ?
            """,
            (MAX_SESSIONS_PER_PROVIDER,),
        ).fetchall()
    except Exception:
        return []
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass

    for r in rows:
        cid = validate_session_id(r["conversation_id"])
        if not cid:
            continue
        title = sanitize_text(r["title"], MAX_TITLE_LEN)
        preview = sanitize_text(r["preview"], MAX_SNIPPET_LEN)
        workspace = ""
        try:
            uris = json.loads(r["workspace_uris"] or "[]")
            if isinstance(uris, list) and uris:
                workspace = sanitize_text(uri_to_path(str(uris[0])), 260)
        except Exception:
            pass
        mod_ms = parse_iso_timestamp_ms(r["last_modified_time"])
        input_ms = parse_iso_timestamp_ms(r["last_user_input_time"])
        updated_ms = max(mod_ms, input_ms)
        step_count = max(0, int(r["step_count"] or 0))
        live_info = live.get(("agy", cid))
        running = bool(live_info)

        recent = list(history_map.get(cid, []))
        if preview and (not recent or preview.lower() != title.lower()):
            if not any(m["text"] == preview for m in recent):
                recent.insert(0, {"role": "summary", "text": preview})
        recent = recent[-MAX_RECENT_MESSAGES:]

        snippet = ""
        for m in reversed(recent):
            if m["role"] == "user":
                snippet = sanitize_text(m["text"], MAX_SNIPPET_LEN)
                break
        if not snippet:
            snippet = preview if preview and preview.lower() != title.lower() else ""

        out.append(
            {
                "id": cid,
                "provider": "agy",
                "title": title or snippet or cid,
                "snippet": snippet,
                "workspace": workspace,
                "gitBranch": "",
                "updatedAtMs": updated_ms,
                "count": step_count,
                "countKind": "steps",
                "running": running,
                "windowAddress": live_info["windowAddress"] if live_info else "",
                "hyprWorkspace": live_info["hyprWorkspace"] if live_info else "",
                "recentMessages": recent,
            }
        )
    return out


def extract_claude_text(content: Any) -> str:
    if isinstance(content, str):
        s = content.strip()
        if any(s.startswith(pfx) for pfx in SKIP_CLAUDE_PREFIXES):
            return ""
        return s
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                t = str(item.get("text") or "").strip()
                if t and not any(t.startswith(pfx) for pfx in SKIP_CLAUDE_PREFIXES):
                    parts.append(t)
        return "\n".join(parts).strip()
    return ""


def collect_claude_history(claude_dir: Path) -> dict[str, dict[str, Any]]:
    history_file = claude_dir / "history.jsonl"
    by_sid: dict[str, dict[str, Any]] = {}
    if not history_file.is_file():
        return by_sid
    for line in read_tail_lines(history_file, MAX_HISTORY_BYTES):
        if not line.strip():
            continue
        try:
            d = json.loads(line)
        except Exception:
            continue
        if not isinstance(d, dict):
            continue
        sid = validate_session_id(d.get("sessionId"))
        if not sid:
            continue
        entry = by_sid.setdefault(sid, {"prompts": [], "project": "", "ts": 0})
        proj = sanitize_text(d.get("project"), 260)
        if proj:
            entry["project"] = proj
        ts = parse_iso_timestamp_ms(d.get("timestamp"))
        if ts > entry["ts"]:
            entry["ts"] = ts
        disp = sanitize_multiline(d.get("display"), MAX_MSG_LEN)
        if disp and not disp.startswith("/"):
            if not entry["prompts"] or entry["prompts"][-1] != disp:
                entry["prompts"].append(disp)
    for sid in by_sid:
        by_sid[sid]["prompts"] = by_sid[sid]["prompts"][-MAX_RECENT_MESSAGES:]
    return by_sid


def parse_claude_session_file(
    jsonl_path: Path,
    hist: dict[str, Any] | None,
    live_info: dict[str, Any] | None,
) -> dict[str, Any] | None:
    sid = validate_session_id(jsonl_path.stem)
    if not sid:
        return None
    try:
        st = jsonl_path.stat()
    except OSError:
        return None

    custom_title = ""
    ai_title = ""
    last_prompt = ""
    cwd = ""
    git_branch = ""
    first_user = ""
    latest_ts = int(st.st_mtime * 1000)
    turn_count = 0
    messages: list[dict[str, str]] = []

    for line in read_head_and_tail_lines(jsonl_path):
        if not line.strip():
            continue
        try:
            d = json.loads(line)
        except Exception:
            continue
        if not isinstance(d, dict):
            continue
        rec_type = d.get("type")
        ts = parse_iso_timestamp_ms(d.get("timestamp"))
        if ts > latest_ts:
            latest_ts = ts
        if not cwd and d.get("cwd"):
            cwd = sanitize_text(d.get("cwd"), 260)
        if d.get("gitBranch"):
            b = sanitize_text(d.get("gitBranch"), 64)
            if b and b != "HEAD":
                git_branch = b

        if rec_type == "custom-title" and d.get("customTitle"):
            custom_title = sanitize_text(d.get("customTitle"), MAX_TITLE_LEN)
        elif rec_type == "ai-title" and d.get("aiTitle"):
            ai_title = sanitize_text(d.get("aiTitle"), MAX_TITLE_LEN)
        elif rec_type == "last-prompt" and d.get("lastPrompt"):
            lp = sanitize_text(d.get("lastPrompt"), MAX_SNIPPET_LEN)
            if lp and not lp.startswith("/"):
                last_prompt = lp
        elif rec_type in ("user", "assistant"):
            msg = d.get("message")
            raw_content = msg.get("content") if isinstance(msg, dict) else msg
            txt = sanitize_multiline(extract_claude_text(raw_content), MAX_MSG_LEN)
            if not txt:
                continue
            turn_count += 1
            if rec_type == "user" and not first_user:
                first_user = sanitize_text(txt, MAX_TITLE_LEN)
            if not messages or messages[-1]["text"] != txt:
                messages.append({"role": rec_type, "text": txt})

    if hist:
        if not cwd and hist.get("project"):
            cwd = hist["project"]
        if hist.get("ts", 0) > latest_ts:
            latest_ts = hist["ts"]
        if not messages and hist.get("prompts"):
            for p in hist["prompts"]:
                messages.append({"role": "user", "text": p})
        if not last_prompt and hist.get("prompts"):
            last_prompt = sanitize_text(hist["prompts"][-1], MAX_SNIPPET_LEN)

    recent = messages[-MAX_RECENT_MESSAGES:]
    title = custom_title or ai_title or first_user or last_prompt or sid
    snippet = last_prompt
    if not snippet:
        for m in reversed(recent):
            if m["role"] == "user":
                snippet = sanitize_text(m["text"], MAX_SNIPPET_LEN)
                break
    if not snippet and recent:
        snippet = sanitize_text(recent[-1]["text"], MAX_SNIPPET_LEN)

    return {
        "id": sid,
        "provider": "claude",
        "title": title,
        "snippet": snippet if snippet.lower() != title.lower() else "",
        "workspace": cwd,
        "gitBranch": git_branch,
        "updatedAtMs": clamp_timestamp_ms(latest_ts),
        "count": turn_count,
        "countKind": "turns",
        "running": bool(live_info),
        "windowAddress": live_info["windowAddress"] if live_info else "",
        "hyprWorkspace": live_info["hyprWorkspace"] if live_info else "",
        "recentMessages": recent,
    }


def collect_claude_sessions(paths: dict[str, Path], live: dict[tuple[str, str], dict[str, Any]]) -> list[dict[str, Any]]:
    projects_dir = paths["claude_dir"] / "projects"
    if not projects_dir.is_dir():
        return []
    hist_map = collect_claude_history(paths["claude_dir"])
    files: list[tuple[float, Path]] = []
    for p in projects_dir.glob("*/*.jsonl"):
        try:
            files.append((p.stat().st_mtime, p))
        except OSError:
            continue
    files.sort(key=lambda item: item[0], reverse=True)

    live_claude_ids = {sid for prov, sid in live if prov == "claude"}
    selected_paths: list[Path] = [p for _, p in files[:MAX_SESSIONS_PER_PROVIDER]]
    selected_set = set(selected_paths)
    if live_claude_ids:
        for _, p in files[MAX_SESSIONS_PER_PROVIDER:]:
            if p not in selected_set and validate_session_id(p.stem) in live_claude_ids:
                selected_paths.append(p)
                selected_set.add(p)

    out: list[dict[str, Any]] = []
    for jsonl_path in selected_paths:
        sid = validate_session_id(jsonl_path.stem)
        if not sid:
            continue
        parsed = parse_claude_session_file(jsonl_path, hist_map.get(sid), live.get(("claude", sid)))
        if parsed:
            out.append(parsed)
    return out


def load_metadata(meta_file: Path) -> dict[str, dict[str, Any]]:
    if not meta_file.is_file():
        return {}
    try:
        raw = json.loads(meta_file.read_text(encoding="utf-8", errors="replace"))
        if not isinstance(raw, dict):
            return {}
        sessions = raw.get("sessions", raw)
        if not isinstance(sessions, dict):
            return {}
        clean: dict[str, dict[str, Any]] = {}
        for key, entry in list(sessions.items())[:1000]:
            if not isinstance(key, str) or ":" not in key or not isinstance(entry, dict):
                continue
            prov, sid = key.split(":", 1)
            if not validate_provider(prov) or not validate_session_id(sid):
                continue
            tags_raw = entry.get("tags", [])
            tags: list[str] = []
            if isinstance(tags_raw, list):
                for t in tags_raw:
                    nt = normalize_tag(t)
                    if nt and nt not in tags and len(tags) < MAX_TAGS_PER_SESSION:
                        tags.append(nt)
            clean[f"{prov}:{sid}"] = {
                "pinned": bool(entry.get("pinned", False)),
                "archived": bool(entry.get("archived", False)),
                "nickname": sanitize_text(entry.get("nickname", ""), MAX_NICKNAME_LEN),
                "tags": tags,
            }
        return clean
    except Exception:
        return {}


def save_metadata(meta_file: Path, sessions_meta: dict[str, dict[str, Any]]) -> None:
    meta_file.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "sessions": sessions_meta}
    fd, tmp_path = tempfile.mkstemp(prefix=".gittyio-sessions-", suffix=".tmp", dir=str(meta_file.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp_path, meta_file)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def load_launch_settings(shell_json: Path) -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "claudePermissionMode": "default",
        "agySkipPermissions": False,
    }
    if not shell_json.is_file():
        return defaults
    try:
        if shell_json.stat().st_size > 512 * 1024:
            return defaults
        raw = json.loads(shell_json.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return defaults
    if not isinstance(raw, dict):
        return defaults

    widgets = (raw.get("bar") or {}).get("widgets") if isinstance(raw.get("bar"), dict) else None
    if not isinstance(widgets, dict):
        return defaults

    for section in ("left", "center", "right"):
        entries = widgets.get(section)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if isinstance(entry, dict) and entry.get("id") == "gittyio.sessions":
                mode = entry.get("claudePermissionMode")
                if mode == "auto":
                    defaults["claudePermissionMode"] = "auto"
                if entry.get("agySkipPermissions") is True:
                    defaults["agySkipPermissions"] = True
                return defaults
    return defaults


def build_workspaces_list(sessions: list[dict[str, Any]], home: Path) -> list[str]:
    seen: list[str] = []
    defaults = [home / "Work", home / "Projects", home / "Code", home]
    for d in defaults:
        if d.is_dir():
            s = str(d)
            if s not in seen:
                seen.append(s)
    for sess in sessions:
        ws = sess.get("workspace") or ""
        if ws and os.path.isdir(ws) and ws not in seen:
            seen.append(ws)
        if len(seen) >= 8:
            break
    return seen


def cmd_list(paths: dict[str, Path]) -> dict[str, Any]:
    live = detect_live_sessions(paths, include_windows=True)
    meta = load_metadata(paths["meta_file"])
    sessions = (
        collect_agy_sessions(paths, live)
        + collect_claude_sessions(paths, live)
        + collect_codex_sessions(paths, live)
    )

    for s in sessions:
        key = f"{s['provider']}:{s['id']}"
        m = meta.get(key) or {}
        s["pinned"] = bool(m.get("pinned", False))
        s["archived"] = bool(m.get("archived", False))
        s["nickname"] = m.get("nickname", "")
        s["tags"] = list(m.get("tags", []))

    sessions.sort(key=lambda item: (item["pinned"], item["running"], item["updatedAtMs"]), reverse=True)
    sessions = sessions[:MAX_TOTAL_SESSIONS]

    live_count = sum(1 for s in sessions if s["running"] and not s["archived"])
    return {
        "generatedAtMs": int(time.time() * 1000),
        "liveCount": live_count,
        "workspaces": build_workspaces_list(sessions, paths["home"]),
        "sessions": sessions,
    }


def filter_visible_agy_ids(agy_dir: Path, candidate_ids: list[str]) -> set[str]:
    """Return subset of agy conversation IDs that are top-level (non-subagent, non-killed)."""
    if not candidate_ids:
        return set()
    db_path = agy_dir / "conversation_summaries.db"
    if not db_path.is_file():
        return set(candidate_ids)
    con = None
    try:
        uri = f"file:{urllib.parse.quote(str(db_path))}?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=1.5)
        placeholders = ",".join("?" for _ in candidate_ids)
        rows = con.execute(
            f"""
            SELECT conversation_id
            FROM conversation_summaries
            WHERE conversation_id IN ({placeholders})
              AND (parent_conversation_id = '' OR parent_conversation_id IS NULL)
              AND (killed = 0 OR killed IS NULL)
            """,
            candidate_ids,
        ).fetchall()
        return {str(r[0]) for r in rows}
    except Exception:
        return set(candidate_ids)
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass


def cmd_live_count(paths: dict[str, Path]) -> dict[str, Any]:
    live = detect_live_sessions(paths, include_windows=False)
    meta = load_metadata(paths["meta_file"])

    agy_candidates = [
        sid for prov, sid in live
        if prov == "agy" and not (meta.get(f"agy:{sid}") or {}).get("archived", False)
    ]
    visible_agy = filter_visible_agy_ids(paths["agy_dir"], agy_candidates)

    claude_count = sum(
        1 for prov, sid in live
        if prov == "claude" and not (meta.get(f"claude:{sid}") or {}).get("archived", False)
    )
    active = {sid for provider, sid in live if provider == "codex"}
    codex_count = sum(
        1 for row in codex_rows(paths["codex_dir"], active)
        if row["id"] in active and not meta.get(f"codex:{row['id']}", {}).get("archived")
    ) if active else 0
    agy_count = len(visible_agy)
    return {
        "liveCount": claude_count + agy_count + codex_count,
        "codexCount": codex_count,
        "claudeCount": claude_count,
        "agyCount": agy_count,
    }


def parse_bool_opt(raw: str | None) -> bool | None:
    if raw is None:
        return None
    val = raw.strip().lower()
    if val in ("1", "true", "yes", "on"):
        return True
    if val in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"invalid boolean value: {raw}")


def cmd_set_meta(paths: dict[str, Path], args: argparse.Namespace) -> dict[str, Any]:
    provider = validate_provider(args.provider)
    sid = validate_session_id(args.id)
    if not provider or not sid:
        raise ValueError("invalid provider or session id")

    meta_file = paths["meta_file"]
    meta_file.parent.mkdir(parents=True, exist_ok=True)
    lock_file = meta_file.parent / f".{meta_file.name}.lock"
    with lock_file.open("a+", encoding="utf-8") as lfh:
        fcntl.flock(lfh.fileno(), fcntl.LOCK_EX)
        try:
            meta = load_metadata(meta_file)
            key = f"{provider}:{sid}"
            entry = dict(meta.get(key) or {"pinned": False, "archived": False, "nickname": "", "tags": []})
            entry["tags"] = list(entry.get("tags", []))

            pin_val = parse_bool_opt(args.pin)
            if pin_val is not None:
                entry["pinned"] = pin_val
                if pin_val:
                    entry["archived"] = False

            arch_val = parse_bool_opt(args.archive)
            if arch_val is not None:
                entry["archived"] = arch_val
                if arch_val:
                    entry["pinned"] = False

            if args.nickname is not None:
                entry["nickname"] = sanitize_text(args.nickname, MAX_NICKNAME_LEN)

            if args.add_tag is not None:
                tag = normalize_tag(args.add_tag)
                if tag and tag not in entry["tags"] and len(entry["tags"]) < MAX_TAGS_PER_SESSION:
                    entry["tags"].append(tag)

            if args.remove_tag is not None:
                tag = normalize_tag(args.remove_tag)
                if tag in entry["tags"]:
                    entry["tags"].remove(tag)

            if not entry["pinned"] and not entry["archived"] and not entry["nickname"] and not entry["tags"]:
                meta.pop(key, None)
            else:
                meta[key] = entry

            save_metadata(meta_file, meta)
        finally:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)
    return {"ok": True, "key": key, "meta": entry}


def cmd_bulk_set_meta(paths: dict[str, Path], args: argparse.Namespace) -> dict[str, Any]:
    raw_keys: list[Any] = []
    if args.keys_json is not None:
        try:
            parsed = json.loads(args.keys_json)
        except Exception as exc:
            raise ValueError(f"invalid --keys-json: {exc}") from exc
        if not isinstance(parsed, list):
            raise ValueError("--keys-json must be a JSON array")
        raw_keys.extend(parsed)
    if args.key:
        raw_keys.extend(args.key)

    pin_val = parse_bool_opt(args.pin)
    arch_val = parse_bool_opt(args.archive)
    if pin_val is None and arch_val is None:
        raise ValueError("at least one of --archive or --pin is required")

    valid_keys: list[str] = []
    seen: set[str] = set()
    skipped = 0
    for item in raw_keys[:MAX_BULK_KEYS]:
        canonical = validate_session_key(item)
        if not canonical:
            skipped += 1
            continue
        if canonical not in seen:
            seen.add(canonical)
            valid_keys.append(canonical)
    if len(raw_keys) > MAX_BULK_KEYS:
        skipped += len(raw_keys) - MAX_BULK_KEYS

    if not valid_keys:
        return {"ok": True, "updated": 0, "skipped": skipped, "keys": []}

    meta_file = paths["meta_file"]
    meta_file.parent.mkdir(parents=True, exist_ok=True)
    lock_file = meta_file.parent / f".{meta_file.name}.lock"
    with lock_file.open("a+", encoding="utf-8") as lfh:
        fcntl.flock(lfh.fileno(), fcntl.LOCK_EX)
        try:
            meta = load_metadata(meta_file)
            for key in valid_keys:
                entry = dict(meta.get(key) or {"pinned": False, "archived": False, "nickname": "", "tags": []})
                entry["tags"] = list(entry.get("tags", []))

                if pin_val is not None:
                    entry["pinned"] = pin_val
                    if pin_val:
                        entry["archived"] = False

                if arch_val is not None:
                    entry["archived"] = arch_val
                    if arch_val:
                        entry["pinned"] = False

                if not entry["pinned"] and not entry["archived"] and not entry["nickname"] and not entry["tags"]:
                    meta.pop(key, None)
                else:
                    meta[key] = entry

            save_metadata(meta_file, meta)
        finally:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)

    return {"ok": True, "updated": len(valid_keys), "skipped": skipped, "keys": valid_keys}


def list_folders(raw: str, home: Path) -> dict[str, Any]:
    if raw == "~" or raw.startswith("~/"):
        raw = str(home) + raw[1:]
    if not raw.startswith("/") or re.search(r"[\x00-\x1f\x7f]", raw):
        raise ValueError("Invalid folder path")
    path = Path(raw).resolve(strict=True)
    if not path.is_dir() or not os.access(path, os.X_OK | os.R_OK):
        raise ValueError("Folder unavailable")
    folders = []
    with os.scandir(path) as entries:
        for entry in entries:
            if entry.name.startswith(".") or re.search(r"[\x00-\x1f\x7f]", entry.name):
                continue
            try:
                if entry.is_dir():
                    folders.append(entry.path)
            except OSError:
                continue
    return {"path": str(path), "parent": str(path.parent), "folders": sorted(folders, key=str.casefold)}


def cmd_focus(args: argparse.Namespace) -> dict[str, Any]:
    return focus_window(args.address)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Omarchy Agent Sessions backend")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("folders").add_argument("--path", required=True)
    sub.add_parser("list")
    sub.add_parser("live-count")

    p_meta = sub.add_parser("set-meta")
    p_meta.add_argument("--provider", required=True)
    p_meta.add_argument("--id", required=True)
    p_meta.add_argument("--pin", default=None)
    p_meta.add_argument("--archive", default=None)
    p_meta.add_argument("--nickname", default=None)
    p_meta.add_argument("--add-tag", default=None)
    p_meta.add_argument("--remove-tag", default=None)

    p_bulk = sub.add_parser("bulk-set-meta")
    p_bulk.add_argument("--keys-json", default=None)
    p_bulk.add_argument("--key", action="append", default=None)
    p_bulk.add_argument("--archive", "--archived", dest="archive", default=None)
    p_bulk.add_argument("--pin", "--pinned", dest="pin", default=None)

    p_focus = sub.add_parser("focus")
    p_focus.add_argument("--address", required=True)

    sub.add_parser("launch-settings")

    args = parser.parse_args(argv)
    paths = default_paths()
    try:
        if args.cmd == "folders":
            result = list_folders(args.path, paths["home"])
        elif args.cmd == "list":
            result = cmd_list(paths)
        elif args.cmd == "live-count":
            result = cmd_live_count(paths)
        elif args.cmd == "set-meta":
            result = cmd_set_meta(paths, args)
        elif args.cmd == "bulk-set-meta":
            result = cmd_bulk_set_meta(paths, args)
        elif args.cmd == "focus":
            result = cmd_focus(args)
        elif args.cmd == "launch-settings":
            result = load_launch_settings(paths["shell_json"])
        else:
            raise ValueError("unknown command")
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1

    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
